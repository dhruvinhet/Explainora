"""Word-level narration timing.

The narrator (Kokoro) already decides how long every phoneme lasts: its
duration predictor's output is what lays the speech out in time. The released
ONNX export just does not return that tensor, so ``timed_kokoro_model``
derives a copy of the model whose graph also outputs it (named ``duration``,
the name kokoro-onnx looks for). The audio is bit-identical; kokoro-onnx then
reports when each phoneme is spoken, and ``word_timings`` turns phoneme spans
into word spans.

When the timed model is unavailable the sentence boundaries are still exact
(each sentence is voiced on its own), and words inside a sentence are placed
in proportion to their phoneme length; such timings are marked ``estimated``.

``align_display_words`` maps the spoken words (numbers spelled out, symbols
expanded) back onto the words of the written narration, which is what
captions, the transcript and visual cues use.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

DURATION_TENSOR = "/encoder/Gather_output_0"
TIMED_OUTPUT = "duration"
_STRESS = re.compile(r"[ˈˌː]")
_derive_lock = threading.Lock()


# ----------------------------------------------------------------------------
# Timed model
# ----------------------------------------------------------------------------

def _timed_model_path(source: Path) -> Path:
    configured = os.environ.get("KOKORO_TIMED_MODEL", "").strip()
    if configured:
        return Path(configured)
    cache_root = Path(os.environ.get("WORK_DIR", Path(__file__).resolve().parent / "work")) / "models"
    stat = source.stat()
    return cache_root / f"{source.stem}-timed-{stat.st_size}-{int(stat.st_mtime)}.onnx"


def derive_timed_model(source: Path, destination: Path) -> Path:
    """Write a copy of the Kokoro graph that also outputs phoneme durations."""
    import onnx

    model = onnx.load(str(source))
    graph = model.graph
    if any(output.name == TIMED_OUTPUT for output in graph.output):
        onnx.save(model, str(destination))
        return destination
    produced = {name for node in graph.node for name in node.output}
    if DURATION_TENSOR not in produced:
        raise ValueError("This Kokoro export has no duration tensor to expose")
    graph.node.append(onnx.helper.make_node("Identity", [DURATION_TENSOR], [TIMED_OUTPUT], name="explainora_duration"))
    graph.output.append(onnx.helper.make_tensor_value_info(TIMED_OUTPUT, onnx.TensorProto.INT64, None))
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + f".{os.getpid()}.part")
    onnx.save(model, str(partial))
    os.replace(partial, destination)
    return destination


def timed_kokoro_model(source: str | Path) -> Optional[Path]:
    """Path of the duration-reporting model, deriving it once if needed.

    Returns ``None`` (the caller keeps the plain model) when the copy cannot
    be made, e.g. without the ``onnx`` package or write access.
    """
    source = Path(source)
    if not source.is_file():
        return None
    target = _timed_model_path(source)
    if target.is_file():
        return target
    with _derive_lock:
        if target.is_file():
            return target
        try:
            return derive_timed_model(source, target)
        except Exception as exc:  # noqa: BLE001 - narration still works untimed
            print(f"[word_timing] timed narrator model unavailable ({type(exc).__name__}: {exc})")
            return None


# ----------------------------------------------------------------------------
# Phonemes -> words
# ----------------------------------------------------------------------------

_PUNCTUATION = set(';:,.!?¡¿—–…"«»“”()[]{}-\'')


def _groups(phonemes: str) -> List[List[int]]:
    """Indexes of the phoneme characters of each space-separated group."""
    groups: List[List[int]] = []
    current: List[int] = []
    for index, char in enumerate(phonemes):
        if char.isspace():
            if current:
                groups.append(current)
                current = []
        elif char not in _PUNCTUATION:
            current.append(index)
    if current:
        groups.append(current)
    return groups


def word_spans_from_phonemes(
    words: Sequence[str],
    phonemes: str,
    starts: Sequence[float],
    ends: Sequence[float],
    word_phonemes: Optional[Sequence[str]] = None,
) -> List[Dict[str, Any]]:
    """Start/end of each word from per-phoneme spans of one utterance.

    ``phonemes[i]`` is spoken from ``starts[i]`` to ``ends[i]``. Usually the
    phoneme string has one space-separated group per word; when the
    phonemizer merged or split words, each word's own phonemes
    (``word_phonemes``) are aligned to the utterance instead.
    """
    if not words:
        return []
    groups = [g for g in _groups(phonemes) if g]
    if len(groups) == len(words):
        owner = groups
    elif word_phonemes is not None and len(word_phonemes) == len(words):
        owner = _align_words(phonemes, word_phonemes)
    else:
        owner = _proportional_groups(groups, words)
    spans: List[Dict[str, Any]] = []
    for word, indexes in zip(words, owner):
        if indexes:
            spans.append({"word": word, "start": float(starts[indexes[0]]), "end": float(ends[indexes[-1]])})
        else:
            spans.append({"word": word, "start": None, "end": None})
    return _fill_gaps(spans)


def _align_words(phonemes: str, word_phonemes: Sequence[str]) -> List[List[int]]:
    plain = [(i, c) for i, c in enumerate(phonemes) if not c.isspace() and not _STRESS.match(c)]
    target = "".join(c for _, c in plain)
    pieces: List[str] = []
    owners: List[int] = []
    for word_index, item in enumerate(word_phonemes):
        for char in _STRESS.sub("", item):
            if not char.isspace():
                pieces.append(char)
                owners.append(word_index)
    source = "".join(pieces)
    result: List[List[int]] = [[] for _ in word_phonemes]
    matcher = difflib.SequenceMatcher(None, source, target, autojunk=False)
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            result[owners[block.a + offset]].append(plain[block.b + offset][0])
    return result


def _proportional_groups(groups: List[List[int]], words: Sequence[str]) -> List[List[int]]:
    """Spread phoneme characters over words by written length (last resort)."""
    flat = [index for group in groups for index in group]
    if not flat:
        return [[] for _ in words]
    weights = [max(1, len(re.sub(r"\W", "", w))) for w in words]
    total = sum(weights)
    result, cursor = [], 0.0
    for weight in weights:
        share = len(flat) * weight / total
        start, end = int(round(cursor)), int(round(cursor + share))
        result.append(flat[start:max(start + 1, end)] if start < len(flat) else [flat[-1]])
        cursor += share
    return result


def _fill_gaps(spans: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Give unplaced words the time between their placed neighbours."""
    known = [i for i, span in enumerate(spans) if span["start"] is not None]
    if not known:
        return spans
    for index, span in enumerate(spans):
        if span["start"] is not None:
            continue
        before = max((i for i in known if i < index), default=None)
        after = min((i for i in known if i > index), default=None)
        low = spans[before]["end"] if before is not None else spans[after]["start"]
        high = spans[after]["start"] if after is not None else spans[before]["end"]
        span["start"] = span["end"] = float(low if before is not None else high)
        if high > low:
            span["end"] = float(high)
    return spans


def proportional_word_spans(words: Sequence[str], start: float, end: float, weights: Optional[Sequence[int]] = None) -> List[Dict[str, Any]]:
    """Estimated spans inside an exactly known utterance window."""
    weights = list(weights or [max(1, len(re.sub(r"\W", "", w))) for w in words])
    total = max(1, sum(weights))
    spans, cursor = [], float(start)
    for word, weight in zip(words, weights):
        width = (float(end) - float(start)) * weight / total
        spans.append({"word": word, "start": round(cursor, 4), "end": round(cursor + width, 4)})
        cursor += width
    return spans


# ----------------------------------------------------------------------------
# Spoken words -> written words
# ----------------------------------------------------------------------------

def _norm(token: str) -> str:
    return re.sub(r"[^a-z0-9]", "", token.casefold())


def align_display_words(display_text: str, spoken: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Time each written word from the spoken-word timings.

    Written words that were spoken differently ("2%" -> "two percent") take
    the span of the spoken words between their matched neighbours.
    """
    display = display_text.split()
    if not display:
        return []
    if not spoken:
        return [{"word": w, "start": None, "end": None} for w in display]
    a = [_norm(w) for w in display]
    b = [_norm(s["word"]) for s in spoken]
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    result: List[Dict[str, Any]] = [{"word": w, "start": None, "end": None} for w in display]
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                source = spoken[j1 + offset]
                result[i1 + offset].update(start=source["start"], end=source["end"])
        elif tag == "replace" and j2 > j1:
            span_start, span_end = spoken[j1]["start"], spoken[j2 - 1]["end"]
            for index, window in zip(range(i1, i2), proportional_word_spans(display[i1:i2], span_start, span_end)):
                result[index].update(start=window["start"], end=window["end"])
    filled = _fill_gaps(result)
    last_end = 0.0
    for word in filled:
        if word["start"] is None:
            word["start"] = word["end"] = last_end
        word["start"] = round(max(float(word["start"]), 0.0), 3)
        word["end"] = round(max(float(word["end"]), word["start"]), 3)
        last_end = word["end"]
    return filled


# ----------------------------------------------------------------------------
# Sidecar files
# ----------------------------------------------------------------------------

def timings_path(wav_path: str | Path) -> Path:
    return Path(wav_path).with_suffix(".words.json")


def write_timings(wav_path: str | Path, words: List[Dict[str, Any]], source: str) -> Path:
    path = timings_path(wav_path)
    path.write_text(json.dumps({"source": source, "words": words}, ensure_ascii=False), encoding="utf-8")
    return path


def read_timings(wav_path: str | Path) -> Optional[Dict[str, Any]]:
    path = timings_path(wav_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("words"), list):
        return None
    return data


def move_timings(source_wav: str | Path, destination_wav: str | Path) -> None:
    source = timings_path(source_wav)
    if source.is_file():
        os.replace(source, timings_path(destination_wav))


CUE_MAX_TOKENS = 4
_JOINERS = re.compile(r"[\s\-‐‑‒–—―/]+")
_CUE_STOPWORDS = frozenset(
    "a an the of to in on at by for and or with from into its it is are was be as that this your our their".split()
)


def find_phrase(words: Sequence[Dict[str, Any]], phrase: str, after_index: int = 0, max_gap: int = 3) -> Optional[int]:
    """Index of the written word where ``phrase`` starts being spoken.

    The phrase's content words (stop words dropped unless that leaves none;
    only the first ``CUE_MAX_TOKENS`` count, so a long line is cued by how it
    starts) must be spoken in order, each within ``max_gap`` words of the
    previous match. Word forms are compared by stem ("outpaces" = "outpace").
    One content word in three may be missing, so "New balance becomes base"
    matches "the new balance is the base" but never an unrelated sentence.
    """
    tokens = [_norm(t) for t in _JOINERS.split(phrase) if _norm(t)]
    content = ([t for t in tokens if t not in _CUE_STOPWORDS] or tokens)[:CUE_MAX_TOKENS]
    if not content:
        return None
    stems = [_stem(t) for t in content]
    # A written word can hold several spoken words ("antigen—dead", "raw‑material",
    # "and/or"): match on those parts and report the written word they belong to.
    spoken: List[str] = []
    owner: List[int] = []
    for index, word in enumerate(words):
        for part in _JOINERS.split(str(word.get("word", ""))):
            if _norm(part):
                spoken.append(_stem(_norm(part)))
                owner.append(index)
    first_part = next((i for i, o in enumerate(owner) if o >= max(0, after_index)), len(owner))
    allowed_missing = len(content) // 3
    best: Optional[Tuple[int, int]] = None
    for start in range(first_part, len(spoken)):
        for first in range(0, allowed_missing + 1):
            if first >= len(stems) or spoken[start] != stems[first]:
                continue
            missing, position = first, start
            for stem in stems[first + 1:]:
                found = next(
                    (j for j in range(position + 1, min(len(spoken), position + 2 + max_gap)) if spoken[j] == stem),
                    None,
                )
                if found is None:
                    missing += 1
                    if missing > allowed_missing:
                        break
                else:
                    position = found
            if missing <= allowed_missing and (best is None or missing < best[1]):
                best = (start, missing)
                if missing == 0:
                    return owner[start]
        if best is not None and best[0] < start - 2 * len(stems):
            break
    return owner[best[0]] if best else None


def _stem(token: str) -> str:
    """Crude English stem: enough to equate inflected forms of one word."""
    word = token
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 4 and re.search(r"(ss|x|z|ch|sh)es$", word):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            word = word[: -len(suffix)]
            if len(word) > 2 and word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]
            break
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def iter_sentences(words: Iterable[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    sentences: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    for word in words:
        current.append(word)
        if re.search(r"[.!?][\"')\]]*$", str(word.get("word", ""))):
            sentences.append(current)
            current = []
    if current:
        sentences.append(current)
    return sentences
