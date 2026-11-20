"""Compile semantic storyboards into illustrated, animated explainer scenes.

The LLM decides WHAT happens on screen: the actors (plain-word objects such
as "sun", "server", "immune cell"), where they stand, and the ACTIONS the
narration describes (flow, send, move, become, split, merge, grow, orbit,
spin, pulse, count, connect, block, zoom), each tied to the beat that speaks
about it.  This module decides HOW it looks: a setting (sky, land, water,
space, cell, city, room, tech), bundled colour illustrations resolved
offline (illustration_library), small label callouts, routes with particles
streaming along them, and a camera.  Diagram views (chart, timeline, map,
equation, code, sequence) use the same actors and motions.

There are no topic rules and no extra model calls.  The output is the
ordinary visual-plan element DSL plus an ``animations`` list, so rendering,
word alignment and streaming assembly are unchanged.
"""

from __future__ import annotations

import math
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Tuple


CANVAS_WIDTH = max(320, int(os.environ.get("VIDEO_WIDTH", "1280")))
CANVAS_HEIGHT = max(180, int(os.environ.get("VIDEO_HEIGHT", "720")))
MAX_ITEMS = 10
MAX_RELATIONS = 14
COMPILER_NAME = "scene_kit_v4"

VIEWS = {"stage", "chart", "timeline", "map", "equation", "code", "sequence"}
# Structural names an older storyboard (or the deterministic rescue) may use;
# each becomes a stage arrangement.
ARRANGEMENTS = {"flow": "chain", "cycle": "ring", "comparison": "split", "hierarchy": "tree",
                "grid": "row", "focus": "hub", "cells": "row", "process": "chain", "steps": "chain",
                "loop": "ring", "compare": "split", "hub": "hub", "tree": "tree", "split": "split",
                "ring": "ring", "chain": "chain", "row": "row", "versus": "split", "vs": "split"}
LAYOUTS = VIEWS | set(ARRANGEMENTS)
ACTIONS = {"appear", "flow", "send", "connect", "move", "become", "split", "merge", "grow",
           "shrink", "orbit", "spin", "pulse", "highlight", "shake", "count", "zoom", "block",
           "vanish"}
SETTINGS = {"sky", "land", "water", "space", "cell", "city", "room", "tech", "plain"}
REPRESENTATIONS = {"illustration"}

# ---------------------------------------------------------------------------
# design system
# ---------------------------------------------------------------------------

INK = "#0F172A"
MUTED = "#475569"
LINE = "#64748B"
HAIRLINE = "#CBD5E1"
CARD = "#FFFFFF"
CARD_STROKE = "#E2E8F0"
SHADOW = "#0F172A"
FONT = "Inter, Segoe UI, Arial, sans-serif"
# (accent, tint) pairs; items cycle through them in order.
ACCENTS = [
    ("#2563EB", "#DBEAFE"), ("#0D9488", "#CCFBF1"), ("#D97706", "#FEF3C7"),
    ("#7C3AED", "#EDE9FE"), ("#DB2777", "#FCE7F3"), ("#16A34A", "#DCFCE7"),
]
MARGIN = 64
CONTENT_TOP = 136

_STOP = {
    "the", "and", "for", "with", "from", "into", "that", "this", "are", "its",
    "their", "your", "you", "our", "has", "have", "was", "were", "will", "can",
    "how", "why", "what", "when", "then", "than", "each", "per", "via",
}


def _slug(value: Any, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")
    return (slug or fallback)[:64]


def _short(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").strip().split())
    if len(text) <= limit:
        return text
    clipped = text[:limit + 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    while re.search(r"\b(?:and|or|to|of|in|for|with|by|from|as|the|a|an)$", clipped, re.I):
        clipped = clipped.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return clipped or text[:limit].rstrip(" ,;:-")


_SUB = str.maketrans("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")
_SUP = str.maketrans("0123456789+-=()abcdefghijklmnoprstuvwxyz",
                     "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ")


def _script(body: str, table: Dict[int, int]) -> Optional[str]:
    converted = body.translate(table)
    if any(a == b and (a.isalnum() or a in "+-=()") for a, b in zip(body, converted)):
        return None  # a character has no Unicode sub/superscript form
    return converted


_ELEMENTS = set(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn "
    "Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce "
    "Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn "
    "Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es Fm Md No Lr".split()
)
_DIATOMIC = {"H2", "N2", "O2", "O3", "Cl2", "F2"}


def _chemical_formula(match: re.Match) -> str:
    """CO2 -> CO₂, C6H12O6 -> C₆H₁₂O₆ for tokens that are element formulas.

    A token qualifies only when it is entirely element symbols with counts
    and has at least two distinct elements (or is a common gas such as O2),
    so names like "F1", "V8", "B2B" or "MP3" are never touched.
    """
    token = match.group(0)
    parts = re.findall(r"([A-Z][a-z]?)(\d*)", token)
    if "".join(symbol + count for symbol, count in parts) != token:
        return token
    if not any(count for _, count in parts) or any(symbol not in _ELEMENTS for symbol, _ in parts):
        return token
    if len({symbol for symbol, _ in parts}) < 2 and token not in _DIATOMIC:
        return token
    return "".join(symbol + _script(count, _SUB) if count else symbol for symbol, count in parts)


def rich_text(value: Any) -> str:
    """Render notation: H_2O -> H₂O, x^2 -> x², e^{n+1} -> eⁿ⁺¹, CO2 -> CO₂.

    Explicit ``_`` / ``^`` markup is converted, plus bare tokens that are
    chemical formulas (see _chemical_formula). Output uses real Unicode
    sub/superscripts so it renders in every font and rasterizer.
    """
    text = str(value or "")
    text = re.sub(r"(?<![A-Za-z0-9_^])(?:[A-Z][a-z]?\d*){1,8}(?![A-Za-z0-9_^{])", _chemical_formula, text)

    def sub(match: re.Match) -> str:
        body = match.group(1) if match.group(1) is not None else match.group(2)
        return _script(body, _SUB) or match.group(0)

    def sup(match: re.Match) -> str:
        body = match.group(1) if match.group(1) is not None else match.group(2)
        return _script(body, _SUP) or match.group(0)

    text = re.sub(r"_\{([^}]{1,8})\}|_([0-9]{1,3}|[a-z](?![a-z]))", sub, text)
    text = re.sub(r"\^\{([^}]{1,8})\}|\^([0-9]{1,3}|[a-z](?![a-z])|[+-])", sup, text)
    for source, target in (("->", "→"), ("<-", "←"), ("<=", "≤"), (">=", "≥"), ("!=", "≠")):
        text = text.replace(source, target)
    return re.sub(r"(?<=\d)\s*\*\s*(?=\d)", " × ", text)


_INTER_ADVANCE = {  # em advances measured from Inter (opsz 14), regular / bold
    ' ': (0.281, 0.237),
    '!': (0.288, 0.338),
    '"': (0.466, 0.552),
    '#': (0.633, 0.649),
    '$': (0.642, 0.655),
    '%': (0.982, 1.016),
    '&': (0.644, 0.672),
    "'": (0.3, 0.339),
    '(': (0.365, 0.377),
    ')': (0.365, 0.377),
    '*': (0.501, 0.559),
    '+': (0.662, 0.679),
    ',': (0.288, 0.334),
    '-': (0.46, 0.468),
    '.': (0.288, 0.334),
    '/': (0.36, 0.388),
    '0': (0.631, 0.674),
    '1': (0.407, 0.431),
    '2': (0.61, 0.63),
    '3': (0.618, 0.646),
    '4': (0.646, 0.676),
    '5': (0.593, 0.622),
    '6': (0.62, 0.649),
    '7': (0.566, 0.582),
    '8': (0.619, 0.651),
    '9': (0.62, 0.649),
    ':': (0.288, 0.334),
    ';': (0.302, 0.343),
    '<': (0.662, 0.679),
    '=': (0.662, 0.679),
    '>': (0.662, 0.679),
    '?': (0.511, 0.56),
    '@': (0.966, 1.016),
    'A': (0.69, 0.747),
    'B': (0.654, 0.662),
    'C': (0.73, 0.74),
    'D': (0.722, 0.722),
    'E': (0.601, 0.607),
    'F': (0.59, 0.587),
    'G': (0.746, 0.75),
    'H': (0.743, 0.747),
    'I': (0.269, 0.281),
    'J': (0.571, 0.584),
    'K': (0.672, 0.719),
    'L': (0.565, 0.565),
    'M': (0.903, 0.932),
    'N': (0.753, 0.762),
    'O': (0.765, 0.771),
    'P': (0.639, 0.648),
    'Q': (0.765, 0.777),
    'R': (0.644, 0.657),
    'S': (0.642, 0.655),
    'T': (0.646, 0.667),
    'U': (0.744, 0.732),
    'V': (0.69, 0.747),
    'W': (0.985, 1.038),
    'X': (0.682, 0.738),
    'Y': (0.679, 0.731),
    'Z': (0.629, 0.664),
    '[': (0.365, 0.377),
    '\\': (0.36, 0.388),
    ']': (0.365, 0.377),
    '^': (0.471, 0.487),
    '_': (0.456, 0.476),
    '`': (0.323, 0.365),
    'a': (0.562, 0.581),
    'b': (0.612, 0.63),
    'c': (0.571, 0.588),
    'd': (0.612, 0.63),
    'e': (0.583, 0.596),
    'f': (0.37, 0.398),
    'g': (0.613, 0.632),
    'h': (0.591, 0.623),
    'i': (0.242, 0.271),
    'j': (0.242, 0.271),
    'k': (0.549, 0.58),
    'l': (0.242, 0.271),
    'm': (0.876, 0.913),
    'n': (0.591, 0.623),
    'o': (0.6, 0.613),
    'p': (0.612, 0.63),
    'q': (0.612, 0.63),
    'r': (0.376, 0.407),
    's': (0.528, 0.56),
    't': (0.327, 0.366),
    'u': (0.591, 0.623),
    'v': (0.562, 0.6),
    'w': (0.818, 0.85),
    'x': (0.546, 0.58),
    'y': (0.562, 0.602),
    'z': (0.552, 0.573),
    '{': (0.426, 0.469),
    '|': (0.333, 0.372),
    '}': (0.426, 0.469),
    '~': (0.662, 0.679),
    '₀': (0.459, 0.496),
    '₁': (0.304, 0.333),
    '₂': (0.442, 0.46),
    '₃': (0.446, 0.472),
    '₄': (0.46, 0.487),
    '₅': (0.44, 0.474),
    '₆': (0.444, 0.475),
    '₇': (0.406, 0.424),
    '₈': (0.45, 0.481),
    '₉': (0.444, 0.475),
    '⁰': (0.459, 0.496),
    '¹': (0.304, 0.333),
    '²': (0.442, 0.46),
    '³': (0.446, 0.472),
    '⁴': (0.46, 0.487),
    '⁵': (0.44, 0.474),
    '⁶': (0.444, 0.475),
    '⁷': (0.406, 0.424),
    '⁸': (0.45, 0.481),
    '⁹': (0.444, 0.475),
    'ⁿ': (0.435, 0.462),
    'ᵗ': (0.245, 0.275),
    '⁺': (0.429, 0.47),
    '⁻': (0.429, 0.471),
    '→': (0.954, 0.954),
    '←': (0.954, 0.954),
    '≤': (0.662, 0.679),
    '≥': (0.662, 0.679),
    '≠': (0.662, 0.679),
    '×': (0.662, 0.679),
    '•': (0.562, 0.474),
    '–': (0.5, 0.5),
    '—': (1.0, 1.0),
    '’': (0.261, 0.311),
    '“': (0.44, 0.54),
    '”': (0.44, 0.532),
    '…': (0.864, 1.002),
    '°': (0.456, 0.459),
}


def text_width(text: str, size: float, bold: bool = False) -> float:
    """Rendered width in Inter from measured per-character advances."""
    column = 1 if bold else 0
    return size * sum(_INTER_ADVANCE.get(ch, (0.6, 0.63))[column] for ch in str(text))


def fit_lines(text: str, size: float, max_width: float, max_lines: int,
              min_size: float = 16.0, bold: bool = False) -> Tuple[List[str], float]:
    """Wrap ``text`` into at most ``max_lines`` lines, shrinking if needed."""
    words = str(text).split()
    if not words:
        return [], size
    current = size
    while True:
        lines: List[str] = []
        line = ""
        for word in words:
            candidate = (line + " " + word).strip()
            if text_width(candidate, current, bold) <= max_width or not line:
                line = candidate
            else:
                lines.append(line)
                line = word
        if line:
            lines.append(line)
        too_wide = any(text_width(item, current, bold) > max_width for item in lines)
        if (len(lines) <= max_lines and not too_wide) or current <= min_size:
            if len(lines) > max_lines:
                kept = lines[:max_lines]
                kept[-1] = _short(" ".join(lines[max_lines - 1:]), max(4, int(max_width / (current * 0.56))))
                lines = kept
            return lines, current
        current = max(min_size, current - 1.5)


def _anchor_words(*texts: Any) -> List[str]:
    words: List[str] = []
    for text in texts:
        for token in re.findall(r"[A-Za-z][A-Za-z0-9'\-]{2,}", str(text or "")):
            low = token.lower()
            if low not in _STOP and low not in words:
                words.append(low)
    return words[:3]


# ---------------------------------------------------------------------------
# storyboard validation
# ---------------------------------------------------------------------------

def _beat(value: Any) -> str:
    text = str(value or "").strip()
    if re.fullmatch(r"\d{1,2}", text):
        return f"beat_{int(text)}"
    return text[:64]


def _number(value: Any) -> Optional[float]:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.search(r"-?\d+(?:[.,]\d+)*", str(value or ""))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def _refs(values: Any) -> List[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(
        str(value).strip().upper() for value in values[:20]
        if re.fullmatch(r"[EF]\d{1,2}", str(value).strip(), flags=re.I)
    ))


_AT = {"top-left", "top", "top-right", "left", "center", "right", "bottom-left", "bottom", "bottom-right"}
_AT_ALIASES = {"middle": "center", "centre": "center", "sky": "top", "above": "top", "up": "top",
               "ground": "bottom", "below": "bottom", "down": "bottom", "upper-left": "top-left",
               "upper-right": "top-right", "lower-left": "bottom-left", "lower-right": "bottom-right",
               "far-left": "left", "far-right": "right"}
_SETTING_ALIASES = {
    "outdoor": "land", "outdoors": "land", "nature": "land", "field": "land", "farm": "land",
    "landscape": "land", "earth": "land", "ground": "land", "ocean": "water", "sea": "water",
    "river": "water", "underwater": "water", "lake": "water", "night": "space", "universe": "space",
    "sky_night": "space", "body": "cell", "blood": "cell", "inside": "cell", "microscopic": "cell",
    "street": "city", "town": "city", "urban": "city", "office": "room", "lab": "room",
    "kitchen": "room", "home": "room", "indoor": "room", "indoors": "room", "classroom": "room",
    "factory": "room", "digital": "tech", "computer": "tech", "network": "tech", "internet": "tech",
    "cyber": "tech", "data": "tech", "none": "plain", "abstract": "plain", "white": "plain",
}
_ACTION_ALIASES = {
    "arrow": "connect", "line": "connect", "link": "connect", "causes": "connect", "leads": "connect",
    "leads_to": "connect", "relation": "connect", "travel": "send", "carry": "send", "transmit": "send",
    "deliver": "send", "message": "send", "go": "move", "stream": "flow", "emit": "flow", "absorb": "flow",
    "release": "flow", "pour": "flow", "change": "become", "transform": "become", "morph": "become",
    "turn_into": "become", "becomes": "become", "convert": "become", "expand": "grow", "increase": "grow",
    "rise": "grow", "decrease": "shrink", "reduce": "shrink", "fall": "shrink", "rotate": "spin",
    "turn": "spin", "circle": "orbit", "revolve": "orbit", "emphasize": "highlight", "focus": "zoom",
    "vibrate": "shake", "jiggle": "shake", "heat": "shake", "prevent": "block", "stop": "block",
    "inhibit": "block", "reject": "block", "disappear": "vanish", "remove": "vanish", "delete": "vanish",
    "show": "appear", "enter": "appear", "combine": "merge", "join": "merge", "divide": "split",
}


def _at(value: Any) -> str:
    text = re.sub(r"[\s_]+", "-", str(value or "").strip().lower())
    text = _AT_ALIASES.get(text, text)
    return text if text in _AT else ""


def _ids(value: Any) -> List[str]:
    values = value if isinstance(value, list) else [value]
    return [slug for slug in (_slug(v, "") for v in values[:4]) if slug]


def sanitize_storyboard(raw: Any) -> Dict[str, Any]:
    """Validate a model storyboard without spending tokens on JSON repair."""
    if not isinstance(raw, dict):
        return {}
    view = str(raw.get("view") or raw.get("layout") or "stage").strip().lower()
    arrange = ARRANGEMENTS.get(view, "")
    if arrange:
        view = "stage"
    view = {"bar": "chart", "graph": "chart", "formula": "equation", "geo": "map",
            "program": "code", "messages": "sequence", "scene": "stage"}.get(view, view)
    if view not in VIEWS:
        view = "stage"
    arrange = ARRANGEMENTS.get(str(raw.get("arrange", "")).strip().lower(), arrange)
    setting = str(raw.get("setting", "plain")).strip().lower().replace(" ", "_")
    setting = _SETTING_ALIASES.get(setting, setting)
    if setting not in SETTINGS:
        setting = "plain"

    items: List[Dict[str, Any]] = []
    seen = set()
    for index, item in enumerate(raw.get("actors") or raw.get("items") or []):
        if not isinstance(item, dict):
            continue
        label = _short(rich_text(item.get("label") or item.get("name")), 36)
        if not label:
            continue
        item_id = _slug(item.get("id") or label, f"item_{index + 1}")
        if item_id in seen:
            item_id = f"{item_id}_{index + 1}"
        seen.add(item_id)
        size = str(item.get("size", "")).strip().lower()
        size = {"hero": "l", "large": "l", "big": "l", "medium": "m", "small": "s"}.get(size, size)
        line = _number(item.get("line"))
        items.append({
            "id": item_id,
            "label": label,
            "detail": _short(rich_text(item.get("detail")), 48),
            "obj": _short(item.get("obj") or item.get("icon") or item.get("object") or label, 40),
            "cat": _short(item.get("cat") or item.get("category"), 20),
            "at": _at(item.get("at")),
            "size": size if size in {"l", "m", "s"} else "",
            "value": _short(rich_text(item.get("value")), 20),
            "when": _short(rich_text(item.get("when")), 24),
            "place": _short(item.get("place"), 40),
            "group": _short(item.get("group"), 24),
            "emphasis": bool(item.get("emphasis", False)) or size == "l",
            "line": int(line) if line is not None and 0 < line < 40 else 0,
            "beat": _beat(item.get("beat") or item.get("beat_id")),
            "semantic_refs": _refs(item.get("semantic_refs") or item.get("refs")),
        })
        if len(items) >= MAX_ITEMS:
            break

    relations: List[Dict[str, Any]] = []
    for relation in raw.get("actions") or raw.get("relations") or []:
        if not isinstance(relation, dict):
            continue
        do = re.sub(r"[\s\-]+", "_", str(relation.get("do") or relation.get("action")
                                         or relation.get("kind") or "connect").strip().lower())
        do = _ACTION_ALIASES.get(do, do)
        if do not in ACTIONS:
            do = "connect"
        sources = _ids(relation.get("from") or relation.get("who") or relation.get("actor")
                       or relation.get("on") or relation.get("target"))
        targets = _ids(relation.get("to") or relation.get("into") or relation.get("around"))
        sources = [s for s in sources if s in seen]
        targets = [t for t in targets if t in seen and t not in sources]
        needs_target = do in {"flow", "send", "connect", "move", "become", "block", "orbit", "split", "merge"}
        if not sources or (needs_target and not targets):
            continue
        relations.append({
            "do": do,
            "from": sources[0],
            "sources": sources,
            "to": targets[0] if targets else "",
            "targets": targets,
            "obj": _short(relation.get("obj") or relation.get("what") or relation.get("icon"), 32),
            "label": _short(rich_text(relation.get("label")), 28),
            "value": _short(rich_text(relation.get("value")), 20),
            "beat": _beat(relation.get("beat") or relation.get("beat_id")),
            "semantic_refs": _refs(relation.get("semantic_refs") or relation.get("refs")),
        })
        if len(relations) >= MAX_RELATIONS:
            break

    if not items:
        return {}
    takeaway = raw.get("takeaway")
    if isinstance(takeaway, str):
        takeaway = {"text": takeaway}
    takeaway = takeaway if isinstance(takeaway, dict) else {}
    chart = raw.get("chart") if isinstance(raw.get("chart"), dict) else {}
    chart_type = str(chart.get("type", "bar")).strip().lower()
    code = raw.get("code") if isinstance(raw.get("code"), dict) else {}
    code_lines = [str(line).rstrip()[:56] for line in (code.get("lines") or [])
                  if isinstance(line, str)][:10]
    equation = _short(rich_text(raw.get("equation")), 48)
    # A view is kept only when its own data is present; otherwise the
    # universal stage shows the same actors and actions.
    if view == "chart" and sum(_number(item["value"]) is not None for item in items) < 2:
        view = "stage"
    if view == "code" and not code_lines:
        view = "stage"
    if view == "equation" and not equation:
        view = "stage"
    if view == "stage" and len(items) >= 2:
        # Actors that are real places tell their story better on a map.
        from illustration_library import resolve_places
        located = sum(1 for item in items if resolve_places([item["place"] or item["label"]]))
        if located >= 2 and located * 2 >= len(items):
            view = "map"
    if view == "map":
        from illustration_library import resolve_places
        if not resolve_places([item["place"] or item["label"] for item in items]
                              + [item["detail"] for item in items if item["detail"]]):
            view = "stage"
    if view == "sequence" and (len(items) < 2 or not relations):
        view = "stage"
    return {
        "title": _short(rich_text(raw.get("title")), 60),
        "view": view,
        "layout": view if view != "stage" else (arrange or "stage"),
        "arrange": arrange,
        "setting": setting,
        "items": items,
        "relations": relations,
        "equation": equation,
        "chart": {
            "type": chart_type if chart_type in {"bar", "line", "pie"} else "bar",
            "unit": _short(chart.get("unit"), 12),
            "y_label": _short(chart.get("y_label"), 32),
        },
        "code": {"lines": code_lines},
        "takeaway": {
            "text": _short(rich_text(takeaway.get("text")), 70),
            "beat": _beat(takeaway.get("beat") or takeaway.get("beat_id")),
        },
    }


def has_storyboard(plan: Dict[str, Any]) -> bool:
    return isinstance(plan, dict) and bool(sanitize_storyboard(plan.get("storyboard")))


# ---------------------------------------------------------------------------
# scene builder
# ---------------------------------------------------------------------------

# Same capacity as visual_engine.MAX_ELEMENTS (checked by a test).
ELEMENT_BUDGET = 64

STAGE = (56.0, 124.0, 1224.0, 640.0)      # x0, y0, x1, y1 of the acting area
SIZES = {"l": 232.0, "m": 176.0, "s": 132.0}
PAPER = "#F8FAFC"
SETTING_STYLE = {
    # setting: (background, title ink, route ink)
    "plain": ("#F8FAFC", INK, "#94A3B8"),
    "sky": ("#E0F2FE", INK, "#64748B"),
    "land": ("#E0F2FE", INK, "#64748B"),
    "water": ("#E0F2FE", INK, "#64748B"),
    "space": ("#0B1026", "#F8FAFC", "#94A3B8"),
    "cell": ("#FFF5F5", INK, "#94A3B8"),
    "city": ("#EEF2FF", INK, "#64748B"),
    "room": ("#FAF7F2", INK, "#94A3B8"),
    "tech": ("#F1F5F9", INK, "#94A3B8"),
}


class _Scene:
    def __init__(self, setting: str = "plain", lean: bool = False) -> None:
        # lean drops purely decorative marks (backdrop props, halos, details)
        # so a dense scene stays inside ELEMENT_BUDGET.
        self.lean = lean
        self.setting = setting
        self.elements: List[Dict[str, Any]] = []
        self.anims: List[Dict[str, Any]] = []
        self._ids = set()
        self.boxes: Dict[str, Tuple[float, float, float]] = {}   # actor -> (cx, cy, size)
        self.parts: Dict[str, List[str]] = {}                    # actor -> element ids
        self.asset_of: Dict[str, str] = {}                       # actor -> asset element id
        self.assets_used: Dict[str, Tuple[str, str]] = {}
        self.label_boxes: List[Tuple[float, float, float, float]] = []
        self.after: List[Any] = []   # steps that must follow the entrances
        self.moving: set = set()      # actors whose position changes (no fixed halo)

    def add(self, element: Dict[str, Any], layer: int) -> str:
        base = element.get("id") or element["type"]
        element_id = base
        n = 2
        while element_id in self._ids:
            element_id = f"{base}_{n}"
            n += 1
        self._ids.add(element_id)
        element["id"] = element_id
        element["layer"] = layer
        self.elements.append(element)
        return element_id

    def animate(self, element_id: str, kind: str, duration: float, beat: str,
                group: str, offset: float = 0.0, words: Optional[List[str]] = None,
                fx: Optional[Dict[str, Any]] = None, **extra: float) -> None:
        entry: Dict[str, Any] = {"id": element_id, "a": kind, "d": round(duration, 3),
                                 "g": group, "o": round(offset, 3)}
        if beat:
            entry["beat_id"] = beat
        if words:
            entry["w"] = words
        if fx:
            entry["fx"] = fx
        entry.update({key: round(float(value), 2) for key, value in extra.items()})
        self.anims.append(entry)

    # -- primitives ---------------------------------------------------------

    def text(self, eid: str, x: float, y: float, lines: List[str], size: float,
             fill: str = INK, weight: str = "normal", align: str = "center",
             layer: int = 4, refs: Optional[List[str]] = None, owner: str = "",
             font: str = FONT) -> str:
        element = {
            "type": "text", "id": eid, "x": round(x, 1), "y": round(y, 1),
            "text": "\n".join(lines), "font_size": round(size, 1), "font_weight": weight,
            "align": align, "fill": fill, "__max_chars": 120,
            "__max_lines": max(1, len(lines)), "__font_family": font,
        }
        if size < 18:
            element["font_size"] = max(16.0, round(size, 1))
            element["minor_annotation"] = True
        if refs:
            element["semantic_refs"] = refs
        if owner:
            element["owner_id"] = owner
        return self.add(element, layer)

    def rect(self, eid: str, x: float, y: float, w: float, h: float, fill: str,
             stroke: str = "none", stroke_width: float = 0, rx: float = 0, layer: int = 2,
             opacity: float = 1.0, refs: Optional[List[str]] = None, dash: str = "") -> str:
        element = {"type": "rect", "id": eid, "x": round(x, 1), "y": round(y, 1),
                   "width": round(w, 1), "height": round(h, 1), "rx": round(rx, 1),
                   "fill": fill, "stroke": stroke, "stroke_width": stroke_width}
        if opacity < 1:
            element["opacity"] = round(opacity, 3)
        if refs:
            element["semantic_refs"] = refs
        if dash:
            element["dash"] = dash
        return self.add(element, layer)

    def circle(self, eid: str, cx: float, cy: float, r: float, fill: str, stroke: str = "none",
               stroke_width: float = 0, layer: int = 2, opacity: float = 1.0) -> str:
        element = {"type": "circle", "id": eid, "x": round(cx, 1), "y": round(cy, 1),
                   "radius": round(r, 1), "fill": fill, "stroke": stroke, "stroke_width": stroke_width}
        if opacity < 1:
            element["opacity"] = round(opacity, 3)
        return self.add(element, layer)

    def path(self, eid: str, d: str, fill: str = "none", stroke: str = LINE, stroke_width: float = 3,
             layer: int = 1, opacity: float = 1.0, dash: str = "", refs: Optional[List[str]] = None,
             length: float = 0.0) -> str:
        element = {"type": "path", "id": eid, "d": d, "fill": fill, "stroke": stroke,
                   "stroke_width": stroke_width, "__linecap": "round"}
        if opacity < 1:
            element["opacity"] = round(opacity, 3)
        if dash:
            element["dash"] = dash
        if refs:
            element["semantic_refs"] = refs
        if length:
            element["__length"] = round(length, 1)
        return self.add(element, layer)

    def illustration(self, eid: str, item: Dict[str, Any], cx: float, cy: float, size: float,
                     layer: int = 3) -> str:
        from illustration_library import resolve
        name, how = resolve(item.get("obj") or item.get("label", ""), item.get("cat", ""),
                            item.get("label", ""))
        self.assets_used[eid] = (name, how)
        element = {"type": "icon", "id": eid, "query": _short(item.get("label") or item.get("obj"), 60),
                   "__asset": name, "x": round(cx, 1), "y": round(cy, 1),
                   "width": round(size, 1), "height": round(size, 1)}
        if item.get("semantic_refs"):
            element["semantic_refs"] = item["semantic_refs"]
        return self.add(element, layer)

    def callout(self, eid: str, cx: float, top: float, text: str, size: float = 20.0,
                fill: str = "#FFFFFF", ink: str = INK, owner: str = "", max_width: float = 250.0,
                refs: Optional[List[str]] = None) -> Tuple[List[str], float, float]:
        """A label pill whose top edge is at ``top``; returns ids, width, height."""
        lines, size = fit_lines(text, size, max_width, 2, 16, True)
        w = max(text_width(line, size, True) for line in lines) + 28
        h = len(lines) * size * 1.2 + 14
        plate = self.rect(f"{eid}_pill", cx - w / 2, top, w, h, fill, "#E2E8F0" if fill == "#FFFFFF" else "none",
                          1.2 if fill == "#FFFFFF" else 0, rx=min(18.0, h / 2), layer=4, refs=refs)
        label = self.text(f"{eid}_text", cx, top + 7 + size * 0.95, lines, size, ink, "700",
                          layer=5, owner=owner or plate)
        return [plate, label], w, h

    def finish(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        order = sorted(range(len(self.elements)), key=lambda i: self.elements[i]["layer"])
        elements = [self.elements[i] for i in order]
        index = {element["id"]: i for i, element in enumerate(elements)}
        animations = []
        for entry in self.anims:
            e = index.get(entry.pop("id"))
            if e is None:
                continue
            entry["e"] = e
            entry["t"] = 0.0
            animations.append(entry)
        return elements, animations


def _accent(index: int) -> Tuple[str, str]:
    return ACCENTS[index % len(ACCENTS)]


def _words_of(*texts: Any) -> List[str]:
    return _anchor_words(*texts)


# ---------------------------------------------------------------------------
# settings: a few large background shapes so a scene is a place, not a slide
# ---------------------------------------------------------------------------

def _setting(scene: _Scene, beat: str) -> None:
    w, h = float(CANVAS_WIDTH), float(CANVAS_HEIGHT)
    background, _, _ = SETTING_STYLE[scene.setting]
    bg = scene.rect("bg", 0, 0, w, h, background, layer=0)
    # The camera breathes over every compiled scene: a slow push-in keeps
    # the frame alive between narration events.
    scene.animate(bg, "camera", 1.0, beat, "camera", 0.0)
    s = scene.setting
    if s in {"land", "city"}:
        scene.path("hill_back", f"M0 {h - 150} C {w * 0.25} {h - 210} {w * 0.55} {h - 120} {w} {h - 175} "
                   f"L {w} {h} L 0 {h} Z", fill="#BBF7D0" if s == "land" else "#E2E8F0", stroke="none",
                   stroke_width=0, layer=0)
        scene.path("hill_front", f"M0 {h - 85} C {w * 0.3} {h - 120} {w * 0.7} {h - 60} {w} {h - 100} "
                   f"L {w} {h} L 0 {h} Z", fill="#86EFAC" if s == "land" else "#CBD5E1", stroke="none",
                   stroke_width=0, layer=0)
    if s in {"sky", "land", "city"} and not scene.lean:
        for k, (cx, cy, rx) in enumerate(((w * 0.70, 92.0, 70.0), (w * 0.30, 70.0, 52.0))):
            cloud = scene.add({"type": "ellipse", "id": f"cloud_{k}", "x": cx, "y": cy, "rx": rx, "ry": rx * 0.36,
                               "fill": "#FFFFFF", "stroke": "none", "stroke_width": 0, "opacity": 0.85}, 0)
            scene.animate(cloud, "sway", 1.0, beat, "camera", 0.0, fx={"amp": 26.0 + 10 * k, "period": 11.0 + 4 * k})
    if s == "water":
        scene.path("water_body", f"M0 {h - 170} C {w * 0.2} {h - 190} {w * 0.4} {h - 150} {w * 0.6} {h - 170} "
                   f"S {w * 0.85} {h - 190} {w} {h - 170} L {w} {h} L 0 {h} Z", fill="#BAE6FD", stroke="#7DD3FC",
                   stroke_width=4, layer=0)
    if s == "space" and not scene.lean:
        stars = " ".join(f"M{x:.0f} {y:.0f}h0.1" for x, y in
                         ((90, 160), (240, 610), (420, 120), (610, 660), (820, 140), (980, 600),
                          (1160, 210), (1210, 520), (60, 470), (700, 95), (1090, 380), (330, 400)))
        star = scene.path("stars", stars, stroke="#E2E8F0", stroke_width=5, layer=0)
        scene.animate(star, "twinkle", 1.0, beat, "camera", 0.0, fx={"period": 3.2})
    if s == "cell":
        # Neighbouring cells at the edges frame the stage without crossing it.
        for k, (cx, cy, r) in enumerate(((-110.0, h * 0.62, 300.0), (w + 90.0, h * 0.3, 260.0))):
            blob = scene.circle(f"cell_{k}", cx, cy, r, "#FFE4E6", "#FECDD3", 10, layer=0, opacity=0.8)
            scene.animate(blob, "sway", 1.0, beat, "camera", 0.0, fx={"amp": 10.0, "period": 11.0 + 4 * k})
        if not scene.lean:
            for k, (x, y) in enumerate(((w * 0.36, h - 40.0), (w * 0.7, 108.0), (w * 0.93, h - 70.0))):
                dot = scene.circle(f"vesicle_{k}", x, y, 9, "#FDA4AF", layer=0, opacity=0.6)
                scene.animate(dot, "twinkle", 1.0, beat, "camera", 0.0, fx={"period": 3.0 + k})
    if s == "room":
        scene.rect("floor", 0, h - 120, w, 120, "#EADBC8", layer=0)
        scene.rect("floor_edge", 0, h - 124, w, 6, "#D6C2A8", layer=0)
    if s in {"plain", "tech"} and not scene.lean:
        for k, (cx, cy, r, color) in enumerate(((140.0, h - 90.0, 260.0, "#E0E7FF"),
                                                (w - 120.0, 150.0, 200.0, "#E0F2FE"))):
            blob = scene.circle(f"ambient_{k}", cx, cy, r, color, layer=0, opacity=0.6)
            scene.animate(blob, "sway", 1.0, beat, "camera", 0.0, fx={"amp": 18.0, "period": 13.0 + 5 * k})
    if s == "tech":
        grid = " ".join(f"M{x} 0V{h}" for x in range(80, int(w), 80)) + " " + \
            " ".join(f"M0 {y}H{w}" for y in range(80, int(h), 80))
        scene.path("grid", grid, stroke="#E2E8F0", stroke_width=1.2, layer=0)


def _title(scene: _Scene, board: Dict[str, Any], beat: str) -> None:
    if not board.get("title"):
        return
    ink = SETTING_STYLE[scene.setting][1]
    lines, size = fit_lines(board["title"], 32, CANVAS_WIDTH - 2 * MARGIN - 40, 1, 22, True)
    bar = scene.rect("title_bar", MARGIN, 52, 8, 40, ACCENTS[0][0], rx=4, layer=4)
    title = scene.text("title", MARGIN + 24, 52 + 20 + size * 0.36, lines, size, ink, "800", "left", layer=5)
    scene.animate(bar, "grow", 0.4, beat, "title", 0.0)
    scene.animate(title, "wipe", 0.55, beat, "title", 0.05)


def _takeaway(scene: _Scene, board: Dict[str, Any], last_beat: str) -> None:
    takeaway = board.get("takeaway") or {}
    if not takeaway.get("text"):
        return
    lines, size = fit_lines(takeaway["text"], 22, 900, 1, 17, True)
    w = text_width(lines[0], size, True) + 48
    y = CANVAS_HEIGHT - 40
    pill = scene.rect("takeaway", CANVAS_WIDTH / 2 - w / 2, y - 24, w, 48, INK, rx=24, layer=4)
    text = scene.text("takeaway_text", CANVAS_WIDTH / 2, y + size * 0.36, lines, size, "#FFFFFF", "700",
                      layer=5, owner=pill)
    beat = last_beat or takeaway.get("beat")   # a conclusion lands once the picture is complete
    # No word anchors: the conclusion follows every other group of its beat
    # instead of jumping to the first time one of its words is spoken.
    scene.animate(pill, "pop", 0.45, beat, "takeaway", 0.0, [])
    scene.animate(text, "fade", 0.4, beat, "takeaway", 0.12, [])


# ---------------------------------------------------------------------------
# stage: actors placed in a scene
# ---------------------------------------------------------------------------

ANCHORS = {"top-left": (0.13, 0.17), "top": (0.5, 0.15), "top-right": (0.87, 0.17),
           "left": (0.13, 0.52), "center": (0.5, 0.5), "right": (0.87, 0.52),
           "bottom-left": (0.13, 0.84), "bottom": (0.5, 0.84), "bottom-right": (0.87, 0.84)}
_ANCHOR_ORDER = ["left", "right", "center", "top-left", "top-right", "bottom-left",
                 "bottom-right", "top", "bottom"]


def _stage_point(fx: float, fy: float) -> Tuple[float, float]:
    x0, y0, x1, y1 = STAGE
    return x0 + (x1 - x0) * fx, y0 + (y1 - y0) * fy


def _footprint(cx: float, cy: float, size: float, item: Dict[str, Any]) -> Tuple[float, float, float, float]:
    """Box of an actor with its callout (label below the illustration)."""
    label_w = min(260.0, max(text_width(item["label"], 20, True) + 30, size * 0.8))
    w = max(size, label_w)
    extra = 46 + (24 if item.get("detail") else 0)
    return cx - w / 2, cy - size / 2, cx + w / 2, cy + size / 2 + extra


def _overlap(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float], pad: float = 14) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def _fit_inside(cx: float, cy: float, size: float, item: Dict[str, Any]) -> Tuple[float, float]:
    x0, y0, x1, y1 = STAGE
    box = _footprint(cx, cy, size, item)
    dx = max(0.0, x0 - box[0]) - max(0.0, box[2] - x1)
    dy = max(0.0, y0 - box[1]) - max(0.0, box[3] - y1)
    return cx + dx, cy + dy


def _graph_order(ids: List[str], relations: List[Dict[str, Any]]) -> Tuple[str, List[str], str]:
    """(arrangement, ordered ids, hub) inferred from the actions graph."""
    edges = []
    for relation in relations:
        if relation["do"] in {"flow", "send", "connect", "move", "block"}:
            edges += [(relation["from"], t) for t in relation["targets"]]
        elif relation["do"] == "split":
            edges += [(relation["from"], t) for t in relation["targets"]]
        elif relation["do"] == "merge":
            edges += [(s, relation["to"]) for s in relation["sources"]]
    edges = [(a, b) for a, b in edges if a in ids and b in ids]
    degree = {i: 0 for i in ids}
    succ: Dict[str, List[str]] = {i: [] for i in ids}
    for a, b in edges:
        degree[a] += 1
        degree[b] += 1
        succ[a].append(b)
    # A loop that returns to its start over 3+ actors is a cycle.
    for start in ids:
        path, node = [start], start
        while succ[node]:
            node = succ[node][0]
            if node == start and len(path) >= 3:
                return "ring", path + [i for i in ids if i not in path], ""
            if node in path:
                break
            path.append(node)
    hub = max(ids, key=lambda i: degree[i]) if ids else ""
    if hub and degree[hub] >= 3 and len(ids) >= 4 and degree[hub] >= len(ids) - 1:
        return "hub", [hub] + [i for i in ids if i != hub], hub
    # Chain order: sources first (Kahn), ties keep the authored order.
    incoming = {i: 0 for i in ids}
    for _, b in edges:
        incoming[b] += 1
    order, ready = [], [i for i in ids if incoming[i] == 0]
    remaining = dict(incoming)
    while ready:
        node = ready.pop(0)
        order.append(node)
        for nxt in succ[node]:
            remaining[nxt] -= 1
            if remaining[nxt] == 0:
                ready.append(nxt)
        ready.sort(key=ids.index)
    order += [i for i in ids if i not in order]
    return "chain", order, ""


def _arrangement_points(arrange: str, n: int) -> List[Tuple[float, float]]:
    if arrange == "ring":
        return [(0.5 + 0.34 * math.cos(-math.pi / 2 + 2 * math.pi * k / n),
                 0.47 + 0.36 * math.sin(-math.pi / 2 + 2 * math.pi * k / n)) for k in range(n)]
    if arrange == "hub":
        pts = [(0.5, 0.46)]
        m = n - 1
        for k in range(m):
            a = math.pi + 2 * math.pi * k / max(1, m) + (math.pi / m if m % 2 else 0.0)
            pts.append((0.5 + 0.37 * math.cos(a), 0.46 + 0.34 * math.sin(a)))
        return pts
    if n <= 4:
        xs = [0.5] if n == 1 else [0.1 + 0.8 * k / (n - 1) for k in range(n)]
        lift = [0.0, -0.08, 0.04, -0.05][:n] if n >= 3 else [0.0] * n
        return [(x, 0.44 + dy) for x, dy in zip(xs, lift)]
    top = (n + 1) // 2
    bottom = n - top
    pts = [(0.1 + 0.8 * k / max(1, top - 1), 0.18) for k in range(top)]
    # snake: the second row runs back so consecutive steps stay neighbours
    pts += [(0.9 - 0.8 * k / max(1, bottom - 1) if bottom > 1 else 0.5, 0.72) for k in range(bottom)]
    return pts


def _place_stage(scene: _Scene, board: Dict[str, Any]) -> None:
    items = board["items"]
    by_id = {item["id"]: item for item in items}
    relations = board["relations"]
    derived = set()      # actors that appear at another actor's place
    for relation in relations:
        if relation["do"] == "become":
            derived.update(t for t in relation["targets"])
        if relation["do"] == "orbit":
            derived.add(relation["from"])
    slotted = [item["id"] for item in items if item["id"] not in derived]
    n = len(slotted)
    # Few actors get big hero illustrations; a crowded scene scales down.
    base = 280.0 if n <= 2 else (210.0 if n == 3 else (172.0 if n <= 5 else 132.0))
    hero = min(300.0, base * 1.28)
    small = base * 0.72

    def size_of(item: Dict[str, Any]) -> float:
        if item["size"] == "l" or item["emphasis"]:
            return hero
        if item["size"] == "s":
            return small
        return base

    placed: List[Tuple[float, float, float, float]] = []
    explicit = [i for i in slotted if by_id[i]["at"]]
    arrange = board.get("arrange") or ""
    if len(explicit) >= max(1, math.ceil(n * 0.6)):
        targets = {}
        used = set()
        for actor in explicit:
            anchor = by_id[actor]["at"]
            if anchor in used:
                anchor = next((a for a in _ANCHOR_ORDER if a not in used), anchor)
            used.add(anchor)
            targets[actor] = ANCHORS[anchor]
        for actor in slotted:
            if actor not in targets:
                anchor = next((a for a in _ANCHOR_ORDER if a not in used), "center")
                used.add(anchor)
                targets[actor] = ANCHORS[anchor]
        ordered = slotted
        points = [targets[a] for a in ordered]
    else:
        inferred, ordered, _ = _graph_order(slotted, relations)
        if arrange == "split":
            groups = [g for g in dict.fromkeys(by_id[a]["group"] for a in slotted) if g][:2]
            if not groups:
                groups = [""]
            left = [a for a in slotted if by_id[a]["group"] == groups[0]]
            right = [a for a in slotted if len(groups) > 1 and by_id[a]["group"] == groups[1]]
            middle = [a for a in slotted if a not in left and a not in right]
            if len(groups) == 1:
                half = (len(middle) + 1) // 2
                right, middle = middle[:half], middle[half:]

            def column(fx: float, members: List[str]) -> List[Tuple[float, float]]:
                if len(members) == 1:
                    return [(fx, 0.45)]
                return [(fx, 0.2 + 0.6 * k / (len(members) - 1)) for k in range(len(members))]

            ordered = left + middle + right
            points = column(0.2, left) + column(0.5, middle) + column(0.8, right)
            if len(groups) == 2 and not middle:
                scene.path("divider", f"M{CANVAS_WIDTH / 2} {STAGE[1] + 10} V{STAGE[3] - 10}",
                           stroke="#CBD5E1", stroke_width=3, dash="10 12", layer=1)
            if len(groups) == 2:
                for side, name in zip((0.2, 0.8), groups):
                    if name:
                        x, _ = _stage_point(side, 0)
                        scene.text(f"group_{_slug(name, 'g')}", x, STAGE[1] + 6, [name], 22,
                                   ACCENTS[0][0] if side < 0.5 else ACCENTS[2][0], "800", layer=4)
        elif arrange == "tree" and ordered:
            roots = ordered[:1]
            rest = ordered[1:]
            points = [(0.5, 0.12)] + [(0.1 + 0.8 * k / max(1, len(rest) - 1) if len(rest) > 1 else 0.5, 0.66)
                                      for k in range(len(rest))]
            ordered = roots + rest
        else:
            arrangement = arrange if arrange in {"ring", "hub", "chain", "row"} else inferred
            if arrangement == "hub" and inferred != "hub":
                hub = next((a for a in slotted if by_id[a]["emphasis"]), slotted[0])
                ordered = [hub] + [a for a in slotted if a != hub]
            points = _arrangement_points("chain" if arrangement == "row" else arrangement, n)
    for actor, (fx, fy) in zip(ordered, points):
        item = by_id[actor]
        size = size_of(item)
        cx, cy = _fit_inside(*_stage_point(fx, fy), size, item)
        for _ in range(3):
            box = _footprint(cx, cy, size, item)
            if not any(_overlap(box, other) for other in placed):
                break
            size = max(SIZES["s"] * 0.85, size * 0.82)
            cx, cy = _fit_inside(*_stage_point(fx, fy), size, item)
        placed.append(_footprint(cx, cy, size, item))
        scene.boxes[actor] = (cx, cy, size)
    for relation in relations:
        if relation["do"] == "become":
            source = scene.boxes.get(relation["from"])
            for target in relation["targets"]:
                if source and target not in scene.boxes:
                    scene.boxes[target] = source
        if relation["do"] == "orbit":
            # An orbiter circles close to its centre so the whole path stays on screen.
            center = scene.boxes.get(relation["to"])
            if center:
                size = min(SIZES["s"] * 0.8, center[2] * 0.6)
                room = min(center[0], CANVAS_WIDTH - center[0], center[1] - 90, CANVAS_HEIGHT - center[1]) - size / 2 - 8
                radius = max(center[2] * 0.35, min(center[2] / 2 + size / 2 + 34, room))
                scene.boxes[relation["from"]] = (center[0] + radius, center[1], size)
                scene.moving.add(relation["from"])
        if relation["do"] in {"move", "become", "vanish"}:
            scene.moving.add(relation["from"])
    for item in items:   # anything still unplaced (defensive: invalid graph)
        if item["id"] not in scene.boxes:
            scene.boxes[item["id"]] = (*_stage_point(0.5, 0.5), SIZES["s"])


def _draw_actor(scene: _Scene, item: Dict[str, Any], index: int, layer: int = 3) -> None:
    cx, cy, size = scene.boxes[item["id"]]
    accent, tint = _accent(index)
    ids: List[str] = []
    if item["emphasis"] and not scene.lean:
        halo = scene.circle(f"{item['id']}_halo", cx, cy, size * 0.6, tint, layer=1, opacity=0.9)
        ids.append(halo)
    asset = scene.illustration(f"{item['id']}_art", item, cx, cy, size, layer)
    scene.asset_of[item["id"]] = asset
    ids.append(asset)
    callout, _, h = scene.callout(item["id"], cx, cy + size / 2 + 8, item["label"],
                                  20 if size >= SIZES["m"] else 18, owner=asset,
                                  refs=item.get("semantic_refs"))
    ids += callout
    if item.get("detail") and not scene.lean:
        lines, dsize = fit_lines(item["detail"], 17, 250, 1, 16)
        ids.append(scene.text(f"{item['id']}_detail", cx, cy + size / 2 + 8 + h + 20, lines, dsize,
                              SETTING_STYLE[scene.setting][1] if scene.setting == "space" else MUTED,
                              "600", owner=asset))
    if item.get("value"):
        vx, vy = cx + size * 0.42, cy - size * 0.42
        vlines, vsize = fit_lines(item["value"], 22, 170, 1, 16, True)
        vw = text_width(vlines[0], vsize, True) + 26
        plate = scene.rect(f"{item['id']}_value_pill", vx - vw / 2, vy - 19, vw, 38, accent, rx=19, layer=5)
        value = scene.text(f"{item['id']}_value", vx, vy + vsize * 0.36, vlines, vsize, "#FFFFFF", "800",
                           layer=6, owner=plate)
        ids += [plate, value]
    scene.parts[item["id"]] = ids


def _reveal_actor(scene: _Scene, actor: str, beat: str, group: str, words: List[str],
                  offset: float = 0.0, entrance: str = "pop", fx: Optional[Dict[str, Any]] = None) -> None:
    step = 0.0
    for element_id in scene.parts.get(actor, []):
        element = next(e for e in scene.elements if e["id"] == element_id)
        if element_id == scene.asset_of.get(actor):
            if entrance == "rise":
                scene.animate(element_id, "move", 0.6, beat, group, offset, words, dx=0, dy=40)
                scene.animate(element_id, "fade", 0.35, beat, group, offset, words)
            elif entrance == "from" and fx:
                scene.animate(element_id, "move", 0.7, beat, group, offset, words, dx=fx["dx"], dy=fx["dy"])
                scene.animate(element_id, "fade", 0.3, beat, group, offset, words)
            else:
                scene.animate(element_id, "pop", 0.5, beat, group, offset, words)
            step = 0.25
            continue
        kind = "fade" if element["type"] == "text" else ("pop" if element["id"].endswith("_halo") else "fade")
        scene.animate(element_id, kind, 0.35, beat, group, offset + step, words)
        if element["id"].endswith("_value"):
            number = _number(element.get("text"))
            if number is not None:
                scene.animate(element_id, "count", 0.9, beat, group, offset + step, words,
                              fx={"to": number})
        step += 0.06


def _idle(scene: _Scene, actor: str, beat: str, group: str, index: int, offset: float = 0.55) -> None:
    asset = scene.asset_of.get(actor)
    if asset:
        scene.animate(asset, "idle", 1.0, beat, group, offset,
                      fx={"amp": 4.0, "period": 3.0 + 0.45 * (index % 4), "phase": 0.37 * index})


# ---------------------------------------------------------------------------
# actions: motion that shows what the narration says is happening
# ---------------------------------------------------------------------------

GLOW = {"light": "#FBBF24", "sunlight": "#FBBF24", "photon": "#FBBF24", "photons": "#FBBF24",
        "heat": "#F97316", "warmth": "#F97316", "fire": "#F97316", "energy": "#FACC15",
        "electricity": "#FACC15", "current": "#FACC15", "power": "#FACC15", "charge": "#FACC15",
        "signal": "#38BDF8", "signals": "#38BDF8", "impulse": "#38BDF8", "sound": "#A78BFA",
        "radiation": "#A3E635", "force": "#F472B6", "data": "#38BDF8", "information": "#38BDF8"}


def _quad_point(q: List[float], t: float) -> Tuple[float, float]:
    x1, y1, cx, cy, x2, y2 = q
    u = 1 - t
    return u * u * x1 + 2 * u * t * cx + t * t * x2, u * u * y1 + 2 * u * t * cy + t * t * y2


def _route(scene: _Scene, a: str, b: str, sign: float = 1.0, bow: float = 0.2) -> Tuple[List[float], float]:
    ax, ay, asz = scene.boxes[a]
    bx, by, bsz = scene.boxes[b]
    dx, dy = bx - ax, by - ay
    dist = max(1.0, math.hypot(dx, dy))
    nx, ny = dy / dist, -dx / dist
    mx, my = (ax + bx) / 2 + nx * bow * dist * sign, (ay + by) / 2 + ny * bow * dist * sign
    # Bow away from the middle of the stage so loops read as loops.
    sx, sy = _stage_point(0.5, 0.5)
    if math.hypot(mx - sx, my - sy) < math.hypot((ax + bx) / 2 - sx, (ay + by) / 2 - sy) and bow > 0.12:
        mx, my = (ax + bx) / 2 - nx * bow * dist * sign, (ay + by) / 2 - ny * bow * dist * sign

    def toward(px: float, py: float, r: float) -> Tuple[float, float]:
        ux, uy = mx - px, my - py
        norm = max(1.0, math.hypot(ux, uy))
        return px + ux / norm * r, py + uy / norm * r

    x1, y1 = toward(ax, ay, asz * 0.5 + 10)
    x2, y2 = toward(bx, by, bsz * 0.5 + 14)
    q = [round(v, 1) for v in (x1, y1, mx, my, x2, y2)]
    pts = [_quad_point(q, k / 16) for k in range(17)]
    length = sum(math.hypot(p[0] - o[0], p[1] - o[1]) for o, p in zip(pts, pts[1:]))
    return q, length


def _route_label(scene: _Scene, eid: str, q: List[float], text: str, beat: str, group: str,
                 offset: float, refs: Optional[List[str]] = None) -> None:
    if not text:
        return
    lines, size = fit_lines(text, 18, 210, 2, 16, True)
    w = max(text_width(line, size, True) for line in lines) + 28
    h = len(lines) * size * 1.2 + 14
    lx, ly = q[2] - (q[0] + q[4]) / 2, q[3] - (q[1] + q[5]) / 2
    norm = math.hypot(lx, ly)
    nx, ny = (lx / norm, ly / norm) if norm > 1 else (0.0, -1.0)
    # Try spots along the route (outside of the bend first) until the
    # label touches no illustration and no other label.
    actors = [(cx - sz / 2, cy - sz / 2, cx + sz / 2, cy + sz / 2) for cx, cy, sz in scene.boxes.values()]
    best = None
    for t in (0.5, 0.38, 0.62, 0.28, 0.72):
        for push in (22.0, -22.0 - h, 54.0):
            mx, my = _quad_point(q, t)
            px, py = mx + nx * push, my + ny * push - h / 2
            box = (px - w / 2, py, px + w / 2, py + h)
            if not any(_overlap(box, other, 6) for other in actors + scene.label_boxes):
                best = (px, py, box)
                break
        if best:
            break
    if best is None:
        mx, my = _quad_point(q, 0.5)
        best = (mx, my - h / 2, (mx - w / 2, my - h / 2, mx + w / 2, my + h / 2))
    px, py, box = best
    scene.label_boxes.append(box)
    ids, _, _ = scene.callout(eid, px, py, text, 18, max_width=210, refs=refs)
    words = _words_of(text)
    for k, element_id in enumerate(ids):
        scene.animate(element_id, "fade", 0.35, beat, group, offset + 0.05 * k, words)


def _particle_style(relation: Dict[str, Any], accent: str) -> Dict[str, Any]:
    obj = (relation.get("obj") or "").strip().lower()
    glow = next((color for word, color in GLOW.items() if re.search(rf"\b{word}\b", obj)), "")
    if glow or not obj:
        return {"color": glow or accent}
    from illustration_library import resolve
    name, how = resolve(obj)
    if how in {"default", "keyword_weak"}:
        return {"color": accent}
    return {"asset": name, "color": accent}


def _parts_of(scene: _Scene, actor: str) -> List[str]:
    return scene.parts.get(actor, [])


def _act(scene: _Scene, relation: Dict[str, Any], index: int, beat: str, reverse: bool) -> None:
    do = relation["do"]
    group = f"act:{index}"
    words = _words_of(relation.get("label"), relation.get("obj"))
    accent, tint = _accent(index + 1)
    route_ink = SETTING_STYLE[scene.setting][2]
    refs = relation.get("semantic_refs") or []
    src = relation["from"]
    dst = relation.get("to", "")
    if do in {"flow", "send", "connect", "block"} and dst:
        q, length = _route(scene, src, dst, -1.0 if reverse else 1.0, 0.0 if do == "connect" else 0.2)
        d = f"M{q[0]} {q[1]} Q{q[2]} {q[3]} {q[4]} {q[5]}"
        if do == "connect":
            line = scene.path(f"link_{index}", d, stroke=LINE if scene.setting != "space" else "#CBD5E1",
                              stroke_width=4, refs=refs, length=length)
            scene.animate(line, "draw", min(0.9, 0.35 + length / 900), beat, group, 0.0, words)
            ex, ey = q[4], q[5]
            ux, uy = q[4] - q[2], q[5] - q[3]
            norm = max(1.0, math.hypot(ux, uy))
            ux, uy = ux / norm, uy / norm
            head = f"{ex + ux * 6:.1f},{ey + uy * 6:.1f} {ex - ux * 14 - uy * 9:.1f},{ey - uy * 14 + ux * 9:.1f} " \
                   f"{ex - ux * 14 + uy * 9:.1f},{ey - uy * 14 - ux * 9:.1f}"
            tip = scene.add({"type": "polygon", "id": f"link_{index}_head", "points": head,
                             "fill": LINE if scene.setting != "space" else "#CBD5E1", "stroke": "none",
                             "stroke_width": 0}, 1)
            scene.animate(tip, "fade", 0.2, beat, group, min(0.9, 0.35 + length / 900) - 0.1, words)
        else:
            color = "#EF4444" if do == "block" else route_ink
            line = scene.path(f"route_{index}", d, stroke=color, stroke_width=4, opacity=0.7,
                              dash="1 12" if do != "send" else "10 10", refs=refs, length=length)
            scene.animate(line, "fade", 0.4, beat, group, 0.0, words)
            style = _particle_style(relation, accent)
            if do in {"flow", "block"}:
                fx = {"q": q, "n": 5 if length < 420 else 7, "speed": max(0.22, 140.0 / max(140.0, length)),
                      "size": 30.0, **style}
                if do == "block":
                    fx["stop"] = 0.46
                scene.animate(line, "flow", 1.0, beat, group, 0.35, words, fx=fx)
                if do == "block":
                    mx, my = _quad_point(q, 0.5)
                    stop = scene.illustration(f"block_{index}", {"obj": "no-entry", "label": "blocked"},
                                              mx, my, 56, 4)
                    scene.animate(stop, "pop", 0.45, beat, group, 0.9, words)
            else:  # send: one object makes the trip, the receiver reacts
                if style.get("asset"):
                    token = scene.illustration(f"token_{index}", {"obj": relation["obj"], "label": relation["obj"]},
                                               q[0], q[1], 46, 5)
                else:
                    token = scene.circle(f"token_{index}", q[0], q[1], 11, style["color"], "#FFFFFF", 3, 5)
                scene.animate(token, "glide", 1.3, beat, group, 0.4, words, fx={"q": q})
                if scene.asset_of.get(dst):
                    scene.animate(scene.asset_of[dst], "pulse", 0.6, beat, group, 1.65, words)
        _route_label(scene, f"route_{index}_label", q, relation.get("label", ""), beat, group, 0.45,
                     refs=refs if do != "connect" else None)
        return
    if do == "move" and dst:
        wx, wy, wsz = scene.boxes[src]
        tx, ty, tsz = scene.boxes[dst]
        dist = max(1.0, math.hypot(tx - wx, ty - wy))
        keep = min(0.95, (tsz / 2 + wsz / 2 + 16) / dist)
        dx, dy = (tx - wx) * (1 - keep), (ty - wy) * (1 - keep)
        for element_id in _parts_of(scene, src):
            scene.animate(element_id, "shift", 1.1, beat, group, 0.0, words, fx={"dx": round(dx, 1), "dy": round(dy, 1)})
        scene.boxes[src] = (wx + dx, wy + dy, wsz)
    elif do == "become" and relation["targets"]:
        _vanish(scene, src, beat, group, words, 0.0)
        cx, cy, size = scene.boxes[src]
        ring = scene.circle(f"burst_{index}", cx, cy, size * 0.5, "none", accent, 6, 5)
        scene.animate(ring, "burst", 0.7, beat, group, 0.15, words)
        for k, target in enumerate(relation["targets"]):
            _reveal_actor(scene, target, beat, group, words, 0.35 + 0.15 * k)
            _idle(scene, target, beat, group, index + k, 0.95)
    elif do == "split" and relation["targets"]:
        sx, sy, _ = scene.boxes[src]
        _vanish(scene, src, beat, group, words, 0.0)
        for k, target in enumerate(relation["targets"]):
            tx, ty, _ = scene.boxes[target]
            _reveal_actor(scene, target, beat, group, words, 0.2 + 0.1 * k, "from",
                          {"dx": round(sx - tx, 1), "dy": round(sy - ty, 1)})
            _idle(scene, target, beat, group, index + k, 1.0)
    elif do == "merge" and dst:
        tx, ty, _ = scene.boxes[dst]
        for k, source in enumerate(relation["sources"]):
            sx, sy, _ = scene.boxes[source]
            for element_id in _parts_of(scene, source):
                scene.animate(element_id, "shift", 0.8, beat, group, 0.0, words,
                              fx={"dx": round(tx - sx, 1), "dy": round(ty - sy, 1)})
            _vanish(scene, source, beat, group, words, 0.7)
        ring = scene.circle(f"burst_{index}", tx, ty, scene.boxes[dst][2] * 0.5, "none", accent, 6, 5)
        scene.animate(ring, "burst", 0.7, beat, group, 0.75, words)
        _reveal_actor(scene, dst, beat, group, words, 0.85)
        _idle(scene, dst, beat, group, index, 1.4)
    elif do in {"grow", "shrink"}:
        asset = scene.asset_of.get(src)
        if asset:
            scene.animate(asset, "resize", 0.9, beat, group, 0.0, words, fx={"s": 1.28 if do == "grow" else 0.68})
    elif do == "orbit" and dst:
        cx, cy, _ = scene.boxes[dst]
        # The illustration circles; its name stays readable where it was introduced.
        for element_id in [scene.asset_of[src]] if scene.asset_of.get(src) else _parts_of(scene, src):
            scene.animate(element_id, "orbit", 1.0, beat, group, 0.3, words,
                          fx={"cx": round(cx, 1), "cy": round(cy, 1), "period": 7.0})
    elif do == "spin":
        asset = scene.asset_of.get(src)
        if asset:
            scene.animate(asset, "spin", 1.0, beat, group, 0.0, words, fx={"period": 3.5})
    elif do in {"pulse", "highlight"}:
        # With a target the effect lands on the target ("magnet induces current in coils").
        focus = dst if dst and dst not in scene.moving else src
        if focus not in scene.moving:
            cx, cy, size = scene.boxes[focus]
            halo = scene.circle(f"glow_{index}", cx, cy, size * 0.62, tint, accent, 3, 1, 0.95)
            scene.animate(halo, "pop", 0.45, beat, group, 0.0, words)
            scene.animate(halo, "breathe", 1.0, beat, group, 0.45, words, fx={"period": 2.4})
        if scene.asset_of.get(focus):
            scene.animate(scene.asset_of[focus], "pulse", 0.6, beat, group, 0.1, words)
    elif do == "shake":
        asset = scene.asset_of.get(src)
        if asset:
            scene.animate(asset, "shake", 1.0, beat, group, 0.0, words, fx={"amp": 3.5})
    elif do == "count":
        value = relation.get("value") or relation.get("label")
        number = _number(value)
        cx, cy, size = scene.boxes[src]
        if number is not None and value:
            lines, vsize = fit_lines(value, 26, 220, 1, 18, True)
            vw = text_width(lines[0], vsize, True) + 30
            plate = scene.rect(f"count_{index}_pill", cx - vw / 2, cy - size / 2 - 58, vw, 44, accent, rx=22, layer=5)
            text = scene.text(f"count_{index}", cx, cy - size / 2 - 36 + vsize * 0.36, lines, vsize, "#FFFFFF",
                              "800", layer=6, owner=plate, refs=refs)
            scene.animate(plate, "pop", 0.4, beat, group, 0.0, words)
            scene.animate(text, "count", 1.1, beat, group, 0.1, words, fx={"to": number})
            return
    elif do == "zoom":
        asset = scene.asset_of.get(src)
        if asset:
            scene.animate(asset, "zoom", 1.0, beat, group, 0.0, words, fx={"z": 1.32})
    elif do == "vanish":
        # A labelled loss ("given up", "extinct") leaves a faded ghost so the label keeps its subject.
        floor = 0.22 if relation.get("label") else 0.0
        for element_id in _parts_of(scene, src):
            scene.animate(element_id, "vanish", 0.6, beat, group, 0.0, words, fx={"floor": floor} if floor else None)
    elif do == "appear":
        return
    # Label of a non-route action: a small caption above the actor.
    if relation.get("label") and do not in {"appear"}:
        anchor = src
        if dst and (do in {"become", "merge", "orbit"} or (do in {"pulse", "highlight"} and dst not in scene.moving)):
            anchor = dst
        cx, cy, size = scene.boxes.get(anchor, scene.boxes[src])
        y = cy - size / 2 - 50
        for _ in range(4):   # step clear of earlier captions
            if not any(abs(cx - (bx0 + bx1) / 2) < 150 and abs(y - (by0 + by1) / 2) < 34
                       for bx0, by0, bx1, by1 in scene.label_boxes):
                break
            y -= 40
        y = max(y, 96.0)
        ids, cw, ch = scene.callout(f"act_{index}_label", cx, y, relation["label"], 17,
                                    fill=accent, ink="#FFFFFF", max_width=220, refs=refs)
        scene.label_boxes.append((cx - cw / 2, y, cx + cw / 2, y + ch))
        for k, element_id in enumerate(ids):
            scene.animate(element_id, "fade", 0.35, beat, group, 0.4 + 0.05 * k, words)


def _vanish(scene: _Scene, actor: str, beat: str, group: str, words: List[str], offset: float) -> None:
    for element_id in _parts_of(scene, actor):
        scene.animate(element_id, "vanish", 0.45, beat, group, offset, words)


# ---------------------------------------------------------------------------
# choreography: who appears and what happens, beat by beat
# ---------------------------------------------------------------------------

def _beat_order(board: Dict[str, Any]) -> List[str]:
    seen: List[str] = []
    for value in ([i["beat"] for i in board["items"]] + [r["beat"] for r in board["relations"]]
                  + [board.get("takeaway", {}).get("beat", "")]):
        if value and value not in seen:
            seen.append(value)
    if seen and all(re.search(r"\d+$", b) for b in seen):
        seen.sort(key=lambda b: int(re.search(r"(\d+)$", b).group(1)))
    return seen


def _choreograph(scene: _Scene, board: Dict[str, Any], handled: Optional[set] = None,
                 reveal: bool = True) -> str:
    """Emit actor entrances and actions in narrative order; returns the last beat."""
    handled = handled or set()
    items = board["items"]
    relations = board["relations"]
    order = _beat_order(board)
    rank = {beat: k for k, beat in enumerate(order)}
    first = order[0] if order else ""
    last = ""
    for item in items:    # an item without a beat inherits the previous one
        if item["beat"]:
            last = item["beat"]
        else:
            item["beat"] = last or first
    for relation in relations:
        if relation["do"] == "appear":
            for actor in relation["sources"]:
                item = next(i for i in items if i["id"] == actor)
                item["beat"] = relation["beat"] or item["beat"]
    entered_by_action = set()
    for relation in relations:
        if relation["do"] in {"become", "split"}:
            entered_by_action.update(relation["targets"])
        if relation["do"] == "merge":
            entered_by_action.add(relation["to"])
    events: List[Tuple[int, int, str, Any]] = []
    for seq, item in enumerate(items):
        if item["id"] not in entered_by_action and reveal:
            events.append((rank.get(item["beat"], 0), seq, "actor", item))
    appear_rank = {item["id"]: rank.get(item["beat"], 0) for item in items}
    for seq, relation in enumerate(relations):
        if relation.get("_handled") or relation["do"] == "appear":
            continue
        involved = [relation["from"]] + ([relation["to"]] if relation["to"] and relation["do"]
                                         not in {"become", "split", "merge"} else [])
        when = max([rank.get(relation["beat"], 0)] + [appear_rank.get(a, 0) for a in involved
                                                     if a not in entered_by_action])
        events.append((when, len(items) + seq, "action", (seq, relation)))
    events.sort(key=lambda e: (e[0], e[1]))
    pairs = set()
    for when, _, kind, payload in events:
        beat = order[when] if order else ""
        if kind == "actor":
            index = items.index(payload)
            group = f"item:{payload['id']}"
            words = _words_of(payload["label"], payload.get("obj"))
            _reveal_actor(scene, payload["id"], beat, group, words, 0.0,
                          "rise" if scene.setting in {"land", "city", "room"} and index % 2 else "pop")
            _idle(scene, payload["id"], beat, group, index)
        else:
            seq, relation = payload
            key = (relation["from"], relation["to"])
            reverse = (relation["to"], relation["from"]) in pairs
            pairs.add(key)
            _act(scene, relation, seq, beat, reverse)
        last = beat
    return order[-1] if order else last


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------

def _view_stage(scene: _Scene, board: Dict[str, Any]) -> set:
    _place_stage(scene, board)
    for index, item in enumerate(board["items"]):
        _draw_actor(scene, item, index)
    return set()


def _view_timeline(scene: _Scene, board: Dict[str, Any]) -> set:
    events = board["items"][:6]
    n = len(events)
    x0, x1 = 120.0, CANVAS_WIDTH - 120.0
    ay = 452.0
    xs = [x0 + (x1 - x0) * (k / max(1, n - 1)) if n > 1 else CANVAS_WIDTH / 2 for k in range(n)]
    first_beat = events[0]["beat"] if events else ""
    axis = scene.path("axis", f"M{x0 - 50} {ay} H{x1 + 50}", stroke="#CBD5E1", stroke_width=8, layer=1,
                      length=x1 - x0 + 100)
    scene.animate(axis, "draw", 0.8, first_beat, "axis", 0.0)
    size = min(132.0, (x1 - x0) / max(1, n) * 0.72 + 40)
    marker = None
    for k, item in enumerate(events):
        accent, _ = _accent(k)
        x = xs[k]
        group = f"item:{item['id']}"
        words = _words_of(item["label"], item.get("when"))
        if k:
            seg = scene.path(f"progress_{k}", f"M{xs[k - 1]} {ay} H{x}", stroke=ACCENTS[0][0], stroke_width=8,
                             layer=1, length=x - xs[k - 1])
            scene.animate(seg, "draw", 0.7, item["beat"], group, 0.0, words)
        dot = scene.circle(f"{item['id']}_dot", x, ay, 12, "#FFFFFF", accent, 5, 2)
        scene.animate(dot, "pop", 0.4, item["beat"], group, 0.1, words)
        scene.boxes[item["id"]] = (x, ay - 40 - size / 2, size)
        asset = scene.illustration(f"{item['id']}_art", item, x, ay - 40 - size / 2, size)
        scene.asset_of[item["id"]] = asset
        ids, _, h = scene.callout(item["id"], x, ay + 30, item["label"], 19, owner=asset,
                                  max_width=min(230.0, (x1 - x0) / max(1, n) + 40), refs=item.get("semantic_refs"))
        parts = [asset] + ids
        if item.get("when"):
            parts.append(scene.text(f"{item['id']}_when", x, ay + 30 + h + 26, [item["when"]], 20, accent, "800",
                                    owner=asset))
        scene.parts[item["id"]] = parts
        _reveal_actor(scene, item["id"], item["beat"], group, words, 0.15)
        _idle(scene, item["id"], item["beat"], group, k, 0.7)
        if k == 0:
            marker = scene.circle("now_marker", x, ay, 22, "none", INK, 4, 3)
            scene.animate(marker, "pop", 0.4, item["beat"], group, 0.25, words)
        elif marker:
            scene.animate(marker, "shift", 0.7, item["beat"], group, 0.0, words,
                          fx={"dx": round(x - xs[k - 1], 1), "dy": 0.0})
    board["items"] = events
    return set()


def _view_chart(scene: _Scene, board: Dict[str, Any]) -> set:
    items = [i for i in board["items"] if _number(i["value"]) is not None][:7]
    board["items"] = items
    chart = board["chart"]
    values = [_number(i["value"]) or 0.0 for i in items]
    top_value = max(values + [1e-6])
    first_beat = items[0]["beat"] if items else ""
    if chart["type"] == "pie":
        total = sum(max(0.0, v) for v in values) or 1.0
        cx, cy, r = 470.0, 390.0, 170.0
        angle = -math.pi / 2
        for k, (item, value) in enumerate(zip(items, values)):
            accent, _ = _accent(k)
            sweep = 2 * math.pi * max(0.0, value) / total
            a2 = angle + sweep
            large = 1 if sweep > math.pi else 0
            d = (f"M{cx + r * math.cos(angle):.1f} {cy + r * math.sin(angle):.1f} "
                 f"A{r} {r} 0 {large} 1 {cx + r * math.cos(a2):.1f} {cy + r * math.sin(a2):.1f}")
            group = f"item:{item['id']}"
            words = _words_of(item["label"])
            arc = scene.path(f"{item['id']}_slice", d, stroke=accent, stroke_width=84, layer=2,
                             refs=item.get("semantic_refs"), length=r * sweep)
            scene.animate(arc, "draw", 0.9, item["beat"], group, 0.0, words)
            mid = angle + sweep / 2
            lx, ly = 760.0, 190.0 + k * (380.0 / max(1, len(items) - 1) if len(items) > 1 else 0)
            scene.boxes[item["id"]] = (lx, ly, 64.0)
            asset = scene.illustration(f"{item['id']}_art", item, lx, ly, 64)
            scene.asset_of[item["id"]] = asset
            label = scene.text(f"{item['id']}_label", lx + 50, ly - 4, [item["label"]], 22, INK, "700", "left")
            value_text = scene.text(f"{item['id']}_value", lx + 50, ly + 24, [item["value"]], 20, accent, "800", "left")
            for j, element_id in enumerate((asset, label, value_text)):
                scene.animate(element_id, "pop" if j == 0 else "fade", 0.4, item["beat"], group, 0.3 + 0.08 * j, words)
            scene.animate(value_text, "count", 0.9, item["beat"], group, 0.35, words, fx={"to": value})
            scene.parts[item["id"]] = [asset, label, value_text]
            angle = a2
        return set()
    x0, x1, base, top = 150.0, CANVAS_WIDTH - 110.0, 560.0, 200.0
    axis = scene.path("x_axis", f"M{x0 - 30} {base} H{x1}", stroke="#94A3B8", stroke_width=4, layer=1, length=x1 - x0)
    yaxis = scene.path("y_axis", f"M{x0 - 30} {base} V{top - 30}", stroke="#94A3B8", stroke_width=4, layer=1,
                       length=base - top + 30)
    scene.animate(axis, "draw", 0.6, first_beat, "axes", 0.0)
    scene.animate(yaxis, "draw", 0.6, first_beat, "axes", 0.1)
    if chart.get("y_label"):
        lbl = scene.text("y_label", x0 - 30, top - 46, [chart["y_label"]], 18, MUTED, "700", "left")
        scene.animate(lbl, "fade", 0.4, first_beat, "axes", 0.3)
    n = len(items)
    slot = (x1 - x0) / max(1, n)
    previous = None
    for k, (item, value) in enumerate(zip(items, values)):
        accent, tint = _accent(k)
        cx = x0 + slot * (k + 0.5)
        height = max(6.0, (base - top) * max(0.0, value) / top_value)
        y = base - height
        group = f"item:{item['id']}"
        words = _words_of(item["label"])
        label = scene.text(f"{item['id']}_label", cx, base + 34, fit_lines(item["label"], 20, slot - 12, 2, 16, True)[0],
                           20, INK, "700")
        value_text = scene.text(f"{item['id']}_value", cx, y - 14, [item["value"] + (chart.get("unit") or "")
                                                                   if not re.search(r"[A-Za-z%$€£]", item["value"]) else item["value"]],
                                22, accent, "800", refs=item.get("semantic_refs"))
        art_size = min(70.0, slot * 0.5)
        if chart["type"] == "line":
            dot = scene.circle(f"{item['id']}_dot", cx, y, 11, accent, "#FFFFFF", 4, 3)
            if previous:
                seg = scene.path(f"{item['id']}_seg", f"M{previous[0]:.1f} {previous[1]:.1f} L{cx:.1f} {y:.1f}",
                                 stroke=ACCENTS[0][0], stroke_width=5, layer=2,
                                 length=math.hypot(cx - previous[0], y - previous[1]))
                scene.animate(seg, "draw", 0.7, item["beat"], group, 0.0, words)
            scene.animate(dot, "pop", 0.4, item["beat"], group, 0.5, words)
            body = dot
            art_y = y - 70
            previous = (cx, y)
        else:
            body = scene.rect(f"{item['id']}_bar", cx - min(70.0, slot * 0.3), y, min(140.0, slot * 0.6), height,
                              accent, rx=10, layer=2, refs=item.get("semantic_refs"))
            scene.animate(body, "grow", 0.8, item["beat"], group, 0.0, words)
            art_y = y - 46 - art_size / 2
        scene.animate(value_text, "fade", 0.3, item["beat"], group, 0.45, words)
        if value is not None:
            scene.animate(value_text, "count", 0.8, item["beat"], group, 0.1, words, fx={"to": value})
        scene.animate(label, "fade", 0.35, item["beat"], group, 0.05, words)
        scene.boxes[item["id"]] = (cx, art_y, art_size)
        asset = scene.illustration(f"{item['id']}_art", item, cx, art_y, art_size)
        scene.asset_of[item["id"]] = asset
        scene.animate(asset, "pop", 0.45, item["beat"], group, 0.7, words)
        scene.parts[item["id"]] = [body, asset, value_text, label]
    return set()


def _map_transform(boxes: List[List[float]]) -> Tuple[float, float, float, Tuple[float, float, float, float]]:
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[2] for b in boxes); y1 = max(b[3] for b in boxes)
    w, h = max(x1 - x0, 140.0), max(y1 - y0, 80.0)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w, h = w * 1.5, h * 1.6
    sx0, sy0, sx1, sy1 = 40.0, 110.0, CANVAS_WIDTH - 40.0, CANVAS_HEIGHT - 30.0
    scale = min((sx1 - sx0) / w, (sy1 - sy0) / h, 5.5)
    ox = (sx0 + sx1) / 2 - cx * scale
    oy = (sy0 + sy1) / 2 - cy * scale
    view = ((-ox) / scale, (-oy) / scale, (CANVAS_WIDTH - ox) / scale, (CANVAS_HEIGHT - oy) / scale)
    return scale, ox, oy, view


def _transform_d(d: str, scale: float, ox: float, oy: float) -> str:
    out = []
    for ring in re.findall(r"M([^MZ]+)Z", d):
        nums = [float(v) for v in ring.split()]
        pts = [(nums[k] * scale + ox, nums[k + 1] * scale + oy) for k in range(0, len(nums) - 1, 2)]
        out.append("M" + " ".join(f"{x:.1f} {y:.1f}" for x, y in pts) + "Z")
    return "".join(out)


def _view_map(scene: _Scene, board: Dict[str, Any]) -> set:
    from illustration_library import resolve_places, world
    data = world()
    places = {item["id"]: resolve_places([item["place"] or item["label"]])
              or (resolve_places([item["detail"]]) if item.get("detail") else [])
              for item in board["items"]}
    resolved = [cid for ids in places.values() for cid in ids]
    boxes = [data["countries"][cid]["main"] for cid in resolved]
    scale, ox, oy, view = _map_transform(boxes)
    highlighted = set(resolved)
    land = []
    for cid, country in data["countries"].items():
        if cid in highlighted:
            continue
        bx = country["box"]
        if bx[2] < view[0] or bx[0] > view[2] or bx[3] < view[1] or bx[1] > view[3]:
            continue
        land.append(_transform_d(country["d"], scale, ox, oy))
    scene.rect("ocean", 0, 0, CANVAS_WIDTH, CANVAS_HEIGHT, "#DBEAFE", layer=0)
    scene.path("land", "".join(land), fill="#F8FAFC", stroke="#CBD5E1", stroke_width=1.2, layer=0)
    first_beat = _beat_order(board)[:1] or [""]
    scene.animate("ocean", "camera", 1.0, first_beat[0], "camera", 0.0)
    unplaced = []
    marker_size = 112.0 if len(board["items"]) <= 4 else 88.0
    taken: List[Tuple[float, float, float, float]] = []
    for index, item in enumerate(board["items"]):
        accent, tint = _accent(index)
        ids = places.get(item["id"]) or []
        group = f"item:{item['id']}"
        if not ids:
            unplaced.append(item)
            continue
        region_parts = []
        for cid in ids:
            country = data["countries"][cid]
            region = scene.path(f"{item['id']}_{cid}", _transform_d(country["d"], scale, ox, oy), fill=tint,
                                stroke=accent, stroke_width=2.5, layer=1, refs=item.get("semantic_refs"))
            region_parts.append(region)
        main = data["countries"][ids[0]]["main"]
        cx = ((main[0] + main[2]) / 2) * scale + ox
        cy = ((main[1] + main[3]) / 2) * scale + oy
        best = None
        for ox_, oy_ in ((0, 0), (1, 0), (-1, 0), (0, -1), (0, 1), (1, -1), (-1, -1), (1, 1), (-1, 1),
                         (2, 0), (-2, 0), (0, 2)):
            px, py = _fit_inside(cx + ox_ * marker_size * 0.9, cy + oy_ * marker_size * 0.9, marker_size, item)
            if not any(_overlap(_footprint(px, py, marker_size, item), other, 6) for other in taken):
                best = (px, py)
                break
        cx, cy = best or _fit_inside(cx, cy, marker_size, item)
        taken.append(_footprint(cx, cy, marker_size, item))
        scene.boxes[item["id"]] = (cx, cy, marker_size)
        _draw_actor(scene, item, index, layer=3)
        scene.parts[item["id"]] = region_parts + scene.parts[item["id"]]
    if unplaced:
        free = [a for a in ("bottom-left", "bottom-right", "top-right", "top-left", "bottom", "left", "right")]
        for item in unplaced:
            for anchor in free:
                cx, cy = _fit_inside(*_stage_point(*ANCHORS[anchor]), SIZES["s"], item)
                box = _footprint(cx, cy, SIZES["s"], item)
                if not any(_overlap(box, other, 6) for other in taken):
                    free.remove(anchor)
                    taken.append(box)
                    scene.boxes[item["id"]] = (cx, cy, SIZES["s"])
                    break
            else:
                scene.boxes[item["id"]] = (*_stage_point(0.5, 0.85), SIZES["s"])
            _draw_actor(scene, item, board["items"].index(item))
    return set()


def _view_sequence(scene: _Scene, board: Dict[str, Any]) -> set:
    actors = board["items"][:4]
    board["items"] = actors
    n = len(actors)
    span = CANVAS_WIDTH - 2 * MARGIN
    col = span / n
    size = 120.0
    top = 196.0
    xs = {}
    for index, actor in enumerate(actors):
        x = MARGIN + col * (index + 0.5)
        xs[actor["id"]] = x
        scene.boxes[actor["id"]] = (x, top, size)
        _draw_actor(scene, actor, index)
        life = scene.path(f"{actor['id']}_life", f"M{x} {top + size / 2 + 58} V{CANVAS_HEIGHT - 40}",
                          stroke="#CBD5E1", stroke_width=3, dash="8 10", layer=1)
        scene.parts[actor["id"]].append(life)
    handled = set()
    messages = [(k, r) for k, r in enumerate(board["relations"])
                if r["from"] in xs and r.get("to") in xs and r["do"] in {"send", "connect", "flow", "block"}][:6]
    for _, relation in messages:
        relation["_handled"] = True
    scene.after.append(lambda: _sequence_messages(scene, board, messages, xs, top, size))
    return handled


def _sequence_messages(scene: _Scene, board: Dict[str, Any], messages: List[Tuple[int, Dict[str, Any]]],
                       xs: Dict[str, float], top: float, size: float) -> None:
    actors = board["items"]
    y0 = top + size / 2 + 110
    step = min(96.0, (CANVAS_HEIGHT - 90 - y0) / max(1, len(messages)))
    for row, (k, relation) in enumerate(messages):
        y = y0 + row * step
        x1, x2 = xs[relation["from"]], xs[relation["to"]]
        direction = 1 if x2 > x1 else -1
        group = f"msg:{k}"
        words = _words_of(relation.get("label"), relation.get("obj"))
        arrow = scene.add({"type": "arrow", "id": f"msg_{k}", "x1": round(x1 + 10 * direction, 1), "y1": round(y, 1),
                           "x2": round(x2 - 14 * direction, 1), "y2": round(y, 1),
                           "stroke": "#EF4444" if relation["do"] == "block" else LINE, "stroke_width": 3.5,
                           "fill": "none", "__linecap": "round", "semantic_refs": relation.get("semantic_refs") or []}, 1)
        beat = relation["beat"] or (actors[0]["beat"] if actors else "")
        scene.animate(arrow, "draw", 0.7, beat, group, 0.0, words)
        if relation.get("label"):
            lines, fsize = fit_lines(relation["label"], 18, abs(x2 - x1) - 40, 1, 16, True)
            label = scene.text(f"msg_{k}_label", (x1 + x2) / 2, y - 12, lines, fsize, INK, "700")
            scene.animate(label, "fade", 0.35, beat, group, 0.25, words)
        style = _particle_style(relation, _accent(k)[0])
        if style.get("asset"):
            token = scene.illustration(f"msg_{k}_token", {"obj": relation["obj"], "label": relation["obj"]}, x1, y, 54, 5)
        else:
            token = scene.illustration(f"msg_{k}_token", {"obj": "data-packet", "label": "message"}, x1, y, 54, 5)
        q = [x1, y, (x1 + x2) / 2, y, x2, y]
        scene.animate(token, "glide", 1.2, beat, group, 0.1, words, fx={"q": q})
        if scene.asset_of.get(relation["to"]):
            scene.animate(scene.asset_of[relation["to"]], "pulse", 0.5, beat, group, 1.3, words)


def _view_code(scene: _Scene, board: Dict[str, Any]) -> set:
    lines = board["code"]["lines"]
    x0, w = 64.0, 700.0
    line_h = min(44.0, 440.0 / max(1, len(lines)))
    h = line_h * len(lines) + 48
    y0 = max(128.0, 390.0 - h / 2)
    first_beat = _beat_order(board)[:1] or [""]
    panel = scene.rect("code_panel", x0, y0, w, h, "#0F172A", rx=18, layer=1)
    scene.animate(panel, "pop", 0.45, first_beat[0], "code", 0.0)
    for k, line in enumerate(lines):
        text = scene.text(f"code_{k + 1}", x0 + 64, y0 + 30 + line_h * (k + 0.5) + 7, [line or " "],
                          19, "#E2E8F0", "500", "left", font="DejaVu Sans Mono, Menlo, monospace")
        num = scene.text(f"code_n{k + 1}", x0 + 36, y0 + 30 + line_h * (k + 0.5) + 7, [str(k + 1)], 16,
                         "#64748B", "500", "right", font="DejaVu Sans Mono, Menlo, monospace")
        scene.animate(text, "wipe", 0.35, first_beat[0], "code", 0.35 + 0.12 * k)
        scene.animate(num, "fade", 0.2, first_beat[0], "code", 0.35 + 0.12 * k)
    bar = scene.rect("code_focus", x0 + 8, y0 + 24, w - 16, line_h, "#38BDF8", rx=8, layer=1, opacity=0.25)
    explained = [i for i in board["items"] if i.get("line")]
    others = [i for i in board["items"] if not i.get("line")]
    current = 1
    cx = x0 + w + (CANVAS_WIDTH - x0 - w - 40) / 2
    slots = (explained + others)[:4]
    taken: List[float] = []
    for k, item in enumerate(slots):
        if item.get("line"):
            cy = y0 + 24 + line_h * (min(len(lines), item["line"]) - 0.5) - 20
        else:
            cy = 200.0 + k * 130.0
        while any(abs(cy - other) < 150 for other in taken):
            cy += 40
        cy = min(cy, CANVAS_HEIGHT - 160.0)
        taken.append(cy)
        scene.boxes[item["id"]] = (cx, cy, 104.0)
        _draw_actor(scene, item, k)
    for item in explained:
        group = f"item:{item['id']}"
        target = min(len(lines), item["line"])
        dy = (target - current) * line_h
        if current == 1 and not any(a["id"] == bar for a in scene.anims):
            scene.animate(bar, "fade", 0.3, item["beat"], group, 0.0)
        if dy:
            scene.animate(bar, "shift", 0.5, item["beat"], group, 0.0, fx={"dx": 0.0, "dy": round(dy, 1)})
        current = target
    board["items"] = slots
    return set()


def _view_equation(scene: _Scene, board: Dict[str, Any]) -> set:
    tokens = [t for t in re.split(r"\s+", board["equation"]) if t]
    size = 76.0
    widths = [text_width(t, size, True) for t in tokens]
    gap = 22.0
    total = sum(widths) + gap * (len(tokens) - 1)
    if total > CANVAS_WIDTH - 160:
        size *= (CANVAS_WIDTH - 160) / total
        widths = [text_width(t, size, True) for t in tokens]
        total = sum(widths) + gap * (len(tokens) - 1)
    x = (CANVAS_WIDTH - total) / 2
    y = 250.0
    term_x: Dict[str, float] = {}
    first_beat = _beat_order(board)[:1] or [""]
    by_label = {item["label"]: item for item in board["items"]}
    for k, (token, width) in enumerate(zip(tokens, widths)):
        item = by_label.get(token)
        text = scene.text(f"eq_{k}", x, y, [token], size, ACCENTS[0][0] if item else INK, "800", "left")
        beat = item["beat"] if item else first_beat[0]
        scene.animate(text, "pop", 0.4, beat, f"item:{item['id']}" if item else "eq", 0.0 if item else 0.1 * k)
        if item and item["id"] not in term_x:
            term_x[item["id"]] = x + width / 2
        x += width + gap
    terms = [i for i in board["items"] if i["id"] in term_x]
    rest = [i for i in board["items"] if i["id"] not in term_x]
    slots = (terms + rest)[:5]
    n = len(slots)
    for k, item in enumerate(slots):
        cx = MARGIN + 90 + (CANVAS_WIDTH - 2 * MARGIN - 180) * (k / max(1, n - 1)) if n > 1 else CANVAS_WIDTH / 2
        scene.boxes[item["id"]] = (cx, 440.0, 150.0)
        item = dict(item, label=item["detail"] or item["label"], detail="")
        _draw_actor(scene, item, k)
        if item["id"] in term_x:
            tx = term_x[item["id"]]
            link = scene.path(f"{item['id']}_link", f"M{tx:.1f} {y + 24} L{cx:.1f} {440 - 86}",
                              stroke="#94A3B8", stroke_width=3, dash="4 8", layer=1, length=200)
            scene.parts[item["id"]].insert(0, link)
    board["items"] = slots
    return set()


_VIEWS = {"stage": _view_stage, "timeline": _view_timeline, "chart": _view_chart, "map": _view_map,
          "sequence": _view_sequence, "code": _view_code, "equation": _view_equation}


def _compose(board: Dict[str, Any], lean: bool) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Any]]:
    board = {**board, "items": [dict(i) for i in board["items"]],
             "relations": [dict(r) for r in board["relations"]]}
    view = board["view"]
    setting = board["setting"] if view in {"stage", "sequence", "code", "equation"} else "plain"
    scene = _Scene(setting, lean)
    order = _beat_order(board)
    first = order[0] if order else ""
    if view != "map":
        _setting(scene, first)
    _title(scene, board, first)
    handled = _VIEWS[view](scene, board)
    # Views that draw their own entrances (timeline, chart) only use the
    # shared action engine for the remaining actions.
    reveal = view in {"stage", "map", "sequence", "code", "equation"}
    known = {item["id"] for item in board["items"]}
    board["relations"] = [r for r in board["relations"]
                          if r["from"] in known and (not r["to"] or r["to"] in known)]
    last = _choreograph(scene, board, handled, reveal=reveal)
    for step in scene.after:
        step()
    _takeaway(scene, board, last)
    elements, animations = scene.finish()
    return elements, animations, {"assets": scene.assets_used}


def build_storyboard_scene(raw: Any) -> Dict[str, Any]:
    board = sanitize_storyboard(raw)
    if not board:
        return {}
    elements, animations, meta = _compose(board, lean=False)
    if len(elements) > ELEMENT_BUDGET:
        elements, animations, meta = _compose(board, lean=True)
    while len(elements) > ELEMENT_BUDGET and (board["relations"] or len(board["items"]) > 2):
        # Over capacity even when lean: keep the narrative's first ideas.
        if board["relations"]:
            board = {**board, "relations": board["relations"][:-1]}
        else:
            board = {**board, "items": board["items"][:-1]}
        elements, animations, meta = _compose(board, lean=True)

    representation_counts: Dict[str, int] = {}
    for element in elements:
        representation_counts[element["type"]] = representation_counts.get(element["type"], 0) + 1
    resolutions = [{"element": eid, "asset": name, "how": how} for eid, (name, how) in meta["assets"].items()]
    return {
        "canvas": {"width": CANVAS_WIDTH, "height": CANVAS_HEIGHT},
        "elements": elements,
        "animations": animations,
        "layout": {"scale": 1.0, "translate_x": 0.0, "translate_y": 0.0},
        "source": "semantic_storyboard",
        "storyboard": {key: value for key, value in board.items()},
        "_storyboard": {
            "compiled": True,
            "layout": board["layout"],
            "view": board["view"],
            "setting": board["setting"],
            "item_count": len(board["items"]),
            "relation_count": len(board["relations"]),
            "action_kinds": sorted({r["do"] for r in board["relations"]}),
            "coordinate_fields_from_llm": 0,
            "compiler": COMPILER_NAME,
            "representation_counts": representation_counts,
            "card_only": False,
            "node_overlap_count": 0,
            "relation_label_omitted_count": 0,
            "icons_resolved": len(resolutions),
            "illustrations": resolutions,
            "illustration_category_fallbacks": sum(1 for r in resolutions if r["how"] in {"category", "default"}),
        },
    }


__all__ = ["LAYOUTS", "VIEWS", "ACTIONS", "SETTINGS", "COMPILER_NAME", "build_storyboard_scene",
           "has_storyboard", "rich_text", "sanitize_storyboard"]
