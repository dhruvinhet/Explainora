"""
answer_pipeline.py - The answer-first video pipeline.

1. ``answer_writer`` writes and critiques the written answer (stored on the job).
2. ``storyboard`` turns the answer into scenes: narration + a template diagram.
3. Optionally the owner reviews/edits the script before rendering.
4. Scenes are voiced and rendered in parallel; each finished scene is
   appended to the live stream and reported, so Studio fills in progressively.

Word timings come from the narrator's own phoneme durations (Kokoro); when
the narrator cannot report them, forced alignment by speech recognition is
used, and an even spread over the measured audio is the last resort. The same
per-word timings drive the diagram reveals, the burnt-in captions (when on)
and the player transcript/captions.

The module knows nothing about Flask or the database: ``app.py`` passes hooks.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import diagram_templates as dt
from answer_writer import write_answer
from scene_renderer import render_scene
from storyboard import build_storyboard, scene_budget

SCENE_WORKERS = max(1, int(os.environ.get("SCENE_WORKERS", "3")))
# A voiced scene longer than its share of the requested length by more than
# FIT_OVER (or shorter by more than FIT_UNDER) is rewritten to fit, once.
FIT_OVER = 1.07
FIT_UNDER = 0.90
TTS_WORKERS = max(1, int(os.environ.get("TTS_WORKERS", "2")))
_tts_slots = threading.BoundedSemaphore(TTS_WORKERS)


@dataclass
class Hooks:
    """Callbacks into the host application (all optional)."""

    stage: Callable[[str, int, str], None] = lambda stage, progress, detail: None
    answer_ready: Callable[[Dict[str, Any]], None] = lambda answer: None
    script_ready: Callable[[Dict[str, Any]], None] = lambda storyboard: None
    review: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    scene_started: Callable[[int], None] = lambda index: None
    scene_ready: Callable[[int, Dict[str, Any]], None] = lambda index, info: None
    cancel_check: Callable[[], None] = lambda: None
    timings: Dict[str, float] = field(default_factory=dict)


# ----------------------------------------------------------------------------
# Script edits from the review step
# ----------------------------------------------------------------------------

def apply_script_edits(storyboard: Dict[str, Any], edits: Any) -> Dict[str, Any]:
    """Storyboard with the owner's title/narration edits applied.

    Only text the owner can see is editable; diagrams stay as planned. An
    edited scene is re-checked so the quality report says if the new wording
    no longer names a label (it is still rendered, with that label timed
    between its neighbours). Raises ValueError for unusable edits.
    """
    if not isinstance(edits, dict):
        raise ValueError("edits must be an object")
    result = json.loads(json.dumps(storyboard))
    scenes = result["scenes"]
    edited = edits.get("scenes") or []
    if not isinstance(edited, list):
        raise ValueError("scenes must be a list")
    budget = storyboard.get("budget") or scene_budget(60)
    for item in edited:
        if not isinstance(item, dict):
            raise ValueError("each scene edit must be an object")
        try:
            index = int(item.get("index"))
        except (TypeError, ValueError):
            raise ValueError("each scene edit needs its index") from None
        if not 0 <= index < len(scenes):
            raise ValueError(f"scene {index + 1} does not exist")
        scene = scenes[index]
        if "title" in item:
            title = " ".join(str(item.get("title") or "").split())
            if not 1 <= len(title) <= 80:
                raise ValueError(f"scene {index + 1} title must be 1-80 characters")
            scene["title"] = title
        if "narration" in item:
            narration = " ".join(str(item.get("narration") or "").split())
            words = len(narration.split())
            if not 3 <= words <= int(budget["scene_words_range"][1] * 1.5):
                raise ValueError(f"scene {index + 1} narration must be 3-{int(budget['scene_words_range'][1] * 1.5)} words")
            scene["narration"] = narration
        scene["edited"] = True
    if edits.get("title"):
        title = " ".join(str(edits["title"]).split())
        if not 1 <= len(title) <= 90:
            raise ValueError("title must be 1-90 characters")
        result["title"] = title
    return result


# ----------------------------------------------------------------------------
# Narration and word timings
# ----------------------------------------------------------------------------

def narrate(narration: str, wav: Path, *, job_id: Optional[str]) -> Dict[str, Any]:
    """Voice one scene and time every written word of its narration."""
    from tts_engine import audio_duration_seconds, synthesize, word_timestamps
    from word_timing import align_display_words, proportional_word_spans, read_timings

    with _tts_slots:
        synthesize(narration, wav, job_id=job_id)
    seconds = audio_duration_seconds(wav)
    timings = read_timings(wav)
    source = (timings or {}).get("source")
    spoken = (timings or {}).get("words") or []
    if source != "kokoro_durations":
        aligned = None
        try:
            aligned = word_timestamps(wav, job_id=job_id)
        except Exception as exc:  # noqa: BLE001 - fall back to an estimate
            print(f"[answer] forced alignment unavailable: {type(exc).__name__}")
        if aligned:
            spoken, source = aligned, "forced_alignment"
        elif not spoken:
            spoken = proportional_word_spans(narration.split(), 0.15, max(0.3, seconds - 0.15))
            source = "estimated"
    words = align_display_words(narration, spoken)
    return {"seconds": seconds, "words": words, "timing_source": source or "estimated"}


# ----------------------------------------------------------------------------
# Rendering
# ----------------------------------------------------------------------------

# The length fit is optional polish: a rewrite that has not come back within
# this many seconds (rate limits, a slow provider) is abandoned and the scene
# renders with its first narration, so the fit can never stall a video.
FIT_DEADLINE_SECONDS = max(5.0, float(os.environ.get("SCENE_FIT_DEADLINE_SECONDS", "40")))
_fit_pool = None
_fit_pool_lock = threading.Lock()


def _fit_executor():
    global _fit_pool
    with _fit_pool_lock:
        if _fit_pool is None:
            _fit_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="length_fit")
        return _fit_pool


def _fit_to_allowance(scene: Dict[str, Any], voice: Dict[str, Any], wav: Path, *, job_id: str,
                      audience: str) -> Dict[str, Any]:
    """Rewrite and re-voice a scene whose speech misses its time allowance.

    ``scene["allow_seconds"]`` is the scene's share of the requested length.
    The rewrite keeps every diagram label and adds no numbers; the version
    closer to the allowance is kept. Returns the voice to use and records what
    happened in ``scene["length_fit"]``."""
    from storyboard import fit_scene_length

    allow = float(scene.get("allow_seconds") or 0)
    if allow <= 0 or scene.get("edited"):
        return voice
    ratio = voice["seconds"] / allow
    if FIT_UNDER <= ratio <= FIT_OVER:
        return voice
    words = len(scene["narration"].split())
    target_words = max(5, int(round(words / ratio)))
    fit = {"allow_seconds": round(allow, 2), "before_seconds": round(voice["seconds"], 2),
           "before_words": words, "target_words": target_words}
    future = _fit_executor().submit(fit_scene_length, dict(scene), target_words, audience=audience, job_id=job_id)
    try:
        narration = future.result(timeout=FIT_DEADLINE_SECONDS)
    except Exception as exc:  # noqa: BLE001 - the scene still renders at its first length
        future.cancel()
        error = f"no rewrite within {FIT_DEADLINE_SECONDS:.0f}s" if isinstance(exc, FutureTimeout) else str(exc)
        scene["length_fit"] = {**fit, "result": "failed", "error": error[:200]}
        return voice
    retry_wav = wav.with_name("narration.fit.wav")
    candidate = narrate(narration, retry_wav, job_id=job_id)
    if abs(candidate["seconds"] / allow - 1) < abs(ratio - 1):
        os.replace(retry_wav, wav)
        for suffix in (".words.json",):
            fitted = retry_wav.with_suffix(suffix)
            if fitted.exists():
                os.replace(fitted, wav.with_suffix(suffix))
        scene["narration"] = narration
        scene["length_fit"] = {**fit, "result": "fitted", "after_seconds": round(candidate["seconds"], 2),
                               "after_words": len(narration.split())}
        return candidate
    retry_wav.unlink(missing_ok=True)
    scene["length_fit"] = {**fit, "result": "kept", "after_seconds": round(candidate["seconds"], 2)}
    return voice


def _render_one(index: int, scene: Dict[str, Any], *, job_id: str, job_dir: Path, theme: Dict[str, Any],
                captions: bool, hooks: Hooks, audience: str = "") -> Dict[str, Any]:
    hooks.cancel_check()
    hooks.scene_started(index)
    scene_dir = job_dir / "segments" / f"scene_{index + 1:03d}"
    scene_dir.mkdir(parents=True, exist_ok=True)
    started = time.time()
    scene = dict(scene)
    voice = narrate(scene["narration"], scene_dir / "narration.wav", job_id=job_id)
    hooks.cancel_check()
    voice = _fit_to_allowance(scene, voice, scene_dir / "narration.wav", job_id=job_id, audience=audience)
    hooks.cancel_check()
    info = render_scene(
        template=scene["template"], data=scene["visual"], title=scene["title"], theme=theme,
        words=voice["words"], audio_wav=scene_dir / "narration.wav", scene_dir=scene_dir, captions=captions,
    )
    record = {
        "index": index,
        "scene_id": index + 1,
        "title": scene["title"],
        "narration": scene["narration"],
        "template": scene["template"],
        "visual": scene["visual"],
        "covers": scene.get("covers", []),
        "words": voice["words"],
        "timing_source": voice["timing_source"],
        "length_fit": scene.get("length_fit"),
        "render_seconds": round(time.time() - started, 2),
        **info,
    }
    (scene_dir / "scene.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return record


def render_scenes(scenes: List[Dict[str, Any]], *, job_id: str, job_dir: Path, style: Optional[str], captions: bool,
                  hooks: Hooks, assembler=None, only: Optional[List[int]] = None,
                  audience: str = "") -> List[Dict[str, Any]]:
    """Render ``scenes`` (or just the indexes in ``only``) in parallel, in
    lesson order as far as possible, appending each to ``assembler``."""
    theme = dt.theme_for_style(style)
    targets = [i for i in range(len(scenes)) if only is None or i in only]
    results: Dict[int, Dict[str, Any]] = {}
    errors: List[BaseException] = []
    with ThreadPoolExecutor(max_workers=min(SCENE_WORKERS, max(1, len(targets)))) as pool:
        futures = {
            pool.submit(_render_one, i, scenes[i], job_id=job_id, job_dir=job_dir, theme=theme,
                        captions=captions, hooks=hooks, audience=audience): i
            for i in targets
        }
        for future in as_completed(futures):
            index = futures[future]
            try:
                record = future.result()
            except BaseException as exc:  # noqa: BLE001 - re-raised after the pool drains
                errors.append(exc)
                for other in futures:
                    other.cancel()
                continue
            results[index] = record
            if assembler is not None:
                total = assembler.add_scene(job_dir / "segments" / f"scene_{index + 1:03d}" / "segment.mp4",
                                            scene_id=index + 1)
                record["stream_total_seconds"] = round(max(0.0, total), 3)
            hooks.scene_ready(index, record)
    if errors:
        raise errors[0]
    return [results[i] for i in targets]


# ----------------------------------------------------------------------------
# Quality report
# ----------------------------------------------------------------------------

def quality_report(storyboard: Dict[str, Any], records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Per-scene checks and the user-facing warnings (same shape as before)."""
    repairs = {r["scene"]: r["kind"] for r in storyboard.get("quality", {}).get("repairs", [])}
    fallback = [r["scene_id"] for r in records if repairs.get(r["scene_id"]) == "fallback"]
    unsynced = [r["scene_id"] for r in records if r.get("cues_missed")]
    edited_unsynced = [r["scene_id"] for r in records if r.get("cues_missed") and storyboard["scenes"][r["index"]].get("edited")]
    warnings = []
    if fallback:
        warnings.append({"code": "fallback_visual",
                         "message": "Some scenes use a simple key-idea card instead of a full diagram.",
                         "scene_ids": fallback})
    if unsynced:
        warnings.append({"code": "visual_not_narrated",
                         "message": "Some diagram labels are not named in the narration, so they appear between the spoken ones.",
                         "scene_ids": unsynced})
    cues_total = sum(int(r.get("cues_total") or 0) for r in records)
    cues_said = sum(int(r.get("cues_said") or 0) for r in records)
    return {
        "pipeline": "answer_first",
        "visual_warnings": warnings,
        "scenes": [
            {"scene_id": r["scene_id"], "template": r["template"], "cues_total": r.get("cues_total"),
             "cues_said": r.get("cues_said"), "cues_missed": r.get("cues_missed"), "repair": repairs.get(r["scene_id"]),
             "timing_source": r.get("timing_source"), "duration_seconds": r.get("duration_seconds"),
             "frames_drawn": r.get("frames_drawn")}
            for r in records
        ],
        "visual_narration_match": round(cues_said / cues_total, 4) if cues_total else 1.0,
        "fallback_scenes": len(fallback),
        "unsynced_scenes": len(unsynced),
        "edited_unsynced_scenes": len(edited_unsynced),
        "storyboard": storyboard.get("quality", {}),
    }


def write_evaluation(path: Path, *, job_id: str, request: Dict[str, Any], answer: Dict[str, Any],
                     storyboard: Dict[str, Any], records: List[Dict[str, Any]], report: Dict[str, Any],
                     timings: Dict[str, float], final_duration: float) -> Path:
    summary = {
        "pipeline": "answer_first",
        "visual_warnings": report["visual_warnings"],
        "problem_3_status": "pass" if not report["visual_warnings"] else "warn",
        "visual_narration_match": report["visual_narration_match"],
        "fallback_scenes": report["fallback_scenes"],
        "unsynced_scenes": report["unsynced_scenes"],
        "scene_count": len(records),
        "final_duration_seconds": final_duration,
        "duration": report.get("duration"),
        "timings": timings,
    }
    data = {
        "job_id": job_id,
        "request": request,
        "summary": summary,
        "answer_review": {"reviewed": answer.get("reviewed"), "issues_fixed": answer.get("issues_fixed", []),
                          "calculations": answer.get("calculations", [])},
        "storyboard_quality": storyboard.get("quality", {}),
        "scenes": report["scenes"],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


# ----------------------------------------------------------------------------
# The job
# ----------------------------------------------------------------------------

def plan_job(payload: Dict[str, Any], *, job_id: str, hooks: Hooks) -> Dict[str, Any]:
    """Write the answer and the storyboard (or reuse an approved one)."""
    prompt = str(payload["prompt"]).strip()
    audience = str(payload.get("audience") or "general learner").strip() or "general learner"
    target = float(payload["duration_seconds"])
    started = time.time()
    hooks.stage("planning", 4, "Writing the answer")
    answer = write_answer(prompt, audience, target, source_text=str(payload.get("source_text") or ""), job_id=job_id)
    hooks.timings["answer_seconds"] = round(time.time() - started, 2)
    hooks.cancel_check()
    hooks.answer_ready(answer)
    hooks.stage("planning", 10, "Turning the answer into scenes")
    storyboard = build_storyboard(answer, prompt, audience, target, job_id=job_id)
    hooks.timings["script_seconds"] = round(time.time() - started, 2)
    hooks.cancel_check()
    return {"answer": answer, "storyboard": storyboard}


def finish_storyboard(storyboard: Dict[str, Any]) -> Dict[str, Any]:
    """Make sure every scene (including edited ones) can be drawn.

    Diagrams were validated and repaired when the storyboard was built and
    edits only change text, so this normally changes nothing; a diagram that
    still cannot be drawn becomes a key-idea card and is reported."""
    from storyboard import _salvage, keyterm_fallback

    scenes = []
    repairs = list(storyboard.get("quality", {}).get("repairs", []))
    for index, scene in enumerate(storyboard["scenes"]):
        scene = dict(scene, index=index)
        scene.pop("marked_narration", None)
        try:
            try:
                scene["visual"] = dt.validate_visual(scene.get("template", ""), scene.get("visual"))
            except dt.VisualError:
                scene["visual"] = dt.validate_visual(scene.get("template", ""),
                                                     _salvage(scene.get("template", ""), scene.get("visual")))
        except dt.VisualError as exc:
            scene["template"], scene["visual"] = "keyterm", keyterm_fallback(scene)
            repairs = [r for r in repairs if r["scene"] != index + 1]
            repairs.append({"scene": index + 1, "kind": "fallback", "problems": [f"diagram: {exc}"]})
        scenes.append(scene)
    result = dict(storyboard, scenes=scenes)
    result["quality"] = dict(storyboard.get("quality", {}), repairs=repairs)
    return result


def with_allowances(scenes: List[Dict[str, Any]], target_seconds: float) -> List[Dict[str, Any]]:
    """Each scene's share of the requested length, by its share of the words.

    The shares add up to the requested length minus the short hold after each
    scene, so scenes that all meet their allowance make a video of the
    requested length (``_fit_to_allowance`` rewrites the ones that miss)."""
    from scene_renderer import SCENE_TAIL_SECONDS

    words = [max(1, len(str(s.get("narration") or "").split())) for s in scenes]
    speech = max(len(scenes) * 2.0, float(target_seconds) - SCENE_TAIL_SECONDS * len(scenes))
    return [dict(s, allow_seconds=round(speech * w / sum(words), 3)) for s, w in zip(scenes, words)]


def duration_report(target: float, final: float, records: List[Dict[str, Any]]) -> Dict[str, Any]:
    fits = [r.get("length_fit") for r in records if r.get("length_fit")]
    return {
        "target_seconds": round(float(target), 2),
        "final_seconds": round(float(final), 2),
        "error_ratio": round(float(final) / float(target) - 1, 4) if target else None,
        "scenes_fitted": sum(1 for f in fits if f.get("result") == "fitted"),
        "scenes_fit_kept": sum(1 for f in fits if f.get("result") in ("kept", "failed")),
    }


def run(payload: Dict[str, Any], *, job_id: str, job_dir: Path, output_dir: Path, captions: bool,
        hooks: Hooks, planned: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Run the whole job. Returns everything the host needs to publish it."""
    from incremental_video_assembler import IncrementalVideoAssembler
    from tts_engine import audio_duration_seconds

    started = time.time()
    job_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    planned = planned or plan_job(payload, job_id=job_id, hooks=hooks)
    answer, storyboard = planned["answer"], planned["storyboard"]
    hooks.script_ready(storyboard)
    if hooks.review is not None:
        hooks.stage("review", 12, "Waiting for you to review the script")
        storyboard = hooks.review(storyboard)
        hooks.cancel_check()
    storyboard = finish_storyboard(storyboard)
    (job_dir / "answer.json").write_text(json.dumps(answer, ensure_ascii=False, indent=2), encoding="utf-8")
    (job_dir / "storyboard.json").write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")

    hooks.stage("rendering", 14, f"Voicing and drawing {len(storyboard['scenes'])} scenes")
    assembler = IncrementalVideoAssembler(job_dir)
    render_started = time.time()
    target = float(payload["duration_seconds"])
    scenes = with_allowances(storyboard["scenes"], target)
    records = render_scenes(scenes, job_id=job_id, job_dir=job_dir, style=payload.get("style"),
                            captions=captions, hooks=hooks, assembler=assembler,
                            audience=str(payload.get("audience") or ""))
    # Narration fitted to length replaces the planned wording everywhere.
    storyboard = dict(storyboard, scenes=[dict(scene, narration=record["narration"])
                                          for scene, record in zip(storyboard["scenes"], records)])
    (job_dir / "storyboard.json").write_text(json.dumps(storyboard, ensure_ascii=False, indent=2), encoding="utf-8")
    hooks.cancel_check()
    hooks.stage("finalizing", 95, "Assembling the final video")
    stream = assembler.finish()
    final_mp4 = output_dir / "final.mp4"
    shutil.copy2(stream, final_mp4)
    final_duration = round(audio_duration_seconds(final_mp4), 3)
    offsets = assembler.scene_offsets()
    for record, offset in zip(records, offsets):
        record["start_seconds"] = offset["start_seconds"]
    hooks.timings.update({
        "render_seconds": round(time.time() - render_started, 2),
        "total_seconds": round(time.time() - started, 2),
    })
    report = quality_report(storyboard, records)
    report["duration"] = duration_report(target, final_duration, records)
    return {
        "answer": answer,
        "storyboard": storyboard,
        "scenes": records,
        "report": report,
        "final_path": final_mp4,
        "final_duration_seconds": final_duration,
        "timings": dict(hooks.timings),
    }


def transcript(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Video-time transcript: one entry per scene with absolute word times and
    the caption lines ([start, end) word ranges) used for burnt-in captions, so
    player captions follow exactly the same timings and line breaks."""
    from scene_renderer import caption_lines

    out = []
    for record in records:
        offset = float(record.get("start_seconds") or 0.0)
        out.append({
            "lines": [list(line) for line in caption_lines(record.get("words") or [])],
            "scene_index": record["index"],
            "title": record["title"],
            "start_seconds": round(offset, 3),
            "duration_seconds": record.get("duration_seconds"),
            "words": [
                {"w": w["word"], "s": round(offset + float(w["start"]), 3), "e": round(offset + float(w["end"]), 3)}
                for w in record.get("words") or []
            ],
        })
    return out


# ----------------------------------------------------------------------------
# Scene redo ("explain this part simpler")
# ----------------------------------------------------------------------------

def _stored_record(job_dir: Path, index: int) -> Optional[Dict[str, Any]]:
    scene_dir = job_dir / "segments" / f"scene_{index + 1:03d}"
    try:
        record = json.loads((scene_dir / "scene.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if (scene_dir / "segment.mp4").is_file() and isinstance(record, dict) else None


def redo_scene(manifest: Dict[str, Any], scene_index: int, *, job_id: str, job_dir: Path, output_dir: Path,
               call_json: Optional[Callable[..., Dict[str, Any]]] = None,
               cancel_check: Callable[[], None] = lambda: None) -> Dict[str, Any]:
    """Rewrite one scene more simply, re-render it and rebuild the video.

    Returns the updated manifest (also written to ``output_dir``) and leaves
    the new ``final.mp4`` in ``output_dir``. Scenes whose rendered files are no
    longer on this machine are rendered again from the manifest so the result
    is always complete."""
    from incremental_video_assembler import IncrementalVideoAssembler
    from storyboard import simplify_scene
    from tts_engine import audio_duration_seconds

    plan = manifest.get("plan") or {}
    scenes = [dict(s) for s in plan.get("scenes") or []]
    if not 0 <= scene_index < len(scenes):
        raise ValueError("That scene does not exist")
    request = manifest.get("request") or {}
    budget = manifest.get("storyboard_budget") or scene_budget(float(request.get("target_duration_seconds") or 60))
    new_scene, kind = simplify_scene(scenes[scene_index], manifest.get("answer") or {}, str(request.get("audience") or ""),
                                     budget, job_id=job_id, call_json=call_json)
    cancel_check()
    scenes[scene_index] = {**scenes[scene_index], **new_scene, "index": scene_index, "id": scene_index + 1,
                           "simplified": True}
    previous = _stored_record(job_dir, scene_index)
    if previous and previous.get("speech_seconds"):
        # The simpler version keeps the time the original scene had.
        scenes[scene_index]["allow_seconds"] = float(previous["speech_seconds"])
    stored = {i: _stored_record(job_dir, i) for i in range(len(scenes)) if i != scene_index}
    missing = [i for i in range(len(scenes)) if i == scene_index or stored.get(i) is None]
    hooks = Hooks(cancel_check=cancel_check)
    rendered = render_scenes(scenes, job_id=job_id, job_dir=job_dir, style=request.get("style"),
                             captions=bool(manifest.get("captions_burned_in")), hooks=hooks, only=missing,
                             audience=str(request.get("audience") or ""))
    for record in rendered:
        scenes[record["index"]]["narration"] = record["narration"]
    records = {**{i: r for i, r in stored.items() if r is not None}, **{r["index"]: r for r in rendered}}
    ordered = [records[i] for i in range(len(scenes))]

    assembly_dir = job_dir / f"redo-{int(time.time() * 1000)}"
    assembly_dir.mkdir(parents=True, exist_ok=True)
    try:
        assembler = IncrementalVideoAssembler(assembly_dir)
        for record in ordered:
            assembler.add_scene(job_dir / "segments" / f"scene_{record['index'] + 1:03d}" / "segment.mp4",
                                scene_id=record["index"] + 1)
        stream = assembler.finish()
        offsets = assembler.scene_offsets()
        staged = output_dir / "final.redo.mp4"
        shutil.copy2(stream, staged)
        final_duration = round(audio_duration_seconds(staged), 3)
        os.replace(staged, output_dir / "final.mp4")
    finally:
        shutil.rmtree(assembly_dir, ignore_errors=True)
    for record, offset in zip(ordered, offsets):
        record["start_seconds"] = offset["start_seconds"]

    storyboard_quality = dict((manifest.get("quality_details") or {}).get("storyboard") or {})
    repairs = [r for r in storyboard_quality.get("repairs", []) if r.get("scene") != scene_index + 1]
    if kind:
        repairs.append({"scene": scene_index + 1, "kind": kind, "problems": ["after simplifying"]})
    storyboard_quality["repairs"] = repairs
    report = quality_report({"scenes": scenes, "quality": storyboard_quality}, ordered)

    updated = json.loads(json.dumps(manifest))
    updated["plan"]["scenes"] = [
        {k: s.get(k) for k in ("id", "index", "title", "narration", "template", "visual", "covers", "simplified") if k in s}
        for s in scenes
    ]
    updated["segments"] = [
        {"scene_id": r["index"] + 1, "duration_seconds": r["duration_seconds"], "narration": r["narration"],
         "template": r["template"], "timing_source": r.get("timing_source")}
        for r in ordered
    ]
    updated["transcript"] = transcript(ordered)
    updated["final_duration_seconds"] = final_duration
    quality = dict(updated.get("quality") or {})
    quality.update({"visual_warnings": report["visual_warnings"],
                    "status": "pass" if not report["visual_warnings"] else "warn"})
    updated["quality"] = quality
    updated["quality_details"] = {k: v for k, v in report.items()}
    updated.setdefault("scene_redos", []).append({"scene_index": scene_index, "repair": kind,
                                                  "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    # Every published change to the media gets a new version, which the links
    # to the video and scene pictures carry so no cached copy of the old
    # files is shown for them.
    updated["media_version"] = int(updated.get("media_version") or 0) + 1
    (output_dir / "manifest.json").write_text(json.dumps(updated, ensure_ascii=False, indent=2), encoding="utf-8")
    return updated
