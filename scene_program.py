"""Scene programs: the planner writes each scene as a small animated vector
program; this module validates it, solves its layout and compiles it.

A scene program is compact JSON (see ``SCENE_PROGRAM_PROMPT``):

* ``parts``  - what to draw, as vector diagram parts (box, value, list,
  layers, grid, chart, timeline, equation, code, table, sequence, map,
  group).  Parts never carry coordinates.
* ``layout`` - how the parts are arranged (row, column, grid, flow, cycle,
  hub, compare, stack).
* ``links``  - labelled connections between parts.
* ``steps``  - the animation: what happens to which part on which spoken
  word (show, draw, flow, send, highlight, count, grow, next, become, mark,
  zoom).

Alignment is solved, not hoped for: every part is measured with Inter
metrics, a layout solver places parts with uniform gaps inside the safe
area (scaling type down to a floor, and trying alternative arrangements),
links are routed around parts, link labels sit on their link, and a
validator checks every element box for overlap or overflow.  A program the
solver cannot place cleanly is rejected, never rendered with collisions.

Nothing in the program is executed: it is parsed as data, every field is
validated, unknown fields are ignored and an invalid part is dropped on its
own.  The output is the ordinary visual-plan element DSL plus an
``animations`` list, so rendering, word alignment and streaming are shared.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from vector_kit import (
    CANVAS_HEIGHT, CANVAS_WIDTH, FONT, _anchor_words, _beat, _number, _refs, _short,
    _slug, fit_lines, rich_text, text_width, _STOP as _STOP_WORDS,
)

COMPILER_NAME = "scene_kit_program_v1"
MAX_CALLOUTS = 4
# Real pictures (asset_library candidates) offered to this compile; set by
# compile_scene_program for the duration of one call.
import threading as _threading
_MEDIA = _threading.local()
PART_KINDS = {"box", "value", "list", "layers", "grid", "chart", "timeline", "equation",
              "code", "table", "sequence", "map", "group", "media"}
LAYOUTS = {"row", "column", "grid", "flow", "cycle", "hub", "compare", "stack"}
STEP_KINDS = {"show", "draw", "flow", "send", "highlight", "count", "grow", "next", "become",
              "mark", "zoom"}
SHAPES = {"card", "pill", "circle", "diamond", "cylinder", "doc", "cloud", "chip", "screen",
          "server", "person"}
LINK_KINDS = {"arrow", "flow", "line", "dashed", "both"}
MAX_PARTS = 7
MAX_CHILDREN = 5
MAX_LINKS = 10
MAX_STEPS = 16
ELEMENT_BUDGET = 64
MAX_SCALE = 1.7      # sparse scenes grow up to this; dense ones shrink to the type floor

# ---------------------------------------------------------------------------
# design system (one theme for every scene)
# ---------------------------------------------------------------------------

THEME = {
    "paper": "#F8FAFC", "ink": "#0F172A", "muted": "#475569", "line": "#64748B",
    "hair": "#CBD5E1", "card": "#FFFFFF", "card_stroke": "#E2E8F0", "good": "#16A34A",
    "bad": "#DC2626", "code_bg": "#0F172A", "code_ink": "#E2E8F0",
    "accents": [("#2563EB", "#DBEAFE"), ("#0D9488", "#CCFBF1"), ("#D97706", "#FEF3C7"),
                ("#7C3AED", "#EDE9FE"), ("#DB2777", "#FCE7F3"), ("#0891B2", "#CFFAFE"),
                ("#65A30D", "#ECFCCB")],
    "font": FONT, "mono": "DejaVu Sans Mono, Menlo, monospace",
    # type scale (px at layout scale 1) and the floor every label keeps
    "title": 34.0, "label": 23.0, "note": 17.0, "small": 16.0, "floor": 16.0,
    "stroke": 2.5, "link": 3.0, "radius": 16.0, "pad": 18.0,
    "gap": 44.0, "min_gap": 28.0,
}
# Safe areas: the content box below the title band and above the takeaway band.
SAFE_X0, SAFE_X1 = 56.0, CANVAS_WIDTH - 56.0
TITLE_BASE = 66.0
CONTENT_TOP, CONTENT_BOTTOM = 112.0, CANVAS_HEIGHT - 82.0
CANVAS_SAFE = (16.0, 12.0, CANVAS_WIDTH - 16.0, CANVAS_HEIGHT - 12.0)

Box = Tuple[float, float, float, float]   # x0, y0, x1, y1

# ---------------------------------------------------------------------------
# sanitizing (data only; nothing is evaluated)
# ---------------------------------------------------------------------------

_LAYOUT_ALIASES = {"horizontal": "row", "line": "row", "chain": "flow", "pipeline": "flow",
                   "process": "flow", "steps": "flow", "sequence": "flow", "vertical": "column",
                   "loop": "cycle", "ring": "cycle", "circle": "cycle", "radial": "hub",
                   "center": "hub", "focus": "hub", "split": "compare", "versus": "compare",
                   "comparison": "compare", "layers": "stack", "layered": "stack",
                   "matrix": "grid", "cells": "grid"}
_KIND_ALIASES = {"node": "box", "card": "box", "shape": "box", "step": "box", "concept": "box",
                 "number": "value", "stat": "value", "metric": "value", "bullets": "list",
                 "checklist": "list", "neural_network": "layers", "network": "layers",
                 "nn": "layers", "cluster": "grid", "array": "grid", "cells": "grid",
                 "tokens": "grid", "graph": "chart", "bar": "chart", "line_chart": "chart",
                 "pie": "chart", "formula": "equation", "math": "equation", "program": "code",
                 "snippet": "code", "messages": "sequence", "geo": "map", "container": "group",
                 "events": "timeline", "history": "timeline"}
_STEP_ALIASES = {"appear": "show", "reveal": "show", "enter": "show", "fade": "show",
                 "pop": "show", "write": "draw", "connect": "draw", "trace": "draw",
                 "stream": "flow", "particles": "flow", "move": "send", "travel": "send",
                 "token": "send", "pulse": "highlight", "emphasize": "highlight",
                 "focus": "highlight", "glow": "highlight", "countup": "count",
                 "count_up": "count", "rise": "grow", "fill": "grow", "advance": "next",
                 "step": "next", "transform": "become", "morph": "become", "replace": "become",
                 "check": "mark", "cross": "mark", "reject": "mark", "approve": "mark",
                 "camera": "zoom"}
_SHAPE_ALIASES = {"box": "card", "rect": "card", "rectangle": "card", "rounded": "card",
                  "oval": "pill", "capsule": "pill", "ellipse": "circle", "node": "circle",
                  "decision": "diamond", "database": "cylinder", "db": "cylinder",
                  "storage": "cylinder", "document": "doc", "file": "doc", "page": "doc",
                  "gpu": "chip", "cpu": "chip", "processor": "chip", "monitor": "screen",
                  "computer": "screen", "laptop": "screen", "display": "screen",
                  "rack": "server", "user": "person", "human": "person", "people": "person"}


def _text(value: Any, limit: int) -> str:
    return _short(rich_text(value), limit)


# Words that describe how something is drawn, not what it is. A note made
# only of them is a drawing instruction that leaked into the picture.
_STYLE_WORDS = {"glowing", "glow", "glows", "highlighted", "highlight", "animated", "pulsing", "pulse",
                "blinking", "flashing", "shining", "bright", "bold", "icon", "arrow", "box", "badge",
                "label", "colored", "coloured", "red", "green", "blue", "yellow", "large", "small",
                "big", "faded", "dashed", "moving", "spinning", "visual", "diagram", "image"}


# Drawing nouns/adjectives that never name the idea itself ("Risk icons",
# "Leadership badge", "glowing core"): removed from any visible label.
_DRAW_WORDS = {"icon", "icons", "badge", "badges", "symbol", "symbols", "graphic", "graphics",
               "illustration", "illustrations", "image", "images", "picture", "pictures", "sticker",
               "stickers", "emoji", "emojis", "clipart", "glowing", "animated", "highlighted", "pulsing",
               "blinking", "flashing", "sparkling", "placeholder"}
_STYLE_ONLY = _STYLE_WORDS | _DRAW_WORDS | {"shapes", "shape", "boxes", "arrows", "cards", "card", "elements",
                                            "element", "visuals", "visual", "items", "group", "row", "column"}


def _label(value: Any, limit: int) -> str:
    """A visible label without drawing instructions; '' when nothing is left."""
    text = _text(value, limit)
    words = re.findall(r"[A-Za-z]+", text)
    if not words or all(w.lower() in _STYLE_ONLY for w in words):
        return "" if words else text
    kept = [t for t in text.split(" ") if re.sub(r"[^A-Za-z]", "", t).lower() not in _DRAW_WORDS
            or not re.sub(r"[^A-Za-z]", "", t)]
    return " ".join(kept).strip(" -:,") or text


def _note(value: Any) -> str:
    note = _label(value, 56)
    words = re.findall(r"[a-z]+", note.lower())
    return "" if words and all(w in _STYLE_WORDS for w in words) else note


def _id(value: Any, fallback: str) -> str:
    return _slug(value, fallback)[:40] or fallback


def _num_list(values: Any, limit: int) -> List[float]:
    out: List[float] = []
    for value in (values if isinstance(values, list) else [])[:limit]:
        number = _number(value)
        if number is not None and math.isfinite(number):
            out.append(number)
    return out


def _label_list(values: Any, limit: int, size: int) -> List[str]:
    return [t for t in (_label(v, size) for v in (values if isinstance(values, list) else [])[:limit]) if t]


def _str_list(values: Any, limit: int, size: int) -> List[str]:
    return [t for t in (_text(v, size) for v in (values if isinstance(values, list) else [])[:limit]) if t]


_CODE_RE = re.compile(r"(?:^\s*(?:def|for|while|if|return|class|import|function|let|const|var)\b.*[:({=]"
                      r"|^\s*[A-Za-z_][A-Za-z0-9_.]*\s*(?:=|\+=|-=)\s*\S|[A-Za-z_]\w*\([^)]*\)\s*[:;{]?\s*$)")


def _looks_like_code(text: str) -> bool:
    return bool(text) and bool(_CODE_RE.search(text)) and (" " not in text.strip() or "=" in text or "(" in text)


def _part(raw: Any, index: int, seen: set, depth: int = 0) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or raw.get("type") or "box").strip().lower().replace(" ", "_")
    kind = _KIND_ALIASES.get(kind, kind)
    if kind not in PART_KINDS or (kind == "group" and depth > 0):
        kind = "box"
    label = _label(raw.get("label") or raw.get("title") or raw.get("name"), 40)
    pid = _id(raw.get("id") or label, f"p{index + 1}")
    while pid in seen:
        pid = f"{pid}_{index + 1}"
    seen.add(pid)
    part: Dict[str, Any] = {"id": pid, "kind": kind, "label": label,
                            "note": _note(raw.get("note") or raw.get("detail") or raw.get("sub")),
                            "beat": _beat(raw.get("beat")), "at": _text(raw.get("at"), 40),
                            "refs": _refs(raw.get("refs") or raw.get("semantic_refs")),
                            "side": _label(raw.get("side") or raw.get("group"), 24),
                            "replaces": _id(raw.get("replaces"), "") if raw.get("replaces") else "",
                            "icon": _short(raw.get("icon"), 32)}
    raw_label = str(raw.get("label") or "")
    if kind == "box" and _looks_like_code(raw_label):
        # code written into a card becomes a code part (line-by-line reveal)
        kind = part["kind"] = "code"
        raw = {**raw, "lines": [raw_label] + [str(raw.get("note") or "")] * bool(raw.get("note"))}
        part["label"], part["note"] = "", ""
    if kind == "box":
        shape = str(raw.get("shape") or "card").strip().lower()
        part["shape"] = _SHAPE_ALIASES.get(shape, shape) if _SHAPE_ALIASES.get(shape, shape) in SHAPES else "card"
        if not label:
            return None
    elif kind == "value":
        part["value"] = _text(raw.get("value") or raw.get("text"), 18)
        if not part["value"]:
            return None
    elif kind == "list":
        part["items"] = _label_list(raw.get("items") or raw.get("points"), 5, 54)
        if not part["items"]:
            return None
    elif kind == "layers":
        sizes = [int(max(1, min(8, n))) for n in _num_list(raw.get("sizes") or raw.get("n"), 6)]
        part["sizes"] = sizes if len(sizes) >= 2 else [3, 5, 5, 2]
        part["names"] = _label_list(raw.get("names"), 6, 16)
    elif kind == "grid":
        items = _label_list(raw.get("items") or raw.get("cells"), 12, 12)
        count = _number(raw.get("n") or raw.get("count"))
        part["items"] = items
        part["n"] = len(items) if items else int(max(2, min(16, count or 8)))
        part["cell"] = _text(raw.get("cell"), 10)
    elif kind == "chart":
        series = raw.get("values") if isinstance(raw.get("values"), list) else []
        raw_labels = raw.get("labels")
        if series and all(isinstance(v, list) for v in series):
            # several series: draw the one the scene builds to (models list the
            # baseline first, the subject last); its name becomes the caption
            names = raw_labels if isinstance(raw_labels, list) else []
            series, raw_labels = series[-1], raw.get("x") or raw.get("categories")
            if len(names) == len(raw.get("values")) and not part["label"]:
                part["label"] = _label(names[-1], 40)
        values = _num_list(series, 7)
        if len(values) < 2:
            return None
        ctype = str(raw.get("type") or raw.get("chart") or "bar").strip().lower()
        part["type"] = ctype if ctype in {"bar", "line", "pie"} else "bar"
        part["values"] = values
        labels = _str_list(raw_labels, len(values), 14)
        part["labels"] = labels + [""] * (len(values) - len(labels))
        part["unit"] = _text(raw.get("unit"), 12)
    elif kind == "timeline":
        events = []
        for event in (raw.get("events") or [])[:6]:
            if isinstance(event, dict):
                when, what = event.get("when") or event.get("date"), event.get("label") or event.get("what")
            elif isinstance(event, (list, tuple)) and len(event) >= 2:
                when, what = event[0], event[1]
            else:
                continue
            when, what = _text(when, 14), _label(what, 28)
            if when or what:
                events.append({"when": when, "label": what})
        if len(events) < 2:
            return None
        part["events"] = events
    elif kind == "equation":
        part["tex"] = _text(raw.get("tex") or raw.get("formula") or raw.get("text"), 60)
        part["terms"] = _str_list(raw.get("terms"), 4, 30)
        if not part["tex"]:
            return None
    elif kind == "code":
        lines = [str(line).rstrip()[:52] for line in (raw.get("lines") or []) if isinstance(line, str)][:9]
        if not lines:
            return None
        part["lines"] = lines
    elif kind == "table":
        rows = []
        for row in (raw.get("rows") or [])[:6]:
            if isinstance(row, list):
                cells = [_text(cell, 26) for cell in row[:3]]
                if any(cells):
                    rows.append(cells)
        if len(rows) < 2:
            return None
        width = max(len(r) for r in rows)
        part["rows"] = [r + [""] * (width - len(r)) for r in rows]
    elif kind == "sequence":
        actors = _str_list(raw.get("actors"), 4, 18)
        messages = []
        for message in (raw.get("messages") or [])[:6]:
            if not isinstance(message, dict):
                continue
            src, dst = message.get("from"), message.get("to")
            src = actors.index(src) if src in actors else (int(src) if isinstance(src, int) else None)
            dst = actors.index(dst) if dst in actors else (int(dst) if isinstance(dst, int) else None)
            if src is None or dst is None or src == dst or not (0 <= src < len(actors)) or not (0 <= dst < len(actors)):
                continue
            messages.append({"from": src, "to": dst, "label": _label(message.get("label"), 22),
                             "at": _text(message.get("at"), 30), "beat": _beat(message.get("beat"))})
        if len(actors) < 2 or not messages:
            return None
        part["actors"], part["messages"] = actors, messages
    elif kind == "map":
        from illustration_library import resolve_places
        places = _str_list(raw.get("places"), 6, 30)
        part["places"] = [p for p in places if resolve_places([p])]
        if not part["places"]:
            return None
    elif kind == "media":
        if depth > 0:
            return None
        offered = {c["id"]: c for c in (getattr(_MEDIA, "candidates", None) or [])}
        asset = offered.get(str(raw.get("use") or raw.get("asset") or raw.get("media") or "").strip())
        if asset is None:
            return None
        labels = {re.sub(r"[^a-z0-9]+", " ", l["text"].lower()).strip(): l for l in asset.get("labels", [])}
        callouts = []
        for item in (raw.get("callouts") or raw.get("items") or [])[:MAX_CALLOUTS + 2]:
            if isinstance(item, str):
                item = {"text": item}
            if not isinstance(item, dict):
                continue
            text = _label(item.get("text") or item.get("label"), 34)
            if not text:
                continue
            want = re.sub(r"[^a-z0-9]+", " ", str(item.get("target") or item.get("on") or "").lower()).strip()
            target = labels.get(want) if want else None
            if target is None and want:
                close = [l for key, l in labels.items() if want in key or (len(key) > 3 and key in want)]
                target = close[0] if len(close) == 1 else None
            callouts.append({"text": text, "target": target["box"] if target else None,
                             "target_text": target["text"] if target else "",
                             "target_part": target.get("part") if target else None,
                             "at": _text(item.get("at"), 40), "beat": _beat(item.get("beat"))})
        part["callouts"] = callouts[:MAX_CALLOUTS]
        part["asset"] = asset
    elif kind == "group":
        layout = str(raw.get("layout") or "row").strip().lower()
        layout = _LAYOUT_ALIASES.get(layout, layout)
        part["layout"] = "column" if layout in {"column", "stack"} else "row"
        children = []
        for k, child in enumerate((raw.get("parts") or raw.get("children") or [])[:MAX_CHILDREN]):
            built = _part(child, index * 10 + k, seen, depth + 1)
            if built:
                children.append(built)
        if not children:
            return None
        part["parts"] = children
    return part


def sanitize_program(raw: Any) -> Dict[str, Any]:
    """Validate a planner scene program; returns {} when nothing is usable."""
    if isinstance(raw, dict) and isinstance(raw.get("scene"), dict):
        raw = raw["scene"]
    if not isinstance(raw, dict):
        return {}
    seen: set = set()
    parts = []
    for index, item in enumerate((raw.get("parts") or raw.get("nodes") or [])[:MAX_PARTS + 3]):
        built = _part(item, index, seen)
        if built:
            parts.append(built)
    parts = parts[:MAX_PARTS]
    media_parts = [p for p in parts if p["kind"] == "media"]
    if media_parts:
        # A picture scene stays simple: the picture (its callouts carry the
        # labels) plus at most one small companion part that is not a card.
        companions = [p for p in parts if p["kind"] in {"value", "equation", "list", "chart", "timeline", "code",
                                                        "table"}][:1]
        parts = [media_parts[0]] + companions
    if not parts:
        return {}
    layout = str(raw.get("layout") or "").strip().lower()
    layout = _LAYOUT_ALIASES.get(layout, layout)
    if layout not in LAYOUTS:
        layout = "row" if len(parts) <= 3 else "grid"
    ids = {p["id"] for p in parts} | {c["id"] for p in parts for c in p.get("parts", [])}
    links = []
    for link in (raw.get("links") or [])[:MAX_LINKS + 4]:
        if not isinstance(link, dict):
            continue
        src, dst = _id(link.get("from"), ""), _id(link.get("to"), "")
        if src not in ids or dst not in ids or src == dst:
            continue
        kind = str(link.get("kind") or link.get("style") or "arrow").strip().lower()
        links.append({"id": f"{src}>{dst}", "from": src, "to": dst,
                      "label": _label(link.get("label"), 24),
                      "kind": kind if kind in LINK_KINDS else "arrow",
                      "refs": _refs(link.get("refs") or link.get("semantic_refs")),
                      "beat": _beat(link.get("beat")), "at": _text(link.get("at"), 30)})
    links = list({l["id"]: l for l in links}.values())[:MAX_LINKS]
    steps = []
    for step in (raw.get("steps") or [])[:MAX_STEPS + 4]:
        if not isinstance(step, dict):
            continue
        do = re.sub(r"[\s\-]+", "_", str(step.get("do") or step.get("action") or "show").strip().lower())
        mark = "cross" if do in {"cross", "reject"} else ("check" if do in {"check", "approve"} else "")
        do = _STEP_ALIASES.get(do, do)
        if do not in STEP_KINDS:
            continue
        target = str(step.get("on") or step.get("target") or step.get("part") or "").strip()
        if ">" in target:
            a, b = (_id(t, "") for t in target.split(">", 1))
            target = f"{a}>{b}"
            if not any(l["id"] == target for l in links):
                if a in ids and b in ids and a != b and len(links) < MAX_LINKS:
                    links.append({"id": target, "from": a, "to": b, "label": "", "kind": "arrow",
                                  "refs": [], "beat": "", "at": ""})
                else:
                    continue
        else:
            target = _id(target, "")
            if target not in ids:
                continue
        steps.append({"do": do, "on": target, "at": _text(step.get("at") or step.get("word"), 40),
                      "beat": _beat(step.get("beat")),
                      "item": int(_number(step.get("item") if step.get("item") is not None else step.get("line")) or 0),
                      "value": _text(step.get("value") or step.get("to_value"), 18),
                      "mark": mark or ("cross" if str(step.get("mark", "")).lower() in {"cross", "x", "no", "fail"} else "check"),
                      "refs": _refs(step.get("refs"))})
    steps = steps[:MAX_STEPS]
    sides = _label_list(raw.get("sides"), 2, 22)
    takeaway = raw.get("takeaway")
    if isinstance(takeaway, dict):
        takeaway = takeaway.get("text")
    return {"title": _label(raw.get("title"), 64), "layout": layout, "parts": parts,
            "links": links, "steps": steps, "sides": sides,
            "takeaway": _text(takeaway, 120)}


# ---------------------------------------------------------------------------
# on-screen numbers come from the narration or the scene's facts, never from
# the drawing: an unsourced number is removed and a chart keeps only its shape
# ---------------------------------------------------------------------------

_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split()) if w != "one"}   # "one of", "one system"
_NUMBER_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
                      "ninety": 90, "hundred": 100, "thousand": 1000, "twice": 2, "double": 2, "half": 0.5})
_MULTIPLIER_RE = re.compile(r"(?<![\w.])\d+(?:\.\d+)?\s?[x×](?![A-Za-z0-9])", re.I)


def _quantities(text: str) -> List[str]:
    from quantity_policy import quantified_tokens
    return quantified_tokens(text) + _MULTIPLIER_RE.findall(text)


def _canon(token: str) -> str:
    """'5x' -> '5', '$1,200' -> '1200', '40 %' -> '40%': the number a viewer reads."""
    t = re.sub(r"[\s,$€£₹]+", "", str(token).lower())
    t = re.sub(r"[x×]$", "", t)
    t = re.sub(r"(percent|percentage)$", "%", t)
    return t


def _sourced_numbers(text: str) -> set:
    allowed = set()
    for token in _quantities(text):
        c = _canon(token)
        allowed.add(c)
        allowed.add(re.sub(r"[^0-9.]", "", c))
    for word in re.findall(r"[a-z]+", text.lower()):
        if word in _NUMBER_WORDS:
            n = _NUMBER_WORDS[word]
            allowed.add(str(n) if not isinstance(n, float) else "0.5")
    for a, b in re.findall(r"\b(\d+)\s*[-–]\s*(\d+)\b", text):   # "6-7 months"
        allowed.update({a, b})
    return {a for a in allowed if a}


def _unsourced(token: str, allowed: set, structural: bool) -> bool:
    from quantity_policy import quantity_requires_source
    c = _canon(token)
    bare = re.sub(r"[^0-9.]", "", c)
    if c in allowed or (bare and bare in allowed and not re.search(r"[%$€£₹]", token)):
        return False
    if re.fullmatch(r"\d+[x×]", token.replace(" ", ""), re.I):
        return True        # "5x" is a claim
    small_index = bool(re.fullmatch(r"\d{1,2}", c)) and int(c) <= 12
    return quantity_requires_source(token, structural_context=structural and small_index)


def _strip_numbers(text: str, allowed: set, structural: bool = True) -> Tuple[str, int]:
    removed = 0
    for token in sorted(set(_quantities(text)), key=len, reverse=True):
        if _unsourced(token, allowed, structural):
            text = re.sub(r"(?<![\w.])" + re.escape(token) + r"(?![\w])", " ", text)
            removed += 1
    text = re.sub(r"\s{2,}", " ", re.sub(r"\s*[:=]\s*$", "", text)).strip(" :=,-–")
    return re.sub(r"\(\s*\)", "", text).strip(), removed


def _narrated_shape(text: str) -> str:
    t = text.lower()
    if re.search(r"exponential|accelerat|faster and faster|explo(?:de|sion|sive)|snowball|compound|skyrocket|runaway|takes? off", t):
        return "exponential"
    if re.search(r"plateau|levels? off|saturat|diminishing|flatten|slows? down", t):
        return "plateau"
    if re.search(r"declin|decreas|drops?|falls?|shrink|reduc|lower|goes? down|cuts?", t):
        return "falling"
    if re.search(r"steady|linear|constant rate|grows? steadily", t):
        return "linear"
    return ""


def _shape_values(shape: str, n: int, values: List[float]) -> List[float]:
    if shape == "exponential":
        return [round(1.6 ** i, 3) for i in range(n)]
    if shape == "plateau":
        return [round(1 - 0.55 ** (i + 1), 3) for i in range(n)]
    if shape == "falling":
        return [round(1.0 - 0.8 * i / max(1, n - 1), 3) for i in range(n)]
    if shape == "linear":
        return [float(i + 1) for i in range(n)]
    return [max(0.0, v) for v in values]


def enforce_sources(prog: Dict[str, Any], source_text: str) -> Tuple[Dict[str, Any], int]:
    """Remove every on-screen number the narration/facts do not state.

    Labels lose the number, notes and timeline dates are dropped, a value
    becomes a plain card, and a chart keeps the narrated shape without values.
    Code lines and equations are notation and stay as written.
    """
    allowed = _sourced_numbers(source_text)
    removed = 0

    def clean(text: str, structural: bool = True) -> str:
        nonlocal removed
        out, n = _strip_numbers(text, allowed, structural)
        removed += n
        return out

    def fix(part: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        nonlocal removed
        part["label"] = clean(part.get("label", ""))
        if part.get("note"):
            stripped, n = _strip_numbers(part["note"], allowed, False)
            if n:
                removed += n
                part["note"] = ""
        kind = part["kind"]
        if kind == "value":
            value, n = _strip_numbers(part["value"], allowed, False)
            if n or not re.search(r"\d", part["value"]):
                removed += n
                if not part["label"] and not value:
                    return None
                part.update({"kind": "box", "shape": "card", "label": part["label"] or value})
                part.pop("value", None)
        elif kind in {"list", "grid"}:
            part["items"] = [i for i in (clean(x) for x in part.get("items", [])) if i] or \
                ([] if kind == "grid" else ["—"])
        elif kind == "layers":
            part["names"] = [clean(x) for x in part.get("names", [])]
        elif kind == "table":
            rows = [[clean(c, False) for c in row] for row in part["rows"]]
            # a column whose every value was an invented number goes, not left blank
            keep = [c for c in range(len(rows[0])) if any(r[c] for r in rows[1:])
                    or not any(r[c] for r in part["rows"][1:])]
            rows = [[r[c] for c in keep] for r in rows]
            if not keep or sum(1 for r in rows if any(r)) < 2:
                return None
            part["rows"] = rows
        elif kind == "timeline":
            for event in part["events"]:
                when, n = _strip_numbers(event["when"], allowed, False)
                if n:
                    removed += n
                    event["when"] = ""
                event["label"] = clean(event["label"])
        elif kind == "sequence":
            for message in part["messages"]:
                message["label"] = clean(message["label"])
        elif kind == "chart":
            bad = sum(1 for v in part["values"] if _unsourced(_num_text(v, ""), allowed, False))
            part["labels"] = [clean(x, False) for x in part["labels"]]
            if bad:
                removed += bad
                part["qualitative"] = True
                part["unit"] = ""
                part["values"] = _shape_values(_narrated_shape(source_text), len(part["values"]), part["values"])
        if kind == "box" and not part["label"]:
            return None
        if kind == "group":
            part["parts"] = [c for c in (fix(c) for c in part["parts"]) if c]
            if not part["parts"]:
                return None
        return part

    parts = [p for p in (fix(p) for p in prog["parts"]) if p]
    ids = {p["id"] for p in parts} | {c["id"] for p in parts for c in p.get("parts", [])}
    links = [l for l in prog["links"] if l["from"] in ids and l["to"] in ids]
    for link in links:
        link["label"] = clean(link["label"])
    steps = [st for st in prog["steps"] if all(x in ids for x in st["on"].split(">"))]
    for st in steps:
        if st.get("value"):
            st["value"], n = _strip_numbers(st["value"], allowed, False)
            removed += n
    out = {**prog, "parts": parts, "links": links, "steps": steps,
           "title": clean(prog.get("title", "")), "takeaway": clean(prog.get("takeaway", "")),
           "sides": [clean(x) for x in prog.get("sides", [])]}
    return out, removed


def has_scene_program(plan: Any, media: Optional[List[Dict[str, Any]]] = None) -> bool:
    """True when the plan carries a usable scene program.

    ``media`` are the candidates offered to the planner: a picture part is
    only valid against them, so a picture-only scene must be checked with the
    same candidates the compiler will use (without them it reads as empty).
    """
    if not isinstance(plan, dict):
        return False
    _MEDIA.candidates = list(media or [])
    try:
        return bool(sanitize_program(plan.get("scene")))
    finally:
        _MEDIA.candidates = []


# ---------------------------------------------------------------------------
# text and geometry helpers
# ---------------------------------------------------------------------------

LINE_H = 1.18


def wrap(text: str, size: float, max_width: float, max_lines: int, bold: bool = False,
         floor: float = THEME["floor"]) -> Tuple[List[str], float]:
    """Wrap and, if needed, shrink to the floor; lines are guaranteed to fit."""
    lines, size = fit_lines(text, size, max(40.0, max_width), max_lines, floor, bold)
    fitted = []
    for line in lines:
        while len(line) > 2 and text_width(line, size, bold) > max_width:
            line = line[:-2].rstrip() + "…"
        fitted.append(line)
    return fitted, size


def block_w(lines: Sequence[str], size: float, bold: bool = False) -> float:
    return max((text_width(line, size, bold) for line in lines), default=0.0)


def block_h(lines: Sequence[str], size: float) -> float:
    return len(lines) * size * LINE_H if lines else 0.0


def overlaps(a: Box, b: Box, pad: float = 0.0) -> bool:
    return a[0] < b[2] + pad and b[0] < a[2] + pad and a[1] < b[3] + pad and b[1] < a[3] + pad


def inflate(box: Box, pad: float) -> Box:
    return (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)


def inside(box: Box, area: Box, tol: float = 0.5) -> bool:
    return box[0] >= area[0] - tol and box[1] >= area[1] - tol and box[2] <= area[2] + tol and box[3] <= area[3] + tol


def quad_point(p0, p1, p2, t: float) -> Tuple[float, float]:
    u = 1 - t
    return (u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0],
            u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1])


def quad_length(p0, p1, p2) -> float:
    pts = [quad_point(p0, p1, p2, k / 16) for k in range(17)]
    return sum(math.dist(pts[k], pts[k + 1]) for k in range(16))


class Canvas:
    """Collects elements, animations and the geometry the validator checks."""

    def __init__(self) -> None:
        self.elements: List[Dict[str, Any]] = []
        self.anims: List[Dict[str, Any]] = []
        self.geo: List[Dict[str, Any]] = []
        self._ids: set = set()

    def add(self, element: Dict[str, Any], layer: int, owner: str, box: Optional[Box],
            role: str = "solid", samples: Optional[List[Tuple[float, float]]] = None) -> str:
        base = re.sub(r"[^A-Za-z0-9_]+", "_", element.get("id") or element["type"])[:48]
        eid, n = base, 2
        while eid in self._ids:
            eid, n = f"{base}_{n}", n + 1
        self._ids.add(eid)
        element["id"], element["layer"] = eid, layer
        if owner:
            element["owner_id"] = owner
        self.elements.append(element)
        if box is not None:
            self.geo.append({"id": eid, "owner": owner, "box": box, "role": role, "samples": samples or []})
        return eid

    def text(self, eid: str, x: float, top: float, lines: List[str], size: float, owner: str,
             fill: str = THEME["ink"], weight: str = "normal", align: str = "center",
             layer: int = 5, font: str = FONT, refs: Optional[List[str]] = None,
             role: str = "solid", mono: bool = False) -> str:
        size = max(THEME["floor"], size)
        bold = weight in {"bold", "600", "700", "800"}
        width = (max(len(l) for l in lines) * size * 0.602) if mono else block_w(lines, size, bold)
        x0 = x - width / 2 if align == "center" else (x - width if align == "right" else x)
        element = {"type": "text", "id": eid, "x": round(x, 1), "y": round(top + size * 0.93, 1),
                   "text": "\n".join(lines), "font_size": round(size, 1), "font_weight": weight,
                   "align": align, "fill": fill, "__max_chars": 140,
                   "__max_lines": max(1, len(lines)), "__font_family": font}
        if size < 18:
            element["minor_annotation"] = True
        if refs:
            element["semantic_refs"] = refs
        return self.add(element, layer, owner, (x0, top, x0 + width, top + block_h(lines, size)), role)

    def rect(self, eid: str, x: float, y: float, w: float, h: float, owner: str, fill: str,
             stroke: str = "none", sw: float = 0.0, rx: float = 0.0, layer: int = 2,
             opacity: float = 1.0, dash: str = "", role: str = "solid",
             refs: Optional[List[str]] = None) -> str:
        element = {"type": "rect", "id": eid, "x": round(x, 1), "y": round(y, 1),
                   "width": round(w, 1), "height": round(h, 1), "rx": round(rx, 1),
                   "fill": fill, "stroke": stroke, "stroke_width": sw}
        if opacity < 1:
            element["opacity"] = round(opacity, 3)
        if dash:
            element["dash"] = dash
        if refs:
            element["semantic_refs"] = refs
        return self.add(element, layer, owner, (x - sw / 2, y - sw / 2, x + w + sw / 2, y + h + sw / 2), role)

    def circle(self, eid: str, cx: float, cy: float, r: float, owner: str, fill: str,
               stroke: str = "none", sw: float = 0.0, layer: int = 3, opacity: float = 1.0,
               role: str = "solid") -> str:
        element = {"type": "circle", "id": eid, "x": round(cx, 1), "y": round(cy, 1),
                   "radius": round(r, 1), "fill": fill, "stroke": stroke, "stroke_width": sw}
        if opacity < 1:
            element["opacity"] = round(opacity, 3)
        e = r + sw / 2
        return self.add(element, layer, owner, (cx - e, cy - e, cx + e, cy + e), role)

    def path(self, eid: str, d: str, owner: str, box: Box, fill: str = "none",
             stroke: str = THEME["line"], sw: float = THEME["link"], layer: int = 1,
             dash: str = "", length: float = 0.0, role: str = "solid", opacity: float = 1.0,
             samples: Optional[List[Tuple[float, float]]] = None,
             refs: Optional[List[str]] = None) -> str:
        element = {"type": "path", "id": eid, "d": d, "fill": fill, "stroke": stroke,
                   "stroke_width": sw, "__linecap": "round"}
        if dash:
            element["dash"] = dash
        if length:
            element["__length"] = round(length, 1)
        if opacity < 1:
            element["opacity"] = round(opacity, 3)
        if refs:
            element["semantic_refs"] = refs
        return self.add(element, layer, owner, inflate(box, sw / 2), role, samples)

    def icon(self, eid: str, asset: str, query: str, cx: float, cy: float, size: float,
             owner: str, layer: int = 4) -> str:
        element = {"type": "icon", "id": eid, "query": query, "__asset": asset,
                   "x": round(cx, 1), "y": round(cy, 1), "width": round(size, 1),
                   "height": round(size, 1)}
        h = size / 2
        return self.add(element, layer, owner, (cx - h, cy - h, cx + h, cy + h))

    def animate(self, eid: str, kind: str, duration: float, beat: str, group: str,
                offset: float = 0.0, words: Optional[List[str]] = None,
                fx: Optional[Dict[str, Any]] = None) -> None:
        entry: Dict[str, Any] = {"id": eid, "a": kind, "d": round(duration, 3), "g": group,
                                 "o": round(offset, 3), "seq": True}
        if beat:
            entry["beat_id"] = beat
        if words:
            entry["w"] = list(words)[:3]
        if fx:
            entry["fx"] = fx
        self.anims.append(entry)

    def finish(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        order = sorted(range(len(self.elements)), key=lambda i: (self.elements[i]["layer"], i))
        elements = [self.elements[i] for i in order]
        index = {element["id"]: i for i, element in enumerate(elements)}
        animations = []
        for entry in self.anims:
            entry = dict(entry)
            e = index.get(entry.pop("id"))
            if e is None:
                continue
            entry["e"], entry["t"] = e, 0.0
            animations.append(entry)
        return elements, animations


def _accent(index: int) -> Tuple[str, str]:
    accents = THEME["accents"]
    return accents[index % len(accents)]


def _strong_icon(icon: str) -> str:
    """An accent icon only when the asset library has an exact match."""
    if not icon:
        return ""
    try:
        from illustration_library import _library, _strong
        phrase = " ".join(re.findall(r"[a-z0-9]+", icon.lower()))
        return _strong(phrase, _library()["assets"]) or ""
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# parts: each spec measures itself at scale ``k`` and knows how to draw
# itself at a position.  Measuring and drawing share one code path, so the
# box the solver reserves is exactly the box that gets drawn.
# ---------------------------------------------------------------------------

def _fs(base: float, k: float) -> float:
    return max(THEME["floor"], base * k)


def _num_text(value: float, unit: str = "") -> str:
    text = f"{value:,.0f}" if abs(value) >= 100 or float(value).is_integer() else f"{value:,.1f}"
    if unit in {"%", "x", "×"}:
        return text + unit
    return f"{text} {unit}".strip() if unit and len(unit) <= 4 else text


class Spec:
    """Measured part: ``w``/``h`` plus a draw function placing it at x, y."""

    def __init__(self, w: float, h: float, draw) -> None:
        self.w, self.h, self._draw = w, h, draw

    def draw(self, canvas: Canvas, x: float, y: float) -> Dict[str, Any]:
        handles = self._draw(canvas, x, y)
        handles.setdefault("box", (x, y, x + self.w, y + self.h))
        return handles


def _header(part: Dict[str, Any], k: float, max_w: float, size: float = 21.0):
    if not part.get("label"):
        return [], 0.0, 0.0
    lines, fs = wrap(part["label"], _fs(size, k), max_w, 2, True)
    return lines, fs, block_h(lines, fs) + 10 * k


def spec_box(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    shape = part.get("shape", "card")
    pad = THEME["pad"] * k
    wrap_w = {"circle": 150, "diamond": 130, "person": 190}.get(shape, 230) * k
    label, lf = wrap(part["label"], _fs(THEME["label"], k), wrap_w, 2, True)
    note, nf = ([], 0.0)
    if part.get("note") and not lean:
        note, nf = wrap(part["note"], _fs(THEME["note"], k), max(wrap_w, block_w(label, lf, True)), 2)
    asset = "" if lean else _strong_icon(part.get("icon", ""))
    isz = 40 * k if asset else 0.0
    tw = max(block_w(label, lf, True), block_w(note, nf))
    th = block_h(label, lf) + (6 * k + block_h(note, nf) if note else 0)
    if shape == "person":
        glyph = 66 * k
        w = max(tw, glyph) + 8 * k
        h = glyph + 10 * k + th
    elif shape == "circle":
        inner_h = th + (isz + 6 * k if asset else 0)
        w = h = max(math.hypot(tw, inner_h) + 22 * k, 112 * k)
    elif shape == "diamond":
        w, h = 2 * (tw + 22 * k), 2 * (th + 18 * k)
        w, h = max(w, 150 * k), max(h, 100 * k)
    else:
        cw = tw + (isz + 12 * k if asset else 0)
        ch = max(th, isz)
        padx = pad * (1.5 if shape == "pill" else 1.0)
        w, h = max(cw + 2 * padx, 140 * k), max(ch + 2 * pad, 72 * k)
        if shape == "cylinder":
            h += 24 * k
        elif shape == "cloud":
            w, h = w + 40 * k, h + 34 * k
        elif shape == "chip":
            w, h = w + 20 * k, h + 20 * k
        elif shape == "screen":
            h += 30 * k
        elif shape == "server":
            w += 24 * k
        elif shape == "doc":
            w += 10 * k

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid, sw = part["id"], THEME["stroke"]
        refs = part.get("refs")
        ids: List[str] = []
        body = (x, y, x + w, y + h)        # where the text block is centred
        if shape == "person":
            r = 15 * k
            cx = x + w / 2
            ids.append(c.circle(f"{pid}_head", cx, y + r + 2 * k, r, pid, tint, accent, sw, 3))
            sy = y + 2 * r + 8 * k
            d = (f"M{cx - 30 * k:.1f} {y + 64 * k:.1f} Q{cx - 30 * k:.1f} {sy:.1f} {cx:.1f} {sy:.1f} "
                 f"Q{cx + 30 * k:.1f} {sy:.1f} {cx + 30 * k:.1f} {y + 64 * k:.1f} Z")
            shape_id = c.path(f"{pid}_body", d, pid, (cx - 30 * k, sy, cx + 30 * k, y + 64 * k),
                              fill=tint, stroke=accent, sw=sw, layer=3, refs=refs)
            ids.append(shape_id)
            body = (x, y + 66 * k + 10 * k, x + w, y + h)
        elif shape == "circle":
            shape_id = c.circle(f"{pid}_shape", x + w / 2, y + h / 2, w / 2, pid, tint, accent, sw, 2)
            ids.append(shape_id)
        elif shape == "diamond":
            cx, cy = x + w / 2, y + h / 2
            d = f"M{cx:.1f} {y:.1f} L{x + w:.1f} {cy:.1f} L{cx:.1f} {y + h:.1f} L{x:.1f} {cy:.1f} Z"
            shape_id = c.path(f"{pid}_shape", d, pid, (x, y, x + w, y + h), fill=tint, stroke=accent,
                              sw=sw, layer=2, refs=refs)
            ids.append(shape_id)
        elif shape == "cylinder":
            ry = 12 * k
            k4 = 0.5523
            d = (f"M{x:.1f} {y + ry:.1f} L{x:.1f} {y + h - ry:.1f} "
                 f"C{x:.1f} {y + h - ry + ry * k4 * 2:.1f} {x + w:.1f} {y + h - ry + ry * k4 * 2:.1f} {x + w:.1f} {y + h - ry:.1f} "
                 f"L{x + w:.1f} {y + ry:.1f} Z")
            shape_id = c.path(f"{pid}_shape", d, pid, (x, y, x + w, y + h), fill=tint, stroke=accent,
                              sw=sw, layer=2, refs=refs)
            top = (f"M{x:.1f} {y + ry:.1f} C{x:.1f} {y + ry - ry * k4 * 2:.1f} {x + w:.1f} {y + ry - ry * k4 * 2:.1f} {x + w:.1f} {y + ry:.1f} "
                   f"C{x + w:.1f} {y + ry + ry * k4 * 2:.1f} {x:.1f} {y + ry + ry * k4 * 2:.1f} {x:.1f} {y + ry:.1f} Z")
            ids += [shape_id, c.path(f"{pid}_cap", top, pid, (x, y, x + w, y + 2 * ry), fill="#FFFFFF",
                                     stroke=accent, sw=sw, layer=3)]
            body = (x, y + 2 * ry, x + w, y + h)
        elif shape == "cloud":
            b = h * 0.30
            d = (f"M{x + b:.1f} {y + h:.1f} Q{x:.1f} {y + h:.1f} {x:.1f} {y + h - b:.1f} "
                 f"Q{x:.1f} {y + h * 0.42:.1f} {x + w * 0.2:.1f} {y + h * 0.40:.1f} "
                 f"Q{x + w * 0.24:.1f} {y:.1f} {x + w * 0.52:.1f} {y + h * 0.12:.1f} "
                 f"Q{x + w * 0.80:.1f} {y:.1f} {x + w * 0.84:.1f} {y + h * 0.42:.1f} "
                 f"Q{x + w:.1f} {y + h * 0.46:.1f} {x + w:.1f} {y + h - b:.1f} "
                 f"Q{x + w:.1f} {y + h:.1f} {x + w - b:.1f} {y + h:.1f} Z")
            shape_id = c.path(f"{pid}_shape", d, pid, (x, y, x + w, y + h), fill=tint, stroke=accent,
                              sw=sw, layer=2, refs=refs)
            ids.append(shape_id)
            body = (x + 10 * k, y + h * 0.24, x + w - 10 * k, y + h)
        else:
            rx = h / 2 if shape == "pill" else THEME["radius"] * k
            fill = "#FFFFFF" if shape in {"screen"} else tint
            inset = 9 * k if shape == "chip" else 0.0
            shape_id = c.rect(f"{pid}_shape", x + inset, y + inset, w - 2 * inset,
                              h - 2 * inset - (30 * k if shape == "screen" else 0), pid,
                              fill, accent, sw, rx=min(rx, 12 * k) if shape in {"chip", "screen", "server", "doc"} else rx,
                              layer=2, refs=refs)
            ids.append(shape_id)
            if shape == "chip":
                pins = []
                x, y, w_, h_ = x + inset, y + inset, w - 2 * inset, h - 2 * inset
                for t in (0.25, 0.5, 0.75):
                    px, py = x + w_ * t, y + h_ * t
                    pins += [f"M{px:.1f} {y - 9 * k:.1f} L{px:.1f} {y:.1f}", f"M{px:.1f} {y + h_:.1f} L{px:.1f} {y + h_ + 9 * k:.1f}",
                             f"M{x - 9 * k:.1f} {py:.1f} L{x:.1f} {py:.1f}", f"M{x + w_:.1f} {py:.1f} L{x + w_ + 9 * k:.1f} {py:.1f}"]
                # pins stay inside the reserved box: draw them inset by the pin length
                ids.append(c.path(f"{pid}_pins", " ".join(pins), pid, (x - 9 * k, y - 9 * k, x + w_ + 9 * k, y + h_ + 9 * k),
                                  stroke=accent, sw=2.5, layer=1))
            elif shape == "screen":
                sy = y + h - 30 * k
                d = (f"M{x + w / 2 - 14 * k:.1f} {sy:.1f} L{x + w / 2 - 22 * k:.1f} {y + h - 4 * k:.1f} "
                     f"L{x + w / 2 + 22 * k:.1f} {y + h - 4 * k:.1f} L{x + w / 2 + 14 * k:.1f} {sy:.1f} Z")
                ids.append(c.path(f"{pid}_stand", d, pid, (x + w / 2 - 22 * k, sy, x + w / 2 + 22 * k, y + h - 4 * k),
                                  fill=accent, stroke=accent, sw=1.5, layer=2))
                body = (x, y, x + w, sy)
            elif shape == "server":
                for row in range(3):
                    ids.append(c.circle(f"{pid}_led{row}", x + 15 * k, y + h * (row + 1) / 4, 3.5 * k, pid,
                                        THEME["good"] if row == 0 else accent, layer=3))
                body = (x + 24 * k, y, x + w, y + h)
            elif shape == "doc":
                f = 20 * k
                ids.append(c.path(f"{pid}_fold", f"M{x + w - f:.1f} {y:.1f} L{x + w - f:.1f} {y + f:.1f} L{x + w:.1f} {y + f:.1f}",
                                  pid, (x + w - f, y, x + w, y + f), stroke=accent, sw=2, layer=3))
        # text block (and accent icon) centred in the body box
        bx0, by0, bx1, by1 = body
        cx = (bx0 + bx1) / 2
        if shape == "person":
            top = by0
        else:
            top = (by0 + by1) / 2 - (th + (isz + 6 * k if asset and shape == "circle" else 0)) / 2
        icon_id = ""
        if asset:
            if shape == "circle":
                icon_id = c.icon(f"{pid}_icon", asset, part.get("icon", ""), cx, top + isz / 2, isz, pid)
                top += isz + 6 * k
            elif shape != "person":
                left = cx - (tw + isz + 12 * k) / 2
                icon_id = c.icon(f"{pid}_icon", asset, part.get("icon", ""), left + isz / 2, (by0 + by1) / 2, isz, pid)
                cx = left + isz + 12 * k + tw / 2
        if icon_id:
            ids.append(icon_id)
        label_id = c.text(f"{pid}_label", cx, top, label, lf, pid, THEME["ink"], "700", refs=refs)
        ids.append(label_id)
        if note:
            ids.append(c.text(f"{pid}_note", cx, top + block_h(label, lf) + 6 * k, note, nf, pid, THEME["muted"]))
        return {"all": ids, "shape": shape_id, "label": label_id, "accent": accent, "tint": tint}

    return Spec(w, h, draw)


def spec_value(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    pad = THEME["pad"] * k
    nf = _fs(52, k)
    value = part["value"]
    nw = text_width(value, nf, True)
    label, lf = wrap(part.get("label") or "", _fs(19, k), max(200 * k, nw), 2)
    w = max(nw, block_w(label, lf), 120 * k) + 2 * pad
    h = nf * LINE_H + (8 * k + block_h(label, lf) if label else 0) + 2 * pad + 6 * k
    match = re.search(r"-?\d[\d,]*\.?\d*", value)
    number = float(match.group(0).replace(",", "")) if match else None

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        card = c.rect(f"{pid}_card", x, y, w, h, pid, "#FFFFFF", THEME["card_stroke"], 1.5,
                      rx=THEME["radius"] * k, layer=2, refs=part.get("refs"))
        bar = c.rect(f"{pid}_bar", x, y, w, 6 * k, pid, accent, rx=3 * k, layer=3)
        num = c.text(f"{pid}_value", x + w / 2, y + pad + 6 * k, [value], nf, pid, accent, "800",
                     refs=part.get("refs"))
        ids = [card, bar, num]
        if label:
            ids.append(c.text(f"{pid}_label", x + w / 2, y + pad + 6 * k + nf * LINE_H + 8 * k, label, lf,
                              pid, THEME["muted"], "600"))
        return {"all": ids, "shape": card, "value": num, "number": number, "label": ids[-1],
                "accent": accent, "tint": tint}

    return Spec(w, h, draw)


def spec_list(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    pad = THEME["pad"] * k
    head, hf, hh = _header(part, k, 400 * k)
    items = [wrap(item, _fs(19, k), 380 * k, 2) for item in part["items"]]
    gap = 12 * k
    bullet = 22 * k
    w = max(block_w(head, hf, True), max(block_w(l, f) for l, f in items) + bullet) + 2 * pad
    h = 2 * pad + hh + sum(block_h(l, f) for l, f in items) + gap * (len(items) - 1)

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        card = c.rect(f"{pid}_card", x, y, w, h, pid, "#FFFFFF", THEME["card_stroke"], 1.5,
                      rx=THEME["radius"] * k, layer=2, refs=part.get("refs"))
        ids = [card]
        cy = y + pad
        if head:
            ids.append(c.text(f"{pid}_label", x + pad, cy, head, hf, pid, THEME["ink"], "700", align="left"))
            cy += hh
        rows, boxes = [], []
        for n, (lines, f) in enumerate(items):
            dot = c.circle(f"{pid}_dot{n}", x + pad + 6 * k, cy + f * 0.6, 5.5 * k, pid, accent, layer=3)
            txt = c.text(f"{pid}_item{n}", x + pad + bullet, cy, lines, f, pid, THEME["ink"], align="left")
            rows.append([dot, txt])
            boxes.append((x + pad / 2, cy - 4 * k, x + w - pad / 2, cy + block_h(lines, f) + 4 * k))
            cy += block_h(lines, f) + gap
        return {"all": ids + [e for r in rows for e in r], "shape": card, "items": rows,
                "item_boxes": boxes, "body": ids, "accent": accent, "tint": tint,
                "item_words": [_anchor_words(t) for t in part["items"]]}

    return Spec(w, h, draw)


def spec_layers(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    sizes = part["sizes"]
    r, vs, hs = 12 * k, 34 * k, 104 * k
    names = [wrap(n, _fs(16, k), hs - 12 * k, 2) for n in part.get("names", [])][:len(sizes)]
    names_h = max((block_h(l, f) for l, f in names), default=0.0)
    head, hf, hh = _header(part, k, max(320 * k, hs * len(sizes)))
    col_h = max(sizes) * vs
    inner_w = (len(sizes) - 1) * hs + 2 * r
    w = max(inner_w + hs * 0.5 if names else inner_w, block_w(head, hf, True)) + 8 * k
    h = hh + col_h + (8 * k + names_h if names else 0)

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids: List[str] = []
        if head:
            ids.append(c.text(f"{pid}_label", x + w / 2, y, head, hf, pid, THEME["ink"], "700"))
        x0 = x + (w - (len(sizes) - 1) * hs) / 2
        top = y + hh
        centers = []
        for li, n in enumerate(sizes):
            cx = x0 + li * hs
            cy0 = top + (col_h - n * vs) / 2 + vs / 2
            centers.append([(cx, cy0 + j * vs) for j in range(n)])
        wires = []
        for li in range(len(sizes) - 1):
            segs, box = [], (centers[li][0][0], top, centers[li + 1][0][0], top + col_h)
            for a in centers[li]:
                for b in centers[li + 1]:
                    segs.append(f"M{a[0] + r:.1f} {a[1]:.1f} L{b[0] - r:.1f} {b[1]:.1f}")
            wires.append(c.path(f"{pid}_wires{li}", " ".join(segs), pid, box, stroke=THEME["hair"],
                                sw=1.4, layer=1, length=hs * len(segs)))
        neurons = []
        for li, col in enumerate(centers):
            layer_ids = [c.circle(f"{pid}_n{li}_{j}", cx, cy, r, pid, tint if 0 < li < len(sizes) - 1 else accent,
                                  accent, 2.0, 3) for j, (cx, cy) in enumerate(col)]
            neurons.append(layer_ids)
            if li < len(names):
                lines, f = names[li]
                ids.append(c.text(f"{pid}_name{li}", col[0][0], top + col_h + 8 * k, lines, f, pid, THEME["muted"], "600"))
        return {"all": ids + wires + [e for l in neurons for e in l], "shape": neurons[0][0] if neurons else "",
                "layers": neurons, "wires": wires, "centers": centers, "body": ids,
                "accent": accent, "tint": tint}

    return Spec(w, h, draw)


def spec_grid(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    n = part["n"]
    items = part.get("items") or []
    text_cells = items or ([part["cell"]] * n if part.get("cell") else [])
    if len(text_cells) > (8 if lean else 12):
        text_cells = []   # many cells read as a cluster; the header names them
    cf = _fs(17, k)
    cw = max([text_width(t, cf, True) + 18 * k for t in text_cells] + [56 * k])
    cw = min(cw, 150 * k)
    ch = 46 * k if text_cells else 40 * k
    best_cols = min(range(1, n + 1), key=lambda cols: abs((cols * cw) / (math.ceil(n / cols) * ch) - 2.2))
    cols = best_cols
    rows = math.ceil(n / cols)
    g = 10 * k
    head, hf, hh = _header(part, k, max(300 * k, cols * (cw + g)))
    gw = cols * cw + (cols - 1) * g
    w = max(gw, block_w(head, hf, True)) + 4 * k
    h = hh + rows * ch + (rows - 1) * g

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids: List[str] = []
        if head:
            ids.append(c.text(f"{pid}_label", x + w / 2, y, head, hf, pid, THEME["ink"], "700"))
        x0 = x + (w - gw) / 2
        cells, boxes = [], []
        for i in range(n):
            col, row = i % cols, i // cols
            cx, cy = x0 + col * (cw + g), y + hh + row * (ch + g)
            cell = [c.rect(f"{pid}_c{i}", cx, cy, cw, ch, pid, tint, accent, 2.0, rx=8 * k, layer=2)]
            if text_cells:
                lines, f = wrap(text_cells[i], cf, cw - 10 * k, 1, True)
                cell.append(c.text(f"{pid}_t{i}", cx + cw / 2, cy + (ch - f * LINE_H) / 2, lines, f, pid,
                                   THEME["ink"], "700"))
            cells.append(cell)
            boxes.append((cx, cy, cx + cw, cy + ch))
        return {"all": ids + [e for cell in cells for e in cell], "shape": cells[0][0], "items": cells,
                "item_boxes": boxes, "body": ids, "accent": accent, "tint": tint,
                "item_words": [_anchor_words(t) for t in items]}

    return Spec(w, h, draw)


def spec_chart(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    values, labels, unit = part["values"], part["labels"], part.get("unit", "")
    n = len(values)
    head, hf, hh = _header(part, k, 420 * k)
    vf, lf = _fs(17, k), _fs(16, k)
    vmax = max(max(values), 1e-9)
    ctype = part["type"]
    shown = not part.get("qualitative")   # unsourced numbers: the shape only
    if ctype == "pie":
        r = 100 * k
        legend = [wrap(f"{labels[i] or f'Part {i + 1}'}" +
                       (f" {round(100 * values[i] / max(sum(values), 1e-9))}%" if shown else ""), lf, 200 * k, 1)
                  for i in range(n)]
        lw = max(block_w(l, f) for l, f in legend) + 26 * k
        w = max(2 * r + 30 * k + lw, block_w(head, hf, True))
        h = hh + max(2 * r, n * 28 * k)
    else:
        slot = max(64 * k, (max(text_width(v, vf, True) for v in [_num_text(v, unit) for v in values]) + 14 * k)
                   if shown else 0.0)
        lab = [wrap(l, lf, slot - 6 * k, 2) for l in labels]
        lab_h = max((block_h(l, f) for l, f in lab), default=0.0)
        plot = 180 * k
        w = max(n * slot, block_w(head, hf, True)) + 8 * k
        h = hh + vf * LINE_H + 6 * k + plot + 8 * k + lab_h

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids: List[str] = []
        if head:
            ids.append(c.text(f"{pid}_label", x + w / 2, y, head, hf, pid, THEME["ink"], "700"))
        marks, value_ids = [], []
        if ctype == "pie":
            cx, cy = x + r, y + hh + max(2 * r, n * 28 * k) / 2
            total = max(sum(values), 1e-9)
            angle = -math.pi / 2
            ly = cy - n * 28 * k / 2
            keys: List[str] = []
            for i, v in enumerate(values):
                a2 = angle + 2 * math.pi * v / total
                large = 1 if a2 - angle > math.pi else 0
                p1 = (cx + r * math.cos(angle), cy + r * math.sin(angle))
                p2 = (cx + r * math.cos(a2), cy + r * math.sin(a2))
                color = _accent(ai + i)[0]
                d = (f"M{cx:.1f} {cy:.1f} L{p1[0]:.1f} {p1[1]:.1f} A{r:.1f} {r:.1f} 0 {large} 1 {p2[0]:.1f} {p2[1]:.1f} Z"
                     if v < total else f"M{cx - r:.1f} {cy:.1f} A{r:.1f} {r:.1f} 0 1 1 {cx + r:.1f} {cy:.1f} A{r:.1f} {r:.1f} 0 1 1 {cx - r:.1f} {cy:.1f} Z")
                marks.append(c.path(f"{pid}_slice{i}", d, pid, (cx - r, cy - r, cx + r, cy + r), fill=color,
                                    stroke="#FFFFFF", sw=2, layer=2))
                lines, f = legend[i]
                sx = cx + r + 30 * k
                keys.append(c.rect(f"{pid}_key{i}", sx, ly + i * 28 * k + 4 * k, 14 * k, 14 * k, pid, color,
                                   rx=3 * k, layer=3))
                value_ids.append(c.text(f"{pid}_leg{i}", sx + 22 * k, ly + i * 28 * k, lines, f, pid, THEME["ink"],
                                        align="left"))
                angle = a2
            return {"all": ids + marks + keys + value_ids, "shape": marks[0],
                    "items": [[m, k_, t] for m, k_, t in zip(marks, keys, value_ids)],
                    "body": ids, "accent": accent, "tint": tint, "chart": "pie"}
        x0 = x + (w - n * slot) / 2
        base = y + hh + vf * LINE_H + 6 * k + plot
        axis = c.path(f"{pid}_axis", f"M{x0:.1f} {base:.1f} L{x0 + n * slot:.1f} {base:.1f}", pid,
                      (x0, base - 1, x0 + n * slot, base + 1), stroke=THEME["line"], sw=2, layer=2)
        ids.append(axis)
        pts = []
        for i, v in enumerate(values):
            bh = max(4 * k, plot * max(v, 0) / vmax)
            cx = x0 + slot * (i + 0.5)
            pts.append((cx, base - bh))
            color = accent if i == values.index(max(values)) else _accent(ai)[0]
            if ctype == "bar":
                marks.append(c.rect(f"{pid}_bar{i}", cx - slot * 0.32, base - bh, slot * 0.64, bh, pid,
                                    color if i == values.index(max(values)) else tint, accent, 2, rx=5 * k, layer=2))
            if shown:
                value_ids.append(c.text(f"{pid}_v{i}", cx, base - bh - 6 * k - vf * LINE_H, [_num_text(v, unit)], vf,
                                        pid, THEME["ink"], "700"))
            lines, f = lab[i]
            if lines:
                ids.append(c.text(f"{pid}_x{i}", cx, base + 8 * k, lines, f, pid, THEME["muted"]))
        if ctype == "line":
            d = "M" + " L".join(f"{px:.1f} {py:.1f}" for px, py in pts)
            length = sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
            line_id = c.path(f"{pid}_line", d, pid, (min(p[0] for p in pts), min(p[1] for p in pts),
                                                     max(p[0] for p in pts), base), stroke=accent, sw=4,
                             layer=2, length=length)
            dots = [c.circle(f"{pid}_pt{i}", px, py, 6 * k, pid, "#FFFFFF", accent, 3, 3) for i, (px, py) in enumerate(pts)]
            return {"all": ids + [line_id] + dots + value_ids, "shape": line_id, "line": line_id,
                    "items": [[d_] + value_ids[i:i + 1] for i, d_ in enumerate(dots)], "body": ids, "accent": accent,
                    "tint": tint, "chart": "line", "values": values, "unit": unit}
        return {"all": ids + marks + value_ids, "shape": marks[0], "bars": marks,
                "items": [[m] + value_ids[i:i + 1] for i, m in enumerate(marks)], "value_ids": value_ids, "body": ids,
                "accent": accent, "tint": tint, "chart": "bar", "values": values, "unit": unit}

    return Spec(w, h, draw)


def spec_timeline(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    events = part["events"]
    wf, lf = _fs(18, k), _fs(17, k)
    whens = [wrap(e["when"], wf, 160 * k, 1, True) for e in events]
    labels = [wrap(e["label"], lf, 160 * k, 2) for e in events]
    slot = max([130 * k] + [block_w(l, f, True) + 20 * k for l, f in whens] + [block_w(l, f) + 20 * k for l, f in labels])
    head, hf, hh = _header(part, k, max(300 * k, slot * len(events)))
    when_h = max(block_h(l, f) for l, f in whens)
    lab_h = max(block_h(l, f) for l, f in labels)
    w = max(slot * len(events), block_w(head, hf, True))
    h = hh + when_h + 12 * k + 18 * k + 12 * k + lab_h

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids: List[str] = []
        if head:
            ids.append(c.text(f"{pid}_label", x + w / 2, y, head, hf, pid, THEME["ink"], "700"))
        x0 = x + (w - slot * len(events)) / 2
        ay = y + hh + when_h + 12 * k + 9 * k
        axis = c.path(f"{pid}_axis", f"M{x0 + 8 * k:.1f} {ay:.1f} L{x0 + slot * len(events) - 8 * k:.1f} {ay:.1f}",
                      pid, (x0, ay - 2, x0 + slot * len(events), ay + 2), stroke=THEME["hair"], sw=4, layer=1,
                      length=slot * len(events))
        rows, boxes = [], []
        for i, ev in enumerate(events):
            cx = x0 + slot * (i + 0.5)
            dot = c.circle(f"{pid}_dot{i}", cx, ay, 9 * k, pid, accent, "#FFFFFF", 3, 3)
            row = [dot]
            lines, f = whens[i]
            if lines:
                row.append(c.text(f"{pid}_when{i}", cx, y + hh, lines, f, pid, accent, "800"))
            lines, f = labels[i]
            if lines:
                row.append(c.text(f"{pid}_ev{i}", cx, ay + 9 * k + 12 * k, lines, f, pid, THEME["ink"]))
            rows.append(row)
            boxes.append((cx - slot / 2 + 4, y + hh - 4, cx + slot / 2 - 4, y + h))
        return {"all": ids + [axis] + [e for r in rows for e in r], "shape": axis, "axis": axis, "items": rows,
                "item_boxes": boxes, "body": ids + [axis], "accent": accent, "tint": tint,
                "item_words": [_anchor_words(e["label"], e["when"]) for e in events]}

    return Spec(w, h, draw)


def spec_equation(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    pad = THEME["pad"] * k
    tex = part["tex"]
    ef = max(24.0, 40 * k)
    while text_width(tex, ef, True) > 760 * k and ef > 24:
        ef -= 2
    cap, cf = wrap(part.get("label") or "", _fs(18, k), max(260 * k, text_width(tex, ef, True)), 2)
    w = max(text_width(tex, ef, True), block_w(cap, cf)) + 2 * pad + 12 * k
    h = 2 * pad + ef * LINE_H + (10 * k + block_h(cap, cf) if cap else 0) + 8 * k

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        card = c.rect(f"{pid}_card", x, y, w, h, pid, "#FFFFFF", THEME["card_stroke"], 1.5,
                      rx=THEME["radius"] * k, layer=2, refs=part.get("refs"))
        tw = text_width(tex, ef, True)
        tx0 = x + (w - tw) / 2
        eq = c.text(f"{pid}_tex", x + w / 2, y + pad, [tex], ef, pid, THEME["ink"], "700", refs=part.get("refs"))
        ids = [card, eq]
        terms = []
        for n, term in enumerate(part.get("terms") or []):
            at = tex.find(term)
            if at < 0:
                continue
            ux0 = tx0 + text_width(tex[:at], ef, True)
            ux1 = ux0 + text_width(term, ef, True)
            uy = y + pad + ef * LINE_H + 2 * k
            terms.append(c.path(f"{pid}_term{n}", f"M{ux0:.1f} {uy:.1f} L{ux1:.1f} {uy:.1f}", pid,
                                (ux0, uy - 2, ux1, uy + 2), stroke=_accent(ai + n)[0], sw=4, layer=3,
                                length=ux1 - ux0))
        if cap:
            ids.append(c.text(f"{pid}_label", x + w / 2, y + pad + ef * LINE_H + 10 * k + 8 * k, cap, cf, pid,
                              THEME["muted"], "600"))
        return {"all": ids + terms, "shape": card, "terms": terms, "accent": accent, "tint": tint}

    return Spec(w, h, draw)


def spec_code(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    lines = part["lines"]
    f = max(THEME["floor"], 18 * k)
    lh = f * 1.5
    pad = 16 * k
    gutter = 34 * k
    cap, capf = wrap(part.get("label") or "", _fs(16, k), 420 * k, 1, True)
    capt = block_h(cap, capf) + 8 * k if cap else 0
    w = max(gutter + max(len(l) for l in lines) * f * 0.602, block_w(cap, capf, True)) + 2 * pad
    h = capt + 2 * pad + lh * len(lines)

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids: List[str] = []
        if cap:
            ids.append(c.text(f"{pid}_label", x, y, cap, capf, pid, THEME["muted"], "700", align="left"))
        card = c.rect(f"{pid}_card", x, y + capt, w, h - capt, pid, THEME["code_bg"], rx=12 * k, layer=2,
                      refs=part.get("refs"))
        ids.append(card)
        rows, boxes = [], []
        for n, line in enumerate(lines):
            ly = y + capt + pad + n * lh
            num = c.text(f"{pid}_ln{n}", x + pad + gutter - 12 * k, ly + (lh - f * LINE_H) / 2, [str(n + 1)], f, pid,
                         "#64748B", align="right", font=THEME["mono"], mono=True)
            txt = c.text(f"{pid}_code{n}", x + pad + gutter, ly + (lh - f * LINE_H) / 2, [line or " "], f, pid,
                         THEME["code_ink"], align="left", font=THEME["mono"], mono=True)
            rows.append([num, txt])
            boxes.append((x + 6 * k, ly, x + w - 6 * k, ly + lh))
        return {"all": ids + [e for r in rows for e in r], "shape": card, "items": rows, "item_boxes": boxes,
                "body": ids, "accent": accent, "tint": tint, "code": True,
                "item_words": [_anchor_words(l) for l in lines]}

    return Spec(w, h, draw)


def spec_table(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    rows = part["rows"]
    f = _fs(18, k)
    cols = len(rows[0])
    cells = [[wrap(cell, f, 230 * k, 1, r == 0) for cell in row] for r, row in enumerate(rows)]
    colw = [max(block_w(cells[r][c_][0], cells[r][c_][1], r == 0) for r in range(len(rows))) + 28 * k for c_ in range(cols)]
    rh = f * 2.1
    head, hf, hh = _header(part, k, max(300 * k, sum(colw)))
    w = max(sum(colw), block_w(head, hf, True))
    h = hh + rh * len(rows)

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids: List[str] = []
        if head:
            ids.append(c.text(f"{pid}_label", x + w / 2, y, head, hf, pid, THEME["ink"], "700"))
        x0 = x + (w - sum(colw)) / 2
        frame = c.rect(f"{pid}_frame", x0, y + hh, sum(colw), rh * len(rows), pid, "#FFFFFF", THEME["card_stroke"],
                       1.5, rx=10 * k, layer=2, refs=part.get("refs"))
        ids.append(frame)
        out_rows, boxes = [], []
        for r, row in enumerate(cells):
            ry = y + hh + r * rh
            row_ids = []
            if r == 0:
                ids.append(c.rect(f"{pid}_head", x0, ry, sum(colw), rh, pid, tint, rx=10 * k, layer=2))
            cx = x0
            for c_, (lines, ff) in enumerate(row):
                if lines:
                    row_ids.append(c.text(f"{pid}_r{r}c{c_}", cx + 14 * k, ry + (rh - ff * LINE_H) / 2, lines, ff, pid,
                                          THEME["ink"], "700" if r == 0 or c_ == 0 else "normal", align="left"))
                cx += colw[c_]
            if r == 0:
                ids += row_ids
            else:
                out_rows.append(row_ids)
                boxes.append((x0 + 3, ry + 2, x0 + sum(colw) - 3, ry + rh - 2))
        return {"all": ids + [e for r in out_rows for e in r], "shape": frame, "items": out_rows,
                "item_boxes": boxes, "body": ids, "accent": accent, "tint": tint,
                "item_words": [_anchor_words(*row) for row in rows[1:]]}

    return Spec(w, h, draw)


def spec_sequence(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    actors, messages = part["actors"], part["messages"]
    af, mf = _fs(19, k), _fs(16, k)
    alabels = [wrap(a, af, 160 * k, 1, True) for a in actors]
    aw = max(block_w(l, f, True) for l, f in alabels) + 32 * k
    ah = af * LINE_H + 20 * k
    mlabels = [wrap(m["label"], mf, 300 * k, 1) for m in messages]
    need = max([aw + 40 * k] + [(block_w(l, f) + 30 * k) / max(1, abs(m["to"] - m["from"]))
                                 for (l, f), m in zip(mlabels, messages)])
    spacing = max(need, 170 * k)
    step = mf * LINE_H + 30 * k
    w = spacing * (len(actors) - 1) + aw
    h = ah + 16 * k + step * len(messages) + 10 * k

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids: List[str] = []
        xs = [x + aw / 2 + i * spacing for i in range(len(actors))]
        for i, (lines, f) in enumerate(alabels):
            color, ttint = _accent(ai + i)
            ids.append(c.rect(f"{pid}_actor{i}", xs[i] - aw / 2, y, aw, ah, pid, ttint, color, 2, rx=ah / 2, layer=2))
            ids.append(c.text(f"{pid}_an{i}", xs[i], y + 10 * k, lines, f, pid, THEME["ink"], "700"))
            ids.append(c.path(f"{pid}_life{i}", f"M{xs[i]:.1f} {y + ah:.1f} L{xs[i]:.1f} {y + h:.1f}", pid,
                              (xs[i] - 1, y + ah, xs[i] + 1, y + h), stroke=THEME["hair"], sw=2, dash="6 6", layer=1))
        rows, routes = [], []
        for n, m in enumerate(messages):
            my = y + ah + 16 * k + step * n + mf * LINE_H + 12 * k
            x1, x2 = xs[m["from"]], xs[m["to"]]
            sgn = 1 if x2 > x1 else -1
            a, b = (x1 + sgn * 6, my), (x2 - sgn * 14 * k, my)
            line = c.path(f"{pid}_msg{n}", f"M{a[0]:.1f} {a[1]:.1f} L{b[0]:.1f} {b[1]:.1f}", pid,
                          (min(a[0], b[0]), my - 1, max(a[0], b[0]), my + 1), stroke=THEME["ink"], sw=2.5, layer=3,
                          length=abs(b[0] - a[0]))
            tip = (x2 - sgn * 3, my)
            head_d = (f"M{tip[0]:.1f} {tip[1]:.1f} L{tip[0] - sgn * 13 * k:.1f} {my - 7 * k:.1f} "
                      f"L{tip[0] - sgn * 13 * k:.1f} {my + 7 * k:.1f} Z")
            head_id = c.path(f"{pid}_mh{n}", head_d, pid, (min(tip[0], tip[0] - sgn * 13 * k), my - 7 * k,
                                                            max(tip[0], tip[0] - sgn * 13 * k), my + 7 * k),
                             fill=THEME["ink"], stroke=THEME["ink"], sw=1, layer=3)
            row = [line, head_id]
            lines, f = mlabels[n]
            if lines:
                row.append(c.text(f"{pid}_ml{n}", (x1 + x2) / 2, my - 8 * k - f * LINE_H, lines, f, pid, THEME["ink"], "600"))
            rows.append(row)
            routes.append(((a[0], my), ((a[0] + b[0]) / 2, my), (b[0], my)))
        return {"all": ids + [e for r in rows for e in r], "shape": ids[0], "items": rows, "routes": routes,
                "body": ids, "accent": accent, "tint": tint,
                "item_words": [_anchor_words(m["label"]) for m in messages],
                "item_steps": [(m.get("at"), m.get("beat")) for m in messages]}

    return Spec(w, h, draw)


def spec_map(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    w, h = 600 * k, 340 * k

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        from illustration_library import resolve_places, world
        pid = part["id"]
        data = world()
        groups = [resolve_places([p]) for p in part["places"]]
        resolved = [cid for ids in groups for cid in ids]
        boxes = [data["countries"][cid]["main"] for cid in resolved]
        bx0, by0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
        bx1, by1 = max(b[2] for b in boxes), max(b[3] for b in boxes)
        bw, bh = max(bx1 - bx0, 60.0) * 1.7, max(by1 - by0, 40.0) * 1.8
        scale = min(w / bw, h / bh, 6.0)
        ox = x + w / 2 - (bx0 + bx1) / 2 * scale
        oy = y + h / 2 - (by0 + by1) / 2 * scale
        frame = (x + 6, y + 6, x + w - 6, y + h - 6)

        def tf(d: str) -> str:
            # rings are kept only when they lie wholly inside the map frame,
            # so the map never spills past its reserved box
            out = []
            for ring in re.findall(r"M([^MZ]+)Z", d):
                nums = [float(v) for v in ring.split()]
                pts = [(nums[i] * scale + ox, nums[i + 1] * scale + oy) for i in range(0, len(nums) - 1, 2)]
                if pts and all(frame[0] <= px <= frame[2] and frame[1] <= py <= frame[3] for px, py in pts):
                    out.append("M" + " ".join(f"{px:.1f} {py:.1f}" for px, py in pts) + "Z")
            return "".join(out)

        def tbox(b) -> Box:
            return (b[0] * scale + ox, b[1] * scale + oy, b[2] * scale + ox, b[3] * scale + oy)

        ocean = c.rect(f"{pid}_ocean", x, y, w, h, pid, "#DBEAFE", "#BFDBFE", 1.5, rx=14 * k, layer=1)
        land = [tf(cn["d"]) for cid, cn in data["countries"].items()
                if cid not in resolved and overlaps(tbox(cn["box"]), frame)]
        land = [d for d in land if d]
        ids = [ocean]
        if land:
            ids.append(c.path(f"{pid}_land", "".join(land), pid, frame, fill="#F8FAFC", stroke="#CBD5E1", sw=1.2, layer=1,
                              role="backdrop"))
        regions, labels, taken = [], [], []
        for i, cids in enumerate(groups):
            color, ttint = _accent(ai + i)
            reg = []
            for j, cid in enumerate(cids):
                d = tf(data["countries"][cid]["d"])
                if d:
                    reg.append(c.path(f"{pid}_reg{i}_{j}", d, pid, frame, fill=ttint, stroke=color, sw=2.2,
                                      layer=2, role="backdrop"))
            mb = tbox(data["countries"][cids[0]]["main"])
            lines, f = wrap(part["places"][i], _fs(17, k), 200 * k, 1, True)
            pw, ph = block_w(lines, f, True) + 22 * k, f * LINE_H + 12 * k
            cx, cy = (mb[0] + mb[2]) / 2, (mb[1] + mb[3]) / 2
            spot = None
            for dx, dy in ((0, 0), (0, -1), (0, 1), (1, 0), (-1, 0), (1, -1), (-1, -1), (1, 1), (-1, 1), (0, -2), (0, 2)):
                px = min(max(cx + dx * pw * 0.8 - pw / 2, x + 10 * k), x + w - 10 * k - pw)
                py = min(max(cy + dy * ph * 1.3 - ph / 2, y + 10 * k), y + h - 10 * k - ph)
                bb = (px, py, px + pw, py + ph)
                if not any(overlaps(bb, t, 6) for t in taken):
                    spot = bb
                    break
            spot = spot or bb
            taken.append(spot)
            pill = c.rect(f"{pid}_pin{i}", spot[0], spot[1], pw, ph, pid, "#FFFFFF", color, 2, rx=ph / 2, layer=4)
            txt = c.text(f"{pid}_place{i}", spot[0] + pw / 2, spot[1] + 6 * k, lines, f, pid, THEME["ink"], "700")
            regions.append(reg)
            labels.append([pill, txt])
        return {"all": ids + [e for r in regions for e in r] + [e for l in labels for e in l], "shape": ocean,
                "items": [r + l for r, l in zip(regions, labels)], "body": ids, "accent": accent, "tint": tint,
                "item_words": [_anchor_words(p) for p in part["places"]]}

    return Spec(w, h, draw)


def spec_group(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    accent, tint = _accent(ai)
    pad, g = 18 * k, 26 * k
    head, hf, hh = _header(part, k, 420 * k, 19.0)
    kids = [make_spec(child, k, ai + n + 1, lean) for n, child in enumerate(part["parts"])]
    if part["layout"] == "column":
        iw = max(s.w for s in kids)
        ih = sum(s.h for s in kids) + g * (len(kids) - 1)
    else:
        iw = sum(s.w for s in kids) + g * (len(kids) - 1)
        ih = max(s.h for s in kids)
    w = max(iw, block_w(head, hf, True)) + 2 * pad
    h = hh + ih + 2 * pad
    rel: Dict[str, Tuple[float, float]] = {}
    cx, cy = pad + (w - 2 * pad - iw) / 2, pad + hh
    for child, s in zip(part["parts"], kids):
        if part["layout"] == "column":
            rel[child["id"]] = (pad + (w - 2 * pad - s.w) / 2, cy)
            cy += s.h + g
        else:
            rel[child["id"]] = (cx, pad + hh + (ih - s.h) / 2)
            cx += s.w + g

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        frame = c.rect(f"{pid}_frame", x, y, w, h, pid, tint, accent, 2, rx=THEME["radius"] * k, layer=1,
                       opacity=1.0, dash="10 8", refs=part.get("refs"))
        ids = [frame]
        if head:
            ids.append(c.text(f"{pid}_label", x + pad, y + pad * 0.7, head, hf, pid, accent, "800", align="left"))
        children = {}
        for child, s in zip(part["parts"], kids):
            rx, ry = rel[child["id"]]
            children[child["id"]] = s.draw(c, x + rx, y + ry)
        return {"all": ids, "shape": frame, "children": children, "body": ids, "accent": accent, "tint": tint}

    spec = Spec(w, h, draw)
    spec.children = {cid: (rx, ry, s.w, s.h) for (cid, (rx, ry)), s in zip(rel.items(), kids)}
    return spec

def _media_zoom(box: Box, focus: Tuple[float, float], overlays: List[Box], cap: float) -> float:
    """Largest gentle zoom about ``focus`` that keeps every overlay inside the picture."""
    z = cap
    for b in overlays:
        while z > 1.0:
            corners = [(focus[0] + (x - focus[0]) * z, focus[1] + (y - focus[1]) * z)
                       for x in (b[0], b[2]) for y in (b[1], b[3])]
            if all(box[0] + 4 <= x <= box[2] - 4 and box[1] + 4 <= y <= box[3] - 4 for x, y in corners):
                break
            z = round(z - 0.005, 3)
    return max(1.0, z)


def spec_media(part: Dict[str, Any], k: float, ai: int, lean: bool) -> Spec:
    """A real picture (photo, diagram, Lottie animation) with timed callouts.

    Callouts aimed at a label the diagram itself carries draw a numbered ring
    on that label; every callout also appears as a chip beside the picture
    when its word is spoken. The credit line sits under the picture.
    """
    from asset_library import credit_line
    accent, tint = _accent(ai)
    asset = part["asset"]
    callouts = part["callouts"]
    km = min(k, 1.15)
    chip_w = 290 * km if callouts else 0.0
    gap = 26 * km if callouts else 0.0
    head, hf, hh = _header(part, km, 700 * km, 19.0)
    credit_lines, cf = wrap(credit_line(asset["credit"]), THEME["floor"], 760 * km, 1)
    credit_h = block_h(credit_lines, cf) + 6 * km
    max_w = min((1040.0 if callouts else 1000.0) * km, (SAFE_X1 - SAFE_X0) - chip_w - gap)
    max_h = min(470.0 * km, CONTENT_BOTTOM - CONTENT_TOP - hh - credit_h - 8)
    aspect = float(asset["width"]) / max(1.0, float(asset["height"]))
    img_w = min(max_w, max_h * aspect)
    img_h = img_w / aspect
    chips = []
    for n, callout in enumerate(callouts):
        lines, f = wrap(callout["text"], _fs(19, km), chip_w - 62 * km, 2, True)
        chips.append((lines, f, max(44 * km, block_h(lines, f) + 18 * km)))
    chips_h = sum(c[2] for c in chips) + 12 * km * max(0, len(chips) - 1)
    body_h = max(img_h + credit_h, chips_h)
    w = img_w + gap + chip_w
    h = hh + body_h
    numbered = any(c["target"] for c in callouts)

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        pid = part["id"]
        ids = []
        if head:
            ids.append(c.text(f"{pid}_label", x, y, head, hf, pid, THEME["ink"], "700", align="left"))
        ix, iy = x, y + hh + (body_h - img_h - credit_h) / 2
        box = (ix, iy, ix + img_w, iy + img_h)
        media_kind = {"animation": "lottie", "drawing": "drawing"}.get(asset["kind"], "image")
        frame = c.rect(f"{pid}_frame", ix - 2, iy - 2, img_w + 4, img_h + 4, pid, "none", THEME["card_stroke"], 2,
                       rx=10, layer=1, role="backdrop")
        media = c.rect(f"{pid}_media", ix, iy, img_w, img_h, pid, "none", layer=1)
        el = next(e for e in c.elements if e["id"] == media)
        el["__media"] = {"kind": media_kind, "path": asset["path"], "w": asset["width"], "h": asset["height"],
                         "frames": int(asset.get("frames") or 0), "fps": float(asset.get("fps") or 0.0),
                         "radius": 10, "crop": asset.get("crop")}
        item_reveal: List[Optional[int]] = [None] * len(callouts)
        if media_kind == "drawing":
            # A drawing is built part by part: the parts its callouts name are
            # drawn in when each callout is spoken, the rest are there from the start.
            layer_parts = [l["part"] for l in asset.get("layers", [])]
            reveal: List[str] = []
            for n, cl in enumerate(callouts):
                tp = cl.get("target_part")
                if tp in layer_parts and tp not in reveal:
                    reveal.append(tp)
            if reveal and len(reveal) == len([lp for lp in layer_parts if lp != "base"]) and "base" not in layer_parts:
                reveal = reveal[1:]      # never open on an empty frame
            for n, cl in enumerate(callouts):
                tp = cl.get("target_part")
                item_reveal[n] = reveal.index(tp) if tp in reveal else None
            el["__media"].update(layers=asset.get("layers", []), reveal=reveal)
        ids += [frame, media]
        credit = c.text(f"{pid}_credit", ix, iy + img_h + 6 * km, credit_lines, cf, pid, THEME["muted"],
                        align="left")
        el_credit = next(e for e in c.elements if e["id"] == credit)
        el_credit["minor_annotation"] = True
        ids.append(credit)
        rows, boxes, overlays, ring_boxes = [], [], [], []
        cx0 = ix + img_w + gap
        cy = y + hh + (body_h - chips_h) / 2
        number = 0
        for n, (callout, (lines, f, ch)) in enumerate(zip(callouts, chips)):
            row = []
            color = accent
            tb = callout["target"]
            if tb and media_kind == "drawing" and (tb[2] - tb[0]) * (tb[3] - tb[1]) > 0.6:
                tb = None      # the part is most of the drawing: a ring would just frame the picture
            if tb:
                number += 1
                rb = (ix + tb[0] * img_w - 6, iy + tb[1] * img_h - 5, ix + tb[2] * img_w + 6, iy + tb[3] * img_h + 5)
                rb = (max(ix + 3, rb[0]), max(iy + 3, rb[1]), min(ix + img_w - 3, rb[2]), min(iy + img_h - 3, rb[3]))
                ring = c.rect(f"{pid}_ring{n}", rb[0], rb[1], rb[2] - rb[0], rb[3] - rb[1], pid, "none", color, 3.5,
                              rx=8, layer=4)
                r = 13 * km
                dx = rb[0] - r * 0.6 if rb[0] - r * 1.2 > ix + 3 else rb[2] + r * 0.6
                dx = min(max(dx, ix + r + 3), ix + img_w - r - 3)
                dy = min(max(rb[1], iy + r + 3), iy + img_h - r - 3)
                dot = c.circle(f"{pid}_rdot{n}", dx, dy, r, pid, color, "#FFFFFF", 2, layer=5)
                num = c.text(f"{pid}_rnum{n}", dx, dy - THEME["floor"] * 0.62, [str(number)], THEME["floor"], pid,
                             "#FFFFFF", "800", layer=6)
                row += [ring, dot, num]
                overlays += [ring, dot, num]
                ring_boxes += [rb, (dx - r, dy - r, dx + r, dy + r)]
            chip = c.rect(f"{pid}_chip{n}", cx0, cy, chip_w, ch, pid, "#FFFFFF", color, 2, rx=12 * km, layer=2)
            r = 12 * km
            badge = c.circle(f"{pid}_cdot{n}", cx0 + 22 * km, cy + ch / 2, r, pid, color, layer=3)
            row += [chip, badge]
            if tb:
                row.append(c.text(f"{pid}_cnum{n}", cx0 + 22 * km, cy + ch / 2 - THEME["floor"] * 0.62, [str(number)],
                                  THEME["floor"], pid, "#FFFFFF", "800", layer=4))
            row.append(c.text(f"{pid}_ctext{n}", cx0 + 44 * km, cy + (ch - block_h(lines, f)) / 2, lines, f, pid,
                              THEME["ink"], "700", align="left"))
            rows.append(row)
            boxes.append((cx0 - 4, cy - 4, cx0 + chip_w + 4, cy + ch + 4))
            cy += ch + 12 * km
        if ring_boxes:
            fx = sum((b[0] + b[2]) / 2 for b in ring_boxes) / len(ring_boxes)
            fy = sum((b[1] + b[3]) / 2 for b in ring_boxes) / len(ring_boxes)
        else:
            fx, fy = ix + img_w * 0.5, iy + img_h * 0.42
        cap = 1.0 if media_kind == "lottie" else (1.04 if media_kind == "drawing" else (1.05 if ring_boxes else 1.08))
        zoom = _media_zoom(box, (fx, fy), ring_boxes, cap)
        return {"all": ids + [e for r_ in rows for e in r_], "shape": frame, "items": rows, "item_boxes": boxes,
                "body": ids, "accent": accent, "tint": tint, "media": media, "overlays": overlays,
                "zoom": zoom, "focus": (round(fx, 1), round(fy, 1)), "media_kind": media_kind,
                "item_words": [_anchor_words(cl["at"], cl["text"]) for cl in callouts],
                "item_steps": [(cl["at"], cl["beat"]) for cl in callouts], "item_reveal": item_reveal}

    return Spec(w, h, draw)


_SPECS = {"box": spec_box, "value": spec_value, "list": spec_list, "layers": spec_layers, "grid": spec_grid,
          "chart": spec_chart, "timeline": spec_timeline, "equation": spec_equation, "code": spec_code,
          "table": spec_table, "sequence": spec_sequence, "map": spec_map, "group": spec_group,
          "media": spec_media}


def make_spec(part: Dict[str, Any], k: float, ai: int, lean: bool, min_w: float = 0.0) -> Spec:
    spec = _SPECS[part["kind"]](part, k, ai, lean)
    if min_w > spec.w and part["kind"] == "box" and part.get("shape") in {"card", "pill", "cylinder", "server", "doc"}:
        stretched = dict(part)
        spec = _stretch_box(stretched, k, ai, lean, min_w)
    if not hasattr(spec, "children"):
        spec.children = {}
    return spec


def _stretch_box(part: Dict[str, Any], k: float, ai: int, lean: bool, min_w: float) -> Spec:
    base = spec_box(part, k, ai, lean)
    extra = min_w - base.w

    def draw(c: Canvas, x: float, y: float) -> Dict[str, Any]:
        # draw the measured box, then widen its body shape to the stack width
        handles = base.draw(c, x + extra / 2, y)
        for element in c.elements:
            if element["id"] == handles.get("shape") and element["type"] == "rect":
                element["x"] = round(x, 1)
                element["width"] = round(min_w, 1)
                for geo in c.geo:
                    if geo["id"] == element["id"]:
                        geo["box"] = (x - 1.5, geo["box"][1], x + min_w + 1.5, geo["box"][3])
        handles["box"] = (x, y, x + min_w, y + base.h)
        return handles

    return Spec(min_w, base.h, draw)


# ---------------------------------------------------------------------------
# layout solver
# ---------------------------------------------------------------------------

def _arrange(layout: str, sizes: List[Tuple[float, float]], gap: float, pair_gap,
             sides: List[int]) -> Tuple[List[Tuple[float, float]], float, float, Dict[str, Any]]:
    """Positions (top-left) for parts; ``pair_gap(i, j)`` widens gaps for labels."""
    n = len(sizes)
    meta: Dict[str, Any] = {}
    if n == 1:
        return [(0.0, 0.0)], sizes[0][0], sizes[0][1], meta
    if layout in {"row", "column", "stack"}:
        horizontal = layout == "row"
        pos, cur = [], 0.0
        cross = max(s[1] if horizontal else s[0] for s in sizes)
        for i, (w, h) in enumerate(sizes):
            if i:
                cur += pair_gap(i - 1, i, horizontal)
            pos.append((cur, (cross - h) / 2) if horizontal else ((cross - w) / 2, cur))
            cur += w if horizontal else h
        return pos, (cur if horizontal else cross), (cross if horizontal else cur), meta
    if layout in {"grid", "flow"}:
        if _arrange.per_row_override:
            per_row = min(n, _arrange.per_row_override)
        elif layout == "flow":
            per_row = n if n <= 4 else math.ceil(n / 2)
        else:
            per_row = 3 if n in (5, 6) else math.ceil(math.sqrt(n))
        rows = [list(range(r, min(n, r + per_row))) for r in range(0, n, per_row)]
        colw = [0.0] * per_row
        for r, row in enumerate(rows):
            for c_, i in enumerate(row):
                slot = (per_row - 1 - c_) if (layout == "flow" and r % 2) else c_
                colw[slot] = max(colw[slot], sizes[i][0])
        gaps_x = [max(gap, max((pair_gap(row[c_], row[c_ + 1], True) for row in rows if c_ + 1 < len(row)), default=gap))
                  for c_ in range(per_row - 1)]
        xs = [sum(colw[:c_]) + sum(gaps_x[:c_]) for c_ in range(per_row)]
        pos = [(0.0, 0.0)] * n
        y = 0.0
        for r, row in enumerate(rows):
            rh = max(sizes[i][1] for i in row)
            for c_, i in enumerate(row):
                slot = (per_row - 1 - c_) if (layout == "flow" and r % 2) else c_
                pos[i] = (xs[slot] + (colw[slot] - sizes[i][0]) / 2, y + (rh - sizes[i][1]) / 2)
            if r + 1 < len(rows):
                vg = gap
                if layout == "flow":
                    vg = max(gap, pair_gap(row[-1], rows[r + 1][0], False))
                y += rh + vg
            else:
                y += rh
        meta["per_row"] = per_row
        return pos, sum(colw) + sum(gaps_x), y, meta
    if layout in {"cycle", "hub"}:
        ring = list(range(1, n)) if layout == "hub" else list(range(n))
        aspect = 1.9
        best = None
        for step in range(1, 400):
            ry = step * 6.0
            rx = ry * aspect
            centers: Dict[int, Tuple[float, float]] = {}
            if layout == "hub":
                centers[0] = (0.0, 0.0)
            for m, i in enumerate(ring):
                ang = -math.pi / 2 + 2 * math.pi * m / len(ring)
                centers[i] = (rx * math.cos(ang), ry * math.sin(ang))
            boxes = {i: (cx - sizes[i][0] / 2, cy - sizes[i][1] / 2, cx + sizes[i][0] / 2, cy + sizes[i][1] / 2)
                     for i, (cx, cy) in centers.items()}
            clash = any(overlaps(boxes[a], boxes[b], gap) for a in boxes for b in boxes if a < b)
            if not clash:
                best = boxes
                break
        boxes = best or boxes
        x0 = min(b[0] for b in boxes.values())
        y0 = min(b[1] for b in boxes.values())
        x1 = max(b[2] for b in boxes.values())
        y1 = max(b[3] for b in boxes.values())
        meta["center"] = (-x0, -y0)
        return [(boxes[i][0] - x0, boxes[i][1] - y0) for i in range(n)], x1 - x0, y1 - y0, meta
    if layout == "compare":
        cols: List[List[int]] = [[], []]
        for i in range(n):
            cols[sides[i] if sides[i] in (0, 1) else (0 if i < math.ceil(n / 2) else 1)].append(i)
        if not cols[1]:
            cols = [cols[0][: math.ceil(n / 2)], cols[0][math.ceil(n / 2):]]
        colw = [max((sizes[i][0] for i in col), default=0.0) for col in cols]
        divider = gap * 2.0
        pos = [(0.0, 0.0)] * n
        heights = []
        for c_, col in enumerate(cols):
            y = 0.0
            for m, i in enumerate(col):
                if m:
                    y += pair_gap(col[m - 1], i, False)
                x = (0.0 if c_ == 0 else colw[0] + divider) + (colw[c_] - sizes[i][0]) / 2
                pos[i] = (x, y)
                y += sizes[i][1]
            heights.append(y)
        H = max(heights)
        for c_, col in enumerate(cols):
            off = (H - heights[c_]) / 2
            for i in col:
                pos[i] = (pos[i][0], pos[i][1] + off)
        meta["divider_x"] = colw[0] + divider / 2
        meta["colw"] = colw
        meta["cols"] = cols
        return pos, colw[0] + divider + colw[1], H, meta
    return _arrange("row", sizes, gap, pair_gap, sides)


_arrange.per_row_override = 0

_ALTERNATIVES = {"row": ["row", "flow", "grid", "column"], "column": ["column", "grid", "row"],
                 "grid": ["grid", "flow", "row", "column"], "flow": ["flow", "grid", "row", "column"],
                 "cycle": ["cycle", "grid", "flow"], "hub": ["hub", "grid", "flow"],
                 "compare": ["compare", "grid", "row"], "stack": ["stack", "column", "grid"]}


# ---------------------------------------------------------------------------
# composition: solve, route, draw, validate
# ---------------------------------------------------------------------------

def _all_parts(prog: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out = {}
    for p in prog["parts"]:
        out[p["id"]] = p
        for c_ in p.get("parts", []):
            out[c_["id"]] = c_
    return out


def _parent_of(prog: Dict[str, Any]) -> Dict[str, str]:
    return {c_["id"]: p["id"] for p in prog["parts"] for c_ in p.get("parts", [])}


def _label_pill(text: str, k: float) -> Tuple[List[str], float, float, float]:
    lines, f = wrap(text, _fs(17, k), 170 * k, 2, True)
    return lines, f, block_w(lines, f, True) + 22 * k, block_h(lines, f) + 10 * k


def _edge_point(box: Box, toward: Tuple[float, float], shape: str, margin: float) -> Tuple[float, float]:
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    dist = math.hypot(dx, dy) or 1.0
    hw, hh = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2
    if shape == "circle":
        r = min(hw, hh)
        t = r / dist
    elif shape == "diamond":
        t = 1.0 / max(1e-6, abs(dx) / hw + abs(dy) / hh)
    else:
        hw, hh = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2
        t = min(hw / abs(dx) if dx else 1e9, hh / abs(dy) if dy else 1e9)
    return cx + dx * t + dx / dist * margin, cy + dy * t + dy / dist * margin


class Composition:
    def __init__(self) -> None:
        self.canvas = Canvas()
        self.handles: Dict[str, Dict[str, Any]] = {}
        self.boxes: Dict[str, Box] = {}
        self.routes: Dict[str, Dict[str, Any]] = {}
        self.k = 1.0
        self.layout = ""
        self.violations: Dict[str, Any] = {}
        self.exclusive: set = set()


def _compose(prog: Dict[str, Any], layout: str, lean: bool, gap_mult: float, per_row: int) -> Optional[Composition]:
    parts = prog["parts"]
    index_of = {p["id"]: i for i, p in enumerate(parts)}
    replacer = {p["replaces"]: p["id"] for p in parts if p.get("replaces") in index_of and p["replaces"] != p["id"]}
    replaced_by = {v: k_ for k_, v in replacer.items()}
    order = [p for p in parts if p["id"] not in replaced_by]
    top_links = []
    parent = _parent_of(prog)
    top_of = lambda pid: parent.get(pid, pid)  # noqa: E731
    for link in prog["links"]:
        a, b = top_of(link["from"]), top_of(link["to"])
        if a != b:
            top_links.append((a, b, link))
    sides_idx = []
    sides = prog.get("sides") or []
    for p in order:
        side = p.get("side", "").lower()
        sides_idx.append(next((n for n, s in enumerate(sides) if s.lower() == side), -1) if side else -1)

    # title and takeaway bands
    comp = Composition()
    c = comp.canvas
    title_lines, title_f = wrap(prog.get("title") or "", 32.0, SAFE_X1 - SAFE_X0 - 24, 1, True, 24.0)
    area_top = CONTENT_TOP if title_lines else 44.0
    take_lines, take_f = (wrap(prog["takeaway"], 21.0, 940.0, 2, True, 17.0) if prog.get("takeaway") else ([], 0.0))
    take_h = block_h(take_lines, take_f) + 20 if take_lines else 0.0
    area_bottom = (CANVAS_HEIGHT - 26 - take_h - 18) if take_lines else CANVAS_HEIGHT - 40.0
    AX0, AX1, AY0, AY1 = SAFE_X0, SAFE_X1, area_top, area_bottom
    AW, AH = AX1 - AX0, AY1 - AY0

    k, upscaled, fit = 1.0, False, None
    for _ in range(8):
        specs = {p["id"]: make_spec(p, k, index_of[p["id"]], lean) for p in parts}
        if layout == "stack":
            mw = max(specs[p["id"]].w for p in order)
            specs = {p["id"]: make_spec(p, k, index_of[p["id"]], lean, min_w=mw) for p in parts}
        sizes = []
        for p in order:
            s = specs[p["id"]]
            if p["id"] in replacer:
                r = specs[replacer[p["id"]]]
                sizes.append((max(s.w, r.w), max(s.h, r.h)))
            else:
                sizes.append((s.w, s.h))
        gap = THEME["gap"] * k * gap_mult
        pos_of = {p["id"]: i for i, p in enumerate(order)}
        need: Dict[Tuple[int, int], Tuple[float, float]] = {}
        for a, b, link in top_links:
            if a in pos_of and b in pos_of and link["label"]:
                _, _, lw, lh = _label_pill(link["label"], k)
                key = tuple(sorted((pos_of[a], pos_of[b])))
                pw, ph = need.get(key, (0.0, 0.0))
                need[key] = (max(pw, lw), max(ph, lh))

        def pair_gap(i: int, j: int, horizontal: bool) -> float:
            lw, lh = need.get(tuple(sorted((i, j))), (0.0, 0.0))
            want = (lw + 30 * k) if horizontal else (lh + 26 * k)
            return max(gap, min(want, 250 * k) if want > 30 * k else gap)

        _arrange.per_row_override = per_row
        pos, W, H, meta = _arrange(layout, sizes, gap, pair_gap, sides_idx)
        _arrange.per_row_override = 0
        sides_h = (_fs(20, k) * LINE_H + 18 * k) if layout == "compare" and sides else 0.0
        f = min(AW / max(W, 1), AH / max(H + sides_h, 1))
        if f >= 1.0:
            fit = (specs, sizes, pos, W, H, meta, sides_h)
            if f > 1.08 and k < MAX_SCALE and not upscaled:
                upscaled = True
                k = min(MAX_SCALE, k * f * 0.96)
                continue
            break
        if fit and upscaled:
            break  # the upscale overshot: keep the last fitting solve
        k *= max(0.45, f) * 0.985
        if k < 0.5:
            return None
    if not fit:
        return None
    specs, sizes, pos, W, H, meta, sides_h = fit
    comp.k, comp.layout = k, layout
    ox, oy = AX0 + (AW - W) / 2, AY0 + (AH - H - sides_h) / 2 + sides_h

    # background, title, takeaway
    bg = c.rect("bg", 0, 0, CANVAS_WIDTH, CANVAS_HEIGHT, "bg", THEME["paper"], layer=0, role="backdrop")
    comp.bg = bg
    if title_lines:
        c.rect("title_bar", SAFE_X0, 30, 6, title_f * 1.05, "title", THEME["accents"][0][0], rx=3, layer=4)
        comp.title = c.text("title", SAFE_X0 + 20, 30 + title_f * 0.04 - title_f * 0.05, title_lines, title_f, "title",
                            THEME["ink"], "800", align="left")
    if take_lines:
        tw = block_w(take_lines, take_f, True) + 44
        ty = CANVAS_HEIGHT - 26 - take_h
        comp.take = [c.rect("takeaway_pill", CANVAS_WIDTH / 2 - tw / 2, ty, tw, take_h, "takeaway", THEME["ink"],
                            rx=min(22, take_h / 2), layer=6),
                     c.text("takeaway", CANVAS_WIDTH / 2, ty + 10, take_lines, take_f, "takeaway", "#FFFFFF", "700",
                            layer=7)]

    # parts (a replacing part shares its predecessor's slot, centred)
    for i, p in enumerate(order):
        sx, sy = ox + pos[i][0], oy + pos[i][1]
        sw_, sh_ = sizes[i]
        members = [p["id"]] + ([replacer[p["id"]]] if p["id"] in replacer else [])
        for pid in members:
            s = specs[pid]
            x, y = sx + (sw_ - s.w) / 2, sy + (sh_ - s.h) / 2
            comp.handles[pid] = s.draw(c, x, y)
            comp.boxes[pid] = (x, y, x + s.w, y + s.h)
            for cid, (rx, ry, cw, ch) in s.children.items():
                comp.boxes[cid] = (x + rx, y + ry, x + rx + cw, y + ry + ch)
                comp.handles[cid] = comp.handles[pid]["children"][cid]
        if len(members) == 2:
            comp.exclusive.add(tuple(sorted(members)))
    if layout == "compare" and meta.get("cols"):
        dx = ox + meta["divider_x"]
        c.path("divider", f"M{dx:.1f} {oy - sides_h:.1f} L{dx:.1f} {oy + H:.1f}", "divider",
               (dx - 1, oy - sides_h, dx + 1, oy + H), stroke=THEME["hair"], sw=2, dash="4 8", role="backdrop")
        comp.sides = []
        for n_, label in enumerate(sides[:2]):
            col = meta["cols"][n_] if n_ < len(meta["cols"]) else []
            if col:
                cx = ox + (meta["colw"][0] / 2 if n_ == 0 else meta["divider_x"] + (W - meta["divider_x"]) / 2)
                lines, f_ = wrap(label, _fs(20, k), meta["colw"][n_], 1, True)
                comp.sides.append(c.text(f"side{n_}", cx, oy - sides_h, lines, f_, "sides",
                                         _accent(n_)[0], "800"))
    _route_links(prog, comp, layout, meta, (ox, oy, W, H))
    comp.violations = validate(comp, prog)
    return comp


def _route_links(prog: Dict[str, Any], comp: Composition, layout: str, meta: Dict[str, Any],
                 frame: Tuple[float, float, float, float]) -> None:
    c, k = comp.canvas, comp.k
    parts = _all_parts(prog)
    parent = _parent_of(prog)
    center = (frame[0] + frame[2] / 2, frame[1] + frame[3] / 2)
    label_boxes: List[Box] = []
    curves: List[List[Tuple[float, float]]] = []
    for link in prog["links"]:
        a, b = link["from"], link["to"]
        if a not in comp.boxes or b not in comp.boxes:
            continue
        ba, bb = comp.boxes[a], comp.boxes[b]
        round_a = parts[a].get("shape", "") if parts[a]["kind"] == "box" else ""
        round_b = parts[b].get("shape", "") if parts[b]["kind"] == "box" else ""
        skip = {a, b, parent.get(a, ""), parent.get(b, "")}
        for pair in comp.exclusive:
            if a in pair or b in pair:
                skip.update(pair)
        obstacles = [inflate(box, 6) for pid, box in comp.boxes.items() if pid not in skip]
        ca = ((ba[0] + ba[2]) / 2, (ba[1] + ba[3]) / 2)
        cb = ((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2)
        length = math.dist(ca, cb) or 1.0
        nx, ny = -(cb[1] - ca[1]) / length, (cb[0] - ca[0]) / length
        mid = ((ca[0] + cb[0]) / 2, (ca[1] + cb[1]) / 2)
        outward = 1.0 if (mid[0] - center[0]) * nx + (mid[1] - center[1]) * ny >= 0 else -1.0
        bows = [0.0, 0.18, -0.18, 0.32, -0.32, 0.5, -0.5]
        if layout == "cycle":
            bows = [0.16 * outward, 0.3 * outward, 0.0, -0.16 * outward, 0.5 * outward]
        best = None
        for bow in bows:
            ctrl = (mid[0] + nx * bow * length, mid[1] + ny * bow * length)
            p0 = _edge_point(ba, ctrl if bow else cb, round_a, 7)
            p2 = _edge_point(bb, ctrl if bow else ca, round_b, 9)
            p1 = ((p0[0] + p2[0]) / 2 + nx * bow * length, (p0[1] + p2[1]) / 2 + ny * bow * length) if bow else \
                ((p0[0] + p2[0]) / 2, (p0[1] + p2[1]) / 2)
            if any(inside((p[0], p[1], p[0], p[1]), inflate(ba, 1)) for p in (p2,)) or \
               any(inside((p[0], p[1], p[0], p[1]), inflate(bb, 1)) for p in (p0,)):
                continue
            samples = [quad_point(p0, p1, p2, t / 24) for t in range(1, 24)]
            hits = sum(1 for s in samples for o in obstacles if o[0] < s[0] < o[2] and o[1] < s[1] < o[3])
            hits += sum(1 for s in samples if not (CANVAS_SAFE[0] < s[0] < CANVAS_SAFE[2] and CANVAS_SAFE[1] < s[1] < CANVAS_SAFE[3]))
            if best is None or hits < best[0]:
                best = (hits, p0, p1, p2, samples)
            if hits == 0:
                break
        if best is None:
            continue
        _, p0, p1, p2, samples = best
        accent = _accent(list(parts).index(a) if a in parts else 0)[0]
        stroke = THEME["line"]
        sw = THEME["link"]
        lid = re.sub(r"[^A-Za-z0-9_]+", "_", link["id"])
        xs = [p0[0], p1[0], p2[0]]
        ys = [p0[1], p1[1], p2[1]]
        d = f"M{p0[0]:.1f} {p0[1]:.1f} Q{p1[0]:.1f} {p1[1]:.1f} {p2[0]:.1f} {p2[1]:.1f}"
        curve_box = (min(s[0] for s in samples + [p0, p2]), min(s[1] for s in samples + [p0, p2]),
                     max(s[0] for s in samples + [p0, p2]), max(s[1] for s in samples + [p0, p2]))
        owner = f"link:{link['id']}"
        curve = c.path(f"L_{lid}", d, owner, curve_box, stroke=stroke, sw=sw, layer=1,
                       dash="9 8" if link["kind"] == "dashed" else "", length=quad_length(p0, p1, p2),
                       role="curve", samples=samples, refs=link.get("refs"))
        heads = []
        ends = [(p2, p1)] + ([(p0, p1)] if link["kind"] == "both" else [])
        if link["kind"] != "line":
            for n_, (tip, ctl) in enumerate(ends):
                dx, dy = tip[0] - ctl[0], tip[1] - ctl[1]
                dist = math.hypot(dx, dy) or 1.0
                ux, uy = dx / dist, dy / dist
                L, Wd = 15.0, 8.5
                bx, by = tip[0] - ux * L, tip[1] - uy * L
                pts = [tip, (bx - uy * Wd, by + ux * Wd), (bx + uy * Wd, by - ux * Wd)]
                hd = "M" + " L".join(f"{px:.1f} {py:.1f}" for px, py in pts) + " Z"
                heads.append(c.path(f"H_{lid}_{n_}", hd, owner, (min(p[0] for p in pts), min(p[1] for p in pts),
                                                                  max(p[0] for p in pts), max(p[1] for p in pts)),
                                    fill=stroke, stroke=stroke, sw=1.5, layer=1))
        label_ids: List[str] = []
        if link["label"]:
            lines, f_, pw, ph = _label_pill(link["label"], k)
            spot = None
            others = [inflate(box, 4) for pid, box in comp.boxes.items()]
            for t in (0.5, 0.42, 0.58, 0.34, 0.66, 0.26, 0.74):
                px, py = quad_point(p0, p1, p2, t)
                for shift in (0.0, 1.0, -1.0):
                    # pill centred on the link, or nudged off it along the normal
                    qx, qy = px + nx * shift * (ph / 2 + 10), py + ny * shift * (ph / 2 + 10)
                    box = (qx - pw / 2, qy - ph / 2, qx + pw / 2, qy + ph / 2)
                    if not inside(box, CANVAS_SAFE):
                        continue
                    if any(overlaps(box, o) for o in others) or any(overlaps(box, l, 6) for l in label_boxes):
                        continue
                    if any(box[0] < s[0] < box[2] and box[1] < s[1] < box[3] for cv in curves for s in cv):
                        continue
                    spot = box
                    break
                if spot:
                    break
            if spot is None:
                px, py = quad_point(p0, p1, p2, 0.5)
                spot = (px - pw / 2, py - ph / 2, px + pw / 2, py + ph / 2)
            label_boxes.append(spot)
            lab_owner = f"lab:{link['id']}"
            label_ids = [c.rect(f"P_{lid}", spot[0], spot[1], pw, ph, lab_owner, "#FFFFFF", THEME["hair"], 1.5,
                                rx=ph / 2, layer=6),
                         c.text(f"T_{lid}", (spot[0] + spot[2]) / 2, spot[1] + 5 * k, lines, f_, lab_owner,
                                THEME["ink"], "700", layer=7)]
        curves.append(samples)
        comp.routes[link["id"]] = {"curve": curve, "heads": heads, "labels": label_ids,
                                   "q": [round(v, 1) for v in (p0[0], p0[1], p1[0], p1[1], p2[0], p2[1])],
                                   "accent": accent, "from": a, "to": b, "kind": link["kind"]}


# ---------------------------------------------------------------------------
# validator: every element box is checked; zero violations is the contract
# ---------------------------------------------------------------------------

def validate(comp: Composition, prog: Dict[str, Any]) -> Dict[str, Any]:
    parent = _parent_of(prog)
    excl = set()
    for a, b in comp.exclusive:
        excl.add((a, b))
        excl.add((b, a))

    def base(owner: str) -> str:
        return owner.split(":", 1)[1] if ":" in owner else owner

    def related(o1: str, o2: str) -> bool:
        if o1 == o2:
            return True
        if (o1, o2) in excl:
            return True
        if parent.get(o1) == o2 or parent.get(o2) == o1:
            return True
        for x, y in ((o1, o2), (o2, o1)):
            if x.startswith("link:") or x.startswith("lab:"):
                route = comp.routes.get(base(x))
                if not route:
                    continue
                ends = {route["from"], route["to"], parent.get(route["from"], ""), parent.get(route["to"], "")}
                for pair in comp.exclusive:
                    if route["from"] in pair or route["to"] in pair:
                        ends.update(pair)
                if y in ends and x.startswith("link:"):
                    return True
                if y.startswith("link:") and base(y) == base(x):
                    return True
        return False

    geo = [g for g in comp.canvas.geo if g["role"] not in {"backdrop", "transient"}]
    out_of_bounds = [g["id"] for g in geo if not inside(g["box"], CANVAS_SAFE)]
    overlaps_found = []
    for i in range(len(geo)):
        gi = geo[i]
        for j in range(i + 1, len(geo)):
            gj = geo[j]
            if related(gi["owner"], gj["owner"]):
                continue
            if gi["role"] == "curve" and gj["role"] == "curve":
                continue
            if gi["role"] == "curve" or gj["role"] == "curve":
                cv, solid = (gi, gj) if gi["role"] == "curve" else (gj, gi)
                b = solid["box"]
                if any(b[0] < s[0] < b[2] and b[1] < s[1] < b[3] for s in cv["samples"]):
                    overlaps_found.append((gi["id"], gj["id"]))
                continue
            a, b = gi["box"], gj["box"]
            if overlaps(a, b, -1.0):
                overlaps_found.append((gi["id"], gj["id"]))
    return {"overlaps": len(overlaps_found), "out_of_bounds": len(out_of_bounds),
            "overlap_pairs": overlaps_found[:12], "out_of_bounds_ids": out_of_bounds[:12]}


# ---------------------------------------------------------------------------
# choreography: steps -> timed animations anchored on spoken words
# ---------------------------------------------------------------------------

def _entrance_kind(element: Dict[str, Any]) -> Tuple[str, float, float]:
    t = element["type"]
    if t == "text":
        return "fade", 0.4, 0.15
    if t == "icon":
        return "pop", 0.45, 0.1
    if t == "path":
        if element.get("fill", "none") == "none":
            return "draw", 0.7, 0.0
        return ("fade", 0.45, 0.0) if " A" in element.get("d", "") else ("pop", 0.45, 0.0)
    if t == "rect":
        area = float(element.get("width", 0)) * float(element.get("height", 0))
        return ("pop", 0.45, 0.0) if area < 70000 and element.get("width", 0) < 420 else ("fade", 0.45, 0.0)
    return "pop", 0.45, 0.0


class _Timeline:
    """Builds events (in narration order) and turns them into animations."""

    def __init__(self, comp: Composition, prog: Dict[str, Any], beats: List[Dict[str, Any]]) -> None:
        self.comp, self.prog = comp, prog
        self.c = comp.canvas
        self.beats = beats
        self.beat_words = [set(re.findall(r"[a-z0-9']+", str(b.get("text", "")).lower())) for b in beats]
        self.by_id = {e["id"]: e for e in self.c.elements}
        self.events: List[Dict[str, Any]] = []
        self.shown: set = set()
        self.items_shown: Dict[str, set] = {}
        self.drawn: set = set()
        self.halo: Optional[str] = None
        self.code_bar: Dict[str, str] = {}
        self.parts = _all_parts(prog)
        self.parent = _parent_of(prog)
        self.deferred_items = {s["on"] for s in prog["steps"] if s["do"] == "next"}
        self.targeted = {s["on"] for s in prog["steps"]}
        self.entered_on: Dict[str, Tuple[List[str], str]] = {}
        self.cycle: Dict[str, int] = {}
        self.n = 0

    # events -------------------------------------------------------------
    def event(self, words: List[str], beat: str, anims: List[Tuple[str, str, float, float, Optional[Dict]]]) -> None:
        if anims:
            self.events.append({"words": [w for w in words if w][:3], "beat": beat, "anims": anims})

    def enter(self, pid: str, words: List[str], beat: str) -> None:
        if pid in self.shown or pid not in self.comp.handles:
            return
        par = self.parent.get(pid)
        if par and par not in self.shown:
            self.enter(par, words, beat)
            if pid in self.shown:
                return
        self.shown.add(pid)
        part, h = self.parts[pid], self.comp.handles[pid]
        words = words or _anchor_words(part.get("at"), part.get("label"), part.get("value"))
        beat = beat or part.get("beat", "")
        self.entered_on[pid] = (words, beat)
        items = h.get("items")
        body = h.get("body", h["all"]) if items is not None else h["all"]
        anims = []
        stagger = part["kind"] in {"grid", "layers", "chart"}
        for n_, eid in enumerate(body):
            kind, d, o = _entrance_kind(self.by_id[eid])
            anims.append((eid, kind, d, o, None))
        if part["kind"] == "layers":
            for wire in h["wires"]:
                anims.append((wire, "draw", 0.9, 0.1, None))
            for li, layer in enumerate(h["layers"]):
                for j, eid in enumerate(layer):
                    anims.append((eid, "pop", 0.4, 0.15 + li * 0.22 + j * 0.03, None))
        if items is not None and (stagger or part["kind"] == "code"):
            for n_, row in enumerate(items):
                for eid in row:
                    kind, d, o = _entrance_kind(self.by_id[eid])
                    if part["kind"] == "chart" and h.get("chart") == "bar" and eid in h.get("bars", []):
                        kind, d = "grow", 0.7
                    anims.append((eid, kind, d, 0.1 + n_ * (0.06 if part["kind"] in {"grid", "code"} else 0.18) + o, None))
            if h.get("line"):
                anims.append((h["line"], "draw", 1.2, 0.1, None))
        if part["kind"] == "value" and h.get("number") is not None:
            anims.append((h["value"], "count", 1.1, 0.15, None))
        self.event(words, beat, anims)
        if items is not None and not stagger and part["kind"] != "code":
            if pid not in self.deferred_items:
                for n_ in range(len(items)):
                    self.item(pid, n_, [], "")
        for child in part.get("parts", []):
            if child["id"] not in self.targeted:
                self.enter(child["id"], [], "")
        self.links_ready()

    def item(self, pid: str, n_: int, words: List[str], beat: str) -> None:
        h = self.comp.handles[pid]
        items = h.get("items") or []
        done = self.items_shown.setdefault(pid, set())
        if not (0 <= n_ < len(items)) or n_ in done:
            return
        done.add(n_)
        words = words or (h.get("item_words") or [[]] * len(items))[n_]
        if not beat and h.get("item_steps"):
            at, beat = h["item_steps"][n_]
            words = _anchor_words(at) or words
        anims = []
        for eid in items[n_]:
            kind, d, o = _entrance_kind(self.by_id[eid])
            anims.append((eid, kind, d, o, None))
        reveal = (h.get("item_reveal") or [])[n_] if n_ < len(h.get("item_reveal") or []) else None
        if reveal is not None:
            anims.append((h["media"], "reveal", 0.7, 0.0, {"rank": reveal}))
        if self.parts[pid]["kind"] == "sequence" and self.room():
            route = h["routes"][n_]
            token = self._token(route, h["accent"], f"{pid}_tok{n_}")
            anims.append((token, "glide", 0.9, 0.35, {"q": [route[0][0], route[0][1], route[1][0], route[1][1],
                                                         route[2][0], route[2][1]]}))
        self.event(words, beat, anims)

    def reveal_rest(self) -> None:
        """Items a program never stepped to still appear (after the stepped ones)."""
        for pid in list(self.shown):
            part, h = self.parts[pid], self.comp.handles[pid]
            if part["kind"] in {"grid", "layers", "chart", "code"} or h.get("items") is None:
                continue
            for n_ in range(len(h["items"])):
                self.item(pid, n_, [], "")

    def links_ready(self) -> None:
        for lid, route in self.comp.routes.items():
            if lid in self.drawn or lid in self.targeted:
                continue
            if route["from"] in self.shown and route["to"] in self.shown:
                self.draw_link(lid, [], "")

    def draw_link(self, lid: str, words: List[str], beat: str) -> None:
        if lid in self.drawn or lid not in self.comp.routes:
            return
        route = self.comp.routes[lid]
        for end in (route["from"], route["to"]):
            self.enter(end, [], beat)
        if lid in self.drawn:
            return
        self.drawn.add(lid)
        link = next((l for l in self.prog["links"] if l["id"] == lid), {})
        words = words or _anchor_words(link.get("at"), link.get("label")) or \
            self.entered_on.get(route["to"], ([], ""))[0]
        anims = [(route["curve"], "draw", 0.7, 0.0, None)]
        anims += [(h_, "fade", 0.25, 0.6, None) for h_ in route["heads"]]
        anims += [(l_, "fade", 0.35, 0.45, None) for l_ in route["labels"]]
        if route["kind"] == "flow":
            anims.append(self._flow(route, 0.8))
        self.event(words, beat or link.get("beat", ""), anims)

    def free(self, box: Box, owner: str) -> bool:
        """True when ``box`` touches nothing but its own part (for step badges)."""
        for g in self.c.geo:
            if g["role"] in {"backdrop", "transient"} or g["owner"] in {owner, f"halo:{owner}"}:
                continue
            if self.parent.get(g["owner"]) == owner or self.parent.get(owner) == g["owner"]:
                continue
            if not inside(box, CANVAS_SAFE):
                return False
            if g["role"] == "curve":
                if any(box[0] < x < box[2] and box[1] < y < box[3] for x, y in g["samples"]):
                    return False
            elif overlaps(box, g["box"], -1.0):
                return False
        return True

    def room(self, n: int = 1) -> bool:
        """Step marks (rings, tokens, badges) only while the element budget allows."""
        return len(self.c.elements) + n <= ELEMENT_BUDGET

    def _flow(self, route: Dict[str, Any], offset: float):
        return (route["curve"], "flow", 1.0, offset, {"q": route["q"], "n": 4, "speed": 0.4,
                                                      "size": 13.0, "color": route["accent"]})

    def _token(self, route, color: str, eid: str) -> str:
        p0 = route[0] if isinstance(route[0], tuple) else (route["q"][0], route["q"][1])
        return self.c.circle(eid, p0[0], p0[1], 9.0, f"token:{eid}", color, "#FFFFFF", 2.5, 8, role="transient")

    def _signal(self, pid: str, h: Dict[str, Any], words: List[str], beat: str) -> None:
        """A signal glides through a layered network, first layer to last."""
        layers = [l for l in h.get("layers", []) if l]
        if len(layers) < 2 or not self.room():
            self._highlight(pid, h, None, words, beat)
            return
        def centre(layer: List[str]) -> Tuple[float, float]:
            pts = [(float(self.by_id[e].get("x", 0)), float(self.by_id[e].get("y", 0))) for e in layer]
            return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
        (x0, y0), (x1, y1) = centre(layers[0]), centre(layers[-1])
        q = [x0, y0, (x0 + x1) / 2, (y0 + y1) / 2, x1, y1]
        token = self._token(((x0, y0),), h["accent"], f"sig_{self.n}")
        self.event(words, beat, [(token, "glide", 1.6, 0.0, {"q": q})])

    def _halo(self, box: Box, owner: str, color: str, eid: str) -> str:
        b = inflate(box, 7)
        return self.c.rect(eid, b[0], b[1], b[2] - b[0], b[3] - b[1], owner, "none", color, 3.5, rx=18, layer=6,
                           role="transient")

    # steps --------------------------------------------------------------
    def step(self, s: Dict[str, Any]) -> None:
        words = _anchor_words(s["at"]) or []
        beat, on, do = s["beat"], s["on"], s["do"]
        self.n += 1
        if ">" in on:
            route = self.comp.routes.get(on)
            if not route:
                return
            if do in {"show", "draw"}:
                self.draw_link(on, words, beat)
            elif do in {"flow", "send", "highlight", "count", "grow", "next", "mark", "zoom", "become"}:
                fresh = on not in self.drawn
                self.draw_link(on, words if fresh else [], beat)
                if do == "flow":
                    if route["kind"] != "flow":
                        self.event(words, beat, [self._flow(route, 0.2 if fresh else 0.0)])
                else:
                    target = self.comp.handles.get(route["to"], {}).get("shape")
                    anims = []
                    if self.room():
                        token = self._token(((route["q"][0], route["q"][1]),), route["accent"], f"tok_{self.n}")
                        anims.append((token, "glide", 1.1, 0.0, {"q": route["q"]}))
                    if anims:
                        self.event(words, beat, anims)
                    elif route["to"] in self.parts:
                        self._highlight(route["to"], self.comp.handles[route["to"]], None, words, beat)
            return
        if on not in self.comp.handles:
            return
        part, h = self.parts[on], self.comp.handles[on]
        if do == "become":
            old = part.get("replaces") or next((p["id"] for p in self.prog["parts"] if p.get("replaces") == on), "")
            target, previous = (on, old) if part.get("replaces") else (next((p["id"] for p in self.prog["parts"]
                                                                              if p.get("replaces") == on), ""), on)
            if not target or not previous:
                self.enter(on, words, beat)
                return
            if previous not in self.shown:
                self.enter(previous, [], beat)
            fade = [(eid, "vanish", 0.5, 0.0, None) for eid in self.comp.handles[previous]["all"]]
            self.event(words, beat, fade)
            self.enter(target, words, beat)
            return
        fresh = on not in self.shown
        if do in {"show", "draw"} or fresh:
            self.enter(on, words, beat)
            if do in {"show", "draw"}:
                return
            words = []  # the action rides on the entrance's word
        if do == "count":
            if part["kind"] == "value" and not fresh and h.get("number") is not None:
                self.event(words, beat, [(h["value"], "count", 1.1, 0.0, None)])
            else:
                self._highlight(on, h, None, words, beat)
        elif do == "grow":
            if part["kind"] == "chart" and h.get("bars"):
                self.event(words, beat, [(b, "grow", 0.7, n_ * 0.15, None) for n_, b in enumerate(h["bars"])])
            else:
                self._highlight(on, h, None, words, beat)
        elif do == "flow":
            if part["kind"] == "layers":
                self._signal(on, h, words, beat)
            elif part["kind"] == "sequence":
                for n_ in range(len(h["items"])):
                    self.item(on, n_, words if n_ == 0 else [], beat)
            else:
                self._highlight(on, h, None, words, beat)
        elif do == "send":
            if part["kind"] == "sequence":
                pending = [n_ for n_ in range(len(h["items"])) if n_ not in self.items_shown.get(on, set())]
                if pending:
                    self.item(on, s["item"] - 1 if s["item"] else pending[0], words, beat)
            else:
                self._highlight(on, h, None, words, beat)
        elif do == "next":
            items = h.get("items") or []
            if not items:
                self._highlight(on, h, None, words, beat)
                return
            if part["kind"] == "code":
                last = getattr(self, "_code_line", {}).get(on, -1)
                n_ = (s["item"] - 1) if s["item"] else last + 1
                n_ = max(0, min(len(items) - 1, n_))
                self._code_line = {**getattr(self, "_code_line", {}), on: n_}
                self._highlight(on, h, n_, words, beat)
                return
            pending = [n_ for n_ in range(len(items)) if n_ not in self.items_shown.get(on, set())]
            n_ = (s["item"] - 1) if s["item"] and (s["item"] - 1) in pending else (pending[0] if pending else -1)
            if n_ >= 0:
                self.item(on, n_, words, beat)
            else:
                self._highlight(on, h, len(items) - 1, words, beat)
        elif do == "highlight":
            item = (s["item"] - 1) if s["item"] else None
            if item is None and part["kind"] == "code" and h.get("item_boxes"):
                # code is explained line by line
                self.cycle[on] = self.cycle.get(on, -1) + 1
                item = self.cycle[on] % len(h["item_boxes"])
            self._highlight(on, h, item, words, beat)
        elif do == "mark" and not self.room(2):
            self._highlight(on, h, None, words, beat)
        elif do == "mark":
            box = self.comp.boxes[on]
            good = s["mark"] != "cross"
            color = THEME["good"] if good else THEME["bad"]
            r = 15.0
            spot = None
            for cx, cy in ((box[2] - 6, box[1] + 6), (box[0] + 6, box[1] + 6), (box[2] - 6, box[3] - 6),
                           (box[0] + 6, box[3] - 6)):
                if self.free((cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2), on):
                    spot = (cx, cy)
                    break
            if spot is None:
                self._highlight(on, h, None, words, beat)
                return
            cx, cy = spot
            badge = self.c.circle(f"mark_{self.n}", cx, cy, r, on, color, "#FFFFFF", 2.5, 7)
            glyph = (f"M{cx - 6:.1f} {cy:.1f} L{cx - 1.5:.1f} {cy + 5:.1f} L{cx + 6.5:.1f} {cy - 5:.1f}" if good else
                     f"M{cx - 5:.1f} {cy - 5:.1f} L{cx + 5:.1f} {cy + 5:.1f} M{cx + 5:.1f} {cy - 5:.1f} L{cx - 5:.1f} {cy + 5:.1f}")
            mark = self.c.path(f"markg_{self.n}", glyph, on, (cx - 7, cy - 7, cx + 7, cy + 7), stroke="#FFFFFF", sw=3.5,
                               layer=7, length=24)
            self.event(words, beat, [(badge, "pop", 0.45, 0.0, None), (mark, "draw", 0.4, 0.3, None)])
        elif do == "zoom":
            # a camera zoom crops the title and edges; focus is an outline
            self._highlight(on, h, None, words, beat)

    def _highlight(self, pid: str, h: Dict[str, Any], item: Optional[int], words: List[str], beat: str) -> None:
        box = self.comp.boxes[pid]
        boxes = h.get("item_boxes") or []
        if self.parts[pid]["kind"] == "media" and (item is None or not boxes):
            # a picture is emphasised by its own callouts, never by a frame drawn around it
            if not boxes:
                return
            item = self.cycle.get(pid, -1) + 1
            self.cycle[pid] = item
            item %= len(boxes)
        anims = []
        if item is not None and 0 <= item < len(boxes):
            if pid in self.items_shown or self.parts[pid]["kind"] not in {"code"}:
                self.item(pid, item, [], beat)
            b = boxes[item]
            if self.parts[pid]["kind"] == "code" and not self.room():
                return
            if self.parts[pid]["kind"] == "code":
                bar = self.c.rect(f"{pid}_hl{self.n}", b[0], b[1], b[2] - b[0], b[3] - b[1], pid, h["accent"], rx=6,
                                  layer=3, opacity=0.4)
                prev = self.code_bar.get(pid)
                if prev:
                    anims.append((prev, "vanish", 0.3, 0.0, None))
                self.code_bar[pid] = bar
                anims.append((bar, "fade", 0.35, 0.0, None))
                self.event(words, beat, anims)
                return
            box = b
        if not self.room():
            return
        # one calm emphasis: an outline fades in and stays until the next one
        halo = self._halo(box, f"halo:{pid}", h["accent"], f"halo_{self.n}")
        if self.halo:
            anims.append((self.halo, "vanish", 0.4, 0.0, {"shrink": 0.0}))
        self.halo = halo
        anims.append((halo, "fade", 0.5, 0.0, None))
        self.event(words, beat, anims)

    # beats --------------------------------------------------------------
    def _beat_for(self, words: List[str], start: int) -> Optional[int]:
        if not self.beats or not words:
            return None
        targets = set(w.lower() for w in words)
        for i in range(start, len(self.beats)):
            if targets & self.beat_words[i]:
                return i
        return None

    def _assign(self) -> List[Optional[int]]:
        """Beat index of every event (narration order, never backwards)."""
        index = {str(b.get("id") or ""): i for i, b in enumerate(self.beats)}
        cursor, out = 0, []
        total = max(1, len(self.events))
        for n_, ev in enumerate(self.events):
            bi = index.get(ev["beat"]) if ev["beat"] else None
            if bi is None and self.beats:
                found = self._beat_for(ev["words"], cursor)
                # an unanchored event keeps its share of the narration
                bi = found if found is not None else max(cursor, min(len(self.beats) - 1, n_ * len(self.beats) // total))
            elif bi is not None:
                bi = max(cursor, bi)
            cursor = bi if bi is not None else cursor
            out.append(bi)
        return out

    def keep_alive(self) -> None:
        """Every stretch of narration gets its own visible change.

        A beat of ~18 spoken words (about 7 s) with nothing new on screen
        reads as a slide. Such beats get a motion tied to their own words:
        a token sent along a link of the part they talk about, or a calm
        outline on that part. Inserted in narration order.
        """
        if not self.beats or not self.shown:
            return
        stop = _STOP_WORDS
        for _round in range(3):
            assigned = self._assign()
            counts = [0] * len(self.beats)
            for bi in assigned:
                if bi is not None:
                    counts[bi] += 1
            need = [i for i, b in enumerate(self.beats)
                    if counts[i] < max(1, math.ceil(len(str(b.get("text", "")).split()) / 18))]
            if not need:
                return
            added = False
            for bi in need:
                if not self.room():
                    return
                words = [w for w in re.findall(r"[a-z0-9']+", str(self.beats[bi].get("text", "")).lower())
                         if w not in stop and len(w) > 2]
                best, hit = None, []
                for pid, part in self.parts.items():
                    if pid not in self.shown or pid not in self.comp.boxes:
                        continue
                    label = set(re.findall(r"[a-z0-9']+", f"{part.get('label', '')} {part.get('note', '')}".lower()))
                    common = [w for w in words if w in label]
                    if common and (best is None or len(common) > len(hit)):
                        best, hit = pid, common
                if best is None:   # no part named: the part the scene is about
                    best = next((p["id"] for p in self.prog["parts"] if p["id"] in self.shown), None)
                if best is None:
                    continue
                beat_id = str(self.beats[bi].get("id") or "")
                at = len(self.events)
                for k_, ev in enumerate(assigned):
                    if ev is not None and ev <= bi:
                        at = k_ + 1
                if not any(ev is not None and ev <= bi for ev in assigned):
                    at = 0 if bi == 0 else at
                before = len(self.events)
                link = next((lid for lid, r in self.comp.routes.items()
                             if lid in self.drawn and best in (r["from"], r["to"])), None)
                if link and (bi + _round) % 2 == 0:
                    r = self.comp.routes[link]
                    token = self._token(((r["q"][0], r["q"][1]),), r["accent"], f"tok_ka{self.n}_{bi}")
                    self.n += 1
                    self.event(hit[:1], beat_id, [(token, "glide", 1.1, 0.0, {"q": r["q"]})])
                else:
                    self.n += 1
                    h = self.comp.handles[best]
                    boxes = h.get("item_boxes") or []
                    item = None
                    if boxes:   # point at the next line / item instead of the whole part
                        self.cycle[best] = self.cycle.get(best, -1) + 1
                        item = self.cycle[best] % len(boxes)
                    self._highlight(best, h, item, hit[:1], beat_id)
                fresh = self.events[before:]
                del self.events[before:]
                self.events[at:at] = fresh
                added = added or bool(fresh)
            if not added:
                return

    def finish(self) -> List[Dict[str, Any]]:
        self.keep_alive()
        ids = [str(b.get("id") or "") for b in self.beats]
        groups = 0
        for n_, (ev, bi) in enumerate(zip(self.events, self._assign())):
            beat = ids[bi] if bi is not None and ids else ""
            groups += 1
            # the opening object appears with the first word, so the picture
            # is never empty while the voice already speaks
            words = [] if n_ == 0 else ev["words"]
            for eid, kind, d, o, fx in ev["anims"]:
                self.c.animate(eid, kind, d, beat, f"g{groups}", o, words, fx)
        return self.events


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------

def _solve(prog: Dict[str, Any]) -> Tuple[Optional[Composition], int]:
    """Try the declared layout first, then alternatives; zero violations wins."""
    tried = 0
    best: Optional[Composition] = None

    def score(comp: Composition) -> Tuple[int, float]:
        v = comp.violations
        return (v["overlaps"] + v["out_of_bounds"], -comp.k)

    n = len([p for p in prog["parts"] if not p.get("replaces")])
    candidates = []
    for lean in (False, True):
        for layout in _ALTERNATIVES.get(prog["layout"], [prog["layout"]]):
            for gap_mult in (1.0, 1.6):
                rows = [0] if layout not in {"flow", "grid"} else [0] + [r for r in (2, 3, 4) if r < n]
                for per_row in rows:
                    candidates.append((lean, layout, gap_mult, per_row))
    best_clean: Optional[Composition] = None
    for lean, layout, gap_mult, per_row in candidates:
        if lean and best_clean is not None:
            break          # a full (non-lean) clean layout beats any lean one
        comp = _compose(prog, layout, lean, gap_mult, per_row)
        tried += 1
        if comp is None:
            continue
        clean = comp.violations["overlaps"] + comp.violations["out_of_bounds"] == 0
        if len(comp.canvas.elements) > ELEMENT_BUDGET and not lean:
            clean = False
        if clean:
            # the declared layout wins when it reads comfortably; otherwise
            # the clean alternative with the largest type does
            if layout == prog["layout"] and comp.k >= 1.0:
                return comp, tried
            if best_clean is None or comp.k > best_clean.k + 0.05:
                best_clean = comp
        if best is None or score(comp) < score(best):
            best = comp
        if tried >= 40:
            break
    return (best_clean or best), tried


def compile_scene_program(raw: Any, beats: Optional[List[Dict[str, Any]]] = None,
                          facts: str = "", media: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    _MEDIA.candidates = list(media or [])
    try:
        return _compile_scene_program(raw, beats, facts)
    finally:
        _MEDIA.candidates = []


def _compile_scene_program(raw: Any, beats: Optional[List[Dict[str, Any]]] = None,
                           facts: str = "") -> Dict[str, Any]:
    """Program JSON -> visual plan with elements and word-anchored animations.

    ``facts`` is the scene's source text beyond its narration (claims, stated
    figures); together they are the only allowed origin of on-screen numbers.
    Returns {} when the program is unusable (nothing valid, or no layout with
    zero overlap / out-of-bounds violations exists).
    """
    prog = sanitize_program(raw)
    if not prog:
        return {}
    source = " ".join([str(b.get("text") or "") for b in (beats or []) if isinstance(b, dict)] + [str(facts or "")])
    prog, unsourced = enforce_sources(prog, source)
    if not prog["parts"]:
        return {}
    comp, tried = _solve(prog)
    while comp is not None and (comp.violations["overlaps"] or comp.violations["out_of_bounds"]
                                or len(comp.canvas.elements) > ELEMENT_BUDGET) and len(prog["parts"]) > 1:
        # Last resort: the narrative's first ideas are kept, the tail is dropped.
        dropped = prog["parts"][-1]["id"]
        prog = {**prog, "parts": prog["parts"][:-1],
                "links": [l for l in prog["links"] if dropped not in (l["from"], l["to"])],
                "steps": [s for s in prog["steps"] if dropped not in s["on"].split(">")]}
        comp, more = _solve(prog)
        tried += more
    if comp is None or comp.violations["overlaps"] or comp.violations["out_of_bounds"]:
        return {}
    timeline = _Timeline(comp, prog, list(beats or []))
    order = [p["id"] for p in prog["parts"]]
    # parts the steps never mention enter in reading order, before the first
    # step that touches a later part
    mentioned = {s["on"].split(">")[0] for s in prog["steps"]} | {s["on"].split(">")[-1] for s in prog["steps"]}
    parent = _parent_of(prog)
    first = str((beats or [{}])[0].get("id") or "") if beats else ""
    for p in prog["parts"]:
        if p["kind"] == "media":
            # the picture is the scene's subject: it is there from the first
            # word (never an empty plate waiting for a later cue)
            timeline.enter(p["id"], [], first)
    for s in prog["steps"]:
        ends = [parent.get(x, x) for x in s["on"].split(">")]
        upto = max((order.index(e) for e in ends if e in order), default=-1)
        for pid in order[:upto]:
            if pid not in mentioned and not prog_part(prog, pid).get("replaces"):
                timeline.enter(pid, [], "")
        timeline.step(s)
    for pid in order:
        if not prog_part(prog, pid).get("replaces"):
            timeline.enter(pid, [], "")
    for lid in comp.routes:
        timeline.draw_link(lid, [], "")
    timeline.reveal_rest()
    if getattr(comp, "take", None):
        last = str((beats or [{}])[-1].get("id") or "") if beats else ""
        timeline.event(_anchor_words(prog["takeaway"]), last,
                       [(comp.take[0], "fade", 0.5, 0.0, None), (comp.take[1], "fade", 0.5, 0.1, None)])
    timeline.finish()
    first_beat = str((beats or [{}])[0].get("id") or "") if beats else ""
    media_handles = [comp.handles[p["id"]] for p in prog["parts"]
                     if p["kind"] == "media" and p["id"] in comp.handles]
    credits = []
    if media_handles:
        # A real picture moves on its own (Ken Burns drift or the animation
        # playing); the stage camera stays still so the two never fight.
        mh = media_handles[0]
        if mh["media_kind"] == "lottie":
            comp.canvas.animate(mh["media"], "play", 1.0, first_beat, "media", 0.0)
        elif mh["zoom"] > 1.0:
            fx = {"z": mh["zoom"], "cx": mh["focus"][0], "cy": mh["focus"][1]}
            for eid in [mh["media"]] + mh["overlays"]:
                comp.canvas.animate(eid, "kenburns", 1.0, first_beat, "media", 0.0, fx=fx)
        part = next(p for p in prog["parts"] if p["kind"] == "media")
        credits.append({**part["asset"]["credit"], "kind": part["asset"]["kind"],
                        "score": part["asset"].get("score")})
    else:
        comp.canvas.animate(comp.bg, "camera", 1.0, first_beat, "camera", 0.0)
    elements, animations = comp.canvas.finish()
    v = validate(comp, prog)   # halos/marks/tokens added by steps are checked too
    counts: Dict[str, int] = {}
    for p in _all_parts(prog).values():
        counts[p["kind"]] = counts.get(p["kind"], 0) + 1
    refs = sorted({r for p in _all_parts(prog).values() for r in p.get("refs", [])} |
                  {r for l in prog["links"] for r in l.get("refs", [])})
    return {
        "canvas": {"width": CANVAS_WIDTH, "height": CANVAS_HEIGHT},
        "elements": elements,
        "animations": animations,
        "layout": {"scale": 1.0, "translate_x": 0.0, "translate_y": 0.0},
        "source": "semantic_storyboard",
        "scene_program": prog,
        "media_credits": credits,
        "_storyboard": {
            "compiled": True,
            "compiler": COMPILER_NAME,
            "layout": comp.layout,
            "declared_layout": prog["layout"],
            "scale": round(comp.k, 3),
            "part_count": len(prog["parts"]),
            "link_count": len(prog["links"]),
            "step_count": len(prog["steps"]),
            "part_kinds": counts,
            "action_kinds": sorted({s["do"] for s in prog["steps"]}),
            "semantic_refs": refs,
            "coordinate_fields_from_llm": 0,
            "card_only": set(counts) <= {"box"} and not prog["steps"],
            "unsourced_numbers_removed": unsourced,
            "alignment": {"overlaps": v["overlaps"], "out_of_bounds": v["out_of_bounds"],
                          "layouts_tried": tried, "element_count": len(elements)},
            "node_overlap_count": v["overlaps"],
        },
    }


def prog_part(prog: Dict[str, Any], pid: str) -> Dict[str, Any]:
    return next((p for p in prog["parts"] if p["id"] == pid), {})


SCENE_PROGRAM_PROMPT = """Write ONE scene as an animated diagram program (JSON). You choose what to draw and how it moves; a layout engine places everything (never give coordinates or sizes).

{"scene":{"title":"short claim","layout":"row|column|grid|flow|cycle|hub|compare|stack",
 "parts":[{"id":"a","kind":"box","label":"2-4 words","note":"optional 3-6 words","shape":"card|pill|circle|diamond|cylinder|doc|cloud|chip|screen|server|person","icon":"optional exact object"}],
 "links":[{"from":"a","to":"b","label":"optional verb","kind":"arrow|flow|line|dashed|both"}],
 "steps":[{"do":"show","on":"a","at":"word spoken","beat":"b1"}],
 "takeaway":"optional one line"}}

PART KINDS (pick what best SHOWS the idea; boxes only when it truly is a set of things):
box {label,note,shape,icon} | value {value:"2%",label} counts up | list {label,items:[...<=5]}
layers {label,sizes:[3,5,5,2],names:[...]} neural/layered networks | grid {label,n:16,cell:"GPU"} or {items:[...]} clusters, tokens, arrays
chart {type:bar|line|pie,values:[...],labels:[...],unit} | timeline {events:[{when,label}]} | equation {tex:"E = mc^2",terms:["mc^2"],label}
code {label,lines:[...<=8]} | table {rows:[[h1,h2],[a,b]]} | sequence {actors:[A,B],messages:[{from:A,to:B,label,at}]}
map {places:["Germany","China"]} | group {label,layout:row|column,parts:[...<=4 boxes]} | any part may set "side":"<one of sides>" for compare, "replaces":"id" to transform one part into another.

STEP ACTIONS (the animation, in narration order): show (enter) | draw (link appears) | flow (particles stream along a link "a>b", or a pulse wave through layers) | send (a token travels "a>b") | highlight (ring; optional "item":n) | count (value counts up) | grow (bars) | next (reveal next list item / timeline event / table row / code line) | become (on the replacing part) | mark {"mark":"check"|"cross"}.
"on" is a part id or "from>to". "at" = one or two words from the narration where it happens. "beat" = the narration beat id.

RULES: 2-6 top-level parts. Labels are real nouns from the narration, never placeholders or drawing words (arrow, box, icon). Numbers only if stated in the scene text or INTERNAL SEMANTIC CONSTRAINTS; never invent statistics. Every required entity/fact there must be visible as a label, note, value or link label carrying its E#/F# in "refs" (never display refs). Notation: H_2O, x^2. Every part must matter to the narration; no decoration. Prefer motion that IS the explanation (data flowing, a token moving, a count rising, a step being checked). Every id used in links and steps must be a part you defined (group children count). When the narration has numbers, stages over time, layers, a formula, code, many similar units, rows of facts or places, show them with value, timeline, layers, equation, code, grid, table or map instead of plain boxes. Code always goes in a code part (3-8 real lines) with a next step per line as it is explained. A chart without stated numbers still gets values, but only as the narrated shape (rising faster and faster, falling, levelling off); the screen shows the curve, not invented ticks. Labels name ideas, never drawing words (icon, badge, glowing). Use 4-10 steps spread over all beats; every beat gets at least one step and long beats two, so something new moves whenever a new idea is spoken. Output only the JSON."""

PROGRAM_EXAMPLE = {"scene": {"title": "Requests are balanced across servers", "layout": "row",
                             "parts": [{"id": "users", "kind": "box", "label": "Users", "shape": "person"},
                                       {"id": "lb", "kind": "box", "label": "Load balancer", "shape": "diamond"},
                                       {"id": "pool", "kind": "group", "label": "Servers", "layout": "column",
                                        "parts": [{"id": "s1", "kind": "box", "label": "Server 1", "shape": "server"},
                                                  {"id": "s2", "kind": "box", "label": "Server 2", "shape": "server"}]}],
                             "links": [{"from": "users", "to": "lb", "label": "requests", "kind": "flow"},
                                       {"from": "lb", "to": "s1"}, {"from": "lb", "to": "s2"}],
                             "steps": [{"do": "show", "on": "users", "at": "users", "beat": "b1"},
                                       {"do": "flow", "on": "users>lb", "at": "requests", "beat": "b1"},
                                       {"do": "send", "on": "lb>s2", "at": "least busy", "beat": "b2"},
                                       {"do": "mark", "on": "s2", "mark": "check", "at": "served", "beat": "b2"}],
                             "takeaway": "No single server gets overwhelmed"}}


__all__ = ["COMPILER_NAME", "SCENE_PROGRAM_PROMPT", "PROGRAM_EXAMPLE", "compile_scene_program",
           "has_scene_program", "sanitize_program", "validate", "rich_text"]
