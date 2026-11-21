"""AI-drawn vector illustrations for scenes with no real picture.

When the real-picture search (asset_library) offers nothing for a scene's
``show`` phrase, an open model on Cerebras draws that object as a flat SVG
in the design-system palette, split into named parts the scene engine can
reveal one by one and ring with callouts.

    draw (qwen-3.8-27b, no reasoning, plan-in-a-comment, ~1-2 s)
      -> sanitize (whitelisted elements/attributes, palette snap, no text,
         no external refs, no filters)  -> structure check (parts, shapes,
         coverage)  -> look check: the same multimodal model names the
         rendered drawing blind and rates it as the intended object (1-5)
      -> score >= 4: offered to the planner as candidate "d1"
      -> else ONE retry with low reasoning and the checker's feedback
      -> else nothing (the scene keeps its scene program).

Accepted drawings are cached on disk by normalized object name, so a repeat
object is instant and free. Every call is logged with tokens, cost and latency.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

MODEL = os.environ.get("ILLUSTRATION_MODEL", "qwen-3.8-27b")
TIMEOUT = float(os.environ.get("ILLUSTRATION_TIMEOUT", "20"))
RETRY_TIMEOUT = float(os.environ.get("ILLUSTRATION_RETRY_TIMEOUT", "30"))
MIN_SCORE = int(os.environ.get("ILLUSTRATION_MIN_SCORE", "4"))
RPM = max(1, int(os.environ.get("ILLUSTRATION_RPM", "60")))
CONCURRENCY = max(1, int(os.environ.get("ILLUSTRATION_CONCURRENCY", "8")))
VIEW_W, VIEW_H = 800, 600
DISPLAY_W = 1200          # part layers are rendered at this width (cropped to the drawing)
VERSION = "v6.1"

PALETTE = {
    "#0F172A": "ink", "#475569": "dark grey", "#64748B": "grey", "#CBD5E1": "light grey",
    "#FFFFFF": "white", "#F8FAFC": "off-white",
    "#2563EB": "blue", "#DBEAFE": "light blue", "#0D9488": "teal", "#CCFBF1": "light teal",
    "#D97706": "amber", "#FEF3C7": "light amber", "#7C3AED": "violet", "#EDE9FE": "light violet",
    "#DB2777": "pink", "#FCE7F3": "light pink", "#0891B2": "cyan", "#CFFAFE": "light cyan",
    "#65A30D": "green", "#ECFCCB": "light green", "#DC2626": "red", "#FEE2E2": "light red",
    "#92400E": "brown", "#FDE68A": "sand",
}
_PAL_RGB = [(h, tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))) for h in PALETTE]
_NAMED = {"black": "#000000", "white": "#FFFFFF", "red": "#FF0000", "green": "#008000", "blue": "#0000FF",
          "yellow": "#FFFF00", "orange": "#FFA500", "gray": "#808080", "grey": "#808080", "silver": "#C0C0C0",
          "brown": "#8B4513", "pink": "#FFC0CB", "purple": "#800080", "gold": "#FFD700", "navy": "#000080",
          "teal": "#008080", "cyan": "#00FFFF", "beige": "#F5F5DC", "tan": "#D2B48C", "maroon": "#800000",
          "darkgray": "#A9A9A9", "darkgrey": "#A9A9A9", "lightgray": "#D3D3D3", "lightgrey": "#D3D3D3"}

SHAPES = {"path", "rect", "circle", "ellipse", "polygon", "polyline", "line"}
ALLOWED = SHAPES | {"svg", "g"}
ATTRS = {"id", "data-label", "d", "x", "y", "width", "height", "cx", "cy", "r", "rx", "ry", "points",
         "x1", "y1", "x2", "y2", "fill", "stroke", "stroke-width", "stroke-linejoin", "stroke-linecap",
         "opacity", "fill-opacity", "stroke-opacity", "transform", "fill-rule", "stroke-dasharray"}
_NUMERIC = re.compile(r"^[\d\s.,eE+\-]*$")
_TRANSFORM = re.compile(r"^(\s*(translate|scale|rotate|matrix|skewX|skewY)\s*\([\d\s.,eE+\-]*\)\s*,?)*\s*$")

SYSTEM = f"""You are an illustrator who draws ONE real object as a clean, flat vector illustration in the style of a modern science textbook, written directly as SVG code.
Output only the SVG, nothing else.
Rules:
- Root: <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {VIEW_W} {VIEW_H}">. No background rectangle. The object is centred and fills about 80% of the canvas.
- Allowed elements: g, path, rect, circle, ellipse, polygon, polyline, line. NO text, image, script, style, filter, gradient, mask, use, foreignObject.
- Colours only from this palette: {", ".join(f"{h} {n}" for h, n in PALETTE.items())}. Outlines #0F172A, stroke-width 3 to 5, stroke-linejoin round. Flat fills, light tints for big areas, strong colours for small accents.
- Split the drawing into 3 to 8 parts, each <g id="part-slug" data-label="Part name (1-3 words)">, in the order a teacher would point at them (main body first). Every shape belongs to a part. Part names are the real names of the object's parts.
- Draw the real thing with its characteristic silhouette, proportions and details so a student recognises it instantly without labels. 25 to 100 shapes in total. Not a box with a label, not a flowchart, no arrows, no words.
- Before the drawing, inside an XML comment at the top of the SVG, plan in under 80 words: the object's recognisable silhouette, its 3-8 parts, and their rough coordinates. Then draw exactly that plan."""

CHECK = """You are checking a drawing for a science video. First, without being told anything, name what the drawing shows in 1-4 words ("guess"). Then you are told the intended subject: "{t}". Rate 1-5 how instantly a student would recognise the drawing as that subject (5 = unmistakable, 3 = only with a label, 1 = something else or just boxes). Reply only JSON: {{"guess": "...", "score": n, "problem": "short"}}"""


def enabled() -> bool:
    if os.environ.get("ILLUSTRATIONS", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    return bool(_keys())


def _keys() -> List[str]:
    keys = [os.environ.get("CEREBRAS_API_KEY", "").strip()]
    keys += [k.strip() for k in os.environ.get("CEREBRAS_API_KEYS", "").split(",")]
    out: List[str] = []
    for k in keys:
        if k and k not in out:
            out.append(k)
    return out


def _cache_dir() -> Path:
    from asset_library import CACHE_DIR
    path = Path(CACHE_DIR) / "drawings"
    path.mkdir(parents=True, exist_ok=True)
    return path


def object_key(name: str) -> str:
    """Normalized object name: 'Microprocessor (CPU) chips' == 'cpu microprocessor chip'."""
    from asset_library import _stem, _words
    words = sorted({_stem(w) for w in _words(name)})
    return " ".join(words)[:80]


# ---------------------------------------------------------------------------
# rate limit + calls
# ---------------------------------------------------------------------------

_gate = threading.BoundedSemaphore(CONCURRENCY)
_stamps: List[float] = []
_stamp_lock = threading.Lock()
_key_turn = [0]


def _wait_slot(deadline: float) -> bool:
    """Sliding one-minute window; never waits past ``deadline``."""
    while True:
        with _stamp_lock:
            now = time.time()
            while _stamps and now - _stamps[0] > 60.0:
                _stamps.pop(0)
            if len(_stamps) < RPM:
                _stamps.append(now)
                return True
            wait = 60.0 - (now - _stamps[0]) + 0.05
        if time.time() + wait > deadline:
            return False
        time.sleep(min(wait, 1.0))


def _post(body: Dict[str, Any], timeout: float, job_id: str, stage: str) -> Dict[str, Any]:
    import requests
    base = os.environ.get("CEREBRAS_BASE_URL", "https://api.cerebras.ai/v1").rstrip("/")
    keys = _keys()
    if not keys:
        raise RuntimeError("no Cerebras key")
    deadline = time.time() + timeout
    attempt = 0
    with _gate:
        while True:
            if not _wait_slot(deadline - 2.0):
                raise TimeoutError("illustration rate window full")
            key = keys[_key_turn[0] % len(keys)]
            _key_turn[0] += 1
            started = time.perf_counter()
            status, error, data = "ok", None, {}
            try:
                r = requests.post(f"{base}/chat/completions", headers={"Authorization": f"Bearer {key}"},
                                  json=body, timeout=max(2.0, deadline - time.time()))
                if r.status_code == 429 and attempt == 0 and time.time() + 3.0 < deadline:
                    retry_after = min(3.0, float(r.headers.get("retry-after", "1.5") or 1.5))
                    attempt += 1
                    time.sleep(retry_after)
                    continue
                if r.status_code != 200:
                    status, error = "error", f"HTTP {r.status_code}"
                else:
                    data = r.json()
            except Exception as exc:  # noqa: BLE001
                status, error = "error", type(exc).__name__
            _log(job_id, stage, body, data, (time.perf_counter() - started) * 1000, status, error, key)
            if status != "ok":
                raise RuntimeError(error or "illustration call failed")
            return data


def _log(job_id, stage, body, data, latency_ms, status, error, key) -> None:
    if not job_id:
        return
    try:
        from api_key_pool import key_fingerprint
        from run_log import log_llm_call
        usage = data.get("usage") or {}
        choice = (data.get("choices") or [{}])[0]
        request = {k: v for k, v in body.items() if k != "messages"}
        request["object"] = stage
        log_llm_call(job_id=job_id, stage=stage, provider="cerebras", model=body["model"],
                     key_prefix=key_fingerprint(key), prompt_tokens=int(usage.get("prompt_tokens") or 0),
                     completion_tokens=int(usage.get("completion_tokens") or 0), latency_ms=latency_ms,
                     status=status, error=error,
                     reasoning_tokens=int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0),
                     finish_reason=choice.get("finish_reason"), response_id=data.get("id"),
                     request_payload=request, response_payload=None)
    except Exception:  # noqa: BLE001 - logging never breaks drawing
        pass


def _usage(data: Dict[str, Any]) -> Tuple[int, int]:
    u = data.get("usage") or {}
    return int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)


def cost_usd(prompt: int, completion: int) -> float:
    from run_log import CEREBRAS_MODEL_PRICING, _pricing_for
    price = _pricing_for(MODEL, CEREBRAS_MODEL_PRICING) or {"input_per_million": 0.0, "output_per_million": 0.0}
    return prompt * price["input_per_million"] / 1e6 + completion * price["output_per_million"] / 1e6


# ---------------------------------------------------------------------------
# sanitize + validate
# ---------------------------------------------------------------------------

def _snap(color: str) -> Optional[str]:
    c = str(color or "").strip()
    low = c.lower()
    if low in {"none", "transparent"}:
        return "none"
    if low in {"currentcolor", "inherit"}:
        return "#0F172A"
    c = _NAMED.get(low, c)
    m = re.fullmatch(r"#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})", c)
    if not m:
        m2 = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", low)
        if not m2:
            return None
        rgb = tuple(min(255, int(v)) for v in m2.groups())
    else:
        h = m.group(1)
        h = "".join(ch * 2 for ch in h) if len(h) == 3 else h
        rgb = tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    best = min(_PAL_RGB, key=lambda p: sum((a - b) ** 2 for a, b in zip(p[1], rgb)))
    return best[0]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:32] or "part"


def _clean_el(el: ET.Element) -> Optional[ET.Element]:
    tag = _local(el.tag)
    if tag not in ALLOWED:
        return None
    out = ET.Element(tag)
    attrs = dict(el.attrib)
    style = attrs.pop("style", "")
    for decl in str(style).split(";"):
        if ":" in decl:
            k, v = decl.split(":", 1)
            attrs.setdefault(k.strip(), v.strip())
    for k, v in attrs.items():
        k = _local(k)
        v = str(v).strip()
        if k not in ATTRS or not v or len(v) > 20000:
            continue
        lv = v.lower()
        if "url(" in lv or "javascript" in lv or "&" in v or "<" in v:
            continue
        if k in {"fill", "stroke"}:
            snapped = _snap(v)
            if snapped is None:
                snapped = "#0F172A" if k == "stroke" else "#CBD5E1"
            v = snapped
        elif k == "transform":
            if not _TRANSFORM.match(v):
                continue
        elif k == "d":
            if not re.fullmatch(r"[MmLlHhVvCcSsQqTtAaZz\d\s.,eE+\-]+", v):
                continue
        elif k in {"id", "data-label"}:
            v = re.sub(r"[^\w\s\-()']", "", v)[:40]
        elif k in {"stroke-linejoin", "stroke-linecap", "fill-rule"}:
            if not re.fullmatch(r"[a-z\-]+", lv):
                continue
        elif not _NUMERIC.match(v.replace("%", "")):
            continue
        out.set(k, v)
    for child in el:
        cleaned = _clean_el(child)
        if cleaned is not None:
            out.append(cleaned)
    return out


def sanitize(svg_text: str) -> Tuple[str, List[Dict[str, Any]], int]:
    """Clean SVG text -> (svg, parts, shape count). Raises ValueError when unusable.

    Parts are the named top-level groups (one wrapper group is looked
    through); loose shapes become an unnamed always-visible base.
    """
    if re.search(r"<!(DOCTYPE|ENTITY)", str(svg_text or ""), re.I):
        raise ValueError("doctype")
    match = re.search(r"<svg[\s\S]*?</svg>", str(svg_text or ""))
    if not match:
        raise ValueError("no svg")
    text = match.group(0)
    text = re.sub(r"<!--[\s\S]*?-->", "", text)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"parse: {exc}") from exc
    clean = _clean_el(root)
    if clean is None or _local(clean.tag) != "svg":
        raise ValueError("not svg")
    top = list(clean)
    groups = [c for c in top if c.tag == "g"]
    if len(groups) == 1 and len(top) == 1 and sum(1 for c in groups[0] if c.tag == "g") >= 2 \
            and not groups[0].get("transform"):
        top = list(groups[0])
    svg = ET.Element("svg", {"xmlns": "http://www.w3.org/2000/svg", "viewBox": f"0 0 {VIEW_W} {VIEW_H}",
                             "width": str(VIEW_W), "height": str(VIEW_H)})
    parts: List[Dict[str, Any]] = []
    base = ET.Element("g", {"id": "base"})
    seen = set()
    for child in top:
        n = sum(1 for e in child.iter() if e.tag in SHAPES)
        if child.tag == "g" and n:
            label = child.get("data-label") or (child.get("id") or "").replace("-", " ").replace("_", " ")
            label = re.sub(r"\s+", " ", label).strip()[:30]
            pid = _slug(child.get("id") or label)
            while pid in seen:
                pid += "x"
            seen.add(pid)
            child.set("id", pid)
            if label:
                child.set("data-label", label)
            parts.append({"id": pid, "label": label.title() if label.islower() else label, "shapes": n})
            svg.append(child)
        elif child.tag in SHAPES:
            base.append(child)
    if len(base):
        svg.insert(0, base)
    shapes = sum(1 for e in svg.iter() if e.tag in SHAPES)
    named = [p for p in parts if p["label"]]
    if shapes < 12:
        raise ValueError(f"too simple ({shapes} shapes)")
    if shapes > 450:
        raise ValueError(f"too complex ({shapes} shapes)")
    if len(named) < 2:
        raise ValueError("fewer than 2 named parts")
    non_rect = sum(1 for e in svg.iter() if e.tag in SHAPES - {"rect", "line"})
    if non_rect == 0 and shapes < 25:
        raise ValueError("boxes only")   # the look check judges everything subtler
    out = ET.tostring(svg, encoding="unicode")
    if len(out) > 150_000:
        raise ValueError("too large")
    return out, parts, shapes


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

def _render(svg: str, width: int, height: int, background: Optional[str] = None):
    import cairosvg
    from PIL import Image
    png = cairosvg.svg2png(bytestring=svg.encode("utf-8"), output_width=width, output_height=height,
                           background_color=background)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def _only(svg: str, keep: Optional[str]) -> str:
    """The drawing with every part except ``keep`` hidden (None: just the base)."""
    root = ET.fromstring(svg)
    for child in list(root):
        cid = child.get("id")
        if cid == "base":
            if keep is not None:
                root.remove(child)
        elif cid != keep:
            root.remove(child)
    return ET.tostring(root, encoding="unicode")


def structure_check(svg: str) -> Tuple[Any, Tuple[int, int, int, int]]:
    """Renders the drawing; returns (image on white, content bbox in viewBox units)."""
    image = _render(svg, VIEW_W, VIEW_H)
    bbox = image.getchannel("A").point(lambda a: 255 if a > 24 else 0).getbbox()
    if not bbox:
        raise ValueError("blank")
    bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if bw < VIEW_W * 0.3 and bh < VIEW_H * 0.4:
        raise ValueError("tiny drawing")
    alpha = image.getchannel("A").crop(bbox)
    ink = sum(alpha.point(lambda a: 255 if a > 24 else 0).histogram()[255:]) / float(max(1, bw * bh))
    if ink < 0.12:
        raise ValueError("almost empty")
    from PIL import Image
    plate = Image.new("RGBA", image.size, (255, 255, 255, 255))
    plate.alpha_composite(image)
    return plate.convert("RGB"), bbox


def build_layers(svg: str, parts: List[Dict[str, Any]], bbox: Tuple[int, int, int, int],
                 folder: Path) -> Dict[str, Any]:
    """Per-part transparent PNG layers cropped to the drawing, plus label boxes."""
    pad = 18
    x0, y0 = max(0, bbox[0] - pad), max(0, bbox[1] - pad)
    x1, y1 = min(VIEW_W, bbox[2] + pad), min(VIEW_H, bbox[3] + pad)
    scale = DISPLAY_W / float(VIEW_W)
    full_w, full_h = DISPLAY_W, int(round(VIEW_H * scale))
    crop = tuple(int(round(v * scale)) for v in (x0, y0, x1, y1))
    folder.mkdir(parents=True, exist_ok=True)
    from PIL import Image
    layers = []
    base_svg = _only(svg, None)
    has_base = ET.fromstring(base_svg).find("g") is not None
    if has_base:
        im = _render(base_svg, full_w, full_h).crop(crop)
        path = folder / "layer_base.png"
        im.save(path)
        layers.append({"part": "base", "path": str(path)})
    labels = []
    for p in parts:
        im = _render(_only(svg, p["id"]), full_w, full_h).crop(crop)
        path = folder / f"layer_{p['id']}.png"
        im.save(path)
        layers.append({"part": p["id"], "path": str(path)})
        box = im.getchannel("A").point(lambda a: 255 if a > 24 else 0).getbbox()
        if box and p["label"]:
            w, h = im.size
            labels.append({"text": p["label"], "part": p["id"],
                           "box": [round(box[0] / w, 4), round(box[1] / h, 4), round(box[2] / w, 4), round(box[3] / h, 4)]})
    full = _render(svg, full_w, full_h).crop(crop)
    plate = Image.new("RGBA", full.size, (255, 255, 255, 255))
    plate.alpha_composite(full)
    still = folder / "drawing.png"
    plate.convert("RGB").save(still)
    return {"layers": layers, "labels": labels, "path": str(still), "width": full.size[0], "height": full.size[1]}


# ---------------------------------------------------------------------------
# model calls
# ---------------------------------------------------------------------------

def _draw_call(target: str, context: str, job_id: str, feedback: str = "") -> Tuple[str, Dict[str, Any]]:
    user = f"Draw: {target}\nThe narration around it: {context[:400]}"
    body: Dict[str, Any] = {"model": MODEL, "temperature": 0.4,
                            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]}
    if feedback:
        body["messages"][1]["content"] += (f"\nA first drawing was rejected by a reviewer: {feedback}. "
                                           "Draw it again so it is unmistakably this object.")
        body.update(reasoning_effort="low", max_tokens=14000)
        timeout = RETRY_TIMEOUT
    else:
        body.update(reasoning_effort="none", max_tokens=9000)
        timeout = TIMEOUT
    data = _post(body, timeout, job_id, "illustration_retry" if feedback else "illustration")
    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    return content, data


def look_check(image, target: str, job_id: str) -> Tuple[int, str, str, Dict[str, Any]]:
    """Blind name + 1-5 recognisability rating from the multimodal model."""
    buf = io.BytesIO()
    image.convert("RGB").resize((512, 384)).save(buf, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    body = {"model": MODEL, "reasoning_effort": "none", "max_tokens": 200, "temperature": 0,
            "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}},
                                                      {"type": "text", "text": CHECK.format(t=target)}]}]}
    data = _post(body, 12.0, job_id, "illustration_check")
    txt = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    m = re.search(r"\{[\s\S]*\}", txt)
    try:
        verdict = json.loads(m.group(0)) if m else {}
    except Exception:  # noqa: BLE001
        verdict = {}
    try:
        score = int(verdict.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    return score, str(verdict.get("guess") or "")[:60], str(verdict.get("problem") or "")[:200], data


REVIEW = """Video topic: "{t}". One scene's narration: "{n}"
The scene needs one picture of a real, physical thing: a person, artefact, machine, organism, building, structure or place that a textbook would picture for THIS scene of THIS topic.
- Never an object that only appears in a comparison or analogy ("imagine a post office" in a video about internet routing -> "network router", not the post office).
- Never a process, trend, idea or abstract noun ("growth", "technology", "recipe" are not physical things); pick the physical thing that carries the idea (for evolution: a fossil skeleton; for democracy: a ballot box).
- Include a field word that removes ambiguity; 2-4 words.
- Only if the scene is purely numbers, an equation or code, answer NONE.
Answer with the name only."""


def review_show(show: str, narration: str, job_id: str = "", topic: str = "") -> str:
    """The director's picture subject, corrected to the real object (not an analogy prop).

    One tiny call on the same open model (~0.5 s). On any failure the
    director's phrase is kept.
    """
    show = re.sub(r"\s+", " ", str(show or "")).strip()[:60]
    if not enabled() or not str(narration or "").strip():
        return show
    body = {"model": MODEL, "reasoning_effort": "low", "max_tokens": 900, "temperature": 0,
            "messages": [{"role": "user", "content": REVIEW.format(n=str(narration)[:700],
                                                                    t=str(topic or show)[:120])}]}
    try:
        data = _post(body, 6.0, job_id, "illustration_subject")
    except Exception:  # noqa: BLE001
        return show
    text = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    text = re.sub(r"[^\w\s\-']", " ", text.strip().splitlines()[0] if text.strip() else "")
    text = re.sub(r"\s+", " ", text).strip()[:60]
    if not text:
        return show
    if text.upper() == "NONE":
        return ""
    return text if 1 <= len(text.split()) <= 6 else show


# ---------------------------------------------------------------------------
# public
# ---------------------------------------------------------------------------

def _one_draft(target: str, context: str, job_id: str, stats: Dict[str, Any], feedback: str,
               lock: threading.Lock) -> Dict[str, Any]:
    record: Dict[str, Any] = {"retry": bool(feedback)}
    t0 = time.time()
    try:
        content, data = _draw_call(target, context, job_id, feedback)
        p, c = _usage(data)
        with lock:
            stats["calls"] += 1
            stats["prompt_tokens"] += p
            stats["completion_tokens"] += c
            stats["cost_usd"] += cost_usd(p, c)
        record.update(draw_s=round(time.time() - t0, 2), completion_tokens=c)
        svg, parts, shapes = sanitize(content)
        image, bbox = structure_check(svg)
        record.update(shapes=shapes, parts=len(parts))
        t1 = time.time()
        score, guess, problem, cdata = look_check(image, target, job_id)
        p, c = _usage(cdata)
        with lock:
            stats["calls"] += 1
            stats["prompt_tokens"] += p
            stats["completion_tokens"] += c
            stats["cost_usd"] += cost_usd(p, c)
        record.update(check_s=round(time.time() - t1, 2), score=score, guess=guess, problem=problem,
                      _best=(svg, parts, bbox, score, guess))
    except Exception as exc:  # noqa: BLE001 - an unusable draft is just not chosen
        record["error"] = str(exc)[:120]
    return record


DRAFTS = max(1, int(os.environ.get("ILLUSTRATION_DRAFTS", "1")))


def _attempts(target: str, context: str, job_id: str, stats: Dict[str, Any], budget: float):
    """DRAFTS fast drafts in parallel (default 1), the best one if it passes;
    else one slower reasoning retry with the reviewer's feedback (if time allows)."""
    from concurrent.futures import ThreadPoolExecutor
    lock = threading.Lock()
    started = time.time()
    with ThreadPoolExecutor(max_workers=DRAFTS) as pool:
        records = list(pool.map(lambda _: _one_draft(target, context, job_id, stats, "", lock), range(DRAFTS)))
    scored = sorted([r for r in records if "_best" in r], key=lambda r: -r["score"])
    for r in records:
        stats["attempts"].append({k: v for k, v in r.items() if k != "_best"})
    if scored and scored[0]["score"] >= MIN_SCORE:
        return scored[0]["_best"]
    if budget and time.time() - started > budget * 0.4:
        stats["retry_skipped"] = "time budget"
        return None
    if scored:
        feedback = f'it looked like "{scored[0]["guess"]}" ({scored[0]["problem"] or "not recognisable"})'
    else:
        feedback = "the drawing was unusable (" + "; ".join(r.get("error", "") for r in records)[:100] + ")"
    r = _one_draft(target, context, job_id, stats, feedback, lock)
    stats["attempts"].append({k: v for k, v in r.items() if k != "_best"})
    if "_best" in r and r["score"] >= MIN_SCORE:
        return r["_best"]
    return None


_inflight: Dict[str, threading.Event] = {}
_inflight_lock = threading.Lock()


def _candidate(meta: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": "d1", "source": "drawing", "kind": "drawing", "title": meta["object"], "about": "",
            "labels": meta["labels"], "score": round(meta["score"] / 5.0, 2), "path": meta["path"],
            "width": meta["width"], "height": meta["height"], "frames": 0, "fps": 0.0, "crop": None,
            "layers": meta["layers"],
            "credit": {"title": meta["object"], "author": "Explainora", "license": "AI-drawn illustration",
                       "license_url": "", "source": "Illustration", "url": "", "model": meta["model"]}}


def draw(show: str, context: str = "", job_id: str = "", budget: float = 0.0) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """(candidates, stats). Candidates is [] when no acceptable drawing was made.

    ``budget`` (seconds, 0 = no limit) skips the slower reasoning retry when
    the scene cannot wait for it (the first scene of a streaming video).
    """
    target = re.sub(r"\s+", " ", str(show or "")).strip()[:60]
    stats: Dict[str, Any] = {"object": target, "cached": False, "calls": 0, "prompt_tokens": 0,
                             "completion_tokens": 0, "cost_usd": 0.0, "seconds": 0.0, "attempts": []}
    key = object_key(target)
    if not key or not enabled():
        stats["skipped"] = "disabled" if key else "no object"
        return [], stats
    digest = hashlib.sha1(f"{VERSION}|{MODEL}|{key}".encode()).hexdigest()[:16]
    folder = _cache_dir() / digest
    meta_path = folder / "meta.json"
    started = time.time()
    # one drawing per object at a time; a second scene asking for it waits for the first
    with _inflight_lock:
        event = _inflight.get(digest)
        owner = event is None
        if owner:
            event = _inflight[digest] = threading.Event()
    if not owner:
        event.wait(timeout=RETRY_TIMEOUT + TIMEOUT + 15)
    try:
        if meta_path.is_file():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                fresh = meta.get("ok") or time.time() - float(meta.get("ts", 0)) < 86400
                if fresh:
                    stats.update(cached=True, seconds=round(time.time() - started, 2), score=meta.get("score"),
                                 guess=meta.get("guess"))
                    if meta.get("ok") and all(Path(l["path"]).is_file() for l in meta["layers"]):
                        return [_candidate(meta)], stats
                    if not meta.get("ok"):
                        stats["skipped"] = "failed recently"
                        return [], stats
            except Exception:  # noqa: BLE001
                pass
        if not owner:
            stats["skipped"] = "concurrent drawing failed"
            return [], stats
        best = _attempts(target, context, job_id, stats, budget)
        stats["seconds"] = round(time.time() - started, 2)
        stats["cost_usd"] = round(stats["cost_usd"], 6)
        if best is None:
            if stats.get("retry_skipped"):
                return [], stats     # not tried fully: a later scene may draw it again
            folder.mkdir(parents=True, exist_ok=True)
            meta_path.write_text(json.dumps({"ok": False, "ts": time.time(), "object": target,
                                             "attempts": stats["attempts"]}), encoding="utf-8")
            return [], stats
        svg, parts, bbox, score, guess = best
        built = build_layers(svg, parts, bbox, folder)
        (folder / "drawing.svg").write_text(svg, encoding="utf-8")
        meta = {"ok": True, "ts": time.time(), "object": target, "key": key, "model": MODEL, "score": score,
                "guess": guess, "parts": parts, **built, "stats": dict(stats)}
        meta_path.write_text(json.dumps(meta, indent=1), encoding="utf-8")
        stats.update(score=score, guess=guess)
        return [_candidate(meta)], stats
    finally:
        if owner:
            with _inflight_lock:
                _inflight.pop(digest, None)
            event.set()
