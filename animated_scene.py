"""Narration-aligned, object-level scene animation (token-efficient).

Design
------
The LLM emits a tiny typed animation list per scene (no prose, fixed JSON
schema) alongside the static visual plan. Each entry says which element
animates, how, when, and for how long:

    {"t": 3, "e": 12, "a": "draw", "d": 0.8}
       t = appear_at seconds (narration time)
       e = element index in the visual plan
       a = animation type
       d = duration in seconds

Supported animation types: fade, draw, move, scale, pulse, pop, wipe.

Rendering
---------
For each frame in the scene we template the SVG in pure Python (inline
attribute values — works with the fast ffmpeg+librsvg renderer, no CSS
needed), rasterize to PNG, and encode the frame series into the segment
MP4 with correct per-frame hold times so animations line up with the
narration. Frame budget is capped (default 16) so cost and latency stay
small.

Token budget
------------
- One extra system block (~900 chars) reused for all scenes.
- Output per scene: <= 16 entries of 6 short fields ≈ 300-500 extra tokens.
- No extra LLM call: the list is part of the same visual plan response.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

MAX_ANIMATIONS_PER_SCENE = int(
    __import__("os").environ.get("MAX_ANIMATIONS_PER_SCENE", "16")
)
# One frame rate for every segment (stream-copy concat needs it): the
# animated renderer uses the same SCENE_FPS as the static renderer.
from fast_render import SCENE_FPS as ANIM_SCENE_FPS  # noqa: E402
ANIM_ENABLED = __import__("os").environ.get(
    "ANIM_ENABLED", "1"
).strip().lower() in {"1", "true", "yes", "on"}

ANIM_SYSTEM_PROMPT = """
STRICT REQUIREMENT — you MUST include an "animations" array in your plan:
Each entry animates ONE element in sync with the narration:

{"t": 3.2, "e": 12, "a": "draw", "d": 0.8}

Fields:
- t  : seconds from scene start when the animation happens (align with narration)
- e  : index of the element in "elements" (0-based, SAME ORDER as your elements array)
- a  : one of fade | draw | move | scale | pulse | pop | wipe
       fade = element appears (use for most elements)
       draw = path/line/arrow draws in (stroke-based)
       move = element slides slightly to indicate flow
       scale = element grows to draw attention
       pulse = brief emphasis highlight
       pop  = appears with a small bounce (use for key new objects)
       wipe = reveal left-to-right (for result/emphasis boxes)
- d  : duration in seconds (0.2-1.2)
- w  : OPTIONAL 1-3 words copied EXACTLY from the narration that this animation
       illustrates (e.g. w=["cache","memory"]). Used to lock the animation to
       the exact moment those words are spoken. Leave out when unsure.

Rules: 4-16 entries. Animate at least one element per scene. Use the right type
per semantics; most elements just fade. Never animate decorative/support
elements. Never exceed the scene's narration length. Return terse numeric
values only.

BUDGET RULE (apply ONLY when a scene_budget block is given):
The ENTIRE video has one shared element budget across all scenes. A scene is
told its position and its allocated share. IMPORTANT scenes may use slightly
more than their share; simple scenes must use less. Never exceed the per-scene
maximum. Keep every scene lean: redundant decorative shapes, background frames,
and duplicate labels waste budget — spend elements on the idea, not on filler.
Same rule for animations: spend them on elements that advance the argument."""

ANIMATION_TYPES = {"fade", "draw", "move", "scale", "pulse", "pop", "wipe", "travel", "grow",
                   # stage motion (compiled storyboards)
                   "vanish", "shift", "resize", "burst", "glide", "count", "flow", "idle", "sway",
                   "spin", "orbit", "shake", "breathe", "twinkle", "camera", "zoom",
                   # real pictures: slow Ken Burns drift, a Lottie animation playing
                   "kenburns", "play",
                   # a drawn illustration: one named part drawn in (fx.rank)
                   "reveal"}
# Motion that runs from its start until the scene ends (a stream of light,
# an orbit, idle breathing). Their duration is set after word alignment.
CONTINUOUS_KINDS = {"flow", "idle", "sway", "spin", "orbit", "shake", "breathe", "twinkle", "camera",
                    "kenburns", "play"}
# Continuous kinds that need every frame (an animation playing back).
FULL_RATE_CONTINUOUS = {"play"}
# State changes that hold their end state (moved, resized, gone).
PERSISTENT_KINDS = {"vanish", "shift", "resize", "reveal"}
ANIM_IDLE_FPS = max(4, int(os.environ.get("ANIM_IDLE_FPS", "12")))

FALLBACK_DURATIONS = {"fade": 0.4, "draw": 0.6, "move": 0.5, "scale": 0.45,
                      "pulse": 0.6, "pop": 0.5, "wipe": 0.6, "travel": 1.0,
                      "grow": 0.7}

FFMPEG_BIN = __import__("os").environ.get(
    "FFMPEG_BIN", "/usr/bin/ffmpeg"
)

_FAST_SVG_ANIMATION_AVAILABLE: Optional[bool] = None


def fast_svg_animation_available() -> bool:
    """Return whether per-frame SVG rasterization is locally fast/supported."""
    global _FAST_SVG_ANIMATION_AVAILABLE
    if _FAST_SVG_ANIMATION_AVAILABLE is not None:
        return _FAST_SVG_ANIMATION_AVAILABLE
    try:
        import cairosvg
        rendered = cairosvg.svg2png(
            bytestring=b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"><rect width="2" height="2"/></svg>',
            output_width=2,
            output_height=2,
        )
        if rendered:
            _FAST_SVG_ANIMATION_AVAILABLE = True
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        completed = subprocess.run(
            [FFMPEG_BIN, "-hide_banner", "-decoders"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
            timeout=10,
        )
        output = completed.stdout.decode("utf-8", errors="replace").lower()
        _FAST_SVG_ANIMATION_AVAILABLE = bool(
            re.search(r"\bsvg\b|librsvg", output)
        )
    except Exception:  # noqa: BLE001
        _FAST_SVG_ANIMATION_AVAILABLE = False
    return bool(_FAST_SVG_ANIMATION_AVAILABLE)


def sanitize_animations(raw: Any, narration_seconds: float, n_elements: int) -> List[Dict[str, Any]]:
    """Normalize and validate a raw animation list.

    Invalid entries are dropped or clamped instead of triggering a repair call.
    Optional fields: w (anchor words), beat_id, g (group: animations that
    belong to one visual object share a start), o (offset in seconds inside
    the group), dx/dy (travel/move distance).
    """
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    limit = MAX_ANIMATIONS_PER_SCENE + 8
    if any(isinstance(item, dict) and item.get("g") is not None for item in raw):
        # Compiled scenes group several elements per visual object.
        limit = max(limit, 260)
    for item in raw[:limit]:
        if not isinstance(item, dict):
            continue
        t = _num(item.get("t"), 0.0)
        e = _num(item.get("e"), None)
        a = str(item.get("a", "fade")).strip().lower()
        d = _num(item.get("d"), None)
        if a not in ANIMATION_TYPES:
            continue
        if e is None or not (0 <= e < n_elements):
            continue
        if d is None or not (0.1 <= d <= 2.5):
            d = FALLBACK_DURATIONS.get(a, 0.4)
        t = max(0.0, min(t, max(0.3, narration_seconds - 0.1)))
        entry: Dict[str, Any] = {"t": round(t, 3), "e": int(e), "a": a, "d": round(d, 3)}
        w = item.get("w")
        if isinstance(w, list) and all(isinstance(x, str) and x.strip() for x in w):
            entry["w"] = [str(x).strip() for x in w[:3]]
        beat_id = str(item.get("beat_id") or item.get("_beat_id") or "").strip()
        if beat_id:
            entry["_beat_id"] = beat_id[:64]
        if item.get("g") is not None:
            entry["g"] = str(item.get("g"))[:64]
            entry["o"] = round(max(0.0, min(3.0, _num(item.get("o"), 0.0) or 0.0)), 3)
        for key in ("dx", "dy"):
            value = _num(item.get(key), None)
            if value is not None:
                entry[key] = round(max(-1400.0, min(1400.0, value)), 2)
        fx = _sanitize_fx(item.get("fx"))
        if fx:
            entry["fx"] = fx
        if item.get("seq") is True:
            entry["seq"] = True
        out.append(entry)
    return out


def _sanitize_fx(raw: Any) -> Dict[str, Any]:
    """Motion parameters of stage animations (numbers, a route, a colour)."""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for key, value in list(raw.items())[:16]:
        if key == "q" and isinstance(value, list) and len(value) == 6:
            try:
                out["q"] = [max(-2000.0, min(4000.0, float(v))) for v in value]
            except (TypeError, ValueError):
                continue
        elif key == "color" and isinstance(value, str) and re.fullmatch(r"#[0-9A-Fa-f]{3,8}", value):
            out["color"] = value
        elif key == "asset" and isinstance(value, str) and re.fullmatch(r"[a-z0-9\-]{1,64}", value):
            out["asset"] = value
        elif key in {"amp", "period", "phase", "dx", "dy", "s", "cx", "cy", "z", "to", "n", "speed",
                     "size", "stop", "floor", "shrink", "rank"}:
            number = _num(value, None)
            if number is not None and math.isfinite(number):
                out[key] = max(-1e9, min(1e9, number))
    return out


def _num(value: Any, default: Optional[float]) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def parse_animations_from_plan(plan: Dict[str, Any], narration_seconds: float) -> List[Dict[str, Any]]:
    """Extract and sanitize the animation list from a visual plan dict."""
    raw = plan.get("animations") or []
    if not raw:
        return []
    n = len(plan.get("elements", []))
    cleaned = sanitize_animations(raw, narration_seconds, n)
    plan["animations"] = cleaned
    return cleaned


# ---------------------------------------------------------------------------
# per-animation SVG attribute templates
# ---------------------------------------------------------------------------

# Each template returns (open, close) SVG fragments interpolated at progress
# p in [0, 1]. 'open' wraps the element; 'close' ends the wrapper. For
# attribute-injection animations we return ('', '') and mutate attrs instead
# via element_attrs_progress().

def element_attrs_progress(anim: Dict[str, Any], p: float, element: Dict[str, Any]) -> Dict[str, str]:
    """Wrapper-group attributes for `element` at animation progress p.

    The attributes are applied to the element's own <g data-e> wrapper, so
    opacity multiplies with the element's authored opacity and every
    transform is taken about the element's own centre (a scale about the SVG
    origin used to make popping elements fly in from the top-left corner).
    """
    kind = anim["a"]
    if p <= 0.0:
        return {"opacity": "0"} if kind in APPEAR_KINDS else {}
    if kind in {"travel", "glide", "burst"} and p >= 1.0:
        return {"opacity": "0"}
    if kind in CONTINUOUS_KINDS or kind in PERSISTENT_KINDS:
        return _stage_attrs(anim, min(1.0, p), element)
    if p >= 1.0:
        return {}
    ease = _ease(p)
    cx, cy = element_center(element)
    if kind == "burst":
        s = 0.6 + 1.1 * ease
        return {"transform": _about(cx, cy, f"scale({s:.4f})"), "opacity": f"{max(0.0, 1.0 - p):.3f}"}
    if kind == "glide":
        q = (anim.get("fx") or {}).get("q")
        if not q:
            return {}
        smooth = p * p * (3 - 2 * p)
        x, y = _quad(q, smooth)
        fade = min(1.0, p / 0.1, (1.0 - p) / 0.1)
        return {"transform": f"translate({x - q[0]:.2f} {y - q[1]:.2f})", "opacity": f"{max(0.0, fade):.3f}"}
    if kind == "fade":
        return {"opacity": f"{ease:.3f}"}
    if kind == "pop":
        s = 0.55 + 0.45 * _pop_curve(p)
        return {"transform": _about(cx, cy, f"scale({s:.4f})"),
                "opacity": f"{min(1.0, p * 3):.3f}"}
    if kind == "scale":
        s = 0.55 + 0.45 * ease
        return {"transform": _about(cx, cy, f"scale({s:.4f})")}
    if kind == "pulse":
        # Retired: a scale bump reads as a box growing and shrinking. Emphasis
        # is a calm outline (an element of its own), so a pulse draws nothing.
        return {}
    if kind == "move":
        dx = float(anim.get("dx", -24.0))
        dy = float(anim.get("dy", 0.0))
        return {"transform": f"translate({dx * (1.0 - ease):.2f} {dy * (1.0 - ease):.2f})"}
    if kind == "wipe":
        x, _, _, _ = element_box(element)
        s = 0.001 + 0.999 * ease
        return {"transform": f"translate({x:.2f} 0) scale({s:.4f} 1) translate({-x:.2f} 0)"}
    if kind == "grow":
        _, y, _, h = element_box(element)
        base = y + h
        s = 0.001 + 0.999 * ease
        return {"transform": f"translate(0 {base:.2f}) scale(1 {s:.4f}) translate(0 {-base:.2f})"}
    if kind == "travel":
        smooth = p * p * (3 - 2 * p)
        dx = float(anim.get("dx", 0.0)) * smooth
        dy = float(anim.get("dy", 0.0)) * smooth
        fade = min(1.0, p / 0.12, (1.0 - p) / 0.12)
        return {"transform": f"translate({dx:.2f} {dy:.2f})", "opacity": f"{max(0.0, fade):.3f}"}
    return {}


def kenburns_zoom(anim: Dict[str, Any], p: float) -> float:
    """Zoom of a Ken Burns drift: eases from 1 to fx.z across the scene."""
    z = max(1.0, min(1.2, float((anim.get("fx") or {}).get("z", 1.0))))
    return 1.0 + (z - 1.0) * _ease_in_out(min(1.0, max(0.0, p)))


def _quad(q: List[float], t: float) -> Tuple[float, float]:
    u = 1.0 - t
    return (u * u * q[0] + 2 * u * t * q[2] + t * t * q[4],
            u * u * q[1] + 2 * u * t * q[3] + t * t * q[5])


def _ease_in_out(p: float) -> float:
    p = min(1.0, max(0.0, p))
    return p * p * (3 - 2 * p)


def _stage_attrs(anim: Dict[str, Any], p: float, element: Dict[str, Any]) -> Dict[str, str]:
    """Attributes of continuous motion and of state changes that persist."""
    kind = anim["a"]
    fx = anim.get("fx") or {}
    elapsed = p * float(anim.get("d", 1.0))
    cx, cy = element_center(element)
    if kind == "vanish":
        e = _ease_in_out(p)
        floor = min(0.6, max(0.0, float(fx.get("floor", 0.0) or 0.0)))
        shrink = float(fx["shrink"]) if "shrink" in fx else (0.45 if floor <= 0 else 0.12)
        return {"opacity": f"{max(floor, 1.0 - e * (1.0 - floor)):.3f}",
                "transform": _about(cx, cy, f"scale({1.0 - shrink * e:.4f})")}
    if kind == "shift":
        e = _ease_in_out(p)
        return {"transform": f"translate({float(fx.get('dx', 0)) * e:.2f} {float(fx.get('dy', 0)) * e:.2f})"}
    if kind == "resize":
        e = _ease_in_out(p)
        s = 1.0 + (float(fx.get("s", 1.25)) - 1.0) * e
        return {"transform": _about(cx, cy, f"scale({s:.4f})")}
    if kind == "kenburns":
        z = kenburns_zoom(anim, p)
        fx_, fy_ = float(fx.get("cx", cx)), float(fx.get("cy", cy))
        return {"transform": f"translate({fx_:.2f} {fy_:.2f}) scale({z:.5f}) translate({-fx_:.2f} {-fy_:.2f})"}
    if kind in {"play", "reveal"}:
        return {}   # the raster worker draws these into the picture itself
    period = max(0.4, float(fx.get("period", 3.0)))
    phase = 2 * math.pi * elapsed / period + float(fx.get("phase", 0.0))
    ramp = min(1.0, elapsed / 0.8)  # motion eases in instead of snapping on
    if kind == "idle":
        return {"transform": f"translate(0 {float(fx.get('amp', 4.0)) * ramp * math.sin(phase):.2f})"}
    if kind == "sway":
        return {"transform": f"translate({float(fx.get('amp', 20.0)) * math.sin(phase):.2f} 0)"}
    if kind == "spin":
        return {"transform": f"rotate({360.0 * elapsed / period:.2f} {cx:.2f} {cy:.2f})"}
    if kind == "orbit":
        ox, oy = float(fx.get("cx", cx)), float(fx.get("cy", cy))
        angle = 360.0 * elapsed / period
        return {"transform": f"rotate({angle:.2f} {ox:.2f} {oy:.2f}) rotate({-angle:.2f} {cx:.2f} {cy:.2f})"}
    if kind == "shake":
        amp = float(fx.get("amp", 3.0)) * ramp
        return {"transform": f"translate({amp * math.sin(elapsed * 31.0):.2f} {amp * 0.6 * math.sin(elapsed * 23.0 + 1):.2f})"}
    if kind == "breathe":
        return {}   # retired: no repeated scale oscillation
    if kind == "twinkle":
        return {"opacity": f"{0.55 + 0.45 * math.sin(phase):.3f}"}
    return {}


def _flow_particles(anim: Dict[str, Any], p: float, element_index: int) -> str:
    """Particles streaming along a route (light, water, packets, money...)."""
    fx = anim.get("fx") or {}
    q = fx.get("q")
    if not q or p <= 0.0:
        return ""
    elapsed = p * float(anim.get("d", 1.0))
    n = int(max(1, min(9, fx.get("n", 5))))
    speed = float(fx.get("speed", 0.35))
    stop = float(fx.get("stop", 1.0))
    color = fx.get("color", "#38BDF8")
    asset = fx.get("asset")
    size = float(fx.get("size", 30.0))
    marks = []
    for k in range(n):
        phase = elapsed * speed - k / n
        if phase < 0:
            continue
        s = phase % 1.0
        x, y = _quad(q, s * stop)
        alpha = min(1.0, s / 0.1, (1.0 - s) / (0.18 if stop < 1 else 0.12))
        if alpha <= 0.02:
            continue
        if asset:
            from illustration_library import asset_markup
            marks.append(f'<g opacity="{alpha:.3f}">{asset_markup(asset, x, y, size, f"p{element_index}_{k}")}</g>')
        else:
            marks.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="13" fill="{color}" opacity="{0.22 * alpha:.3f}"/>'
                         f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6.5" fill="{color}" opacity="{alpha:.3f}"/>')
    return "".join(marks)


def _count_text(svg: str, element_index: int, anim: Dict[str, Any], p: float) -> str:
    """Show a number counting up to its final value inside the element's text."""
    span = _wrapper_span(svg, element_index)
    if span is None or p >= 1.0:
        return svg
    start, open_end, close_end = span
    inner = svg[open_end:close_end]
    match = re.search(r">([^<>]*?)(\d[\d,]*(?:\.\d+)?)", inner)
    if not match:
        return svg
    literal = match.group(2)
    target = float(literal.replace(",", ""))
    decimals = len(literal.split(".")[1]) if "." in literal else 0
    value = target * _ease(max(0.0, p))
    shown = f"{value:,.{decimals}f}" if "," in literal else f"{value:.{decimals}f}"
    inner = inner[:match.start(2)] + shown + inner[match.end(2):]
    return svg[:open_end] + inner + svg[close_end:]


def _ease(p: float) -> float:
    return min(1.0, max(0.0, 1.0 - (1.0 - p) ** 3))  # ease-out cubic


def _pop_curve(p: float) -> float:
    # fast overshoot bounce: peaks at p~0.65 then settles to 1
    if p <= 0.65:
        return p / 0.65 * 1.12
    return 1.12 - 0.12 * ((p - 0.65) / 0.35)


def draw_dash_progress(anim: Dict[str, Any], p: float, element: Dict[str, Any]) -> Optional[str]:
    """Stroke dash attributes for a 'draw' animation at progress p.

    Returns None when the element is fully drawn, so an authored dash pattern
    (dashed connectors) is restored after the stroke finishes.
    """
    if anim["a"] != "draw" or p >= 1.0:
        return None
    est = _estimate_length(element)
    if est <= 0:
        est = 400.0
    remaining = est * (1.0 - _ease(p))
    return f'stroke-dasharray="{est:.0f}" stroke-dashoffset="{remaining:.0f}"'


def _estimate_length(element: Dict[str, Any]) -> float:
    if float(element.get("__length", 0) or 0) > 0:
        return float(element["__length"])
    t = str(element.get("type", ""))
    if t in {"line", "arrow"}:
        dx = float(element.get("x2", 0)) - float(element.get("x1", 0))
        dy = float(element.get("y2", 0)) - float(element.get("y1", 0))
        return (dx * dx + dy * dy) ** 0.5
    if t == "rect":
        return 2.0 * (float(element.get("width", 0)) + float(element.get("height", 0)))
    if t in {"circle", "ellipse"}:
        rx = float(element.get("radius", element.get("rx", 30)))
        return 2.0 * 3.1416 * rx
    if t == "path" and isinstance(element.get("d"), str):
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", element["d"])]
        if len(nums) >= 4:
            return sum(abs(a - b) for a, b in zip(nums[::2], nums[1::2]))
    return 0.0


# ---------------------------------------------------------------------------
# frame scheduling
# ---------------------------------------------------------------------------

@dataclass
class AnimFrame:
    hold_seconds: float  # real time this frame represents
    per_anim: List[float]  # animation index -> progress in [0,1]
    time: float = 0.0        # absolute scene time at frame center (seconds)
    seed: int = 0            # per-job determinism seed (camera variety)


def _normalize_word(text: str) -> str:
    """Casefold a word for matching (whisper words and planner 'w' lists)."""
    return re.sub(r"[^a-z0-9'\-]", "", str(text or "").lower()).strip()


def _align_animation_to_words(
    animation: Dict[str, Any],
    words: List[Dict[str, Any]],
) -> Optional[float]:
    """Find the whisper start time of an animation's anchor words.

    The animation's 'w' field lists the narration words it illustrates; we
    align to the START of the FIRST listed word that actually appears in the
    alignment. If none of the anchor words appear, return None (caller keeps
    the blended narration-relative timing).
    """
    anchors = animation.get("w") or []
    if not words or not anchors:
        return None
    norm_words = [(_normalize_word(wd.get("word", "")), wd) for wd in words]
    # Build a normalized narration word list in order (whisper sometimes splits
    # punctuation; match the anchor against whole and merged runs).
    for anchor in anchors:
        na = _normalize_word(anchor)
        if not na:
            continue
        for nw, wd in norm_words:
            if na == nw:
                return float(wd["start"])
        # fuzzy: anchor contained within a whisper word (e.g. 'memory,' → 'memory')
        for nw, wd in norm_words:
            if na in nw or nw in na:
                return float(wd["start"])
    return None


def narrate_align_animations(
    animations: List[Dict[str, Any]],
    total_seconds: float,
    narration: str = "",
    words: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Re-sequence animations to feel narration-driven (teacher pacing).

    Two deterministic transforms, pure Python, zero LLM tokens:
    1. Clump-and-distribute: when several animations start within a short
       window, keep them but stretch the clump so each element appears when
       the narration reaches it (rough phrase model: narration words evenly
       spaced across total_seconds; a 't' is nudged toward the moment the
       element's own label/position suggests, approximated by element order).
    2. Pause moments: compress idle gaps longer than ~1.5s so the scene never
       visually stalls while the narration is still flowing (we shift late
       animations earlier to fill the gap).

    Element order approximates narrative order because render_visual_plan
    emits elements in plan order, and the planner is told to list elements
    in the order they are spoken about.
    """
    if not animations or total_seconds <= 0:
        return animations
    out = [dict(a) for a in animations]

    beat_timed = all(
        "_beat_start_fraction" in animation and "_beat_end_fraction" in animation
        for animation in out
    )
    if beat_timed:
        # The picture is never empty while the voice speaks: when no object
        # belongs to the opening beat, the first object of the earliest beat
        # appears from the first word; everything else keeps its beat.
        earliest = min(float(a["_beat_start_fraction"]) for a in out)
        if earliest > 0.0:
            first = next(a for a in out if float(a["_beat_start_fraction"]) == earliest)
            key = first.get("g", f"e{first['e']}")
            for animation in out:
                if (float(animation["_beat_start_fraction"]) == earliest
                        and animation.get("g", f"e{animation['e']}") == key):
                    animation["_beat_start_fraction"] = 0.0
                    animation["_beat_end_fraction"] = earliest
        aligned = _align_beat_timed(out, total_seconds, words)
        aligned.sort(key=lambda a: (a["e"], a["t"]))
        return _owner_after_container(aligned, total_seconds)

    # Sort by element index (narrative order) then by original time, so the
    # viewer follows the same order the visual was designed with.
    out.sort(key=lambda a: (a["e"], a["t"]))

    # Spread: place animations evenly-ish across the narration, weighted by
    # element index. Earlier elements appear earlier; later ones later.
    # Keep each animation within [0, total - d].
    n = len(out)
    max_start = max(0.05, total_seconds - max((a["d"] for a in out), default=0.4))
    if beat_timed:
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for animation in out:
            groups.setdefault(str(animation.get("_beat_id", "")), []).append(animation)
        for group in groups.values():
            group.sort(key=lambda animation: (
                bool(animation.get("_late_emphasis")), animation["e"], animation["t"]
            ))
            for rank, animation in enumerate(group):
                start = float(animation.get("_beat_start_fraction", 0)) * total_seconds
                end = float(animation.get("_beat_end_fraction", 1)) * total_seconds
                usable = max(0.1, end - start - animation["d"])
                fraction = rank / max(1, len(group) - 1) if len(group) > 1 else 0.45
                animation["t"] = round(max(0.05, min(max_start, start + 0.08 + usable * fraction)), 3)
    elif n > 1:
        indices = sorted({a["e"] for a in out})
        imin, imax = indices[0], indices[-1]
        span = (imax - imin) if imax > imin else 1
        for a in out:
            frac = ((a["e"] - imin) / span) if span else 0.5
            # blend: 60% toward narrative order, 40% keep LLM's timing (it may
            # know things we don't, e.g. key moment emphasis)
            blended = 0.4 * a["t"] + 0.6 * frac * max_start
            a["t"] = round(max(0.05, min(max_start, blended)), 3)

    # Pause moments: collapse gaps > 1.5s by pulling the later animation's
    # start up to at most 1.5s after the previous animation's end.
    if not beat_timed:
        out.sort(key=lambda a: a["t"])
        prev_end = 0.0
        for a in out:
            if a["t"] - prev_end > 1.5 and a["t"] > 0.6:
                a["t"] = round(prev_end + 1.2, 3)
            prev_end = max(prev_end, a["t"] + a["d"])
    out.sort(key=lambda a: (a["e"], a["t"]))

    # ---- feature B: whisper word-timestamp anchoring -------------------------
    # For animations carrying a 'w' list, the whispered narration audio tells
    # us the exact moment those words are spoken. Anchor the animation to that
    # moment (blend 70% whisper / 30% narrative-order time so a misaligned
    # whisper word can't drag an animation into an absurd position).
    if words:
        for rank, a in enumerate(out):
            anchored = _align_animation_to_words(a, words)
            if anchored is None and not beat_timed:
                # Not every planner animation carries explicit anchor words.
                # Map its narrative-order rank to an actually spoken word so
                # the complete visual sequence spans the complete narration
                # instead of ending halfway through the scene.
                word_index = round(
                    (rank / max(1, len(out) - 1)) * max(0, len(words) - 1)
                )
                anchored = float(words[word_index].get("start", a["t"]))
            # Exact word timing dominates, while a small amount of the
            # planner's intended timing preserves deliberate visual grouping.
            if anchored is not None:
                blended = 0.85 * anchored + 0.15 * a["t"]
                a["t"] = round(max(0.05, min(max_start, blended)), 3)

    return _owner_after_container(out, total_seconds)


def _owner_after_container(out: List[Dict[str, Any]], total_seconds: float) -> List[Dict[str, Any]]:
    """A label/detail never appears before the object it belongs to."""
    max_start = max(0.05, total_seconds - 0.3)
    id_to_animation: Dict[str, Dict[str, Any]] = {}
    for animation in out:
        element = animation.get("_element")
        if not isinstance(element, dict):
            continue
        element_id = str(element.get("id", "")).strip()
        if element_id and (
            element_id not in id_to_animation
            or float(animation["t"]) < float(id_to_animation[element_id]["t"])
        ):
            id_to_animation[element_id] = animation
    for animation in out:
        element = animation.get("_element")
        if not isinstance(element, dict):
            continue
        owner_id = str(element.get("owner_id") or element.get("label_for") or "").strip()
        owner_animation = id_to_animation.get(owner_id)
        if owner_animation is None:
            continue
        minimum_start = float(owner_animation["t"]) + min(0.12, float(owner_animation["d"]) * 0.35)
        if float(animation["t"]) < minimum_start:
            animation["t"] = round(min(max_start, minimum_start), 3)

    out.sort(key=lambda a: (a["e"], a["t"]))
    return out


def build_frame_schedule(
    animations: List[Dict[str, Any]], total_seconds: float, fps: int = ANIM_SCENE_FPS
) -> List[AnimFrame]:
    """Event-driven frame list for one scene.

    Progress is tracked per ANIMATION (an element may fade in and later pulse;
    keying progress by element let the later pulse hide the element until its
    own start). Inside animation windows frames are sampled at ``fps``;
    between windows one hold frame covers the whole static stretch, so the
    rasterization cost depends on how much moves, not on narration length.
    """
    fps = max(2, min(30, int(fps)))
    total_seconds = max(0.05, float(total_seconds))
    dt = 1.0 / fps
    windows = [(float(a["t"]), float(a["t"]) + float(a["d"])) for a in animations]
    max_frames = max(2, int(os.environ.get("ANIM_MAX_FRAMES", "1200")))
    # Continuous motion (idle breathing, orbits, the camera) is sampled at
    # ANIM_IDLE_FPS; everything that enters, travels or transforms gets the
    # full rate. A stream's first seconds also get the full rate.
    full = []
    idle = []
    for animation, (start, end) in zip(animations, windows):
        if animation.get("a") in FULL_RATE_CONTINUOUS:
            full.append((start, end))
        elif animation.get("a") in CONTINUOUS_KINDS:
            idle.append((start, end))
            if animation.get("a") == "flow":
                full.append((start, min(end, start + 2.5)))
        else:
            full.append((start, end))
    idle_step = max(1, int(round(fps / ANIM_IDLE_FPS)))

    # Union of the active intervals, snapped to the frame grid.
    intervals = sorted((max(0.0, s), min(total_seconds, e)) for s, e in full if e > 0)
    merged: List[List[float]] = []
    for s, e in intervals:
        if merged and s <= merged[-1][1] + dt:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])

    def progress_at(t: float) -> List[float]:
        values = []
        for a_t, a_end in windows:
            if t < a_t:
                values.append(0.0)
            elif t >= a_end:
                values.append(1.0)
            else:
                values.append(round((t - a_t) / max(1e-6, a_end - a_t), 4))
        return values

    grid = set()
    for s, e in merged:
        for k in range(int(math.floor(s / dt)), int(math.ceil(e / dt)) + 1):
            grid.add(k)
    for s, e in idle:
        for k in range(int(math.floor(max(0.0, s) / dt)), int(math.ceil(min(total_seconds, e) / dt)) + 1):
            if k % idle_step == 0:
                grid.add(k)
    times: List[float] = [0.0]
    for k in sorted(grid):
        t = k * dt
        if 0.0 < t < total_seconds and t > times[-1] + 1e-9:
            times.append(t)
    if len(times) > max_frames:
        step = len(times) / max_frames
        times = [times[int(i * step)] for i in range(max_frames)]
    frames: List[AnimFrame] = []
    for index, start in enumerate(times):
        end = times[index + 1] if index + 1 < len(times) else total_seconds
        if end - start <= 1e-6:
            continue
        frames.append(AnimFrame(hold_seconds=end - start, per_anim=progress_at(start),
                                time=start + (end - start) / 2.0))
    return frames


# ---------------------------------------------------------------------------
# render one scene (SVG text -> animated segment.mp4)
# ---------------------------------------------------------------------------





def _patch_element_in_svg(svg: str, element_index: int, extra_attrs: str) -> str:
    """Add attributes to the element's wrapper group (never to its shapes)."""
    span = _wrapper_span(svg, element_index)
    if span is None:
        return svg
    start, open_end, _ = span
    tag = svg[start:open_end]
    for key in re.findall(r'([A-Za-z_:][\w:.-]*)="', extra_attrs):
        tag = re.sub(r'\s+' + re.escape(key) + r'="[^"]*"', "", tag)
    tag = tag[:-1].rstrip() + " " + extra_attrs.strip() + ">"
    return svg[:start] + tag + svg[open_end:]




def _patch_dash_in_svg(svg: str, element_index: int, dash_attrs: str) -> str:
    """Put draw-progress dash attributes on the element's stroked shapes."""
    span = _wrapper_span(svg, element_index)
    if span is None:
        return svg
    _, open_end, close_end = span
    inner = svg[open_end:close_end]

    def patch(m: re.Match) -> str:
        tag = m.group(0)
        for key in ("stroke-dasharray", "stroke-dashoffset"):
            tag = re.sub(r'\s+' + key + r'="[^"]*"', "", tag)
        head, tail = (tag[:-2].rstrip(), "/>") if tag.endswith("/>") else (tag[:-1].rstrip(), ">")
        return f"{head} {dash_attrs}{tail}"

    inner = re.sub(r"<(?:line|path|polyline|polygon)\b[^>]*>", patch, inner)
    return svg[:open_end] + inner + svg[close_end:]


def _wrap_scene_with_camera(svg: str, frame: "AnimFrame", total: float,
                            canvas_w: float, canvas_h: float,
                            camera_spec: Dict[str, Any],
                            element_bboxes: List[Tuple[float, float, float, float]]) -> str:
    """Wrap the scene content in a camera-transform <g> at this frame's time."""
    from camera_engine import camera_transform
    # canvas width/height may come from viewBox or explicit attributes
    cw, ch = canvas_w or 1280.0, canvas_h or 720.0
    m = re.search(r'<svg[^>]*viewBox="[\d.\s\-]*"', svg)
    if m:
        vb = m.group(0)
        parts = [x for x in re.findall(r"[\d.\-]+", vb[vb.index('viewBox'):])]
        if len(parts) >= 4:
            cw, ch = float(parts[2]), float(parts[3])
    t = frame.time
    tr = camera_transform(t, total, camera_spec, cw, ch, element_bboxes,
                          seed=frame.seed)
    # place a <g> wrapper around all content after the first '<svg...>' tag
    # and before the closing '</svg>'. The defs group stays un-wrapped so
    # filters/markers are unaffected.
    svg_start = svg.find("<svg")
    _gt = svg.find(">", svg_start)
    start = _gt + 1 if _gt >= 0 else 0
    end = svg.rfind("</svg>")
    if start < end:
        return (svg[:start]
                + f'<g transform="{tr}">'
                + svg[start:end]
                + "</g>"
                + svg[end:])
    return svg


def _wrap_with_transform(svg: str, transform: str) -> str:
    if not transform:
        return svg
    svg_start = svg.find("<svg")
    start = svg.find(">", svg_start) + 1
    end = svg.rfind("</svg>")
    if 0 < start < end:
        return svg[:start] + f'<g transform="{transform}">' + svg[start:end] + "</g>" + svg[end:]
    return svg


def _stage_camera(t: float, total: float, animations: List[Dict[str, Any]]) -> str:
    """A slow push-in over the scene, plus zooms onto actors when cued."""
    from fast_render import VIDEO_WIDTH, VIDEO_HEIGHT
    w, h = float(VIDEO_WIDTH), float(VIDEO_HEIGHT)
    z = 1.0 + 0.035 * _ease_in_out(t / max(0.1, total))
    cx, cy = w / 2, h / 2
    for anim in animations:
        if anim["a"] != "zoom":
            continue
        start, dur = float(anim["t"]), float(anim["d"])
        if not (start <= t <= start + dur):
            continue
        ease_in = _ease_in_out((t - start) / 0.8)
        ease_out = _ease_in_out((start + dur - t) / 0.8)
        k = min(ease_in, ease_out)
        tx, ty = element_center(anim.get("_element") or {})
        target = float((anim.get("fx") or {}).get("z", 1.3))
        z = z + (target - z) * k
        cx = cx + (tx - cx) * k
        cy = cy + (ty - cy) * k
    # keep the view inside the canvas
    cx = min(max(cx, w / (2 * z)), w - w / (2 * z))
    cy = min(max(cy, h / (2 * z)), h - h / (2 * z))
    if abs(z - 1.0) < 1e-4:
        return ""
    return f"translate({w / 2:.2f} {h / 2:.2f}) scale({z:.5f}) translate({-cx:.2f} {-cy:.2f})"


def _element_bboxes_from_plan(
    elements: List[Dict[str, Any]],
    svg: str,
) -> List[Tuple[float, float, float, float]]:
    """Estimate an (x, y, w, h) bbox for each plan element (render order).

    Positions come from the plan element dictionaries (rect/circle/text-like
    fields: x/y/w/h or x/y/r or xy). Used only by the camera layer to choose
    focus targets; a missing element falls back to canvas center so the
    camera motion degrades gracefully instead of crashing.
    """
    boxes: List[Tuple[float, float, float, float]] = []
    for el in elements or []:
        if isinstance(el.get("x"), (int, float)) and isinstance(el.get("y"), (int, float)):
            w = float(el.get("w") or 0.0) or 120.0
            h = float(el.get("h") or 0.0) or 60.0
            boxes.append((float(el["x"]), float(el["y"]), w, h))
        elif isinstance(el.get("xy"), list) and len(el["xy"]) >= 2:
            boxes.append((float(el["xy"][0]), float(el["xy"][1]), 120.0, 60.0))
        else:
            boxes.append((640.0, 360.0, 120.0, 60.0))  # canvas center fallback
    return boxes


def _render_frame_svg(svg: str, animations: List[Dict[str, Any]], frame: AnimFrame) -> str:
    patched = svg
    per_element: Dict[int, List[Dict[str, str]]] = {}
    for index, anim in enumerate(animations):
        p = frame.per_anim[index] if index < len(frame.per_anim) else 1.0
        element = anim.get("_element") or {}
        dash = draw_dash_progress(anim, p, element)
        if dash:
            patched = _patch_dash_in_svg(patched, anim["e"], dash)
        if anim["a"] == "draw" and p <= 0.0:
            per_element.setdefault(anim["e"], []).append({"opacity": "0"})
            continue
        per_element.setdefault(anim["e"], []).append(element_attrs_progress(anim, p, element))
    for index, anim in enumerate(animations):
        p = frame.per_anim[index] if index < len(frame.per_anim) else 1.0
        if anim["a"] == "count" and 0.0 <= p < 1.0:
            patched = _count_text(patched, anim["e"], anim, p)
        elif anim["a"] == "flow" and p > 0.0:
            marks = _flow_particles(anim, p, anim["e"])
            span = _wrapper_span(patched, anim["e"]) if marks else None
            if span:
                close_at = span[2] - len("</g>")
                patched = patched[:close_at] + marks + patched[close_at:]
    for e_idx, items in per_element.items():
        merged = _merge_attrs(items)
        if merged:
            attr_str = " ".join(f'{k}="{v}"' for k, v in merged.items())
            patched = _patch_element_in_svg(patched, e_idx, attr_str)
    return patched


def _rasterize_frames(jobs: List[Tuple[Any, ...]]) -> None:
    """Rasterize a scene's unique frames, in parallel worker processes.

    A job is (svg_text, png_path) or (svg_text, png_path, media_state). Frames
    whose vector layer is identical share one SVG file, and each worker gets a
    contiguous run of frames, so a worker compositing a playing animation
    rasterizes the vector layer once and reuses it.
    """
    if not jobs:
        return
    try:
        import cairosvg  # noqa: F401 - the workers use the same renderer
    except Exception:  # noqa: BLE001 - hosts without cairo keep the existing path
        for job in jobs:
            rasterize_svg(job[0], job[1])
        return
    workers = max(1, int(os.environ.get(
        "ANIM_RASTER_WORKERS", str(max(1, min(4, os.cpu_count() or 1)))
    )))
    workers = min(workers, max(1, len(jobs) // 8))
    vw = int(os.environ.get("VIDEO_WIDTH", "1280"))
    vh = int(os.environ.get("VIDEO_HEIGHT", "720"))
    folder = jobs[0][1].parent
    svg_files: Dict[str, Path] = {}
    rows_all = []
    for job in jobs:
        svg_text, png_path = job[0], job[1]
        digest = hashlib.sha1(svg_text.encode("utf-8")).hexdigest()
        svg_path = svg_files.get(digest)
        if svg_path is None:
            svg_path = png_path.with_suffix(".svg")
            svg_path.write_text(svg_text, encoding="utf-8")
            svg_files[digest] = svg_path
        media = json.dumps(job[2], separators=(",", ":")) if len(job) > 2 and job[2] else ""
        rows_all.append(f"{svg_path}\t{png_path}\t{media}\n")
    chunk = (len(rows_all) + workers - 1) // workers
    manifests: List[Path] = []
    for worker in range(workers):
        rows = rows_all[worker * chunk:(worker + 1) * chunk]
        if not rows:
            continue
        manifest = folder / f"raster_{worker}.txt"
        manifest.write_text("".join(rows), encoding="utf-8")
        manifests.append(manifest)
    script = str(Path(__file__).with_name("frame_raster.py"))
    processes = [
        subprocess.Popen([sys.executable, script, str(m), str(vw), str(vh)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for m in manifests
    ]
    errors = []
    for process in processes:
        _, stderr = process.communicate(timeout=300)
        if process.returncode != 0:
            errors.append(stderr.decode("utf-8", "replace")[-400:])
    if errors:
        raise RuntimeError("Frame rasterization failed: " + errors[0])


def rasterize_svg(svg_text: str, png_path: Path) -> None:
    """Rasterize frames without assuming FFmpeg was built with SVG support."""
    png_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        vw = int(os.environ.get("VIDEO_WIDTH", "1280"))
        vh = int(os.environ.get("VIDEO_HEIGHT", "720"))
        import cairosvg
        cairosvg.svg2png(
            bytestring=svg_text.encode("utf-8"),
            write_to=str(png_path),
            output_width=vw,
            output_height=vh,
        )
        if png_path.exists() and png_path.stat().st_size > 0:
            return
    except Exception as cairo_error:  # noqa: BLE001
        print(f"CairoSVG animation frame fallback: {cairo_error}")
    # The established static renderer detects FFmpeg support and falls back to
    # installed Edge/Chrome. This avoids repeating a guaranteed FFmpeg error.
    from video_engine import svg_to_png
    svg_to_png(svg_text, png_path)


def _CAMERA_ENABLED() -> bool:
    """Resolve camera state from the isolated job runtime when available."""
    try:
        from job_runtime import current_runtime

        runtime = current_runtime()
        if runtime is not None:
            return runtime.camera_enabled
        import os as _os
        return str(_os.environ.get("CAMERA", "1")).strip().lower() not in {
            "0", "false", "no", "off",
        }
    except Exception:  # noqa: BLE001
        return True


_MEDIA_TAG = re.compile(r'<image data-media="([^"]*)"[^>]*/>')


def extract_media(svg: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Split a scene SVG into its vector layer and its real-picture spec.

    The picture is composited under the vector layer in the raster workers
    (per frame: Ken Burns crop or the Lottie frame), so its still copy is
    removed from the SVG the frames are rendered from.
    """
    match = _MEDIA_TAG.search(svg)
    if not match:
        return svg, None
    try:
        spec = json.loads(html.unescape(match.group(1)))
    except Exception:  # noqa: BLE001
        return svg, None
    return svg[:match.start()] + svg[match.end():], spec


def _media_element_index(elements: List[Dict[str, Any]]) -> Optional[int]:
    for index, element in enumerate(elements):
        if isinstance(element, dict) and isinstance(element.get("__media"), dict):
            return index
    return None


def _media_state(media: Dict[str, Any], media_index: Optional[int], animations: List[Dict[str, Any]],
                 frame: "AnimFrame", fps: int) -> Dict[str, Any]:
    """What the picture looks like in this frame (opacity, crop, Lottie frame)."""
    items, zoom, play_t = [], 1.0, None
    focus = None
    reveal: Dict[int, float] = {}
    for index, anim in enumerate(animations):
        if media_index is None or int(anim["e"]) != media_index:
            continue
        p = frame.per_anim[index] if index < len(frame.per_anim) else 1.0
        if anim["a"] == "kenburns":
            zoom = kenburns_zoom(anim, p)
            fx = anim.get("fx") or {}
            focus = (float(fx.get("cx", 0.0)), float(fx.get("cy", 0.0)))
        elif anim["a"] == "play":
            play_t = max(0.0, p * float(anim.get("d", 0.0)))
        elif anim["a"] == "reveal":
            rank = int((anim.get("fx") or {}).get("rank", 0))
            reveal[rank] = max(reveal.get(rank, 0.0), min(1.0, max(0.0, p)))
        else:
            items.append(element_attrs_progress(anim, p, anim.get("_element") or {}))
    merged = _merge_attrs(items) if items else {}
    opacity = float(merged.get("opacity", 1.0)) if merged else 1.0
    state: Dict[str, Any] = {"o": round(max(0.0, min(1.0, opacity)), 3)}
    if media["kind"] == "lottie":
        frames = max(1, int(media.get("frames") or 1))
        rate = float(media.get("fps") or 30.0)
        # an animation plays at its own rate and loops for the whole scene
        state["f"] = int(round((play_t or 0.0) * rate)) % frames
    elif zoom > 1.0 and focus is not None:
        state["z"] = round(zoom, 4)
        state["c"] = [round(v, 2) for v in focus]
    if media["kind"] == "drawing":
        # progress of each part being drawn in, in reveal order (0 = not yet)
        state["r"] = [round(_ease_in_out(reveal.get(i, 0.0)), 2) for i in range(len(media.get("reveal") or []))]
    return state


def render_animated_segment(
    svg: str,
    elements: List[Dict[str, Any]],
    animations: List[Dict[str, Any]],
    wav_path: Path,
    output_mp4: Path,
    fps: int = ANIM_SCENE_FPS,
    narration: str = "",
    caption_text: str = "",
    camera_spec: Optional[Dict[str, Any]] = None,
    job_seed: int = 0,
) -> Path:
    """Render one scene: animated frame PNGs + narration wav -> segment mp4.

    Frame timing: first animation frame holds until its animation's start,
    transitions are sampled at fps. Audio track is copied to match.
    Animations are narration-aligned (narrate_align_animations) before
    scheduling: pure Python pacing transform, zero tokens.
    """
    from video_engine import audio_duration_seconds

    total = audio_duration_seconds(wav_path)

    # ---- feature B: word-level alignment -------------------------------------
    # words.json is written by the TTS stage's background whisper pass. If it
    # exists, animations that carry a 'w' list are locked to the exact moment
    # their anchor words are spoken.
    _words: Optional[List[Dict[str, Any]]] = None
    if ANIM_ENABLED:
        try:
            from tts_engine import load_word_timestamps
            _words = load_word_timestamps(wav_path.parent)
        except Exception:  # noqa: BLE001
            _words = None
    animations = narrate_align_animations(animations, total, narration, words=_words)
    for animation in animations:
        if animation["a"] in CONTINUOUS_KINDS:
            # Continuous motion runs from its cue to the end of the scene.
            animation["d"] = round(max(0.3, total - float(animation["t"])), 3)
        elif animation["a"] == "zoom":
            _, beat_end = _beat_window_seconds(animation, total, _words)
            animation["d"] = round(max(1.8, min(total - float(animation["t"]), beat_end - float(animation["t"]))), 3)
    # Transforms are taken about each element's own geometry.
    for animation in animations:
        if not animation.get("_element") and 0 <= int(animation["e"]) < len(elements):
            animation["_element"] = elements[int(animation["e"])]

    frames = build_frame_schedule(animations, total, fps)
    if not frames:
        raise RuntimeError("No frames scheduled for animated segment")
    svg, media = extract_media(svg)
    media_index = _media_element_index(elements) if media else None
    if media:
        # the picture itself moves; no scene camera on top of it
        camera_spec = None
        animations = [a for a in animations if a["a"] != "camera"]
        frames = build_frame_schedule(animations, total, fps)

    # ---- feature D: camera layer ---------------------------------------------
    # A 2D camera that drifts/zooms across the scene. Zero tokens (spec comes
    # from the planner's optional 'camera' field, ~20 extra tokens/scene).
    stage_camera = any(a["a"] == "camera" for a in animations) and _CAMERA_ENABLED()
    camera_spec = camera_spec or {}
    if stage_camera:
        camera_spec = {}
    if _CAMERA_ENABLED() and camera_spec:
        for frame in frames:
            frame.seed = job_seed
        element_bboxes = _element_bboxes_from_plan(elements, svg)
    else:
        element_bboxes = None
        if not camera_spec:
            camera_spec = None

    output_mp4 = Path(output_mp4)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="simi_anim_") as tmp:
        tmp_path = Path(tmp)
        pngs: List[Path] = []
        seen = {}  # element-progress key -> png path
        raster_jobs: List[Tuple[str, Path]] = []
        for fi, frame in enumerate(frames):
            key = json.dumps(frame.per_anim)
            # reuse identical frames (static stretches between animations)
            png_name = f"frame_{fi:04d}.png"
            dedup = seen.get(key)
            if dedup is not None:
                pngs.append(dedup)
                continue
            media_state = _media_state(media, media_index, animations, frame, fps) if media else None
            if media_state is not None:
                key += json.dumps(media_state, sort_keys=True)
                dedup = seen.get(key)
                if dedup is not None:
                    pngs.append(dedup)
                    continue
            svg_frame = _render_frame_svg(svg, animations, frame)
            if stage_camera:
                svg_frame = _wrap_with_transform(svg_frame, _stage_camera(frame.time, total, animations))
                key += json.dumps({"cam": round(frame.time, 3)})
            if camera_spec:
                # camera transform differs every frame -> unique frames
                from fast_render import VIDEO_WIDTH as _CAM_W, VIDEO_HEIGHT as _CAM_H
                svg_frame = _wrap_scene_with_camera(
                    svg_frame, frame, total, float(_CAM_W), float(_CAM_H),
                    camera_spec, element_bboxes or [],
                )
                key += json.dumps({"cam": frame.time}, sort_keys=True)
            png_file = tmp_path / png_name
            if media_state is not None:
                raster_jobs.append((svg_frame, png_file, {**media, **media_state}))
            else:
                raster_jobs.append((svg_frame, png_file))
            pngs.append(png_file)
            seen[key] = png_file
        _rasterize_frames(raster_jobs)

        # ---- encode ---------------------------------------------------------
        # Encode the variable-duration PNG sequence in one FFmpeg process.
        # The old implementation launched one encoder per frame and then a
        # concat process, which made local encoding dominate end-to-end time.
        from fast_render import (
            VIDEO_WIDTH as _VW, VIDEO_HEIGHT as _VH,
            caption_chunks_for_scene, _drawtext_filter, _music_filter,
            _captions_enabled,
        )
        # Convert each distinct frame to YUV once, then let fps= repeat it.
        # Converting after fps= redid the colour conversion for every repeated
        # frame; the encoded stream is bit-identical either way.
        vf = (
            f"scale={_VW}:{_VH}:force_original_aspect_ratio=decrease,"
            f"pad={_VW}:{_VH}:(ow-iw)/2:(oh-ih)/2:white,format=yuv420p,fps={fps}"
        )
        if stage_camera and total > 1.2:
            # Scenes dip briefly through the page colour instead of cutting.
            vf += (f",fade=t=in:st=0:d=0.3:color=0xF8FAFC,"
                   f"fade=t=out:st={max(0.0, total - 0.28):.3f}:d=0.28:color=0xF8FAFC")
        chunks = []
        if _captions_enabled() and caption_text:
            chunks = caption_chunks_for_scene(caption_text, total)
            if chunks:
                vf += "," + _drawtext_filter(
                    chunks, textfile_dir=tmp_path / "captions"
                )
        list_file = tmp_path / "list.txt"
        concat_rows: List[str] = []
        for png, frame in zip(pngs, frames):
            safe_path = str(png.resolve()).replace("'", "'\\''")
            concat_rows.extend((f"file '{safe_path}'\n", f"duration {frame.hold_seconds:.9f}\n"))
        # concat demuxer applies the final duration only when the last file is
        # repeated without a duration directive.
        safe_last = str(pngs[-1].resolve()).replace("'", "'\\''")
        concat_rows.append(f"file '{safe_last}'\n")
        list_file.write_text("".join(concat_rows), encoding="utf-8")
        video_only = tmp_path / "video_only.mp4"
        subprocess.run(
            [FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "concat", "-safe", "0", "-i", str(list_file),
             "-vf", vf + ",format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast",
             # fade/drawtext renegotiate formats; pin 4:2:0 so every player
             # (Safari, phones, Telegram) decodes the final MP4
             "-pix_fmt", "yuv420p",
             "-crf", "26", "-r", str(fps), "-an", str(video_only)],
            check=True, timeout=120,
        )

        # ---- narration (and optional ducked music bed) -----------------------
        import os as _os
        from fast_render import MUSIC_TRACK_PATH, MUSIC_VOLUME
        use_music = bool(MUSIC_TRACK_PATH) and _os.path.isfile(MUSIC_TRACK_PATH)
        if use_music:
            music_filter = _music_filter(total)
            subprocess.run(
                [FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y",
                 "-i", str(video_only),
                 "-i", str(wav_path.resolve()),
                 "-i", MUSIC_TRACK_PATH,
                 "-t", f"{total:.6f}",
                 "-filter_complex",
                 f"[1:a][2:a]{music_filter}[mixed]",
                 "-map", "0:v", "-map", "[mixed]",
                 "-c:v", "copy",
                 "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "1",
                 "-shortest",
                 str(output_mp4)],
                check=True, timeout=120,
            )
        else:
            subprocess.run(
                [FFMPEG_BIN, "-hide_banner", "-loglevel", "error", "-y",
                 "-i", str(video_only),
                 "-i", str(wav_path.resolve()),
                 "-t", f"{total:.6f}",
                 "-filter_complex", "[1:a]loudnorm=I=-16:TP=-1.5:LRA=7[narration]",
                 "-map", "0:v", "-map", "[narration]",
                 "-c:v", "copy",
                 "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "1",
                 "-shortest",
                 str(output_mp4)],
                check=True, timeout=120,
            )

    if not output_mp4.exists():
        raise RuntimeError(f"Animated segment not produced: {output_mp4}")
    return output_mp4


APPEAR_KINDS = {"fade", "pop", "wipe", "travel", "grow", "burst", "glide"}


def element_center(element: Dict[str, Any]) -> Tuple[float, float]:
    """Visual centre of a plan element in plan coordinates."""
    box = element_box(element)
    return box[0] + box[2] / 2.0, box[1] + box[3] / 2.0


def element_box(element: Dict[str, Any]) -> Tuple[float, float, float, float]:
    """(x, y, w, h) of a plan element, estimated from its geometry fields."""
    kind = str(element.get("type", "")).lower()

    def f(key: str, default: float = 0.0) -> float:
        try:
            return float(element.get(key, default))
        except (TypeError, ValueError):
            return default

    if kind == "rect":
        return f("x"), f("y"), f("width"), f("height")
    if kind == "circle":
        r = f("radius", 20)
        return f("x") - r, f("y") - r, 2 * r, 2 * r
    if kind == "ellipse":
        return f("x") - f("rx"), f("y") - f("ry"), 2 * f("rx"), 2 * f("ry")
    if kind == "icon":
        w, h = f("width", 60), f("height", 60)
        return f("x") - w / 2, f("y") - h / 2, w, h
    if kind in {"line", "arrow"}:
        x1, y1, x2, y2 = f("x1"), f("y1"), f("x2"), f("y2")
        return min(x1, x2), min(y1, y2), abs(x2 - x1), abs(y2 - y1)
    if kind == "text":
        size = f("font_size", 20)
        text = str(element.get("text", ""))
        width = max(1, len(max(text.split("\n") or [""], key=len))) * size * 0.55
        align = str(element.get("align", "left")).lower()
        x = f("x")
        left = x - width / 2 if align in {"center", "middle"} else (x - width if align in {"right", "end"} else x)
        lines = max(1, len(text.split("\n")))
        return left, f("y") - size * 0.8, width, size * (0.9 + 1.18 * (lines - 1))
    nums: List[float] = []
    if kind == "path":
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", str(element.get("d", "")))]
    elif kind in {"polygon", "polyline"}:
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", str(element.get("points", "")))]
    if len(nums) >= 2:
        xs, ys = nums[0::2], nums[1::2]
        return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    return f("x"), f("y"), 0.0, 0.0


def _about(cx: float, cy: float, inner: str) -> str:
    return f"translate({cx:.2f} {cy:.2f}) {inner} translate({-cx:.2f} {-cy:.2f})"


def _wrapper_span(svg: str, element_index: int) -> Optional[Tuple[int, int, int]]:
    """(open_start, open_end, close_end) of the element's <g data-e> wrapper."""
    marker = f'<g data-e="{element_index}"'
    start = svg.find(marker + ">")
    if start < 0:
        start = svg.find(marker + " ")
    if start < 0:
        return None
    open_end = svg.find(">", start) + 1
    depth = 1
    for m in re.finditer(r"<g[\s>]|</g>", svg[open_end:]):
        depth += -1 if m.group(0) == "</g>" else 1
        if depth == 0:
            return start, open_end, open_end + m.end()
    return None


def _merge_attrs(items: List[Dict[str, str]]) -> Dict[str, str]:
    """Compose several animations' attributes for one element."""
    opacity = 1.0
    transforms: List[str] = []
    for attrs in items:
        if "opacity" in attrs:
            opacity *= float(attrs["opacity"])
        if attrs.get("transform"):
            transforms.append(attrs["transform"])
    merged: Dict[str, str] = {}
    if opacity < 0.999:
        merged["opacity"] = f"{opacity:.3f}"
    if transforms:
        merged["transform"] = " ".join(transforms)
    return merged


def _beat_window_seconds(
    animation: Dict[str, Any], total_seconds: float,
    words: Optional[List[Dict[str, Any]]],
) -> Tuple[float, float]:
    """Spoken window of an animation's beat.

    Beat fractions are word-count fractions of the scene narration. With
    word timestamps the fraction maps to the actual spoken word, so the
    window follows the real speech instead of assuming a constant speed.
    """
    start_f = float(animation.get("_beat_start_fraction", 0.0))
    end_f = float(animation.get("_beat_end_fraction", 1.0))
    if not words:
        return start_f * total_seconds, end_f * total_seconds
    count = len(words)

    def at(fraction: float, edge: str) -> float:
        if fraction <= 0.0:
            return 0.0
        if fraction >= 1.0:
            return total_seconds
        index = min(count - 1, max(0, int(round(fraction * count))))
        return float(words[index].get("start", fraction * total_seconds))

    return at(start_f, "start"), at(end_f, "end")


def _anchor_in_window(
    anchors: List[str], words: List[Dict[str, Any]], start: float, end: float,
) -> Optional[float]:
    """Start time of the first anchor word spoken inside [start, end)."""
    window = [
        (_normalize_word(word.get("word", "")), float(word.get("start", 0.0)))
        for word in words
        if start - 0.35 <= float(word.get("start", 0.0)) < end
    ]
    for anchor in anchors:
        target = _normalize_word(anchor)
        if len(target) < 2:
            continue
        for spoken, at in window:
            if spoken == target:
                return at
        for spoken, at in window:
            if len(spoken) >= 4 and len(target) >= 4 and (target.startswith(spoken) or spoken.startswith(target)):
                return at
    return None


def _align_beat_timed(
    out: List[Dict[str, Any]], total_seconds: float,
    words: Optional[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Place every animation inside its beat's spoken window.

    Animations sharing a group ``g`` form one visual object: they start
    together (plus their small offsets ``o``). Objects in a beat are spread
    through the beat in order; an object whose anchor words are spoken in
    that beat starts exactly on the first such word.
    """
    max_start = max(0.05, total_seconds - 0.3)
    beats: Dict[Tuple[str, float, float], List[Dict[str, Any]]] = {}
    for animation in out:
        window = (str(animation.get("_beat_id", "")),
                  float(animation.get("_beat_start_fraction", 0.0)),
                  float(animation.get("_beat_end_fraction", 1.0)))
        beats.setdefault(window, []).append(animation)
    for members in beats.values():
        start, end = _beat_window_seconds(members[0], total_seconds, words)
        end = max(start + 0.4, end)
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for animation in members:
            key = str(animation.get("g") if animation.get("g") is not None else f"e{animation['e']}")
            if animation.get("_late_emphasis"):
                key = f"late:{key}"
            groups.setdefault(key, []).append(animation)
        # Authored order (the list order) is the narrative order; dict
        # insertion keeps it. Late emphasis always goes last.
        ordered = sorted(groups.values(), key=lambda group: any(a.get("_late_emphasis") for a in group))
        count = len(ordered)
        usable = max(0.1, (end - start) * 0.8)
        previous_base = None
        for rank, group in enumerate(ordered):
            if any(a.get("_late_emphasis") for a in group):
                # Emphasis lands as the beat finishes, after its reveal.
                base = max(start, end - max(float(a["d"]) for a in group) - 0.15)
            else:
                base = start + 0.05 + usable * (rank / max(1, count))
            anchors = next((a.get("w") for a in group if a.get("w")), None)
            if words and anchors:
                spoken = _anchor_in_window(anchors, words, start, end)
                if spoken is not None:
                    base = spoken
            if previous_base is not None and any(a.get("seq") for a in group):
                # Sequenced groups (a compiled scene's events) depend on the
                # ones before them: a link never draws before its endpoint.
                base = max(base, min(previous_base + 0.3, max(start, end - 0.3)))
            previous_base = base
            for animation in group:
                animation["t"] = round(max(0.05, min(max_start, base + float(animation.get("o", 0.0)))), 3)
                if animation["t"] + animation["d"] > total_seconds:
                    animation["d"] = round(max(0.1, total_seconds - animation["t"]), 3)
    return out
