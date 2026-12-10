"""
storyboard.py - Turn the written answer into scenes: one idea, one diagram each.

Every scene has spoken narration and a diagram chosen from the template
library (``diagram_templates``) and filled with structured data. A scene is
only accepted when its diagram can be drawn and every label on it is said in
the narration (so each label can appear exactly when it is spoken). Together
the scenes must cover every part of the answer and fit the requested length.

Failing scenes are sent back to the model with the exact problems (at most two
repair rounds, keeping the better version each time). Anything still wrong is
repaired deterministically: list items the narration never mentions are
dropped when the diagram stays meaningful; a diagram that cannot be drawn
becomes a key-term card built from the scene's own narration and is reported
as a fallback in the quality warnings.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import diagram_templates as dt
from word_timing import find_phrase

MAX_REPAIR_ROUNDS = 2
SCENE_SECONDS = 14.0          # planned length of one scene
MAX_SCENE_SECONDS = 24.0      # longest a single diagram may stay up
MIN_SCENE_SECONDS = 5.0

TEMPLATE_GUIDE = """Diagram templates (pick the one whose structure IS the idea; fill only real content):
- process: ordered stages of a mechanism or procedure. {"steps":[{"label":"...","detail":"..."}]} 2-6 steps (never 1)
- comparison: two options, states or before/after. {"left":{"title":"...","points":[{"label":"...","detail":"..."}]},"right":{...},"verdict":"one-line conclusion"} 1-4 points a side
- parts: components of one thing. {"object":"...","layout":"radial" or "layers","parts":[{"label":"...","detail":"..."}]} 2-6 parts; layers = stacked top to bottom
- cycle: a loop that repeats. {"center":"...","stages":[{"label":"...","detail":"..."}]} 3-6 stages
- chart: real quantities. Bars: {"kind":"bar","unit":"$ or % or empty","y_label":"...","bars":[{"label":"...","value":123}]} 2-8 bars.
  Line: {"kind":"line","unit":"...","x":["0","10","20"],"x_label":"...","series":[{"label":"...","values":[1,2,3]}]} 1-3 series, one value per x label
- timeline: events in time order. {"events":[{"when":"1796","label":"...","detail":"..."}]} 2-6 events
- keyterm: define one term or formula. {"term":"...","definition":"one sentence","formula":"optional, e.g. A = P(1 + r)^n","symbols":[{"symbol":"A","label":"final amount"}]}
- stat: 1-4 headline numbers. {"stats":[{"value":"$4,322","label":"...","detail":"..."}]} value is a short figure (max 14 characters)
Limits: label max 40 characters, detail max 110, values are plain numbers in charts."""

STORYBOARD_SYSTEM_PROMPT = """You turn a finished written answer into the scenes of a narrated explainer video.
The answer is the content; do not add new claims and do not drop any part of it. Keep the answer's
qualifiers ("usually", "about", "in healthy people"): a shortened sentence must stay exactly as true.

Rules:
- One idea per scene. Scene 1 gives the direct answer. Then the steps in order, the worked example
  (with its numbers), the analogy, the misconception if there is one, and the last scene recaps the takeaways.
  Short parts may share a scene; a long step may take two scenes.
- narration is what the narrator says: natural spoken sentences for the stated audience, no stage directions,
  no "in this scene", no markdown. Keep each scene's narration within its word range.
- The diagram must show what the narration explains, using the template whose structure matches the idea
  (sequence -> process or timeline, components -> parts, two things -> comparison, loop -> cycle,
  quantities -> chart or stat, a definition or formula -> keyterm). Never use a diagram as decoration.
- Vary the diagrams: no template may be used for more than 40% of the scenes. Most ideas fit more than one
  structure (a mechanism can be a process, a cycle or parts; a contrast is a comparison; numbers are a chart
  or stat; history is a timeline), so pick the one that shows each idea best and keep the video varied.
- The narration comes first and is never bent to fit a diagram. Write each scene as natural, grammatical
  spoken sentences with no markup, as a teacher would say it aloud. Only then draw the diagram: every label
  (step/part/stage/event/bar/series/stat labels, comparison points, the key term, symbol meanings) is a 1-4
  word caption made of words the narration already says, in the order they are said, so each label appears on
  screen at the moment it is said. If a label cannot be taken from the narration as written, change the label
  or drop that item; never add words to a sentence, repeat a phrase or reorder a sentence just to make a label
  fit. Headings (comparison titles, the parts object, the cycle center, the verdict) appear with their content
  and need not be said. Details (max 110 characters) may add a fact that agrees with the narration.
- A scene's diagram shows the inside of its one idea: its 2-6 stages, parts, sides, events or numbers.
  Never draw a single box: a process needs at least 2 steps, a cycle 3 stages. Use keyterm only for a
  definition or formula.
- Use real numbers from the answer in charts and stats; never invent data.
- covers lists which parts of the answer the scene delivers: "answer", "step:1", "step:2", ...,
  "example", "analogy", "misconception", "takeaways".
- key_terms lists answer key terms that appear on this scene's diagram.

""" + TEMPLATE_GUIDE + """

Return exactly one JSON object:
{"title": "video title", "scenes": [{"title": "max 60 chars", "narration": "...", "template": "process",
  "visual": {...template data...}, "covers": ["answer"], "key_terms": ["..."]}]}"""

REPAIR_SYSTEM_PROMPT = """You are fixing a storyboard for a narrated explainer video. Each scene has narration and a
diagram from a fixed template library; the problems found by an automatic checker are listed.
The narration is never edited to fit a label: the diagram follows the narration. A label is a 1-4 word
caption made of words the narration already says, in the order said. Fix every listed problem with the
smallest change:
- A label that is not said: change the LABEL (and its detail if needed) to a 1-4 word caption taken from the
  narration as written, with the same meaning. If no part of the narration says it, remove that item from the
  diagram or choose a template that fits what is said. Do NOT edit the narration for this, and never add,
  repeat or reorder words in a sentence so that a label is said: the narration of a scene whose only
  problems are unsaid labels is kept exactly as it is.
- A diagram that cannot be drawn: shorten or correct its data.
- Length or coverage problems: rewrite whole sentences as natural, grammatical speech with no markup, whatever
  that does to the labels (labels that are then not said are fixed by changing or dropping the label). To lengthen, say more of what the answer itself explains (its steps,
  example, analogy, key terms) in more detail; never add claims, qualifiers or filler the answer does not
  contain, and never drop a qualifier the answer has ("in healthy people", "usually", "about").
Keep scenes without problems unchanged.
Return the complete storyboard at the top level, in the same shape:
{"title": "...", "scenes": [{"title": "...", "narration": "...", "template": "...", "visual": {...},
  "covers": [...], "key_terms": [...]}]}

""" + TEMPLATE_GUIDE


# ----------------------------------------------------------------------------
# Budget
# ----------------------------------------------------------------------------

# The storyboard's estimated speaking time must be within this share of the
# time the video has for speech; the narrator's pace absorbs the rest.
SPEECH_TOLERANCE = 0.10


def estimate_speech_seconds(narration: str) -> float:
    """The narrator's speaking time for ``narration``, estimated from text
    (on 77 voiced answer-pipeline scenes: real/estimate 1.04 on average,
    1.01-1.08 per video)."""
    from duration_calibrator import feature_seconds

    return feature_seconds(strip_marks(narration)) if str(narration or "").strip() else 0.0


def speech_goal_seconds(budget: Dict[str, Any], scene_count: int) -> float:
    """Seconds of speech a video of the budget's length has with
    ``scene_count`` scenes (each scene ends with a short silent hold)."""
    from scene_renderer import SCENE_TAIL_SECONDS

    target = float(budget.get("target_seconds") or budget["total_words"] / budget["words_per_second"])
    return max(2.0 * max(1, scene_count), target - SCENE_TAIL_SECONDS * max(1, scene_count))


def scene_budget(target_seconds: float) -> Dict[str, Any]:
    """Scene count and narration words for a video of ``target_seconds``."""
    from duration_calibrator import duration_budget

    target = max(20.0, float(target_seconds))
    count = max(3, min(12, int(round(target / SCENE_SECONDS))))
    budget = duration_budget(target, count)
    words = int(budget["target_words"])
    wps = words / max(1.0, float(budget["spoken_target_seconds"]))
    per_scene = words / count
    return {
        "scene_count": count,
        "scene_count_range": [max(3, count - 1), min(14, count + 2)],
        "target_seconds": round(target, 2),
        "total_words": words,
        "total_words_range": [int(words * 0.9), int(math.ceil(words * 1.1))],
        "scene_words": int(round(per_scene)),
        "scene_words_range": [max(10, int(MIN_SCENE_SECONDS * wps)), int(MAX_SCENE_SECONDS * wps)],
        "words_per_second": round(wps, 3),
    }


# ----------------------------------------------------------------------------
# Validation
# ----------------------------------------------------------------------------

def _words(text: str) -> List[Dict[str, Any]]:
    return [{"word": w} for w in str(text or "").split()]


def required_covers(answer: Dict[str, Any]) -> List[str]:
    tags = ["answer"] + [f"step:{i}" for i in range(1, len(answer.get("steps") or []) + 1)] + ["example"]
    if answer.get("analogy"):
        tags.append("analogy")
    if answer.get("misconception"):
        tags.append("misconception")
    tags.append("takeaways")
    return tags


def _norm_text(text: str) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", str(text or "").casefold()).strip() + " "


def check_scene(scene: Any, budget: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Normalized scene (or None if unusable) and the problems found."""
    if not isinstance(scene, dict):
        return None, ["scene must be an object"]
    problems: List[str] = []
    title = re.sub(r"\s+", " ", str(scene.get("title") or "")).strip()[:80]
    marked = re.sub(r"\s+", " ", str(scene.get("narration") or "")).strip()
    narration = strip_marks(marked)
    template = str(scene.get("template") or "").strip().lower()
    if not title:
        problems.append("title is empty")
    word_count = len(narration.split())
    low, high = budget["scene_words_range"]
    if word_count < low:
        problems.append(f"narration has {word_count} words; needs at least {low}")
    elif word_count > high:
        problems.append(f"narration has {word_count} words; split the idea or cut to at most {high}")
    covers = [str(c).strip().lower() for c in scene.get("covers") or [] if str(c).strip()]
    key_terms = [str(t).strip() for t in scene.get("key_terms") or [] if str(t).strip()]
    try:
        visual = dt.validate_visual(template, scene.get("visual"))
    except dt.VisualError as exc:
        return {"title": title, "narration": narration, "template": template, "visual": scene.get("visual"),
                "covers": covers, "key_terms": key_terms, "marked_narration": marked}, problems + [f"diagram: {exc}"]
    normalized = {"title": title, "narration": narration, "template": template, "visual": visual,
                  "covers": covers, "key_terms": key_terms, "marked_narration": marked}
    unsaid = unsaid_labels(normalized)
    if unsaid:
        problems.append(_LABEL_PROBLEM + " in the narration: " + "; ".join(f'"{u}"' for u in unsaid))
    if template != "keyterm" and len(dt.spoken_labels(template, visual)) < 2:
        problems.append("diagram needs at least 2 labelled elements (or use keyterm for a single definition)")
    return normalized, problems


def strip_marks(text: str) -> str:
    """Narration as spoken: label marks removed."""
    text = re.sub(r"\[\[\s*(.*?)\s*\]\]", r"\1", str(text or ""))
    return re.sub(r"\s+", " ", text.replace("[[", "").replace("]]", "")).strip()


def unsaid_labels(scene: Dict[str, Any]) -> List[str]:
    words = _words(scene["narration"])
    return [label for label in dt.spoken_labels(scene["template"], scene["visual"]) if find_phrase(words, label) is None]


def check_storyboard(raw: Any, answer: Dict[str, Any], budget: Dict[str, Any]) -> Dict[str, Any]:
    """All scenes normalized, per-scene problems and storyboard-wide problems."""
    scenes_in = raw.get("scenes") if isinstance(raw, dict) else None
    if not isinstance(scenes_in, list) or not scenes_in:
        return {"title": "", "scenes": [], "scene_problems": {}, "global_problems": ["scenes must be a non-empty list"],
                "terms_not_shown": [], "terms_not_said": []}
    scenes, scene_problems = [], {}
    for index, scene in enumerate(scenes_in):
        normalized, problems = check_scene(scene, budget)
        scenes.append(normalized if normalized is not None else {"title": "", "narration": "", "template": "",
                                                                   "visual": None, "covers": [], "key_terms": []})
        if problems:
            scene_problems[index] = problems
    global_problems = []
    low, high = budget["scene_count_range"]
    if not low <= len(scenes) <= high:
        global_problems.append(f"use {low}-{high} scenes (got {len(scenes)})")
    # Length is judged by the narrator's estimated speaking time (syllables,
    # sentences, digits), which tracks the real voice within a few percent;
    # word counts alone miss by up to 15 % on technical topics.
    speech = sum(estimate_speech_seconds(s["narration"]) for s in scenes)
    goal = speech_goal_seconds(budget, len(scenes))
    if scenes and abs(speech / goal - 1) > SPEECH_TOLERANCE:
        words_off = int(round(abs(goal - speech) * budget["words_per_second"]))
        global_problems.append(
            f"the narration would run about {speech:.0f} s but must run {goal * (1 - SPEECH_TOLERANCE):.0f}-"
            f"{goal * (1 + SPEECH_TOLERANCE):.0f} s for the video length: "
            f"{'add' if speech < goal else 'cut'} about {words_off} words of narration")
    from answer_writer import _answer_texts, number_tokens

    # The narration may only state numbers the fact-checked answer states.
    known = {n for text in _answer_texts(answer) for n in number_tokens(text)}
    new_numbers = sorted({n for s in scenes for n in number_tokens(s["narration"]) if n not in known})
    if new_numbers:
        global_problems.append("narration states numbers the answer does not: " + ", ".join(new_numbers)
                               + "; use only the answer's numbers")
    overused = template_overuse(scenes)
    if overused:
        global_problems.append(overused)
    covered = {c for s in scenes for c in s["covers"]}
    missing = [tag for tag in required_covers(answer) if tag not in covered]
    if missing:
        global_problems.append("parts of the answer no scene covers: " + ", ".join(missing))
    visible = _norm_text(" ".join(
        dt.visible_text(s["template"], s["visual"]) for s in scenes if isinstance(s.get("visual"), dict)
    ))
    narrated = _norm_text(" ".join(s["narration"] for s in scenes))
    terms_not_shown = [t["term"] for t in answer.get("key_terms") or [] if _norm_text(t["term"]) not in visible]
    terms_not_said = [t for t in terms_not_shown if _norm_text(t) not in narrated]
    title = re.sub(r"\s+", " ", str(raw.get("title") or answer.get("title") or "")).strip()[:90]
    return {"title": title, "scenes": scenes, "scene_problems": scene_problems, "global_problems": global_problems,
            "terms_not_shown": terms_not_shown, "terms_not_said": terms_not_said}


MAX_TEMPLATE_SHARE = 0.4


def template_overuse(scenes: List[Dict[str, Any]]) -> str:
    """A problem when one template fills more than ~40% of the scenes."""
    count = len(scenes)
    if count < 4:
        return ""
    limit = max(2, int(math.floor(MAX_TEMPLATE_SHARE * count)))
    used: Dict[str, int] = {}
    for scene in scenes:
        used[scene.get("template") or ""] = used.get(scene.get("template") or "", 0) + 1
    over = [(t, n) for t, n in used.items() if t and n > limit]
    if not over:
        return ""
    return "; ".join(f"template {t} is used in {n} of {count} scenes (at most {limit})" for t, n in over) + \
        ": draw some of those ideas with another template whose structure fits them (cycle, parts, comparison, " \
        "timeline, chart, stat, process, keyterm)"


def _problem_count(result: Dict[str, Any]) -> int:
    return sum(len(p) for p in result["scene_problems"].values()) + len(result["global_problems"])


# ----------------------------------------------------------------------------
# Deterministic repair (after the model's repair rounds)
# ----------------------------------------------------------------------------

_LIST_KEYS = {"process": "steps", "cycle": "stages", "parts": "parts", "timeline": "events", "stat": "stats"}


def _first_sentence(text: str, limit: int) -> str:
    sentence = re.split(r"(?<=[.!?])\s+", text.strip())[0] if text.strip() else ""
    if len(sentence) > limit:
        sentence = sentence[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return sentence


def keyterm_fallback(scene: Dict[str, Any]) -> Dict[str, Any]:
    term = scene["title"][: dt.LABEL_MAX].strip() or "Key idea"
    return {"term": term, "definition": _first_sentence(scene["narration"], 180) or term, "formula": "", "symbols": []}


def _salvage(template: str, visual: Any) -> Any:
    """Drawable data recovered without losing meaning: over-long details are
    shortened and formula symbols without a formula are dropped."""
    if not isinstance(visual, dict):
        return visual
    data = copy.deepcopy(visual)

    def shorten(item: Any) -> None:
        if isinstance(item, dict) and isinstance(item.get("detail"), str) and len(item["detail"]) > dt.DETAIL_MAX:
            item["detail"] = item["detail"][: dt.DETAIL_MAX - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"

    for key in ("steps", "stages", "parts", "events", "stats", "bars"):
        for item in data.get(key) or []:
            shorten(item)
    for side in ("left", "right"):
        for item in (data.get(side) or {}).get("points") or [] if isinstance(data.get(side), dict) else []:
            shorten(item)
    if isinstance(data.get("verdict"), str) and len(data["verdict"]) > dt.DETAIL_MAX:
        data["verdict"] = data["verdict"][: dt.DETAIL_MAX - 1].rsplit(" ", 1)[0] + "…"
    if template == "keyterm" and data.get("symbols") and not str(data.get("formula") or "").strip():
        data["symbols"] = []
    return data


def _drop_unsaid(template: str, visual: Dict[str, Any], unsaid: set) -> Optional[Dict[str, Any]]:
    """The diagram without its unsaid items, when what is left still shows the
    idea (lists keep at least two items, each comparison side one point, a
    formula keeps the symbols that are said). ``None`` when nothing can go."""
    key = _LIST_KEYS.get(template)
    if key:
        kept = [item for item in visual[key] if item["label"] not in unsaid]
        low = max(dt.LIMITS[template][0], 2 if template != "stat" else 1)
        return dict(visual, **{key: kept}) if len(kept) >= low and len(kept) < len(visual[key]) else None
    if template == "comparison":
        sides = {side: [p for p in visual[side]["points"] if p["label"] not in unsaid] for side in ("left", "right")}
        if all(sides.values()) and any(len(sides[s]) < len(visual[s]["points"]) for s in sides):
            return dict(visual, **{s: dict(visual[s], points=sides[s]) for s in sides})
        return None
    if template == "keyterm":
        symbols = [x for x in visual.get("symbols") or [] if x["label"] not in unsaid]
        return dict(visual, symbols=symbols) if len(symbols) < len(visual.get("symbols") or []) else None
    return None


def repair_scene(scene: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """Best drawable version of a scene and the kind of repair made (if any)."""
    scene = copy.deepcopy(scene)
    salvaged = False
    try:
        scene["visual"] = dt.validate_visual(scene["template"], scene["visual"])
    except dt.VisualError:
        try:
            scene["visual"] = dt.validate_visual(scene["template"], _salvage(scene["template"], scene["visual"]))
            salvaged = True
        except dt.VisualError:
            scene["template"], scene["visual"] = "keyterm", keyterm_fallback(scene)
            return scene, "fallback"
    unsaid = set(unsaid_labels(scene))
    if not unsaid:
        return scene, "trimmed" if salvaged else None
    candidate = _drop_unsaid(scene["template"], scene["visual"], unsaid)
    if candidate is not None:
        try:
            trimmed = dict(scene, visual=dt.validate_visual(scene["template"], candidate))
            if not unsaid_labels(trimmed):
                return trimmed, "trimmed"
        except dt.VisualError:
            pass
    return scene, "unsynced"


# ----------------------------------------------------------------------------
# Build
# ----------------------------------------------------------------------------

def _default_call() -> Callable[..., Dict[str, Any]]:
    from director import _call_json

    return _call_json


def _unwrap(data: Any) -> Any:
    """Accept {"storyboard": {...}} as well as the storyboard itself."""
    if isinstance(data, dict) and not isinstance(data.get("scenes"), list) and isinstance(data.get("storyboard"), dict):
        return data["storyboard"]
    return data


def _shape_validator(data: Dict[str, Any]) -> None:
    scenes = _unwrap(data).get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("scenes must be a non-empty list")
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict) or not str(scene.get("narration") or "").strip():
            raise ValueError(f"scene {index + 1} needs narration")
        if str(scene.get("template") or "").strip().lower() not in dt.TEMPLATES:
            raise ValueError(f"scene {index + 1} template must be one of {', '.join(dt.TEMPLATES)}")


def _for_model(result: Dict[str, Any]) -> Dict[str, Any]:
    scenes = []
    for scene in result["scenes"]:
        shown = {k: v for k, v in scene.items() if k != "marked_narration"}
        shown["narration"] = scene.get("marked_narration") or scene["narration"]
        scenes.append(shown)
    return {"title": result["title"], "scenes": scenes}


_LABEL_PROBLEM = "these diagram labels are not said"


def _pin_narration(fixed: Any, before: Dict[str, Any]) -> Any:
    """Never let a repair edit narration to fit a diagram label.

    A scene whose only problems were unsaid labels keeps its narration exactly
    (the label is changed or dropped instead). A scene rewritten for another
    reason (length, coverage) goes back to its previous narration when the
    rewrite made one of its previously unsaid labels said, since that is a
    label spliced into a sentence."""
    scenes = fixed.get("scenes") if isinstance(fixed, dict) else None
    if not isinstance(scenes, list) or len(scenes) != len(before["scenes"]):
        return fixed
    pinned = []
    for index, scene in enumerate(scenes):
        previous = before["scenes"][index]
        problems = before["scene_problems"].get(index) or []
        if isinstance(scene, dict) and problems:
            keep = False
            if all(p.startswith(_LABEL_PROBLEM) for p in problems):
                keep = True
            elif any(p.startswith(_LABEL_PROBLEM) for p in problems):
                words = _words(strip_marks(scene.get("narration")))
                keep = any(find_phrase(words, label) is not None for label in _unsaid_or_none(previous))
            if keep:
                scene = dict(scene, narration=previous.get("marked_narration") or previous["narration"])
        pinned.append(scene)
    return dict(fixed, scenes=pinned)


def _unsaid_or_none(scene: Dict[str, Any]) -> List[str]:
    try:
        return unsaid_labels(scene)
    except Exception:  # noqa: BLE001 - a scene whose diagram cannot be read has no labels to compare
        return []


def build_storyboard(
    answer: Dict[str, Any],
    prompt: str,
    audience: str,
    target_seconds: float,
    *,
    job_id: Optional[str] = None,
    call_json: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Scenes for the video plus a ``quality`` record of what was repaired."""
    call = call_json or _default_call()
    budget = scene_budget(target_seconds)
    answer_view = {k: v for k, v in answer.items()
                   if k not in ("markdown", "issues_fixed", "reviewed", "fact_check", "calculations")}
    request = {"question": prompt, "audience": audience or "general learner", "budget": budget, "answer": answer_view}
    raw = call(STORYBOARD_SYSTEM_PROMPT, request, 9000, "storyboard", job_id, _shape_validator, 3)
    best = check_storyboard(_unwrap(raw), answer, budget)
    first_pass_problems = {"scenes": len(best["scene_problems"]), "global": list(best["global_problems"])}
    rounds = 0
    while _problem_count(best) and rounds < MAX_REPAIR_ROUNDS:
        rounds += 1
        problems = {
            "scene_problems": {f"scene {i + 1}": p for i, p in best["scene_problems"].items()},
            "storyboard_problems": best["global_problems"],
        }
        try:
            fixed = call(REPAIR_SYSTEM_PROMPT, {**request, "storyboard": _for_model(best), "problems": problems},
                         9000, "storyboard_repair", job_id, _shape_validator, 2)
        except Exception as exc:  # noqa: BLE001 - keep the best version so far
            print(f"[storyboard] repair round {rounds} failed: {type(exc).__name__}: {str(exc)[:200]}")
            break
        candidate = check_storyboard(_pin_narration(_unwrap(fixed), best), answer, budget)
        if _problem_count(candidate) <= _problem_count(best):
            best = candidate
    scenes, repairs = [], []
    usable = [(i, s) for i, s in enumerate(best["scenes"]) if s.get("narration", "").strip()]
    for index, (source_index, scene) in enumerate(usable):
        problems = best["scene_problems"].get(source_index)
        if not scene.get("title"):
            scene = dict(scene, title=_first_sentence(scene["narration"], 60).rstrip(".…") or "Key idea")
        repaired, kind = repair_scene(scene) if problems else (scene, None)
        if kind:
            repairs.append({"scene": index + 1, "kind": kind, "problems": problems})
        repaired.pop("marked_narration", None)
        scenes.append({**repaired, "index": index})
    if not scenes:
        raise RuntimeError("The storyboard had no usable scenes")
    return {
        "title": best["title"] or answer.get("title") or prompt,
        "scenes": scenes,
        "budget": budget,
        "quality": {
            "first_pass_scenes_with_problems": first_pass_problems["scenes"],
            "first_pass_global_problems": first_pass_problems["global"],
            "repair_rounds": rounds,
            "remaining_global_problems": best["global_problems"],
            "key_terms_not_shown": best["terms_not_shown"],
            "key_terms_not_said": best["terms_not_said"],
            "repairs": repairs,
        },
    }


# ----------------------------------------------------------------------------
# "Explain this part simpler": rewrite one scene
# ----------------------------------------------------------------------------

SIMPLIFY_SYSTEM_PROMPT = """A viewer found one scene of an explainer video hard to follow and asked for it to be
explained more simply. Rewrite that one scene for them.

- Same idea and same facts as the original scene and the written answer; do not add new claims.
- Simpler: everyday words, short sentences, one thing at a time, and a concrete everyday example or comparison.
  Define any technical term in plain words the moment it is used.
- Similar length: keep the narration within the given word range.
- The diagram must show what the narration explains, with fewer and plainer labels if that helps.
  Write the narration first as natural spoken sentences with no markup, then make every diagram label a 1-4
  word caption of words the narration already says, in the order said; never bend a sentence to fit a label,
  change the label instead. Headings (comparison titles, the parts object, the cycle center, the verdict) need
  not be said. A different template is fine if it shows the idea better.

""" + TEMPLATE_GUIDE + """

Return exactly one JSON object for the scene:
{"title": "max 60 chars", "narration": "...", "template": "...", "visual": {...}, "covers": [...], "key_terms": [...]}"""


def simplify_scene(
    scene: Dict[str, Any],
    answer: Dict[str, Any],
    audience: str,
    budget: Dict[str, Any],
    *,
    job_id: Optional[str] = None,
    call_json: Optional[Callable[..., Dict[str, Any]]] = None,
) -> Tuple[Dict[str, Any], Optional[str]]:
    """A simpler version of ``scene`` and the repair kind applied (if any).

    The model must return a drawable scene with narration in range; labels it
    failed to say are repaired like any other scene (trimmed or reported)."""
    call = call_json or _default_call()
    original = {k: scene.get(k) for k in ("title", "narration", "template", "visual", "covers", "key_terms")}
    answer_view = {k: v for k, v in answer.items() if k in ("title", "direct_answer", "steps", "example", "analogy", "key_terms")}
    words = {"scene_words_range": budget["scene_words_range"]}

    def valid(data: Dict[str, Any]) -> None:
        normalized, problems = check_scene(data, budget)
        hard = [p for p in problems if not p.startswith("these diagram labels are not said")]
        if normalized is None or hard:
            raise ValueError("; ".join(hard or problems))
        if _norm_text(normalized["narration"]) == _norm_text(scene.get("narration", "")):
            raise ValueError("the narration must be rewritten, not repeated")

    raw = call(SIMPLIFY_SYSTEM_PROMPT, {"audience": audience or "general learner", "scene": original,
                                        "answer": answer_view, "budget": words}, 4000, "scene_simplify", job_id, valid, 3)
    normalized, problems = check_scene(raw, budget)
    normalized = dict(normalized, covers=normalized["covers"] or list(scene.get("covers") or []))
    repaired, kind = repair_scene(normalized) if problems else (normalized, None)
    repaired.pop("marked_narration", None)
    return repaired, kind
