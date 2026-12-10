"""Diagram templates: the only way a scene is drawn.

A scene picks one template and fills in structured data. Each template turns
that data into a fixed, well-spaced layout made of *elements*; every element
carries the words (its ``cue``) that the narrator says when it should appear.
``scene_renderer`` reveals each element at the moment its cue is spoken.

Templates
---------
process     ordered steps joined by arrows
comparison  two sides (before/after, A vs B) with matching points
parts       a whole and its labelled parts (radial) or layers (stacked)
cycle       stages that loop back to the start
chart       bar chart (named values) or line chart (values over x)
timeline    dated events in order
keyterm     a term, its definition, an optional formula and its symbols
stat        one to four key numbers with what they measure

``validate_visual`` checks a filled template against its schema;
``build_diagram`` lays it out. Nothing here calls a model.
"""

from __future__ import annotations

import math
import re
import threading
from dataclasses import dataclass, field
from functools import lru_cache
from html import escape
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from diagram_icons import icon_for, icon_svg

WIDTH = 1280
HEIGHT = 720
MARGIN_X = 64
TITLE_Y = 84
CONTENT_TOP = 128
FONT = "Inter, 'DejaVu Sans', Arial, sans-serif"

TEMPLATES = ("process", "comparison", "parts", "cycle", "chart", "timeline", "keyterm", "stat")

THEMES: Dict[str, Dict[str, Any]] = {
    "clean": {
        "background": "#F7F8FB", "surface": "#FFFFFF", "border": "#D5DBE6", "ink": "#141B2D",
        "muted": "#56627A", "accent": "#2F5BEA", "accent_soft": "#E6EDFF", "line": "#8A96AD",
        "palette": ["#2F5BEA", "#0E9F8E", "#E08A00", "#D9480F", "#7048E8", "#1C7ED6"],
        "caption_bg": "#141B2D", "caption_ink": "#FFFFFF", "caption_hi": "#9DB7FF", "grid": "#E6E9F0",
    },
    "whiteboard": {
        "background": "#FFFFFF", "surface": "#FFFFFF", "border": "#2B2B2B", "ink": "#1A1A1A",
        "muted": "#4A4A4A", "accent": "#D6336C", "accent_soft": "#FFE3EC", "line": "#3A3A3A",
        "palette": ["#1971C2", "#2B8A3E", "#D6336C", "#E8590C", "#6741D9", "#0C8599"],
        "caption_bg": "#1A1A1A", "caption_ink": "#FFFFFF", "caption_hi": "#FFC9DA", "grid": "#ECECEC",
    },
    "blueprint": {
        "background": "#0B2447", "surface": "#11305C", "border": "#5D8BD6", "ink": "#F1F6FF",
        "muted": "#B9CCEB", "accent": "#5CE1E6", "accent_soft": "#173E70", "line": "#8FB3EA",
        "palette": ["#5CE1E6", "#FFD166", "#06D6A0", "#F78C6B", "#C792EA", "#82AAFF"],
        "caption_bg": "#04132A", "caption_ink": "#FFFFFF", "caption_hi": "#5CE1E6", "grid": "#183B6B",
    },
}
_STYLE_THEME = {"mono": "whiteboard", "whiteboard": "whiteboard", "ocean": "blueprint", "blueprint": "blueprint"}


def theme_for_style(style: Optional[str]) -> Dict[str, Any]:
    return THEMES[_STYLE_THEME.get(str(style or "").strip().lower(), "clean")]


# ----------------------------------------------------------------------------
# Schema
# ----------------------------------------------------------------------------

class VisualError(ValueError):
    """A filled template that cannot be drawn as given."""


LIMITS = {
    "process": (2, 6), "comparison": (1, 4), "parts": (2, 6), "cycle": (3, 6),
    "chart": (2, 8), "timeline": (2, 6), "keyterm": (0, 5), "stat": (1, 4),
}
LABEL_MAX = 40
DETAIL_MAX = 110


def _text(value: Any, field_name: str, max_len: int, required: bool = True) -> str:
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    if not text:
        if required:
            raise VisualError(f"{field_name} is empty")
        return ""
    if len(text) > max_len:
        raise VisualError(f"{field_name} is {len(text)} characters; keep it under {max_len}")
    return text


def _items(data: Dict[str, Any], key: str, template: str) -> List[Dict[str, Any]]:
    items = data.get(key)
    low, high = LIMITS[template]
    if not isinstance(items, list):
        raise VisualError(f"{template}.{key} must be a list")
    if not low <= len(items) <= high:
        raise VisualError(f"{template}.{key} needs {low}-{high} items, got {len(items)}")
    return [item if isinstance(item, dict) else {"label": item} for item in items]


def _labelled(item: Dict[str, Any], where: str) -> Dict[str, str]:
    return {
        "label": _text(item.get("label"), f"{where}.label", LABEL_MAX),
        "detail": _text(item.get("detail"), f"{where}.detail", DETAIL_MAX, required=False),
    }


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool):
        raise VisualError(f"{where} must be a number")
    try:
        number = float(str(value).replace(",", "")) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        raise VisualError(f"{where} must be a number") from None
    if not math.isfinite(number):
        raise VisualError(f"{where} must be a finite number")
    return number


def validate_visual(template: str, data: Any) -> Dict[str, Any]:
    """Normalized template data that is known to draw (with and without
    captions), or ``VisualError`` describing what is wrong."""
    normalized = _normalize_visual(template, data)
    for captions in (False, True):
        try:
            build_diagram(template, normalized, "", THEMES["clean"], captions=captions)
        except VisualError:
            raise
        except Exception as exc:  # noqa: BLE001 - any layout failure means "cannot be drawn"
            raise VisualError(f"{template} diagram cannot be drawn: {type(exc).__name__}: {exc}") from exc
    return normalized


def _normalize_visual(template: str, data: Any) -> Dict[str, Any]:
    """Normalized template data, or ``VisualError`` describing what is wrong."""
    if template not in TEMPLATES:
        raise VisualError(f"unknown template {template!r}; use one of {', '.join(TEMPLATES)}")
    if not isinstance(data, dict):
        raise VisualError("visual must be an object")
    if template in ("process", "cycle"):
        key = "steps" if template == "process" else "stages"
        result: Dict[str, Any] = {key: [_labelled(item, f"{key}[{i}]") for i, item in enumerate(_items(data, key, template))]}
        if template == "cycle":
            result["center"] = _text(data.get("center"), "center", LABEL_MAX, required=False)
        return result
    if template == "comparison":
        sides = {}
        for side in ("left", "right"):
            panel = data.get(side)
            if not isinstance(panel, dict):
                raise VisualError(f"comparison.{side} must be an object with title and points")
            points = _items(panel, "points", template)
            sides[side] = {
                "title": _text(panel.get("title"), f"{side}.title", LABEL_MAX),
                "points": [_labelled(p, f"{side}.points[{i}]") for i, p in enumerate(points)],
            }
        sides["verdict"] = _text(data.get("verdict"), "verdict", DETAIL_MAX, required=False)
        return sides
    if template == "parts":
        layout = str(data.get("layout") or "radial").strip().lower()
        if layout not in ("radial", "layers"):
            raise VisualError("parts.layout must be radial or layers")
        return {
            "object": _text(data.get("object"), "object", LABEL_MAX),
            "layout": layout,
            "parts": [_labelled(item, f"parts[{i}]") for i, item in enumerate(_items(data, "parts", template))],
        }
    if template == "chart":
        kind = str(data.get("kind") or "bar").strip().lower()
        if kind not in ("bar", "line"):
            raise VisualError("chart.kind must be bar or line")
        unit = _text(data.get("unit"), "unit", 16, required=False)
        y_label = _text(data.get("y_label"), "y_label", LABEL_MAX, required=False)
        x_label = _text(data.get("x_label"), "x_label", LABEL_MAX, required=False)
        if kind == "bar":
            bars = []
            for i, item in enumerate(_items(data, "bars", template)):
                bars.append({**_labelled(item, f"bars[{i}]"), "value": _number(item.get("value"), f"bars[{i}].value")})
            return {"kind": kind, "unit": unit, "y_label": y_label, "x_label": x_label, "bars": bars}
        x = data.get("x")
        if not isinstance(x, list) or not 2 <= len(x) <= 12:
            raise VisualError("line chart x needs 2-12 labels")
        x_labels = [_text(v, f"x[{i}]", 14) for i, v in enumerate(x)]
        series_in = data.get("series")
        if not isinstance(series_in, list) or not 1 <= len(series_in) <= 3:
            raise VisualError("line chart needs 1-3 series")
        series = []
        for i, item in enumerate(series_in):
            if not isinstance(item, dict):
                raise VisualError(f"series[{i}] must be an object")
            values = item.get("values")
            if not isinstance(values, list) or len(values) != len(x_labels):
                raise VisualError(f"series[{i}].values needs exactly {len(x_labels)} numbers (one per x label)")
            series.append({
                "label": _text(item.get("label"), f"series[{i}].label", LABEL_MAX),
                "values": [_number(v, f"series[{i}].values[{j}]") for j, v in enumerate(values)],
            })
        return {"kind": kind, "unit": unit, "y_label": y_label, "x_label": x_label, "x": x_labels, "series": series}
    if template == "timeline":
        events = []
        for i, item in enumerate(_items(data, "events", template)):
            events.append({**_labelled(item, f"events[{i}]"), "when": _text(item.get("when"), f"events[{i}].when", 24)})
        return {"events": events}
    if template == "keyterm":
        symbols_in = data.get("symbols") or []
        if not isinstance(symbols_in, list) or len(symbols_in) > LIMITS["keyterm"][1]:
            raise VisualError("keyterm.symbols must be a list of at most 5")
        symbols = []
        for i, item in enumerate(symbols_in):
            if not isinstance(item, dict):
                raise VisualError(f"symbols[{i}] must be an object")
            symbols.append({
                "symbol": _text(item.get("symbol"), f"symbols[{i}].symbol", 12),
                "label": _text(item.get("label") or item.get("meaning"), f"symbols[{i}].label", LABEL_MAX),
            })
        formula = _text(data.get("formula"), "formula", 60, required=False)
        if symbols and not formula:
            raise VisualError("keyterm.symbols need a formula")
        return {
            "term": _text(data.get("term"), "term", LABEL_MAX),
            "definition": _text(data.get("definition"), "definition", 180),
            "formula": formula,
            "symbols": symbols,
        }
    stats = []
    for i, item in enumerate(_items(data, "stats", template)):
        stats.append({**_labelled(item, f"stats[{i}]"), "value": _text(item.get("value"), f"stats[{i}].value", 14)})
    return {"stats": stats}


def spoken_labels(template: str, data: Dict[str, Any]) -> List[str]:
    """Every visible label the narration must say (in element order)."""
    return [element.cue for element in build_diagram(template, data, "", THEMES["clean"]).elements
            if element.cue and not element.follows]


def visible_text(template: str, data: Dict[str, Any]) -> str:
    """All words drawn on screen (labels, details, titles, values)."""
    parts: List[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            parts.append(str(value))
        elif isinstance(value, dict):
            for key, inner in value.items():
                if key not in ("kind", "layout"):
                    walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(data)
    return " ".join(parts)


# ----------------------------------------------------------------------------
# Text layout
# ----------------------------------------------------------------------------

_measure_local = threading.local()


def _measure_context(bold: bool):
    """A cairo context with the drawing font selected (one per thread)."""
    contexts = getattr(_measure_local, "contexts", None)
    if contexts is None:
        import cairocffi as cairo

        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
        contexts = {}
        for weight in (False, True):
            context = cairo.Context(surface)
            context.select_font_face(
                "Inter", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD if weight else cairo.FONT_WEIGHT_NORMAL
            )
            contexts[weight] = context
        _measure_local.contexts = contexts
    return contexts[bold]


@lru_cache(maxsize=20000)
def _advance(text: str, size: float, bold: bool) -> float:
    context = _measure_context(bold)
    context.set_font_size(size)
    return float(context.text_extents(text)[4])


def text_width(text: str, size: float, weight: int = 400) -> float:
    """Rendered width of ``text`` measured with the same font cairo draws."""
    return _advance(text, round(float(size), 2), weight >= 600)


def wrap(text: str, size: float, max_width: float, weight: int = 400) -> List[str]:
    lines: List[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and text_width(candidate, size, weight) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def fit(text: str, max_width: float, max_height: float, size: float, min_size: float,
        weight: int = 400, line_height: float = 1.22, max_lines: int = 6) -> Tuple[float, List[str]]:
    """Largest font size (down to ``min_size``) at which ``text`` fits the box."""
    while True:
        lines = wrap(text, size, max_width, weight)
        too_wide = any(text_width(line, size, weight) > max_width * 1.02 for line in lines)
        if (len(lines) * size * line_height <= max_height and len(lines) <= max_lines and not too_wide) or size <= min_size:
            break
        size = max(min_size, size - 1)
    if len(lines) * size * line_height > max_height or len(lines) > max_lines:
        keep = max(1, min(max_lines, int(max_height // (size * line_height))))
        if len(lines) > keep:
            lines = lines[:keep]
            lines[-1] = lines[-1].rstrip(".,;:") + "…"
    return size, lines


def text_block(lines: Sequence[str], x: float, y: float, size: float, color: str, *, weight: int = 400,
               anchor: str = "start", line_height: float = 1.22, family: str = FONT, baseline_first: bool = True) -> str:
    """``y`` is the top of the block."""
    out = []
    for index, line in enumerate(lines):
        baseline = y + size * (0.9 if baseline_first else 0) + index * size * line_height
        out.append(
            f'<text x="{x:.1f}" y="{baseline:.1f}" font-family="{family}" font-size="{size:.1f}" '
            f'font-weight="{weight}" fill="{color}" text-anchor="{anchor}">{escape(line)}</text>'
        )
    return "".join(out)


def block_height(lines: Sequence[str], size: float, line_height: float = 1.22) -> float:
    return len(lines) * size * line_height


# ----------------------------------------------------------------------------
# Elements and animation
# ----------------------------------------------------------------------------

def ease(p: float) -> float:
    p = max(0.0, min(1.0, p))
    return 1 - (1 - p) ** 3


@dataclass
class Element:
    id: str
    cue: str                      # words the narrator says when it appears ("" = follows its owner)
    draw: Callable[[float, bool], str]
    duration: float = 0.5         # reveal animation length in seconds
    lead: float = 0.0             # start this many seconds before the cue
    follows: Optional[str] = None  # appear together with another element
    delay: float = 0.0            # extra delay after the element it follows
    optional: bool = False        # a heading: use its cue if said, else follow ``follows``


@dataclass
class Diagram:
    template: str
    title: str
    theme: Dict[str, Any]
    elements: List[Element] = field(default_factory=list)
    backdrop: str = ""

    def frame(self, progress: Dict[str, float], focus: Optional[str], caption: str = "") -> str:
        t = self.theme
        body = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">',
            f'<defs><pattern id="dots" width="28" height="28" patternUnits="userSpaceOnUse">'
            f'<circle cx="2" cy="2" r="1.4" fill="{t["grid"]}"/></pattern></defs>',
            f'<rect width="{WIDTH}" height="{HEIGHT}" fill="{t["background"]}"/>',
            f'<rect width="{WIDTH}" height="{HEIGHT}" fill="url(#dots)"/>',
            _title_svg(self.title, t),
            self.backdrop,
        ]
        for element in self.elements:
            p = progress.get(element.id, 0.0)
            if p > 0:
                body.append(element.draw(p, element.id == focus))
        body.append(caption)
        body.append("</svg>")
        return "".join(body)


def _title_svg(title: str, t: Dict[str, Any]) -> str:
    size, lines = fit(title, WIDTH - 2 * MARGIN_X, 46, 34, 24, weight=700, max_lines=1)
    width = text_width(lines[0], size, 700) if lines else 0
    return (
        f'<rect x="{MARGIN_X}" y="44" width="6" height="44" rx="3" fill="{t["accent"]}"/>'
        + text_block(lines, MARGIN_X + 22, 46, size, t["ink"], weight=700)
        + f'<rect x="{MARGIN_X + 22}" y="98" width="{min(width, 220):.1f}" height="4" rx="2" fill="{t["accent"]}" fill-opacity="0.35"/>'
    )


def ease_back(p: float) -> float:
    """Ease-out with a small overshoot, so a card settles into place."""
    p = max(0.0, min(1.0, p))
    c = 1.5
    return 1 + (c + 1) * (p - 1) ** 3 + c * (p - 1) ** 2


def _appear(fragment: str, p: float, cx: float, cy: float, rise: float = 14.0) -> str:
    e = ease(p)
    scale = 0.9 + 0.1 * ease_back(p)
    dy = (1 - e) * rise
    return (
        f'<g opacity="{min(1.0, p * 1.6):.3f}" transform="translate({cx:.1f} {cy + dy:.1f}) '
        f'scale({scale:.4f}) translate({-cx:.1f} {-cy:.1f})">{fragment}</g>'
    )


def _mix(color: str, base: str, amount: float) -> str:
    """``amount`` of ``color`` over ``base`` (both #RRGGBB)."""
    try:
        c = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(base[i:i + 2], 16) for i in (1, 3, 5)]
    except (ValueError, IndexError):
        return base
    return "#" + "".join(f"{round(bv + (cv - bv) * amount):02X}" for cv, bv in zip(c, b))


def _card(x: float, y: float, w: float, h: float, t: Dict[str, Any], focus: bool, color: Optional[str] = None,
          fill: Optional[str] = None) -> str:
    """A raised card: soft shadow, a light tint of its colour and a colour
    band along the top, so each item reads as its own coloured object."""
    stroke = color or t["border"]
    halo = ""
    if focus:
        halo = (f'<rect x="{x - 7:.1f}" y="{y - 7:.1f}" width="{w + 14:.1f}" height="{h + 14:.1f}" rx="21" '
                f'fill="{t["accent"]}" fill-opacity="0.16"/>')
        stroke = t["accent"]
    shadow = (f'<rect x="{x + 1:.1f}" y="{y + 5:.1f}" width="{w:.1f}" height="{h:.1f}" rx="16" fill="#0B1533" '
              f'fill-opacity="0.07"/>')
    body_fill = fill or (_mix(color, t["surface"], 0.07) if color else t["surface"])
    card = (f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="16" fill="{body_fill}" '
            f'stroke="{stroke}" stroke-width="{3 if focus else 2}"/>')
    band = ""
    if color and not fill and h >= 60:
        band = (f'<path d="M {x + 1:.1f} {y + 17:.1f} a 16 16 0 0 1 16 -16 h {w - 34:.1f} a 16 16 0 0 1 16 16 '
                f'v -6 h {-(w - 2):.1f} z" fill="{color}"/>')
    return halo + shadow + card + band


def _icon_disc(name: str, cx: float, cy: float, r: float, color: str, t: Dict[str, Any]) -> str:
    return (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{_mix(color, t["surface"], 0.16)}"/>'
            + icon_svg(name, cx, cy, r * 1.15, color, 2.2))


def _polyline_prefix(points: Sequence[Tuple[float, float]], p: float) -> List[Tuple[float, float]]:
    lengths = [math.dist(points[i], points[i + 1]) for i in range(len(points) - 1)]
    total = sum(lengths) or 1.0
    remaining = total * max(0.0, min(1.0, p))
    out = [points[0]]
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        if remaining >= length:
            out.append(b)
            remaining -= length
        else:
            f = remaining / length if length else 0
            out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
            break
    return out


def _arrow(points: Sequence[Tuple[float, float]], p: float, color: str, width: float = 3.0) -> str:
    drawn = _polyline_prefix(points, ease(p))
    if len(drawn) < 2:
        return ""
    path = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in drawn)
    svg = f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>'
    if p >= 0.98:
        (x1, y1), (x2, y2) = drawn[-2], drawn[-1]
        angle = math.atan2(y2 - y1, x2 - x1)
        size = 12
        a1 = (x2 - size * math.cos(angle - 0.45), y2 - size * math.sin(angle - 0.45))
        a2 = (x2 - size * math.cos(angle + 0.45), y2 - size * math.sin(angle + 0.45))
        svg += f'<path d="M {a1[0]:.1f} {a1[1]:.1f} L {x2:.1f} {y2:.1f} L {a2[0]:.1f} {a2[1]:.1f}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>'
    return svg


def _badge(cx: float, cy: float, text: str, color: str, t: Dict[str, Any], r: float = 17) -> str:
    return (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r}" fill="{color}"/>'
            f'<text x="{cx:.1f}" y="{cy + 6:.1f}" font-family="{FONT}" font-size="17" font-weight="700" '
            f'fill="{t["surface"] if t is not THEMES["blueprint"] else t["background"]}" text-anchor="middle">{escape(text)}</text>')


def _content_box(captions: bool) -> Tuple[float, float, float, float]:
    bottom = HEIGHT - (118 if captions else 56)
    return MARGIN_X, CONTENT_TOP, WIDTH - 2 * MARGIN_X, bottom - CONTENT_TOP


def _label_card(x: float, y: float, w: float, h: float, label: str, detail: str, t: Dict[str, Any], focus: bool,
                color: Optional[str] = None, number: Optional[str] = None, align: str = "start") -> str:
    """A card with a bold label and optional detail; a number badge sits above
    the text in tall cards and beside it in short ones."""
    pad = 18
    icon = icon_for(label, detail)
    stacked = bool(number or icon) and h >= 150
    lead = bool(number or icon) and not stacked and w >= 170
    inset = 46 if lead else 0
    top_reserved = 64 if stacked else 0
    inner_x = x + pad + inset
    inner_w = w - 2 * pad - inset
    room = h - 2 * pad - top_reserved
    label_size, label_lines = fit(label, inner_w, room * 0.5 if detail else room, 28, 16, weight=700, max_lines=2)
    lh = block_height(label_lines, label_size)
    accent = color or t["accent"]
    svg = _card(x, y, w, h, t, focus, color)
    if stacked:
        if number:
            svg += _badge(x + pad + 17, y + pad + 26, number, accent, t, r=18)
        if icon:
            svg += _icon_disc(icon, x + w - pad - 28 if number else x + pad + 28, y + pad + 28, 28, accent, t)
    elif lead:
        if number:
            svg += _badge(x + pad + 17, y + h / 2, number, accent, t, r=18)
        else:
            svg += _icon_disc(icon, x + pad + 19, y + h / 2, 20, accent, t)
    anchor = "start" if align == "start" else "middle"
    anchor_x = inner_x if align == "start" else x + w / 2
    if detail:
        detail_size, detail_lines = fit(detail, inner_w, room - lh - 8, 20, 13, max_lines=4)
        dh = block_height(detail_lines, detail_size)
        top = y + pad + top_reserved + max(0.0, (room - lh - 8 - dh) / (3 if stacked else 2))
        svg += text_block(label_lines, anchor_x, top, label_size, t["ink"], weight=700, anchor=anchor)
        svg += text_block(detail_lines, anchor_x, top + lh + 8, detail_size, t["muted"], anchor=anchor)
    else:
        top = y + pad + top_reserved + (room - lh) / (3 if stacked else 2)
        svg += text_block(label_lines, anchor_x, top, label_size, t["ink"], weight=700, anchor=anchor)
    return svg


# ----------------------------------------------------------------------------
# Templates
# ----------------------------------------------------------------------------

def _process(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    steps = data["steps"]
    n = len(steps)
    rows = [steps] if n <= 4 else [steps[: (n + 1) // 2], steps[(n + 1) // 2:]]
    gap = 64
    row_h = min(300, (ch - (len(rows) - 1) * 70) / len(rows))
    rects: List[Tuple[float, float, float, float]] = []
    for r, row in enumerate(rows):
        count = len(rows[0])
        w = (cw - (count - 1) * gap) / count
        y = y0 + (ch - (len(rows) * row_h + (len(rows) - 1) * 70)) / 2 + r * (row_h + 70)
        for i in range(len(row)):
            rects.append((x0 + i * (w + gap), y, w, row_h))
    for index, step in enumerate(steps):
        x, y, w, h = rects[index]
        color = t["palette"][index % len(t["palette"])]
        if index:
            px, py, pw, ph = rects[index - 1]
            if abs(py - y) < 1:
                points = [(px + pw + 8, py + ph / 2), (x - 8, y + h / 2)]
            else:
                points = [(px + pw / 2, py + ph + 8), (px + pw / 2, py + ph + 35), (x + w / 2, py + ph + 35), (x + w / 2, y - 8)]
            d.elements.append(Element(
                f"arrow_{index}", "", (lambda pts: lambda p, f: _arrow(pts, p, t["line"]))(points),
                duration=0.35, follows=f"step_{index}", delay=-0.35,
            ))
        d.elements.append(Element(
            f"step_{index}", step["label"],
            (lambda x, y, w, h, s, c, i: lambda p, f: _appear(
                _label_card(x, y, w, h, s["label"], s["detail"], t, f, c, number=str(i + 1)), p, x + w / 2, y + h / 2))(
                x, y, w, h, step, color, index),
        ))


def _comparison(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    verdict_h = 70 if data.get("verdict") else 0
    gap = 72
    w = (cw - gap) / 2
    h = ch - verdict_h - (18 if verdict_h else 0)
    colors = (t["palette"][0], t["palette"][3])
    d.backdrop += (f'<text x="{x0 + cw / 2:.1f}" y="{y0 + h / 2 + 10:.1f}" font-family="{FONT}" font-size="26" '
                   f'font-weight="800" fill="{t["muted"]}" text-anchor="middle">vs</text>')
    for s, side in enumerate(("left", "right")):
        panel = data[side]
        x = x0 + s * (w + gap)
        color = colors[s]
        head_h = 64

        def head(p, f, x=x, color=color, panel=panel):
            size, lines = fit(panel["title"], w - 40, head_h - 12, 28, 18, weight=800, max_lines=1)
            frag = (_card(x, y0, w, h, t, f and False, color)
                    + f'<path d="M {x:.1f} {y0 + 16:.1f} a 16 16 0 0 1 16 -16 h {w - 32:.1f} a 16 16 0 0 1 16 16 v {head_h - 16} h {-w:.1f} z" fill="{color}"/>'
                    + text_block(lines, x + w / 2, y0 + (head_h - size) / 2 - 2, size, "#FFFFFF", weight=800, anchor="middle"))
            if f:
                frag = (f'<rect x="{x - 6:.1f}" y="{y0 - 6:.1f}" width="{w + 12:.1f}" height="{h + 12:.1f}" rx="20" '
                        f'fill="{t["accent"]}" fill-opacity="0.12"/>') + frag
            return _appear(frag, p, x + w / 2, y0 + h / 2)

        d.elements.append(Element(f"{side}_title", panel["title"], head, follows=f"{side}_point_0", delay=-0.4,
                                  optional=True))
        points = panel["points"]
        slot = (h - head_h - 24) / max(1, len(points))
        for i, point in enumerate(points):
            py = y0 + head_h + 12 + i * slot

            def row(p, f, x=x, py=py, point=point, color=color):
                text_x = x + 58
                label_size, label_lines = fit(point["label"], w - 84, slot * 0.5, 27, 15, weight=700, max_lines=2)
                frag = ""
                if f:
                    frag += f'<rect x="{x + 12:.1f}" y="{py + 4:.1f}" width="{w - 24:.1f}" height="{slot - 8:.1f}" rx="12" fill="{t["accent_soft"]}"/>'
                glyph = icon_for(point["label"], point["detail"])
                if glyph and slot >= 56:
                    frag += _icon_disc(glyph, x + 30, py + slot / 2, 17, color, t)
                else:
                    frag += f'<circle cx="{x + 30:.1f}" cy="{py + slot / 2:.1f}" r="7" fill="{color}"/>'
                lh = block_height(label_lines, label_size)
                if point["detail"]:
                    dsize, dlines = fit(point["detail"], w - 84, slot - lh - 18, 20, 12, max_lines=3)
                    top = py + (slot - lh - 6 - block_height(dlines, dsize)) / 2
                    frag += text_block(label_lines, text_x, top, label_size, t["ink"], weight=700)
                    frag += text_block(dlines, text_x, top + lh + 6, dsize, t["muted"])
                else:
                    frag += text_block(label_lines, text_x, py + (slot - lh) / 2, label_size, t["ink"], weight=700)
                return _appear(frag, p, x + w / 2, py + slot / 2, rise=8)

            d.elements.append(Element(f"{side}_point_{i}", point["label"], row))
    if verdict_h:
        vy = y0 + h + 18

        def verdict(p, f):
            size, lines = fit(data["verdict"], cw - 60, verdict_h - 16, 24, 15, weight=700, max_lines=2)
            frag = (_card(x0, vy, cw, verdict_h, t, f, t["accent"], t["accent_soft"])
                    + text_block(lines, x0 + cw / 2, vy + (verdict_h - block_height(lines, size)) / 2, size, t["ink"], weight=700, anchor="middle"))
            return _appear(frag, p, x0 + cw / 2, vy + verdict_h / 2)

        last = f"right_point_{len(data['right']['points']) - 1}"
        d.elements.append(Element("verdict", data["verdict"], verdict, follows=last, delay=1.0, optional=True))


def _parts(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    parts = data["parts"]
    if data["layout"] == "layers":
        band_w = cw * 0.46
        gap = 10
        band_h = min(124, (ch - 50 - gap * (len(parts) - 1)) / len(parts))
        total = len(parts) * band_h + (len(parts) - 1) * gap
        top = y0 + 50 + (ch - 50 - total) / 2

        def whole(p, f):
            size, lines = fit(data["object"], band_w, 40, 26, 16, weight=800, max_lines=1)
            frag = text_block(lines, x0 + band_w / 2, y0 + 2, size, t["accent"] if f else t["ink"], weight=800, anchor="middle")
            return _appear(frag, p, x0 + band_w / 2, y0 + 20)

        d.elements.append(Element("object", data["object"], whole, follows="part_0", delay=-0.6, optional=True))
        for i, part in enumerate(parts):
            y = top + i * (band_h + gap)
            color = t["palette"][i % len(t["palette"])]

            def band(p, f, y=y, part=part, color=color):
                size, lines = fit(part["label"], band_w - 40, band_h - 16, 26, 15, weight=800, max_lines=2)
                frag = ""
                if f:
                    frag += f'<rect x="{x0 - 6:.1f}" y="{y - 6:.1f}" width="{cw + 12:.1f}" height="{band_h + 12:.1f}" rx="18" fill="{t["accent"]}" fill-opacity="0.12"/>'
                frag += (f'<rect x="{x0:.1f}" y="{y:.1f}" width="{band_w:.1f}" height="{band_h:.1f}" rx="14" fill="{color}" fill-opacity="0.9"/>'
                         + text_block(lines, x0 + band_w / 2, y + (band_h - block_height(lines, size)) / 2, size, "#FFFFFF", weight=800, anchor="middle"))
                if part["detail"]:
                    dsize, dlines = fit(part["detail"], cw - band_w - 60, band_h - 6, 21, 13, max_lines=3)
                    frag += (f'<line x1="{x0 + band_w + 8:.1f}" y1="{y + band_h / 2:.1f}" x2="{x0 + band_w + 36:.1f}" y2="{y + band_h / 2:.1f}" stroke="{t["line"]}" stroke-width="2"/>'
                             + text_block(dlines, x0 + band_w + 48, y + (band_h - block_height(dlines, dsize)) / 2, dsize, t["ink"]))
                return _appear(frag, p, x0 + cw / 2, y + band_h / 2, rise=10)

            d.elements.append(Element(f"part_{i}", part["label"], band))
        return
    cx, cy = x0 + cw / 2, y0 + ch / 2
    radius = min(ch / 2 - 30, 165)

    def whole(p, f):
        size, lines = fit(data["object"], radius * 1.6, radius * 1.2, 30, 16, weight=800, max_lines=3)
        frag = (f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius + (8 if f else 0):.1f}" fill="{t["accent"]}" fill-opacity="{0.16 if f else 0.0}"/>'
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}" fill="{t["accent_soft"]}" stroke="{t["accent"]}" stroke-width="3"/>'
                + text_block(lines, cx, cy - block_height(lines, size) / 2, size, t["ink"], weight=800, anchor="middle"))
        return _appear(frag, p, cx, cy)

    d.elements.append(Element("object", data["object"], whole, follows="part_0", delay=-0.6, optional=True))
    left = parts[0::2]
    right = parts[1::2]
    card_w = (cw - 2 * radius) / 2 - 70
    for side, group in (("left", left), ("right", right)):
        slot = ch / max(1, len(group))
        for j, part in enumerate(group):
            index = parts.index(part)
            card_h = min(slot - 16, 150)
            y = y0 + j * slot + (slot - card_h) / 2
            x = x0 if side == "left" else x0 + cw - card_w
            anchor = (x + card_w, y + card_h / 2) if side == "left" else (x, y + card_h / 2)
            angle = math.atan2(anchor[1] - cy, anchor[0] - cx)
            edge = (cx + radius * math.cos(angle), cy + radius * math.sin(angle))
            color = t["palette"][index % len(t["palette"])]

            def labelled(p, f, x=x, y=y, card_h=card_h, part=part, anchor=anchor, edge=edge, color=color):
                line = _arrow([anchor, edge], min(1.0, p * 1.3), color, 2.5)
                dot = f'<circle cx="{edge[0]:.1f}" cy="{edge[1]:.1f}" r="7" fill="{color}"/>' if p > 0.7 else ""
                card = _appear(_label_card(x, y, card_w, card_h, part["label"], part["detail"], t, f, color), p, x + card_w / 2, y + card_h / 2)
                return line + dot + card

            d.elements.append(Element(f"part_{index}", part["label"], labelled, duration=0.6))


def _cycle(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    stages = data["stages"]
    n = len(stages)
    cx, cy = x0 + cw / 2, y0 + ch / 2
    rx, ry = min(cw / 2 - 180, 390), ch / 2 - 70
    node_w, node_h = 300, 124
    angles = [-math.pi / 2 + 2 * math.pi * i / n for i in range(n)]
    centers = [(cx + rx * math.cos(a), cy + ry * math.sin(a)) for a in angles]
    if data.get("center"):
        def center(p, f):
            size, lines = fit(data["center"], 240, 90, 26, 15, weight=800, max_lines=3)
            frag = text_block(lines, cx, cy - block_height(lines, size) / 2, size, t["accent"] if f else t["muted"], weight=800, anchor="middle")
            return _appear(frag, p, cx, cy)
        d.elements.append(Element("center", data["center"], center, follows="stage_0", delay=-0.5, optional=True))

    def arc_points(a1: float, a2: float) -> List[Tuple[float, float]]:
        if a2 <= a1:
            a2 += 2 * math.pi
        pad = 0.30 if n > 3 else 0.42
        steps = 24
        return [(cx + rx * math.cos(a1 + pad + (a2 - a1 - 2 * pad) * k / steps),
                 cy + ry * math.sin(a1 + pad + (a2 - a1 - 2 * pad) * k / steps)) for k in range(steps + 1)]

    for i, stage in enumerate(stages):
        x, y = centers[i][0] - node_w / 2, centers[i][1] - node_h / 2
        color = t["palette"][i % len(t["palette"])]
        if i:
            pts = arc_points(angles[i - 1], angles[i])
            d.elements.append(Element(f"arc_{i}", "", (lambda pts: lambda p, f: _arrow(pts, p, t["line"]))(pts),
                                      duration=0.4, follows=f"stage_{i}", delay=-0.4))
        d.elements.append(Element(
            f"stage_{i}", stage["label"],
            (lambda x, y, s, c, i: lambda p, f: _appear(_label_card(x, y, node_w, node_h, s["label"], s["detail"], t, f, c, number=str(i + 1)), p, x + node_w / 2, y + node_h / 2))(x, y, stage, color, i),
        ))
    closing = arc_points(angles[-1], angles[0])
    d.elements.append(Element("arc_close", "", lambda p, f: _arrow(closing, p, t["accent"]), duration=0.6,
                              follows=f"stage_{n - 1}", delay=0.9))


def _nice_step(span: float) -> float:
    raw = span / 4 if span > 0 else 1
    magnitude = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * magnitude:
            return m * magnitude
    return 10 * magnitude


def _format_value(value: float, unit: str) -> str:
    if abs(value) >= 1_000_000:
        text = f"{value / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"
    elif abs(value) >= 10_000:
        text = f"{value / 1000:.0f}k"
    elif abs(value - round(value)) < 1e-9:
        text = f"{int(round(value)):,}"
    else:
        text = f"{value:,.2f}".rstrip("0").rstrip(".")
    if not unit:
        return text
    if unit in ("$", "€", "£", "₹"):
        return f"{unit}{text}" if value >= 0 else f"-{unit}{text[1:]}"
    return f"{text}{unit}" if unit in ("%", "x", "×") else f"{text} {unit}"


def _chart(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    unit = data.get("unit", "")
    left_pad = 96
    plot_x, plot_y = x0 + left_pad, y0 + 20
    plot_w, plot_h = cw - left_pad - 20, ch - 110
    if data["kind"] == "bar":
        values = [b["value"] for b in data["bars"]]
    else:
        values = [v for s in data["series"] for v in s["values"]]
    low, high = min(0.0, min(values)), max(0.0, max(values))
    step = _nice_step(high - low or 1)
    low = math.floor(low / step) * step
    high = math.ceil(high / step) * step
    if high == low:
        high = low + step

    def y_of(v: float) -> float:
        return plot_y + plot_h * (1 - (v - low) / (high - low))

    axis = []
    tick = low
    while tick <= high + 1e-9:
        y = y_of(tick)
        axis.append(f'<line x1="{plot_x:.1f}" y1="{y:.1f}" x2="{plot_x + plot_w:.1f}" y2="{y:.1f}" stroke="{t["grid"]}" stroke-width="1.5"/>')
        axis.append(f'<text x="{plot_x - 14:.1f}" y="{y + 6:.1f}" font-family="{FONT}" font-size="17" fill="{t["muted"]}" text-anchor="end">{escape(_format_value(tick, unit))}</text>')
        tick += step
    zero_y = y_of(0.0)
    axis.append(f'<line x1="{plot_x:.1f}" y1="{zero_y:.1f}" x2="{plot_x + plot_w:.1f}" y2="{zero_y:.1f}" stroke="{t["line"]}" stroke-width="2.5"/>')
    if data.get("y_label"):
        axis.append(f'<text x="{x0 + 8:.1f}" y="{plot_y + plot_h / 2:.1f}" font-family="{FONT}" font-size="18" fill="{t["muted"]}" text-anchor="middle" transform="rotate(-90 {x0 + 8:.1f} {plot_y + plot_h / 2:.1f})">{escape(data["y_label"])}</text>')
    if data.get("x_label"):
        axis.append(f'<text x="{plot_x + plot_w / 2:.1f}" y="{y0 + ch - 4:.1f}" font-family="{FONT}" font-size="18" fill="{t["muted"]}" text-anchor="middle">{escape(data["x_label"])}</text>')
    d.backdrop += "".join(axis)

    if data["kind"] == "bar":
        bars = data["bars"]
        slot = plot_w / len(bars)
        bar_w = min(150, slot * 0.6)
        for i, bar in enumerate(bars):
            bx = plot_x + i * slot + (slot - bar_w) / 2
            color = t["palette"][i % len(t["palette"])]

            def draw(p, f, i=i, bar=bar, bx=bx, color=color):
                e = ease(p)
                v_y = y_of(bar["value"])
                top = zero_y + (v_y - zero_y) * e
                y1, y2 = min(top, zero_y), max(top, zero_y)
                frag = ""
                if f:
                    frag += f'<rect x="{bx - 10:.1f}" y="{plot_y:.1f}" width="{bar_w + 20:.1f}" height="{plot_h:.1f}" rx="12" fill="{t["accent"]}" fill-opacity="0.10"/>'
                frag += f'<rect x="{bx:.1f}" y="{y1:.1f}" width="{bar_w:.1f}" height="{max(0.0, y2 - y1):.1f}" rx="8" fill="{color}"/>'
                if p > 0.6:
                    label_y = (top - 12) if bar["value"] >= 0 else (top + 28)
                    frag += f'<text x="{bx + bar_w / 2:.1f}" y="{label_y:.1f}" font-family="{FONT}" font-size="24" font-weight="800" fill="{t["ink"]}" text-anchor="middle" opacity="{min(1.0, (p - 0.6) * 2.5):.2f}">{escape(_format_value(bar["value"], unit))}</text>'
                size, lines = fit(bar["label"], slot - 12, 50, 19, 13, weight=700, max_lines=2)
                frag += text_block(lines, bx + bar_w / 2, zero_y + 10 if bar["value"] >= 0 else plot_y + plot_h + 10, size, t["ink"], weight=700, anchor="middle")
                return f'<g opacity="{min(1.0, p * 2):.3f}">{frag}</g>'

            d.elements.append(Element(f"bar_{i}", bar["label"], draw, duration=0.7))
        return
    xs = data["x"]
    step_x = plot_w / max(1, len(xs) - 1)
    labels = []
    for i, label in enumerate(xs):
        x = plot_x + i * step_x
        labels.append(f'<text x="{x:.1f}" y="{plot_y + plot_h + 28:.1f}" font-family="{FONT}" font-size="17" fill="{t["muted"]}" text-anchor="middle">{escape(label)}</text>')
    d.backdrop += "".join(labels)
    for s, series in enumerate(data["series"]):
        color = t["palette"][s % len(t["palette"])]
        points = [(plot_x + i * step_x, y_of(v)) for i, v in enumerate(series["values"])]

        def draw(p, f, points=points, series=series, color=color, s=s):
            drawn = _polyline_prefix(points, ease(p))
            path = "M " + " L ".join(f"{x:.1f} {y:.1f}" for x, y in drawn)
            frag = f'<path d="{path}" fill="none" stroke="{color}" stroke-width="{6 if f else 4.5}" stroke-linecap="round" stroke-linejoin="round"/>'
            for (x, y) in points:
                if x <= drawn[-1][0] + 0.5:
                    frag += f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="{t["surface"]}" stroke="{color}" stroke-width="3"/>'
            if p >= 0.98:
                end_x, end_y = points[-1]
                value = _format_value(series["values"][-1], unit)
                frag += (f'<text x="{end_x - 10:.1f}" y="{end_y - 18 - s * 2:.1f}" font-family="{FONT}" font-size="22" font-weight="800" fill="{color}" text-anchor="end">{escape(value)}</text>')
            legend_y = plot_y + 6 + s * 34
            frag += (f'<rect x="{plot_x + 16:.1f}" y="{legend_y:.1f}" width="22" height="22" rx="5" fill="{color}"/>'
                     f'<text x="{plot_x + 48:.1f}" y="{legend_y + 18:.1f}" font-family="{FONT}" font-size="20" font-weight="700" fill="{t["ink"]}">{escape(series["label"])}</text>')
            return frag

        d.elements.append(Element(f"series_{s}", series["label"], draw, duration=2.2))


def _timeline(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    events = data["events"]
    n = len(events)
    axis_y = y0 + ch / 2
    d.backdrop += f'<line x1="{x0:.1f}" y1="{axis_y:.1f}" x2="{x0 + cw:.1f}" y2="{axis_y:.1f}" stroke="{t["line"]}" stroke-width="4" stroke-linecap="round"/>'
    slot = cw / n
    card_w = min(330, slot * (1.7 if n > 3 else 0.9))
    max_h = ch / 2 - 40
    for i, event in enumerate(events):
        x = x0 + slot * (i + 0.5)
        above = i % 2 == 0
        color = t["palette"][i % len(t["palette"])]
        when_size, when_lines = fit(event["when"], card_w - 30, 40, 32, 16, weight=800, max_lines=1)
        label_size, label_lines = fit(event["label"], card_w - 30, 64, 25, 14, weight=700, max_lines=2)
        used = 14 + when_size * 1.25 + 4 + block_height(label_lines, label_size)
        dsize, dlines = (0.0, [])
        if event["detail"]:
            dsize, dlines = fit(event["detail"], card_w - 30, max_h - used - 22, 19, 12, max_lines=3)
            used += 6 + block_height(dlines, dsize)
        card_h = min(max_h, used + 16)
        cy = axis_y - 30 - card_h if above else axis_y + 30
        cx_card = min(max(x - card_w / 2, x0), x0 + cw - card_w)

        def draw(p, f, x=x, above=above, color=color, cy=cy, cx_card=cx_card, card_h=card_h,
                 when=(when_size, when_lines), label=(label_size, label_lines), detail=(dsize, dlines)):
            stem = (f'<line x1="{x:.1f}" y1="{axis_y:.1f}" x2="{x:.1f}" y2="{(cy + card_h) if above else cy:.1f}" stroke="{color}" stroke-width="3"/>'
                    f'<circle cx="{x:.1f}" cy="{axis_y:.1f}" r="{12 if f else 10}" fill="{color}" stroke="{t["background"]}" stroke-width="4"/>')
            body = _card(cx_card, cy, card_w, card_h, t, f, color)
            body += text_block(when[1], cx_card + 16, cy + 18, when[0], color, weight=800)
            label_top = cy + 18 + when[0] * 1.25
            body += text_block(label[1], cx_card + 16, label_top, label[0], t["ink"], weight=700)
            if detail[1]:
                body += text_block(detail[1], cx_card + 16, label_top + block_height(label[1], label[0]) + 6, detail[0], t["muted"])
            return stem + _appear(body, p, cx_card + card_w / 2, cy + card_h / 2, rise=10 if above else -10)

        d.elements.append(Element(f"event_{i}", event["label"], draw))


def _keyterm(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    symbols = data["symbols"]
    has_formula = bool(data["formula"])
    term_h = 200 if has_formula else ch

    icon = icon_for(data["term"], data["definition"]) or "book"

    def term(p, f):
        if has_formula:
            size, lines = fit(data["term"], cw - 160, 70, 54, 30, weight=800, max_lines=1)
            dsize, dlines = fit(data["definition"], cw - 160, term_h - size * 1.3 - 50, 28, 17, max_lines=5)
            top = y0 + 18
            height = size * 1.3 + 36 + block_height(dlines, dsize) + 10
            frag = (_card(x0, top - 18, cw, height, t, f, t["accent"])
                    + _icon_disc(icon, x0 + 62, top - 18 + height / 2, 36, t["accent"], t)
                    + text_block(lines, x0 + 124, top, size, t["accent"], weight=800)
                    + text_block(dlines, x0 + 124, top + size * 1.3 + 12, dsize, t["ink"]))
            return _appear(frag, p, x0 + cw / 2, top + 60)
        # A definition on its own: one large card in the middle of the frame.
        w = min(cw, 980)
        x = x0 + (cw - w) / 2
        text_w = w - 210
        size, lines = fit(data["term"], text_w, 140, 60, 32, weight=800, max_lines=2)
        dsize, dlines = fit(data["definition"], text_w, ch * 0.45, 34, 20, max_lines=5)
        inner = block_height(lines, size) + 34 + block_height(dlines, dsize)
        h = min(ch, max(260.0, inner + 110))
        y = y0 + (ch - h) / 2
        ty = y + (h - inner) / 2
        frag = (_card(x, y, w, h, t, f, t["accent"])
                + _icon_disc(icon, x + 100, y + h / 2, 56, t["accent"], t)
                + text_block(lines, x + 180, ty, size, t["accent"], weight=800)
                + f'<rect x="{x + 180:.1f}" y="{ty + block_height(lines, size) + 12:.1f}" width="72" height="5" rx="2.5" fill="{t["accent"]}" fill-opacity="0.45"/>'
                + text_block(dlines, x + 180, ty + block_height(lines, size) + 34, dsize, t["ink"]))
        return _appear(frag, p, x + w / 2, y + h / 2)

    d.elements.append(Element("term", data["term"], term))
    if not has_formula:
        return
    fy = y0 + term_h + 18
    fh = 96

    def formula(p, f):
        size, lines = fit(data["formula"], cw - 80, fh - 20, 46, 24, max_lines=1)
        frag = (_card(x0 + cw * 0.15, fy, cw * 0.7, fh, t, f, t["line"], t["accent_soft"])
                + text_block(lines, x0 + cw / 2, fy + (fh - size) / 2 - 4, size, t["ink"], weight=700, anchor="middle"))
        return _appear(frag, p, x0 + cw / 2, fy + fh / 2)

    d.elements.append(Element("formula", "", formula,
                              follows="symbol_0" if symbols else "term", delay=-0.5 if symbols else 0.6))
    if not symbols:
        return
    sy = fy + fh + 22
    per_row = min(len(symbols), 3)
    chip_w = (cw - (per_row - 1) * 18) / per_row
    chip_h = min(72, (y0 + ch - sy - 14) / math.ceil(len(symbols) / per_row))
    for i, symbol in enumerate(symbols):
        r, c = divmod(i, per_row)
        x = x0 + c * (chip_w + 18)
        y = sy + r * (chip_h + 14)
        color = t["palette"][i % len(t["palette"])]

        def chip(p, f, x=x, y=y, symbol=symbol, color=color):
            ssize, slines = fit(symbol["symbol"], 90, chip_h - 16, 30, 18, weight=800, max_lines=1)
            lsize, llines = fit(symbol["label"], chip_w - 120, chip_h - 12, 22, 13, weight=600, max_lines=2)
            frag = (_card(x, y, chip_w, chip_h, t, f, color)
                    + text_block(slines, x + 56, y + (chip_h - ssize) / 2 - 2, ssize, color, weight=800, anchor="middle")
                    + text_block(llines, x + 104, y + (chip_h - block_height(llines, lsize)) / 2, lsize, t["ink"], weight=600))
            return _appear(frag, p, x + chip_w / 2, y + chip_h / 2, rise=8)

        d.elements.append(Element(f"symbol_{i}", symbol["label"], chip))


def _stat(data: Dict[str, Any], d: Diagram, box) -> None:
    t = d.theme
    x0, y0, cw, ch = box
    stats = data["stats"]
    n = len(stats)
    cols = n if n <= 3 else 2
    rows = math.ceil(n / cols)
    gap = 28
    w = (cw - (cols - 1) * gap) / cols
    h = min(300, (ch - (rows - 1) * gap) / rows)
    top = y0 + (ch - rows * h - (rows - 1) * gap) / 2
    for i, stat in enumerate(stats):
        r, c = divmod(i, cols)
        x, y = x0 + c * (w + gap), top + r * (h + gap)
        color = t["palette"][i % len(t["palette"])]

        def card(p, f, x=x, y=y, stat=stat, color=color):
            vsize, vlines = fit(stat["value"], w - 40, h * 0.38, 76, 34, weight=800, max_lines=1)
            lsize, llines = fit(stat["label"], w - 40, h * 0.22, 26, 16, weight=700, max_lines=2)
            frag = _card(x, y, w, h, t, f, color)
            used = vsize * 1.15 + 10 + block_height(llines, lsize)
            dsize, dlines = (0, [])
            if stat["detail"]:
                dsize, dlines = fit(stat["detail"], w - 40, h - used - 50, 19, 13, max_lines=3)
                used += 8 + block_height(dlines, dsize)
            ty = y + (h - used) / 2
            frag += text_block(vlines, x + w / 2, ty, vsize, color, weight=800, anchor="middle")
            frag += text_block(llines, x + w / 2, ty + vsize * 1.15 + 10, lsize, t["ink"], weight=700, anchor="middle")
            if dlines:
                frag += text_block(dlines, x + w / 2, ty + vsize * 1.15 + 18 + block_height(llines, lsize), dsize, t["muted"], anchor="middle")
            return _appear(frag, p, x + w / 2, y + h / 2)

        d.elements.append(Element(f"stat_{i}", stat["label"], card, duration=0.6))


_BUILDERS = {
    "process": _process, "comparison": _comparison, "parts": _parts, "cycle": _cycle,
    "chart": _chart, "timeline": _timeline, "keyterm": _keyterm, "stat": _stat,
}


def build_diagram(template: str, data: Dict[str, Any], title: str, theme: Dict[str, Any], *, captions: bool = False) -> Diagram:
    """Lay out validated template data (see ``validate_visual``)."""
    diagram = Diagram(template=template, title=title, theme=theme)
    _BUILDERS[template](data, diagram, _content_box(captions))
    return diagram


# ----------------------------------------------------------------------------
# Captions
# ----------------------------------------------------------------------------

def caption_svg(words: Sequence[str], active: int, theme: Dict[str, Any]) -> str:
    """One caption line; ``active`` is the word being spoken (-1 for none)."""
    if not words:
        return ""
    size = 28.0
    line = " ".join(words)
    while text_width(line, size, 600) > WIDTH - 220 and size > 18:
        size -= 1
    space = text_width(" ", size, 600)
    widths = [text_width(word, size, 600) for word in words]
    total = sum(widths) + space * (len(words) - 1)
    x = (WIDTH - total) / 2
    y = HEIGHT - 50
    out = [f'<rect x="{x - 26:.1f}" y="{y - size - 14:.1f}" width="{total + 52:.1f}" height="{size + 32:.1f}" '
           f'rx="{(size + 32) / 2:.1f}" fill="{theme["caption_bg"]}" fill-opacity="0.88"/>']
    for index, (word, width) in enumerate(zip(words, widths)):
        color = theme["caption_hi"] if index == active else theme["caption_ink"]
        out.append(f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size:.0f}" font-weight="600" fill="{color}">{escape(word)}</text>')
        x += width + space
    return "".join(out)
