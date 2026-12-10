"""
scene_renderer.py - Turn one storyboard scene into a narrated, word-synced MP4.

A scene is a diagram from ``diagram_templates`` plus its narration audio and
the narration's word timings (``word_timing``). Each diagram element appears
when the narrator says its cue words; the element just named is highlighted
until the next one is said; the burnt-in caption highlights the word being
spoken. The same word timings are stored for the player transcript and the
web captions, so everything shares one clock.

Frames are drawn only when something visible changes, sampled at the
segment frame rate, and handed to ffmpeg's concat demuxer with per-frame
durations, so a mostly still diagram costs a few dozen rasterisations rather
than one per frame. Encoding settings match ``fast_render`` so segments can be
stream-copied together by ``IncrementalVideoAssembler``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import diagram_templates as dt
from fast_render import CRF, PRESET, SCENE_FPS, VIDEO_HEIGHT, VIDEO_WIDTH
from tts_engine import FFMPEG_BIN, audio_duration_seconds
from word_timing import find_phrase

SCENE_TAIL_SECONDS = 0.6      # hold the finished diagram briefly after speech
CAPTION_MAX_WORDS = 9         # words per caption line
CAPTION_MAX_SECONDS = 4.0     # never keep one caption line up longer than this
# A scene encode normally takes a few seconds. One that runs far past this is
# hung (a stuck ffmpeg, a starved CPU) and is killed and tried once more, so a
# single bad encode cannot stall a whole video for minutes.
ENCODE_TIMEOUT_BASE_SECONDS = max(10.0, float(os.environ.get("SCENE_ENCODE_TIMEOUT_SECONDS", "45")))
ENCODE_TIMEOUT_PER_SECOND = 2.0
ENCODE_ATTEMPTS = 2
LOGGER = logging.getLogger(__name__)


class SceneRenderError(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# Timing
# ----------------------------------------------------------------------------

def schedule_elements(diagram: dt.Diagram, words: Sequence[Dict[str, Any]], duration: float) -> Dict[str, Any]:
    """When each element starts appearing, and which cues were actually said.

    Required cues (labels) are matched in diagram order, each search starting
    after the previous match and falling back to the whole narration. A label
    that is never said is placed between its matched neighbours so the
    diagram still builds in order, and is reported in ``missed``. Headings
    (``optional``) use their cue when it is said and otherwise appear with the
    element they belong to; pure followers (arrows, formulas) always do.
    """
    starts: Dict[str, float] = {}
    cue_word: Dict[str, int] = {}
    missed: List[str] = []
    cued = [e for e in diagram.elements if not e.follows and e.cue]
    cursor = 0
    raw: List[Optional[float]] = []
    for element in cued:
        index = None
        if words:
            index = find_phrase(words, element.cue, cursor)
            if index is None:
                index = find_phrase(words, element.cue, 0)
        if index is None:
            raw.append(None)
            missed.append(element.id)
            continue
        cue_word[element.id] = index
        cursor = index + 1
        raw.append(max(0.0, float(words[index]["start"]) - element.lead))
    # Unsaid labels: interpolate between matched neighbours.
    speech_end = float(words[-1]["end"]) if words else max(0.5, duration - SCENE_TAIL_SECONDS)
    for i, value in enumerate(raw):
        if value is not None:
            continue
        before = next((raw[j] for j in range(i - 1, -1, -1) if raw[j] is not None), 0.0)
        after_index = next((j for j in range(i + 1, len(raw)) if raw[j] is not None), None)
        after = raw[after_index] if after_index is not None else speech_end
        gap_count = (after_index if after_index is not None else len(raw)) - i + 1
        raw[i] = before + (after - before) / max(1, gap_count)
    for element, value in zip(cued, raw):
        starts[element.id] = float(value or 0.0)
    for element in diagram.elements:
        if element.optional and element.cue and words:
            index = find_phrase(words, element.cue, 0)
            if index is not None:
                cue_word[element.id] = index
                starts[element.id] = max(0.0, float(words[index]["start"]) - element.lead)
    pending = [e for e in diagram.elements if e.id not in starts]
    for _ in range(len(pending) + 1):
        for element in list(pending):
            anchor = element.follows
            if anchor is None or anchor in starts or not any(e.id == anchor for e in diagram.elements):
                base = starts.get(anchor, 0.0) if anchor else 0.0
                starts[element.id] = max(0.0, base + element.delay)
                pending.remove(element)
    latest = max(0.0, duration - 0.25)
    for element in diagram.elements:
        starts[element.id] = min(starts[element.id], max(0.0, latest - element.duration))
    focusable = [e.id for e in diagram.elements if e.id in cue_word or (not e.follows and e.cue)]
    return {"starts": starts, "cue_word": cue_word, "missed": missed, "cued": focusable,
            "required": [e.id for e in cued]}


def caption_lines(words: Sequence[Dict[str, Any]]) -> List[Tuple[int, int]]:
    """Split the narration into caption lines: [start, end) word ranges."""
    lines: List[Tuple[int, int]] = []
    start = 0
    for i, word in enumerate(words):
        text = str(word.get("word", ""))
        count = i - start + 1
        span = float(word["end"]) - float(words[start]["start"])
        sentence_end = text.endswith((".", "!", "?", ":", ";"))
        clause_end = text.endswith(",") and count >= 5
        if sentence_end or clause_end or count >= CAPTION_MAX_WORDS or span >= CAPTION_MAX_SECONDS:
            lines.append((start, i + 1))
            start = i + 1
    if start < len(words):
        lines.append((start, len(words)))
    return lines


def _state_at(t: float, diagram: dt.Diagram, schedule: Dict[str, Any], words: Sequence[Dict[str, Any]],
              lines: Sequence[Tuple[int, int]], captions: bool) -> Tuple:
    starts = schedule["starts"]
    progress = []
    for element in diagram.elements:
        p = (t - starts[element.id]) / max(0.05, element.duration)
        progress.append(round(max(0.0, min(1.0, p)), 3))
    # The highlighted element is the cued one whose reveal started most recently.
    focus = None
    best = -1.0
    for element_id in schedule["cued"]:
        s = starts[element_id]
        if s <= t and s >= best:
            focus, best = element_id, s
    caption_key = None
    if captions and words:
        for line_start, line_end in lines:
            first = float(words[line_start]["start"])
            last = float(words[line_end - 1]["end"])
            nxt = float(words[line_end]["start"]) if line_end < len(words) else last + 0.6
            if first - 0.05 <= t < max(last + 0.25, min(nxt, last + 0.6)):
                active = -1
                for k in range(line_start, line_end):
                    if float(words[k]["start"]) <= t < float(words[k]["end"]) + 0.08:
                        active = k - line_start
                caption_key = (line_start, line_end, active)
                break
    return tuple(progress), focus, caption_key


def frame_states(diagram: dt.Diagram, schedule: Dict[str, Any], words: Sequence[Dict[str, Any]], duration: float,
                 captions: bool, fps: int = SCENE_FPS) -> List[Tuple[Tuple, int]]:
    """Run-length list of (state, frame_count) covering ``duration`` at ``fps``."""
    lines = caption_lines(words) if captions else []
    total = max(1, int(math.ceil(duration * fps)))
    runs: List[Tuple[Tuple, int]] = []
    for frame in range(total):
        state = _state_at(frame / fps, diagram, schedule, words, lines, captions)
        if runs and runs[-1][0] == state:
            runs[-1] = (state, runs[-1][1] + 1)
        else:
            runs.append((state, 1))
    return runs


def _state_svg(state: Tuple, diagram: dt.Diagram, words: Sequence[Dict[str, Any]]) -> str:
    progress_values, focus, caption_key = state
    progress = {e.id: p for e, p in zip(diagram.elements, progress_values)}
    caption = ""
    if caption_key:
        line_start, line_end, active = caption_key
        caption = dt.caption_svg([str(w["word"]) for w in words[line_start:line_end]], active, diagram.theme)
    return diagram.frame(progress, focus, caption)


# ----------------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------------

def _rasterize(svg: str, path: Path) -> None:
    import cairosvg

    cairosvg.svg2png(bytestring=svg.encode("utf-8"), write_to=str(path),
                     output_width=VIDEO_WIDTH, output_height=VIDEO_HEIGHT)


def encode_timeout(duration: float) -> float:
    """Seconds one scene encode may take before it counts as hung."""
    return round(ENCODE_TIMEOUT_BASE_SECONDS + ENCODE_TIMEOUT_PER_SECOND * max(0.0, duration), 1)


def _encode(cmd: List[str], output: Path, timeout: float) -> int:
    """Run the encode, killing and retrying it once if it fails or hangs.

    Returns the number of attempts used; raises SceneRenderError when every
    attempt failed."""
    problem = ""
    for attempt in range(1, ENCODE_ATTEMPTS + 1):
        output.unlink(missing_ok=True)
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            problem = f"Scene encode took longer than {timeout:.0f}s"
        else:
            if result.returncode == 0 and output.is_file():
                return attempt
            problem = f"Scene encode failed: {result.stderr.strip()[-400:]}"
        LOGGER.warning("scene_encode_retry", extra={"attempt": attempt, "problem": problem[:200]})
    raise SceneRenderError(problem + f" (after {ENCODE_ATTEMPTS} attempts)")


def render_scene(
    *,
    template: str,
    data: Dict[str, Any],
    title: str,
    theme: Dict[str, Any],
    words: Sequence[Dict[str, Any]],
    audio_wav: Path,
    scene_dir: Path,
    captions: bool,
) -> Dict[str, Any]:
    """Render ``scene_dir/segment.mp4`` and ``scene_dir/scene.png``.

    Returns the segment duration, how many element cues were said (for the
    quality report) and the element start times (stored for the player).
    """
    scene_dir = Path(scene_dir)
    scene_dir.mkdir(parents=True, exist_ok=True)
    frames_dir = scene_dir / "frames"
    shutil.rmtree(frames_dir, ignore_errors=True)
    frames_dir.mkdir()
    diagram = dt.build_diagram(template, data, title, theme, captions=captions)
    speech = audio_duration_seconds(audio_wav)
    if speech <= 0:
        raise SceneRenderError("The scene narration audio is empty")
    duration = round(speech + SCENE_TAIL_SECONDS, 3)
    schedule = schedule_elements(diagram, words, duration)
    runs = frame_states(diagram, schedule, words, duration, captions)

    rendered: Dict[Tuple, Path] = {}
    concat_lines: List[str] = []
    for state, count in runs:
        path = rendered.get(state)
        if path is None:
            path = frames_dir / f"f{len(rendered):05d}.png"
            _rasterize(_state_svg(state, diagram, words), path)
            rendered[state] = path
        concat_lines.append(f"file '{path.name}'")
        concat_lines.append(f"duration {count / SCENE_FPS:.6f}")
    concat_lines.append(f"file '{rendered[runs[-1][0]].name}'")
    concat_file = frames_dir / "frames.txt"
    concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")

    poster = scene_dir / "scene.png"
    final_state = (tuple(1.0 for _ in diagram.elements), None, None)
    _rasterize(_state_svg(final_state, diagram, words), poster)

    output = scene_dir / "segment.mp4"
    cmd = [
        FFMPEG_BIN, "-y", "-loglevel", "error",
        "-f", "concat", "-safe", "0", "-i", str(concat_file),
        "-i", str(audio_wav),
        "-filter_complex",
        f"[0:v]fps={SCENE_FPS},format=yuv420p[v];[1:a]loudnorm=I=-16:TP=-1.5:LRA=7,apad[a]",
        "-map", "[v]", "-map", "[a]",
        "-t", f"{duration:.6f}",
        "-c:v", "libx264", "-preset", PRESET, "-pix_fmt", "yuv420p", "-crf", str(CRF), "-r", str(SCENE_FPS),
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "1",
        str(output),
    ]
    attempts = _encode(cmd, output, encode_timeout(duration))
    shutil.rmtree(frames_dir, ignore_errors=True)
    element_times = {
        element.id: round(schedule["starts"][element.id], 3) for element in diagram.elements
    }
    info = {
        "duration_seconds": round(audio_duration_seconds(output), 3),
        "speech_seconds": round(speech, 3),
        "frames_drawn": len(rendered),
        "encode_attempts": attempts,
        "cues_total": len(schedule["required"]),
        "cues_said": len([i for i in schedule["required"] if i in schedule["cue_word"]]),
        "cues_missed": [e.cue for e in diagram.elements if e.id in schedule["missed"] and e.cue],
        "element_times": element_times,
    }
    (scene_dir / "render.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return info
