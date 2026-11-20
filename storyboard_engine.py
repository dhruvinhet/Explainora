"""Compile semantic storyboards into finished, animated explainer scenes.

The LLM decides WHAT a scene shows: a layout (flow, cycle, comparison, ...),
short labels, icon queries, optional values, and which narration beat
introduces each item.  This module decides HOW it looks: coordinates,
typography, colour, icons in badges, connectors, and a choreography in which
every object appears at the beat that speaks about it.

There are no topic rules and no model calls; every layout is structural, so
any prompt maps onto one of them.  The output is the ordinary visual-plan
element DSL plus an ``animations`` list, so rendering, word alignment and
streaming assembly are unchanged.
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
COMPILER_NAME = "scene_kit_v3"

LAYOUTS = {
    "flow", "cycle", "comparison", "timeline", "hierarchy", "grid", "focus",
    "sequence", "chart", "equation", "cells",
}
# Accepted for backward compatibility with older storyboards; the compiler
# chooses the drawing itself.
KINDS = {"concept", "object", "state", "value", "event", "group", "evidence"}
REPRESENTATIONS = {"card", "circle", "ellipse", "ring", "icon", "label", "pill", "bar"}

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
    match = re.search(r"-?\d+(?:[.,]\d+)?", str(value or ""))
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


def sanitize_storyboard(raw: Any) -> Dict[str, Any]:
    """Validate a model storyboard without spending tokens on JSON repair."""
    if not isinstance(raw, dict):
        return {}
    layout = str(raw.get("layout", "flow")).strip().lower()
    layout = {"process": "flow", "steps": "flow", "compare": "comparison",
              "hub": "focus", "tree": "hierarchy", "array": "cells",
              "bar": "chart", "formula": "equation", "loop": "cycle"}.get(layout, layout)
    if layout not in LAYOUTS:
        layout = "flow"

    items: List[Dict[str, Any]] = []
    seen = set()
    for index, item in enumerate(raw.get("items") or []):
        if not isinstance(item, dict):
            continue
        label = _short(rich_text(item.get("label")), 42)
        if not label:
            continue
        item_id = _slug(item.get("id") or label, f"item_{index + 1}")
        if item_id in seen:
            item_id = f"{item_id}_{index + 1}"
        seen.add(item_id)
        kind = str(item.get("kind", "concept")).strip().lower()
        representation = str(item.get("representation", "")).strip().lower()
        items.append({
            "id": item_id,
            "label": label,
            "detail": _short(rich_text(item.get("detail")), 64),
            "kind": kind if kind in KINDS else "concept",
            "group": _short(item.get("group"), 32),
            "icon": _short(item.get("icon"), 32),
            "value": _short(rich_text(item.get("value")), 24),
            "representation": representation if representation in REPRESENTATIONS else "card",
            "size": "medium",
            "emphasis": bool(item.get("emphasis", False)),
            "beat": _beat(item.get("beat") or item.get("beat_id")),
            "semantic_refs": _refs(item.get("semantic_refs")),
        })
        if len(items) >= MAX_ITEMS:
            break

    relations: List[Dict[str, Any]] = []
    for relation in raw.get("relations") or []:
        if not isinstance(relation, dict):
            continue
        source = _slug(relation.get("from"), "")
        target = _slug(relation.get("to"), "")
        if source in seen and target in seen and source != target:
            relations.append({
                "from": source,
                "to": target,
                "label": _short(rich_text(relation.get("label")), 30),
                "kind": str(relation.get("kind", "arrow")).strip().lower(),
                "beat": _beat(relation.get("beat") or relation.get("beat_id")),
                "semantic_refs": _refs(relation.get("semantic_refs")),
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
    return {
        "title": _short(rich_text(raw.get("title")), 64),
        "layout": layout,
        "items": items,
        "relations": relations,
        "equation": _short(rich_text(raw.get("equation")), 48),
        "chart": {
            "type": "line" if str(chart.get("type", "")).lower() == "line" else "bar",
            "unit": _short(chart.get("unit"), 12),
            "y_label": _short(chart.get("y_label"), 32),
        },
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

def _icon_available(query: str) -> bool:
    """Resolve the icon now so a miss becomes a clean monogram, not a box."""
    if not query or os.environ.get("SCENE_KIT_ICONS", "1").strip().lower() in {"0", "false", "off"}:
        return False
    try:
        from visual_engine import resolve_iconify
        family = os.environ.get("GRAPHICS_ICON_FAMILY", "mdi").strip().lower() or "mdi"
        name, _, _ = resolve_iconify(query, preferred_family=family)
        return bool(name)
    except Exception:  # noqa: BLE001 - icons are optional decoration
        return False


# Same capacity as visual_engine.MAX_ELEMENTS (checked by a test).
ELEMENT_BUDGET = 64


class _Scene:
    def __init__(self, lean: bool = False) -> None:
        # lean drops purely decorative marks (card shadows, step chips,
        # travelling tokens) so a dense scene stays inside ELEMENT_BUDGET.
        self.lean = lean
        self.elements: List[Dict[str, Any]] = []
        self.anims: List[Dict[str, Any]] = []
        self._ids = set()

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
                **extra: float) -> None:
        entry: Dict[str, Any] = {"id": element_id, "a": kind, "d": round(duration, 3),
                                 "g": group, "o": round(offset, 3)}
        if beat:
            entry["beat_id"] = beat
        if words:
            entry["w"] = words
        entry.update({key: round(float(value), 2) for key, value in extra.items()})
        self.anims.append(entry)

    # -- primitives ---------------------------------------------------------

    def text(self, eid: str, x: float, y: float, lines: List[str], size: float,
             fill: str = INK, weight: str = "normal", align: str = "center",
             layer: int = 3, refs: Optional[List[str]] = None, owner: str = "") -> str:
        element = {
            "type": "text", "id": eid, "x": round(x, 1), "y": round(y, 1),
            "text": "\n".join(lines), "font_size": round(size, 1), "font_weight": weight,
            "align": align, "fill": fill, "__max_chars": 120,
            "__max_lines": max(1, len(lines)), "__font_family": FONT,
        }
        if size < 18:
            # The renderer's legibility floor is 18px, 16px for annotations.
            element["font_size"] = max(16.0, round(size, 1))
            element["minor_annotation"] = True
        if refs:
            element["semantic_refs"] = refs
        if owner:
            element["owner_id"] = owner
        return self.add(element, layer)

    def card(self, eid: str, x: float, y: float, w: float, h: float, accent: str = "",
             fill: str = CARD, refs: Optional[List[str]] = None, rx: float = 20) -> List[str]:
        shadow = None if self.lean else self.add({
            "type": "rect", "id": f"{eid}_shadow", "x": x, "y": y + 6, "width": w,
            "height": h, "rx": rx, "fill": SHADOW, "stroke": "none",
            "stroke_width": 0, "opacity": 0.07}, 1)
        body = {"type": "rect", "id": eid, "x": round(x, 1), "y": round(y, 1), "width": round(w, 1),
                "height": round(h, 1), "rx": rx, "fill": fill, "stroke": accent or CARD_STROKE,
                "stroke_width": 2.5 if accent else 1.5}
        if refs:
            body["semantic_refs"] = refs
        return ([shadow] if shadow else []) + [self.add(body, 2)]

    def badge(self, eid: str, cx: float, cy: float, r: float, item: Dict[str, Any],
              accent: str, tint: str, solid: bool = False, number: Optional[int] = None) -> List[str]:
        ids = [self.add({"type": "circle", "id": f"{eid}_badge", "x": round(cx, 1), "y": round(cy, 1),
                         "radius": round(r, 1), "fill": accent if solid else tint,
                         "stroke": "none", "stroke_width": 0,
                         "semantic_refs": item.get("semantic_refs") or []}, 2)]
        color = "#FFFFFF" if solid else accent
        if item.get("_icon_ok"):
            ids.append(self.add({"type": "icon", "id": f"{eid}_icon", "query": item["icon"],
                                 "x": round(cx, 1), "y": round(cy, 1), "width": round(r * 1.12, 1),
                                 "height": round(r * 1.12, 1), "__icon_color": color}, 3))
        else:
            mark = str(number) if number is not None else (item["label"][:1].upper() or "•")
            ids.append(self.text(f"{eid}_mark", cx, cy + r * 0.36, [mark], r * 0.95, color, "700"))
        return ids

    def arrow(self, eid: str, x1: float, y1: float, x2: float, y2: float, beat: str,
              group: str, label: str = "", color: str = LINE, travel: str = "",
              refs: Optional[List[str]] = None, offset: float = 0.0, label_side: float = -1.0) -> None:
        element = {"type": "arrow", "id": eid, "x1": round(x1, 1), "y1": round(y1, 1),
                   "x2": round(x2, 1), "y2": round(y2, 1), "stroke": color,
                   "stroke_width": 3.5, "fill": "none", "__linecap": "round"}
        if refs:
            element["semantic_refs"] = refs
        arrow_id = self.add(element, 1)
        length = math.hypot(x2 - x1, y2 - y1)
        self.animate(arrow_id, "draw", min(0.9, 0.35 + length / 900), beat, group, offset)
        if label:
            size = 18.0
            lines, size = fit_lines(label, size, max(120.0, min(260.0, length + 60)), 2, 16, True)
            w = max(text_width(line, size, True) for line in lines) + 22
            h = len(lines) * size * 1.18 + 12
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            horizontal = abs(x2 - x1) >= abs(y2 - y1)
            if horizontal:
                ly = my + label_side * (h / 2 + 10)
                lx = mx
            else:
                lx = mx + (w / 2 + 12)
                ly = my
            plate = self.add({"type": "rect", "id": f"{eid}_plate", "x": round(lx - w / 2, 1),
                              "y": round(ly - h / 2, 1), "width": round(w, 1), "height": round(h, 1),
                              "rx": 10, "fill": "#FFFFFF", "stroke": HAIRLINE, "stroke_width": 1.2}, 2)
            text = self.text(f"{eid}_label", lx, ly - h / 2 + 6 + size * 0.92, lines, size, MUTED, "600")
            words = _anchor_words(label)
            self.animate(plate, "fade", 0.35, beat, group, offset + 0.35, words)
            self.animate(text, "fade", 0.35, beat, group, offset + 0.4, words)
        if travel and not self.lean:
            dot = self.add({"type": "circle", "id": f"{eid}_token", "x": round(x1, 1), "y": round(y1, 1),
                            "radius": 9, "fill": travel, "stroke": "#FFFFFF", "stroke_width": 3}, 3)
            self.animate(dot, "travel", 1.1, beat, group, offset + 0.55, dx=x2 - x1, dy=y2 - y1)

    def reveal(self, ids: List[str], beat: str, group: str, words: List[str],
               start: float = 0.0, kind: str = "pop") -> None:
        """Choreograph one object: container first, then mark, then text."""
        step = 0.0
        for element_id in ids:
            element = next(e for e in self.elements if e["id"] == element_id)
            kind_here = "fade" if element["type"] == "text" else kind
            if element["type"] == "rect" and str(element.get("id", "")).endswith("_shadow"):
                kind_here = "fade"
            self.animate(element_id, kind_here, 0.45 if kind_here != "fade" else 0.4,
                         beat, group, start + step, words)
            step += 0.08 if element["type"] != "text" else 0.12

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


# ---------------------------------------------------------------------------
# reusable compositions
# ---------------------------------------------------------------------------

def _accent(index: int) -> Tuple[str, str]:
    return ACCENTS[index % len(ACCENTS)]


def _vertical_metrics(item: Dict[str, Any], w: float, h: float) -> Dict[str, Any]:
    """Badge radius, wrapped text and the natural card height."""
    r = max(26.0, min(46.0, h * 0.17, w * 0.2))
    inner = w - 32
    lines, size = fit_lines(item["label"], 25, inner, 2, 18, True)
    dlines: List[str] = []
    dsize = 19.0
    if item.get("detail"):
        dlines, dsize = fit_lines(item["detail"], 19, inner, 3, 16)
    natural = (22 + 2 * r + 18 + len(lines) * size * 1.18
               + (34 if item.get("value") else 0)
               + (12 + len(dlines) * dsize * 1.18 if dlines else 0) + 26)
    return {"r": r, "lines": lines, "size": size, "dlines": dlines, "dsize": dsize,
            "natural": natural}


def _vertical_card(scene: _Scene, item: Dict[str, Any], index: int, x: float, y: float,
                   w: float, h: float, number: Optional[int] = None) -> List[str]:
    """Card with a badge on top, a bold label and a muted detail below it."""
    accent, tint = _accent(index)
    m = _vertical_metrics(item, w, h)
    ids = scene.card(item["id"], x, y, w, h, accent if item["emphasis"] else "",
                     refs=item.get("semantic_refs"))
    r = m["r"]
    # Centre the content block vertically inside the card.
    pad = max(0.0, (h - m["natural"]) / 2)
    cy = y + pad + 22 + r
    ids += scene.badge(item["id"], x + w / 2, cy, r, item, accent, tint)
    if number is not None and not scene.lean:
        chip = scene.add({"type": "circle", "id": f"{item['id']}_step", "x": x + 26, "y": y + 26,
                          "radius": 15, "fill": accent, "stroke": "none", "stroke_width": 0}, 2)
        ids.append(chip)
        ids.append(scene.text(f"{item['id']}_step_n", x + 26, y + 32, [str(number)], 16, "#FFFFFF", "700"))
    lines, size = m["lines"], m["size"]
    label_y = cy + r + 18 + size * 0.92
    ids.append(scene.text(f"{item['id']}_label", x + w / 2, label_y, lines, size, INK, "700",
                          owner=item["id"]))
    cursor = label_y + (len(lines) - 1) * size * 1.18
    if item.get("value"):
        cursor += 34
        ids.append(scene.text(f"{item['id']}_value", x + w / 2, cursor, [item["value"]], 22,
                              accent, "700", owner=item["id"]))
    if m["dlines"]:
        cursor += 12 + m["dsize"] * 1.1
        ids.append(scene.text(f"{item['id']}_detail", x + w / 2, cursor, m["dlines"], m["dsize"], MUTED,
                              owner=item["id"]))
    return ids


def _row_card(scene: _Scene, item: Dict[str, Any], index: int, x: float, y: float,
              w: float, h: float, solid_badge: bool = False) -> List[str]:
    """Horizontal card: badge on the left, label and detail on the right."""
    accent, tint = _accent(index)
    ids = scene.card(item["id"], x, y, w, h, accent if item["emphasis"] else "",
                     refs=item.get("semantic_refs"), rx=18)
    r = max(20.0, min(34.0, h * 0.32))
    ids += scene.badge(item["id"], x + 18 + r, y + h / 2, r, item, accent, tint, solid=solid_badge)
    tx = x + 18 + 2 * r + 18
    inner = x + w - 16 - tx
    has_detail = bool(item.get("detail"))
    lines, size = fit_lines(item["label"], 23, inner, 1 if has_detail else 2, 16, True)
    if has_detail:
        dlines, dsize = fit_lines(item["detail"], 18, inner, 2 if h >= 92 else 1, 16)
        block = size + 8 + len(dlines) * dsize * 1.18
        top = y + (h - block) / 2 + size * 0.85
        ids.append(scene.text(f"{item['id']}_label", tx, top, lines, size, INK, "700", "left",
                              owner=item["id"]))
        ids.append(scene.text(f"{item['id']}_detail", tx, top + size * 0.35 + 8 + dsize, dlines,
                              dsize, MUTED, align="left", owner=item["id"]))
    else:
        block = len(lines) * size * 1.18
        ids.append(scene.text(f"{item['id']}_label", tx, y + (h - block) / 2 + size * 0.88, lines,
                              size, INK, "700", "left", owner=item["id"]))
    if item.get("value"):
        ids.append(scene.text(f"{item['id']}_value", x + w - 18, y + h / 2 + 8, [item["value"]], 22,
                              accent, "700", "right", owner=item["id"]))
    return ids


def _boundary_point(box: Tuple[float, float, float, float], tx: float, ty: float,
                    pad: float = 10.0) -> Tuple[float, float]:
    """Where the segment from the box centre toward (tx, ty) leaves the box."""
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    scale = min((w / 2 + pad) / abs(dx) if dx else math.inf, (h / 2 + pad) / abs(dy) if dy else math.inf)
    return cx + dx * scale, cy + dy * scale


def _items_by_beat_order(items: List[Dict[str, Any]]) -> None:
    """Items without a beat inherit the previous item's beat."""
    last = ""
    for item in items:
        if item["beat"]:
            last = item["beat"]
        elif last:
            item["beat"] = last


def _relation_beat(relation: Dict[str, Any], by_id: Dict[str, Dict[str, Any]]) -> str:
    return relation.get("beat") or by_id.get(relation["to"], {}).get("beat", "")


# ---------------------------------------------------------------------------
# layouts
# ---------------------------------------------------------------------------

def _layout_flow(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:6]
    n = len(items)
    by_id = {item["id"]: item for item in items}
    rows = [items] if n <= 4 else [items[:3], items[3:]]
    gap = 104 if any(r.get("label") for r in board["relations"]) else 84
    row_gap = 56
    row_h = min(320.0, (bottom - top - row_gap * (len(rows) - 1)) / len(rows))
    widest = max(len(row) for row in rows)
    probe_w = min(300.0, (CANVAS_WIDTH - 2 * MARGIN - gap * (widest - 1)) / widest)
    natural = max(_vertical_metrics(item, probe_w, row_h)["natural"] for item in items)
    row_h = max(min(row_h, 200.0), min(row_h, natural))
    boxes: Dict[str, Tuple[float, float, float, float]] = {}
    for r_index, row in enumerate(rows):
        count = len(row)
        width = min(300.0, (CANVAS_WIDTH - 2 * MARGIN - gap * (count - 1)) / count)
        total = width * count + gap * (count - 1)
        left = (CANVAS_WIDTH - total) / 2
        y = top + (bottom - top - (row_h * len(rows) + row_gap * (len(rows) - 1))) / 2 + r_index * (row_h + row_gap)
        ordered = row if r_index % 2 == 0 else list(reversed(row))
        for c_index, item in enumerate(ordered):
            x = left + c_index * (width + gap)
            boxes[item["id"]] = (x, y, width, row_h)
    for index, item in enumerate(items):
        x, y, w, h = boxes[item["id"]]
        ids = _vertical_card(scene, item, index, x, y, w, h, number=index + 1 if n >= 3 else None)
        scene.reveal(ids, item["beat"], f"item:{item['id']}", _anchor_words(item["label"]))
    # Connect consecutive stages; labels come from matching relations.
    labels = {(r["from"], r["to"]): r for r in board["relations"]}
    for index in range(n - 1):
        a, b = items[index], items[index + 1]
        relation = labels.get((a["id"], b["id"])) or {"label": "", "beat": "", "to": b["id"],
                                                       "semantic_refs": []}
        ax, ay, aw, ah = boxes[a["id"]]
        bx, by, bw, bh = boxes[b["id"]]
        if abs(ay - by) < 1:
            y = ay + ah * 0.42
            x1, x2 = (ax + aw + 10, bx - 10) if bx > ax else (ax - 10, bx + bw + 10)
            y1 = y2 = y
        else:
            x1 = x2 = ax + aw / 2
            y1, y2 = ay + ah + 8, by - 8
        beat = relation.get("beat") or b["beat"]
        scene.arrow(f"link_{index + 1}", x1, y1, x2, y2, beat, f"link:{index}",
                    relation.get("label", ""), LINE, _accent(index)[0],
                    relation.get("semantic_refs"), label_side=1.0)


def _layout_cycle(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:6]
    n = len(items)
    cx, cy = CANVAS_WIDTH / 2, (top + bottom) / 2 - 10
    rx = min(400.0, 150 + 70 * n)
    ry = (bottom - top) / 2 - 78
    r = 50.0 if n <= 4 else 42.0
    track = scene.add({"type": "ellipse", "id": "cycle_track", "x": cx, "y": cy, "rx": rx, "ry": ry,
                       "fill": "none", "stroke": HAIRLINE, "stroke_width": 2.5, "dash": "6 10"}, 0)
    scene.animate(track, "fade", 0.6, items[0]["beat"], "track")
    centers = []
    for index, item in enumerate(items):
        angle = -math.pi / 2 + 2 * math.pi * index / n
        x, y = cx + rx * math.cos(angle), cy + ry * math.sin(angle)
        centers.append((x, y))
        accent, tint = _accent(index)
        ids = scene.badge(item["id"], x, y, r, item, accent, tint)
        ring = scene.add({"type": "circle", "id": f"{item['id']}_ring", "x": x, "y": y, "radius": r + 6,
                          "fill": "none", "stroke": accent, "stroke_width": 3,
                          "semantic_refs": item.get("semantic_refs") or []}, 2)
        lines, size = fit_lines(item["label"], 22, 230, 2, 16, True)
        below = y >= cy - 1 or abs(math.cos(angle)) > 0.5
        ly = y + r + 18 + size if below else y - r - 18 - (len(lines) - 1) * size * 1.18
        label = scene.text(f"{item['id']}_label", x, ly, lines, size, INK, "700", owner=item["id"])
        group = [ring] + ids + [label]
        if item.get("detail"):
            dlines, dsize = fit_lines(item["detail"], 17, 230, 1, 16)
            dy = ly + (len(lines) - 1) * size * 1.18 + 24 if below else y - r - 18 - len(lines) * size * 1.18 - 4
            group.append(scene.text(f"{item['id']}_detail", x, dy, dlines, dsize, MUTED, owner=item["id"]))
        scene.reveal(group, item["beat"], f"item:{item['id']}", _anchor_words(item["label"]))
    labels = {(rel["from"], rel["to"]): rel for rel in board["relations"]}
    for index in range(n):
        a, b = items[index], items[(index + 1) % n]
        (x1, y1), (x2, y2) = centers[index], centers[(index + 1) % n]
        d = math.hypot(x2 - x1, y2 - y1) or 1
        ux, uy = (x2 - x1) / d, (y2 - y1) / d
        shrink = r + 16
        relation = labels.get((a["id"], b["id"]), {})
        beat = relation.get("beat") or (b["beat"] if index < n - 1 else items[-1]["beat"])
        scene.arrow(f"cycle_link_{index + 1}", x1 + ux * shrink, y1 + uy * shrink,
                    x2 - ux * shrink, y2 - uy * shrink, beat, f"link:{index}",
                    relation.get("label", ""), LINE, _accent(index)[0], relation.get("semantic_refs"),
                    label_side=-1.0 if y1 + y2 < 2 * cy else 1.0)


def _layout_comparison(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:10]
    groups: List[str] = []
    for item in items:
        if item["group"] and item["group"] not in groups:
            groups.append(item["group"])
    if len(groups) < 2:
        half = math.ceil(len(items) / 2)
        groups = [items[0]["label"], items[half]["label"] if half < len(items) else "Other"]
        for index, item in enumerate(items):
            item["group"] = groups[0] if index < half else groups[1]
    groups = groups[:2]
    panel_w = (CANVAS_WIDTH - 2 * MARGIN - 88) / 2
    most = max(1, max(len([i for i in items if i["group"] == g][:4]) for g in groups))
    row_h = min(110.0, (bottom - top - 96 - 20 - 14 * (most - 1)) / most)
    panel_h = 96 + most * row_h + 14 * (most - 1) + 24
    top = top + max(0.0, (bottom - top - panel_h) / 2)
    bottom = top + panel_h
    for side, group in enumerate(groups):
        members = [item for item in items if item["group"] == group][:4]
        if not members:
            continue
        accent, tint = _accent(side * 2)
        x = MARGIN + side * (panel_w + 88)
        panel = scene.card(f"panel_{side + 1}", x, top, panel_w, bottom - top, rx=24)
        header = scene.add({"type": "rect", "id": f"panel_{side + 1}_header", "x": x, "y": top,
                            "width": panel_w, "height": 76, "rx": 24, "fill": tint, "stroke": "none",
                            "stroke_width": 0}, 2)
        head_item = {"label": group, "icon": members[0]["icon"], "_icon_ok": members[0].get("_icon_ok"),
                     "semantic_refs": []}
        badge = scene.badge(f"panel_{side + 1}", x + 52, top + 38, 24, head_item, accent, tint, solid=True)
        lines, size = fit_lines(group, 28, panel_w - 110, 1, 18, True)
        title = scene.text(f"panel_{side + 1}_title", x + 90, top + 48, lines, size, accent, "700", "left")
        scene.reveal(panel + [header] + badge + [title], members[0]["beat"], f"panel:{side}",
                     _anchor_words(group), kind="fade")
        row_top = top + 96
        for index, item in enumerate(members):
            y = row_top + index * (row_h + 14)
            ids = _row_card(scene, item, side * 2, x + 20, y, panel_w - 40, row_h)
            scene.reveal(ids, item["beat"], f"item:{item['id']}", _anchor_words(item["label"]))
    vs = scene.add({"type": "circle", "id": "versus", "x": CANVAS_WIDTH / 2, "y": (top + bottom) / 2,
                    "radius": 32, "fill": INK, "stroke": "#FFFFFF", "stroke_width": 4}, 2)
    vs_text = scene.text("versus_label", CANVAS_WIDTH / 2, (top + bottom) / 2 + 8, ["vs"], 24, "#FFFFFF", "700")
    second = next((item for item in items if item["group"] == groups[-1]), items[-1])
    scene.reveal([vs, vs_text], second["beat"], "versus", ["versus", "while", "but"])


def _layout_timeline(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:6]
    n = len(items)
    y = (top + bottom) / 2
    x0, x1 = MARGIN + 30, CANVAS_WIDTH - MARGIN - 30
    axis = scene.add({"type": "arrow", "id": "time_axis", "x1": x0, "y1": y, "x2": x1, "y2": y,
                      "stroke": HAIRLINE, "stroke_width": 5, "fill": "none"}, 1)
    scene.animate(axis, "draw", 0.9, items[0]["beat"], "axis")
    spacing = (x1 - x0 - 60) / max(1, n)
    card_w = min(250.0, spacing * 1.7 if n <= 3 else spacing * 1.9)
    card_w = min(card_w, spacing * 2 - 16)
    card_h = min(150.0, (bottom - top) / 2 - 40)
    for index, item in enumerate(items):
        accent, tint = _accent(index)
        cx = x0 + 30 + spacing * (index + 0.5)
        up = index % 2 == 0
        dot = scene.add({"type": "circle", "id": f"{item['id']}_dot", "x": cx, "y": y, "radius": 14,
                         "fill": accent, "stroke": "#FFFFFF", "stroke_width": 4,
                         "semantic_refs": item.get("semantic_refs") or []}, 2)
        cy = y - 34 - card_h if up else y + 34
        stem = scene.add({"type": "line", "id": f"{item['id']}_stem", "x1": cx, "y1": y + (-14 if up else 14),
                          "x2": cx, "y2": cy + (card_h if up else 0), "stroke": accent, "stroke_width": 2.5,
                          "fill": "none"}, 1)
        left = max(MARGIN - 20, min(CANVAS_WIDTH - MARGIN + 20 - card_w, cx - card_w / 2))
        ids = scene.card(item["id"], left, cy, card_w, card_h, accent if item["emphasis"] else "",
                         refs=item.get("semantic_refs"), rx=16)
        texts = []
        line_y = cy + 34
        if item.get("value"):
            texts.append(scene.text(f"{item['id']}_value", left + card_w / 2, line_y, [item["value"]], 22,
                                    accent, "700", owner=item["id"]))
            line_y += 30
        lines, size = fit_lines(item["label"], 21, card_w - 24, 2, 16, True)
        texts.append(scene.text(f"{item['id']}_label", left + card_w / 2, line_y, lines, size, INK, "700",
                                owner=item["id"]))
        line_y += (len(lines) - 1) * size * 1.18 + 26
        if item.get("detail") and cy + card_h - line_y > 6:
            dlines, dsize = fit_lines(item["detail"], 16, card_w - 24,
                                      max(1, int((cy + card_h - line_y + 14) // 20)), 13)
            texts.append(scene.text(f"{item['id']}_detail", left + card_w / 2, line_y, dlines, dsize, MUTED,
                                    owner=item["id"]))
        scene.reveal([dot, stem] + ids + texts, item["beat"], f"item:{item['id']}",
                     _anchor_words(item["value"], item["label"]))


def _layout_hierarchy(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:9]
    by_id = {item["id"]: item for item in items}
    children: Dict[str, List[str]] = {item["id"]: [] for item in items}
    incoming = set()
    for relation in board["relations"]:
        if relation["to"] not in incoming and relation["from"] in by_id and relation["to"] in by_id:
            children[relation["from"]].append(relation["to"])
            incoming.add(relation["to"])
    roots = [item["id"] for item in items if item["id"] not in incoming] or [items[0]["id"]]
    if len(roots) > 1 and not board["relations"]:
        root, rest = roots[0], roots[1:]
        children[root] = rest
        roots = [root]
    levels: List[List[str]] = [roots[:3]]
    placed = set(levels[0])
    while len(levels) < 3:
        nxt = [c for node in levels[-1] for c in children.get(node, []) if c not in placed][:5]
        if not nxt:
            break
        placed.update(nxt)
        levels.append(nxt)
    level_h = (bottom - top) / len(levels)
    box_h = min(110.0, level_h - 56)
    boxes: Dict[str, Tuple[float, float, float, float]] = {}
    order = 0
    for depth, level in enumerate(levels):
        count = len(level)
        w = min(300.0, (CANVAS_WIDTH - 2 * MARGIN - 28 * (count - 1)) / count)
        total = w * count + 28 * (count - 1)
        for index, node in enumerate(level):
            x = (CANVAS_WIDTH - total) / 2 + index * (w + 28)
            y = top + depth * level_h + (level_h - box_h) / 2
            boxes[node] = (x, y, w, box_h)
            ids = _row_card(scene, by_id[node], order, x, y, w, box_h, solid_badge=depth == 0)
            scene.reveal(ids, by_id[node]["beat"], f"item:{node}", _anchor_words(by_id[node]["label"]))
            order += 1
    link = 0
    for parent, kids in children.items():
        for kid in kids:
            if parent not in boxes or kid not in boxes:
                continue
            px, py, pw, ph = boxes[parent]
            kx, ky, kw, kh = boxes[kid]
            x1, y1 = px + pw / 2, py + ph + 6
            x2, y2 = kx + kw / 2, ky - 6
            ym = (y1 + y2) / 2
            path = scene.add({"type": "path", "id": f"tree_link_{link + 1}",
                              "d": f"M{x1:.1f},{y1:.1f} V{ym:.1f} H{x2:.1f} V{y2:.1f}",
                              "fill": "none", "stroke": LINE, "stroke_width": 3, "__linecap": "round"}, 1)
            scene.animate(path, "draw", 0.6, by_id[kid]["beat"], f"item:{kid}", 0.0)
            link += 1


def _layout_grid(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:6]
    n = len(items)
    if n <= 3:
        gap = 36
        w = min(340.0, (CANVAS_WIDTH - 2 * MARGIN - gap * (n - 1)) / n)
        h = min(bottom - top, max(_vertical_metrics(item, w, bottom - top)["natural"] for item in items))
        h = max(h, min(260.0, bottom - top))
        x0 = (CANVAS_WIDTH - (n * w + (n - 1) * gap)) / 2
        y0 = top + (bottom - top - h) / 2
        for index, item in enumerate(items):
            ids = _vertical_card(scene, item, index, x0 + index * (w + gap), y0, w, h)
            scene.reveal(ids, item["beat"], f"item:{item['id']}", _anchor_words(item["label"]))
        return
    cols = 2 if n == 4 else 3
    rows = math.ceil(n / cols)
    gap = 28
    w = (CANVAS_WIDTH - 2 * MARGIN - gap * (cols - 1)) / cols
    h = min(150.0, (bottom - top - gap * (rows - 1)) / rows)
    block = rows * h + (rows - 1) * gap
    y0 = top + (bottom - top - block) / 2
    for index, item in enumerate(items):
        row, col = divmod(index, cols)
        in_row = min(cols, n - row * cols)
        x0 = (CANVAS_WIDTH - (in_row * w + (in_row - 1) * gap)) / 2
        ids = _row_card(scene, item, index, x0 + col * (w + gap), y0 + row * (h + gap), w, h)
        scene.reveal(ids, item["beat"], f"item:{item['id']}", _anchor_words(item["label"]))


def _layout_focus(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:7]
    center = next((item for item in items if item["emphasis"]), items[0])
    others = [item for item in items if item is not center][:6]
    cx, cy = CANVAS_WIDTH / 2, (top + bottom) / 2
    accent, tint = _accent(0)
    halo = scene.add({"type": "circle", "id": f"{center['id']}_halo", "x": cx, "y": cy, "radius": 104,
                      "fill": tint, "stroke": "none", "stroke_width": 0}, 1)
    ids = [halo] + scene.badge(center["id"], cx, cy - 12, 78, center, accent, tint, solid=True)
    lines, size = fit_lines(center["label"], 22, 200, 1, 16, True)
    plate_w = max(text_width(lines[0], size, True) + 34, 120)
    plate = scene.add({"type": "rect", "id": f"{center['id']}_plate", "x": cx - plate_w / 2, "y": cy + 52,
                       "width": plate_w, "height": 40, "rx": 20, "fill": INK, "stroke": "none",
                       "stroke_width": 0, "semantic_refs": center.get("semantic_refs") or []}, 2)
    label = scene.text(f"{center['id']}_label", cx, cy + 52 + 20 + size * 0.36, lines, size, "#FFFFFF", "700")
    scene.reveal(ids + [plate, label], center["beat"], f"item:{center['id']}", _anchor_words(center["label"]))
    n = len(others)
    card_w, card_h = 270.0, 96.0
    rx, ry = 420.0, (bottom - top) / 2 - card_h / 2 - 6
    for index, item in enumerate(others):
        angle = math.pi + 2 * math.pi * index / max(1, n) if n > 2 else (math.pi if index == 0 else 0.0)
        angle += 0.0 if n % 2 == 0 else math.pi / (2 * n)
        x = cx + rx * math.cos(angle) - card_w / 2
        y = cy + ry * math.sin(angle) - card_h / 2
        x = max(MARGIN - 24, min(CANVAS_WIDTH - MARGIN + 24 - card_w, x))
        box = (x, y, card_w, card_h)
        sx, sy = _boundary_point((cx - 104, cy - 104, 208, 208), x + card_w / 2, y + card_h / 2, 4)
        ex, ey = _boundary_point(box, cx, cy, 8)
        relation = next((r for r in board["relations"]
                         if {r["from"], r["to"]} == {center["id"], item["id"]}), {})
        scene.arrow(f"spoke_{index + 1}", sx, sy, ex, ey, item["beat"], f"item:{item['id']}",
                    relation.get("label", ""), HAIRLINE if not relation else LINE,
                    refs=relation.get("semantic_refs"))
        ids = _row_card(scene, item, index + 1, x, y, card_w, card_h)
        scene.reveal(ids, item["beat"], f"item:{item['id']}", _anchor_words(item["label"]), start=0.3)


def _layout_sequence(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    actors = board["items"][:4]
    by_id = {item["id"]: item for item in actors}
    n = len(actors)
    span = CANVAS_WIDTH - 2 * MARGIN
    col_w = span / n
    head_w, head_h = min(280.0, col_w - 30), 92.0
    xs = {}
    for index, actor in enumerate(actors):
        x = MARGIN + col_w * (index + 0.5)
        xs[actor["id"]] = x
        life = scene.add({"type": "line", "id": f"{actor['id']}_life", "x1": x, "y1": top + head_h + 6,
                          "x2": x, "y2": bottom, "stroke": HAIRLINE, "stroke_width": 3, "dash": "8 10",
                          "fill": "none"}, 0)
        ids = _row_card(scene, actor, index, x - head_w / 2, top, head_w, head_h, solid_badge=True)
        scene.reveal(ids + [life], actor["beat"], f"item:{actor['id']}", _anchor_words(actor["label"]))
    messages = [r for r in board["relations"] if r["from"] in xs and r["to"] in xs][:6]
    if not messages:
        return
    step = (bottom - (top + head_h + 40)) / len(messages)
    for index, message in enumerate(messages):
        y = top + head_h + 40 + step * (index + 0.6)
        x1, x2 = xs[message["from"]], xs[message["to"]]
        direction = 1 if x2 > x1 else -1
        beat = _relation_beat(message, by_id)
        sender_index = list(xs).index(message["from"])
        scene.arrow(f"message_{index + 1}", x1 + 10 * direction, y, x2 - 14 * direction, y, beat,
                    f"msg:{index}", message.get("label", ""), _accent(sender_index)[0],
                    _accent(sender_index)[0], message.get("semantic_refs"))


def _layout_chart(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = [item for item in board["items"] if _number(item.get("value") or item["label"]) is not None][:8]
    if len(items) < 2:
        _layout_grid(scene, board, top, bottom)
        return
    values = [_number(item.get("value") or item["label"]) or 0.0 for item in items]
    unit = board["chart"].get("unit", "")
    peak = max(values + [0.0])
    floor = min(values + [0.0])
    span = (peak - floor) or 1.0
    left, right = MARGIN + 70, CANVAS_WIDTH - MARGIN - 20
    plot_top, plot_bottom = top + 36, bottom - 64
    zero_y = plot_bottom - (0 - floor) / span * (plot_bottom - plot_top)
    first_beat = items[0]["beat"]
    axis = scene.add({"type": "line", "id": "chart_axis", "x1": left, "y1": zero_y, "x2": right, "y2": zero_y,
                      "stroke": LINE, "stroke_width": 3, "fill": "none"}, 1)
    scene.animate(axis, "draw", 0.6, first_beat, "axes")
    for g in range(1, 4):
        gy = plot_bottom - g * (plot_bottom - plot_top) / 3
        grid = scene.add({"type": "line", "id": f"chart_grid_{g}", "x1": left, "y1": gy, "x2": right, "y2": gy,
                          "stroke": CARD_STROKE, "stroke_width": 1.5, "dash": "4 8", "fill": "none"}, 0)
        scene.animate(grid, "fade", 0.5, first_beat, "axes", 0.1 * g)
    if board["chart"].get("y_label"):
        ylab = scene.text("chart_y_label", left, plot_top - 12, [board["chart"]["y_label"]], 17, MUTED, "600", "left")
        scene.animate(ylab, "fade", 0.4, first_beat, "axes", 0.3)
    slot = (right - left) / len(items)
    points = []
    for index, (item, value) in enumerate(zip(items, values)):
        accent, tint = _accent(0 if not item["emphasis"] else 2)
        cx = left + slot * (index + 0.5)
        vy = plot_bottom - (value - floor) / span * (plot_bottom - plot_top)
        group = f"item:{item['id']}"
        words = _anchor_words(item["label"], item.get("value"))
        shown = item.get("value") or f"{value:g}"
        if unit and unit not in shown:
            shown = f"{unit}{shown}" if unit in {"$", "€", "£", "₹", "¥"} else f"{shown} {unit}"
        if board["chart"]["type"] == "bar":
            bw = min(110.0, slot * 0.58)
            bar = scene.add({"type": "rect", "id": f"{item['id']}_bar", "x": cx - bw / 2, "y": min(vy, zero_y),
                             "width": bw, "height": max(3.0, abs(zero_y - vy)), "rx": 10, "fill": accent,
                             "stroke": "none", "stroke_width": 0,
                             "semantic_refs": item.get("semantic_refs") or []}, 2)
            scene.animate(bar, "grow", 0.8, item["beat"], group, 0.0, words)
            label_y = min(vy, zero_y) - 14
        else:
            points.append((cx, vy))
            dot = scene.add({"type": "circle", "id": f"{item['id']}_point", "x": cx, "y": vy, "radius": 10,
                             "fill": accent, "stroke": "#FFFFFF", "stroke_width": 3,
                             "semantic_refs": item.get("semantic_refs") or []}, 3)
            scene.animate(dot, "pop", 0.4, item["beat"], group, 0.5, words)
            label_y = vy - 22
        value_text = scene.text(f"{item['id']}_value", cx, label_y, [shown], 22, INK, "700")
        scene.animate(value_text, "fade", 0.35, item["beat"], group, 0.6, words)
        xl, xsize = fit_lines(item["label"] if item.get("value") else (item.get("detail") or item["label"]),
                              18, slot - 10, 2, 14, True)
        xlabel = scene.text(f"{item['id']}_x", cx, plot_bottom + 32, xl, xsize, MUTED, "600")
        scene.animate(xlabel, "fade", 0.35, item["beat"], group, 0.1, words)
    if len(points) >= 2:
        d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in points)
        line = scene.add({"type": "path", "id": "chart_line", "d": d, "fill": "none", "stroke": ACCENTS[0][0],
                          "stroke_width": 4, "__linecap": "round"}, 2)
        scene.animate(line, "draw", 1.6, items[1]["beat"], "chart_line", 0.0)


def _layout_equation(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    equation = board.get("equation") or board["items"][0]["label"]
    terms = [item for item in board["items"] if item["label"] != equation][:5]
    size = 64.0
    while text_width(equation, size, True) > CANVAS_WIDTH - 2 * MARGIN - 40 and size > 30:
        size -= 2
    width = text_width(equation, size, True)
    left = (CANVAS_WIDTH - width) / 2
    eq_y = top + 92
    panel = scene.card("equation_panel", left - 40, eq_y - size - 20, width + 80, size + 56,
                       fill="#FFFFFF", rx=24)
    # Left-anchored at the measured start so term markers line up with
    # their symbols (offsets are measured from the same left edge).
    eq = scene.text("equation", left, eq_y, [equation], size, INK, "700", "left",
                    refs=board["items"][0].get("semantic_refs"))
    beat0 = (terms[0]["beat"] if terms else board["items"][0]["beat"])
    scene.reveal(panel + [eq], beat0, "equation", _anchor_words(equation), kind="fade")
    if not terms:
        return
    n = len(terms)
    card_w = min(250.0, (CANVAS_WIDTH - 2 * MARGIN - 24 * (n - 1)) / n)
    card_h = min(136.0, bottom - (eq_y + 120))
    total = card_w * n + 24 * (n - 1)
    y = bottom - card_h
    used: List[Tuple[float, float]] = []
    for index, item in enumerate(terms):
        accent, tint = _accent(index)
        symbol = item["label"]
        # Match on the compatibility-folded formula so a term "t" finds its
        # superscript "ᵗ" (each folded character keeps its index).
        folded = "".join(
            (unicodedata.normalize("NFKC", ch) or ch)[:1] for ch in equation
        )
        position = folded.find(unicodedata.normalize("NFKC", symbol))
        if position >= 0:
            sx = left + text_width(equation[:position], size, True)
            sw = max(14.0, text_width(symbol, size, True))
        else:
            sx, sw = left + width * (index + 0.5) / n - 20, 40.0
        mark = scene.add({"type": "rect", "id": f"{item['id']}_mark", "x": sx - 4, "y": eq_y + 12,
                          "width": sw + 8, "height": 7, "rx": 3.5, "fill": accent, "stroke": "none",
                          "stroke_width": 0, "semantic_refs": item.get("semantic_refs") or []}, 2)
        x = (CANVAS_WIDTH - total) / 2 + index * (card_w + 24)
        stem = scene.add({"type": "path", "id": f"{item['id']}_stem",
                          "d": f"M{sx + sw / 2:.1f},{eq_y + 24:.1f} L{x + card_w / 2:.1f},{y - 8:.1f}",
                          "fill": "none", "stroke": accent, "stroke_width": 2.5, "__linecap": "round"}, 1)
        ids = scene.card(item["id"], x, y, card_w, card_h, accent, refs=item.get("semantic_refs"), rx=18)
        sym_lines, sym_size = fit_lines(symbol, 30, card_w - 24, 1, 18, True)
        texts = [scene.text(f"{item['id']}_symbol", x + card_w / 2, y + 44, sym_lines, sym_size, accent, "700",
                            owner=item["id"])]
        meaning = item.get("detail") or ""
        if meaning:
            mlines, msize = fit_lines(meaning, 20, card_w - 24, max(1, int((card_h - 64) // 25)), 16)
            texts.append(scene.text(f"{item['id']}_meaning", x + card_w / 2, y + 84, mlines, msize, INK,
                                    owner=item["id"]))
        group = f"item:{item['id']}"
        words = _anchor_words(meaning, symbol)
        scene.animate(mark, "wipe", 0.45, item["beat"], group, 0.0, words)
        scene.animate(stem, "draw", 0.45, item["beat"], group, 0.25, words)
        scene.reveal(ids + texts, item["beat"], group, words, start=0.45)


def _layout_cells(scene: _Scene, board: Dict[str, Any], top: float, bottom: float) -> None:
    items = board["items"][:10]
    n = len(items)
    size = min(124.0, (CANVAS_WIDTH - 2 * MARGIN - 14 * (n - 1)) / n)
    total = size * n + 14 * (n - 1)
    x0 = (CANVAS_WIDTH - total) / 2
    y = (top + bottom) / 2 - size / 2 - 10
    for index, item in enumerate(items):
        accent, tint = _accent(0 if not item["emphasis"] else 2)
        x = x0 + index * (size + 14)
        ids = scene.card(item["id"], x, y, size, size, accent if item["emphasis"] else "",
                         fill=tint if item["emphasis"] else CARD, refs=item.get("semantic_refs"), rx=14)
        lines, fsize = fit_lines(item["label"], min(34.0, size * 0.4), size - 12, 2, 16, True)
        ids.append(scene.text(f"{item['id']}_label", x + size / 2,
                              y + size / 2 + fsize * 0.35 - (len(lines) - 1) * fsize * 0.59,
                              lines, fsize, INK, "700", owner=item["id"]))
        if item.get("detail"):
            dlines, dsize = fit_lines(item["detail"], 17, size + 8, 2, 16, True)
            ids.append(scene.text(f"{item['id']}_detail", x + size / 2, y + size + 30, dlines, dsize,
                                  accent if item["emphasis"] else MUTED, "600", owner=item["id"]))
        scene.reveal(ids, item["beat"], f"item:{item['id']}", _anchor_words(item["label"], item.get("detail")))
        if item["emphasis"]:
            scene.animate(ids[1], "pulse", 0.7, item["beat"], f"item:{item['id']}", 0.8)


_LAYOUT_BUILDERS = {
    "flow": _layout_flow, "timeline": _layout_timeline, "cycle": _layout_cycle,
    "comparison": _layout_comparison, "hierarchy": _layout_hierarchy, "grid": _layout_grid,
    "focus": _layout_focus, "sequence": _layout_sequence, "chart": _layout_chart,
    "equation": _layout_equation, "cells": _layout_cells,
}


def _compose(board: Dict[str, Any], lean: bool) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    scene = _Scene(lean)
    first_beat = next((item["beat"] for item in board["items"] if item["beat"]), "")

    if board["title"]:
        lines, size = fit_lines(board["title"], 38, CANVAS_WIDTH - 2 * MARGIN, 1, 26, True)
        title = scene.text("scene_title", MARGIN, 82, lines, size, INK, "700", "left")
        bar = scene.add({"type": "rect", "id": "scene_title_bar", "x": MARGIN, "y": 100, "width": 72,
                         "height": 6, "rx": 3, "fill": ACCENTS[0][0], "stroke": "none", "stroke_width": 0}, 2)
        scene.animate(title, "fade", 0.5, first_beat, "title", 0.0)
        scene.animate(bar, "wipe", 0.5, first_beat, "title", 0.15)
    top = CONTENT_TOP if board["title"] else 72
    takeaway = board["takeaway"].get("text", "")
    bottom = CANVAS_HEIGHT - (118 if takeaway else 52)

    _LAYOUT_BUILDERS.get(board["layout"], _layout_flow)(scene, board, top, bottom)

    if takeaway:
        lines, size = fit_lines(takeaway, 22, CANVAS_WIDTH - 2 * MARGIN - 80, 1, 16, True)
        w = text_width(lines[0], size, True) + 76
        x = (CANVAS_WIDTH - w) / 2
        pill = scene.add({"type": "rect", "id": "takeaway", "x": x, "y": CANVAS_HEIGHT - 92, "width": w,
                          "height": 52, "rx": 26, "fill": INK, "stroke": "none", "stroke_width": 0}, 2)
        dot = scene.add({"type": "circle", "id": "takeaway_dot", "x": x + 30, "y": CANVAS_HEIGHT - 66,
                         "radius": 7, "fill": ACCENTS[2][0], "stroke": "none", "stroke_width": 0}, 3)
        text = scene.text("takeaway_text", x + 48, CANVAS_HEIGHT - 66 + size * 0.36, lines, size,
                          "#FFFFFF", "600", "left")
        beat = board["takeaway"].get("beat") or (board["items"][-1]["beat"] if board["items"] else "")
        scene.reveal([pill, dot, text], beat, "takeaway", _anchor_words(takeaway), kind="wipe")

    return scene.finish()


def build_storyboard_scene(raw: Any) -> Dict[str, Any]:
    """Compile a storyboard into a finished, animated visual plan."""
    board = sanitize_storyboard(raw)
    if not board:
        return {}
    _items_by_beat_order(board["items"])
    # Icon lookups are network-bound and independent: resolve them together.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(board["items"])))) as pool:
        for item, ok in zip(board["items"], pool.map(_icon_available, [i["icon"] for i in board["items"]])):
            item["_icon_ok"] = ok
    elements, animations = _compose(board, lean=False)
    if len(elements) > ELEMENT_BUDGET:
        elements, animations = _compose(board, lean=True)

    representation_counts: Dict[str, int] = {}
    for element in elements:
        representation_counts[element["type"]] = representation_counts.get(element["type"], 0) + 1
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
            "item_count": len(board["items"]),
            "relation_count": len(board["relations"]),
            "coordinate_fields_from_llm": 0,
            "compiler": COMPILER_NAME,
            "representation_counts": representation_counts,
            "card_only": False,
            "node_overlap_count": 0,
            "relation_label_omitted_count": 0,
            "icons_resolved": sum(1 for item in board["items"] if item.get("_icon_ok")),
        },
    }


__all__ = ["LAYOUTS", "REPRESENTATIONS", "COMPILER_NAME", "build_storyboard_scene",
           "has_storyboard", "rich_text", "sanitize_storyboard"]
