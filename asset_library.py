"""Real pictures for scenes: Wikimedia Commons diagrams/photos and LottieFiles
animations, found at run time and admitted only when they really show what
the scene needs.

One decision path per scene:

    director names the real thing the picture must show (scene["show"])
      -> Commons + LottieFiles searched in parallel (short timeouts, disk cache)
      -> licence filter, text relevance (title / description / categories)
      -> picture gate: a local CLIP model scores each preview against the
         target phrase versus generic decoy classes (icon, logo, text, spinner,
         abstract shapes...); below the threshold an asset is never offered
      -> at most three candidates are listed to the visual planner, which
         either puts one in a ``media`` part or draws a scene program.

Why run-time search and not an offline Lottie library: the Lottie Simple
License forbids collecting or compiling LottieFiles files to build a similar
service, so only assets a scene actually used are cached on disk.

Attribution: every candidate carries a credit record (title, author, licence,
source URL). A used asset's credit is drawn under it and stored in the job
manifest (``/api/jobs/<id>/credits``).
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = Path(os.environ.get("MEDIA_CACHE_DIR", Path(os.environ.get("WORK_DIR", BASE_DIR / "work")) / "media_cache"))
USER_AGENT = os.environ.get(
    "MEDIA_USER_AGENT",
    "Explainora/1.0 (educational explainer videos; https://github.com/explainora)")
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
LOTTIE_API = "https://graphql.lottiefiles.com/2022-08"
SEARCH_TIMEOUT = float(os.environ.get("MEDIA_SEARCH_TIMEOUT", "3.0"))
TOTAL_BUDGET = float(os.environ.get("MEDIA_TOTAL_BUDGET", "5.0"))
# Commons metadata is accurate, so its text check is strict and the picture
# gate moderate; LottieFiles names are terse, so its picture gate is stricter.
GATE_MIN_P = float(os.environ.get("MEDIA_GATE_MIN_P", "0.50"))
GATE_MIN_P_LOTTIE = float(os.environ.get("MEDIA_GATE_MIN_P_LOTTIE", "0.70"))
MAX_LOTTIE_BYTES = int(os.environ.get("MEDIA_MAX_LOTTIE_BYTES", str(900_000)))
DISPLAY_WIDTH = 960      # Commons standard thumbnail bucket used on screen
GATE_WIDTH = 330         # small bucket used for the picture gate
CLIP_VISION = "Qdrant/clip-ViT-B-32-vision"
CLIP_TEXT = "Qdrant/clip-ViT-B-32-text"

_ALLOW_SHARE_ALIKE = os.environ.get("MEDIA_ALLOW_SHARE_ALIKE", "1").strip().lower() not in {"0", "false", "no", "off"}
LOTTIE_LICENSE = "Lottie Simple License"
LOTTIE_LICENSE_URL = "https://lottiefiles.com/page/license"

# Decoy classes: what a mismatched search hit usually is.
DECOYS = ["a user interface icon", "a logo", "a page of text", "abstract shapes", "a loading spinner",
          "a cartoon character", "a check mark", "a map", "a flag", "a chart"]

_STOP = set("""a an the of and or to in on for with by from at as is are be into onto its it this that these those
its their his her our your over under how what why when where which who using use used showing show shows
picture image photo diagram illustration animation real simple""".split())


def enabled() -> bool:
    return os.environ.get("MEDIA_ASSETS", "1").strip().lower() not in {"0", "false", "no", "off"}


def _words(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9]+", str(text or "").lower()) if w not in _STOP and len(w) > 1]


def _stem(word: str) -> str:
    for suffix in ("ies", "es", "s", "ing", "ed"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def text_overlap(target: str, text: str) -> float:
    """Share of the target's content words found in ``text`` (stemmed)."""
    want = {_stem(w) for w in _words(target)}
    if not want:
        return 0.0
    have = {_stem(w) for w in _words(text)}
    return len(want & have) / len(want)


def _matched_words(target: str, text: str) -> int:
    have = {_stem(w) for w in _words(text)}
    return len({_stem(w) for w in _words(target)} & have)


def _strip_html(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(value or "")))).strip()


def _http(url: str, data: Optional[bytes] = None, timeout: float = SEARCH_TIMEOUT,
          headers: Optional[Dict[str, str]] = None, limit: int = 8_000_000) -> bytes:
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read(limit + 1)
    if len(body) > limit:
        raise ValueError("response too large")
    return body


def _cache_path(*parts: str) -> Path:
    path = CACHE_DIR.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _fetch_file(url: str, name: str, timeout: float = SEARCH_TIMEOUT, limit: int = 8_000_000) -> Path:
    path = _cache_path("files", name)
    if path.is_file() and path.stat().st_size > 0:
        return path
    body = _http(url, timeout=timeout, limit=limit)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(body)
    tmp.replace(path)
    return path


# ---------------------------------------------------------------------------
# licences
# ---------------------------------------------------------------------------

def commons_license_ok(short_name: str) -> bool:
    """Free licences whose terms a credit line satisfies."""
    name = str(short_name or "").strip().lower()
    if not name:
        return False
    if "public domain" in name or name in {"pd", "cc0", "cc0 1.0"} or name.startswith("cc0") or name.startswith("pd-"):
        return True
    if re.match(r"^cc[ -]by(?:[ -]\d(?:\.\d)?)?$", name):
        return True
    if re.match(r"^cc[ -]by[ -]sa(?:[ -]\d(?:\.\d)?)?", name):
        return _ALLOW_SHARE_ALIKE
    return False   # GFDL-only, NC/ND variants, fair use, unknown


# ---------------------------------------------------------------------------
# picture gate (local CLIP, no API cost)
# ---------------------------------------------------------------------------

_clip_lock = threading.Lock()
_clip: Optional[Tuple[Any, Any]] = None
_clip_failed = False
_text_cache: Dict[str, Any] = {}


def _clip_models():
    global _clip, _clip_failed
    if _clip is not None or _clip_failed:
        return _clip
    with _clip_lock:
        if _clip is None and not _clip_failed:
            try:
                from fastembed import ImageEmbedding, TextEmbedding
                threads = int(os.environ.get("MEDIA_CLIP_THREADS", "2"))
                _clip = (ImageEmbedding(CLIP_VISION, threads=threads), TextEmbedding(CLIP_TEXT, threads=threads))
            except Exception as error:  # noqa: BLE001 - no model: no media, scenes keep the program path
                print(f"media gate unavailable: {error}")
                _clip_failed = True
    return _clip


def warm() -> None:
    """Load the gate model in the background at server start."""
    if enabled():
        threading.Thread(target=_clip_models, name="media-gate-warm", daemon=True).start()


def _text_vectors(texts: List[str]):
    import numpy as np
    models = _clip_models()
    missing = [t for t in texts if t not in _text_cache]
    if missing:
        for text, vec in zip(missing, models[1].embed(missing)):
            vec = np.asarray(vec, dtype="float32")
            _text_cache[text] = vec / (np.linalg.norm(vec) + 1e-9)
    return np.stack([_text_cache[t] for t in texts])


def gate_scores(target: str, images: List[Any]) -> List[float]:
    """P(target) for each image among the target and the decoy classes.

    Decoys that share a word with the target are left out (a target that is
    itself a map is not penalised for looking like one).
    """
    import numpy as np
    models = _clip_models()
    if models is None or not images:
        return [0.0] * len(images)
    want = {_stem(w) for w in _words(target)}
    decoys = [d for d in DECOYS if not ({_stem(w) for w in _words(d)} & want)]
    texts = [f"a picture of {target}"] + decoys
    t = _text_vectors(texts)
    with _clip_lock:   # onnxruntime sessions are shared; one batch at a time
        vecs = np.asarray(list(models[0].embed(images)), dtype="float32")
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9
    logits = vecs @ t.T * 100.0
    logits -= logits.max(axis=1, keepdims=True)
    probs = np.exp(logits)
    probs /= probs.sum(axis=1, keepdims=True)
    return [round(float(p), 3) for p in probs[:, 0]]


# ---------------------------------------------------------------------------
# Wikimedia Commons
# ---------------------------------------------------------------------------

_LANG_SUFFIX = re.compile(r"[-_ (](?:af|ar|az|be|bg|bn|bs|ca|cs|cy|da|de|el|eo|es|et|eu|fa|fi|fr|ga|gl|gu|he|hi|hr|hu|hy|id|is|it|ja|ka|kk|km|kn|ko|ku|ky|la|lt|lv|mk|ml|mn|mr|ms|mt|my|nb|ne|nl|nn|no|pa|pl|ps|pt|ro|ru|si|sk|sl|sq|sr|sv|sw|ta|te|tg|th|tk|tl|tr|uk|ur|uz|vi|yi|zh)(?:[-_][a-z]+)?\)?(?:\s*\([^)]*\))?\.(?:svg|png|jpe?g|gif|tiff?)$", re.I)
_GENERATED = re.compile(r"midjourney|dall[-· ]?e|stable diffusion|ai[- ]generated|generated (?:by|with|using) (?:ai|an ai)|"
                        r"chatgpt|\bgrok\b|text-to-image|neural style|deepdream|firefly", re.I)
_LANG_WORDS = re.compile(r"\b(?:multilingual|deutsch|español|français|русский|arabic|persian)\b", re.I)


def _commons_search(query: str, limit: int = 12) -> List[Dict[str, Any]]:
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap|drawing", "gsrnamespace": "6", "gsrlimit": str(limit),
        "prop": "imageinfo", "iiprop": "url|size|mime|extmetadata", "iiurlwidth": str(DISPLAY_WIDTH),
        "iiextmetadatafilter": "LicenseShortName|Artist|ImageDescription|Categories|ObjectName|LicenseUrl",
    }
    body = _http(COMMONS_API + "?" + urllib.parse.urlencode(params))
    pages = (json.loads(body).get("query") or {}).get("pages") or {}
    out = []
    for page in sorted(pages.values(), key=lambda p: p.get("index", 0)):
        info = (page.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata") or {}
        get = lambda key: _strip_html((meta.get(key) or {}).get("value", ""))  # noqa: E731
        title = str(page.get("title", "")).replace("File:", "", 1)
        mime = str(info.get("mime", ""))
        if not info.get("thumburl") or mime not in {"image/jpeg", "image/png", "image/svg+xml", "image/tiff", "image/webp"}:
            continue
        if int(info.get("width") or 0) < 300 or int(info.get("height") or 0) < 200:
            continue
        if _LANG_SUFFIX.search(title) or _LANG_WORDS.search(title):
            continue  # a diagram labelled in another language
        if _GENERATED.search(" ".join([title, get("ImageDescription"), get("Categories")])):
            continue  # AI-generated pictures are not reference media
        license_name = get("LicenseShortName")
        if not commons_license_ok(license_name):
            continue
        aspect = int(info["width"]) / max(1, int(info["height"]))
        if not 0.45 <= aspect <= 2.6:
            continue
        out.append({
            "source": "commons", "key": str(page.get("pageid") or title),
            "title": re.sub(r"\.(svg|png|jpe?g|tiff?|webp)$", "", title, flags=re.I),
            "about": get("ImageDescription")[:240], "categories": get("Categories").replace("|", ", ")[:300],
            "mime": mime, "width": int(info["width"]), "height": int(info["height"]),
            "thumb": info["thumburl"], "original": info.get("url", ""),
            "page": info.get("descriptionurl", ""),
            "credit": {"title": title, "author": get("Artist")[:120] or "Unknown author",
                       "license": license_name, "license_url": get("LicenseUrl"),
                       "source": "Wikimedia Commons", "url": info.get("descriptionurl", "")},
        })
    return out


def _gate_thumb(url: str) -> str:
    return re.sub(r"/\d+px-", f"/{GATE_WIDTH}px-", url, count=1)


def _style_value(node, name: str) -> str:
    style = node.get("style") or ""
    match = re.search(name + r"\s*:\s*([^;]+)", style)
    return (match.group(1) if match else node.get(name) or "").strip()


def _length(value: str, default: float) -> float:
    match = re.match(r"\s*(-?[\d.]+(?:e-?\d+)?)", str(value or ""))
    if not match:
        return default
    number = float(match.group(1))
    return number * (1.333 if str(value).strip().endswith("pt") else 1.0)


def svg_labels(svg_bytes: bytes, width: int, height: int) -> List[Dict[str, Any]]:
    """English text labels of an SVG diagram with their boxes (0..1 of the image).

    Multilingual Commons diagrams keep every language in <switch> blocks; the
    English (or default) branch is the one the rendered thumbnail shows. Text
    width is estimated from the font size (labels are short), which is enough
    to put a highlight ring around a label.
    """
    try:
        import xml.etree.ElementTree as ET
        from svgelements import Matrix
        root = ET.fromstring(svg_bytes)
    except Exception:  # noqa: BLE001
        return []
    tag = lambda node: node.tag.rsplit("}", 1)[-1]  # noqa: E731
    view = [float(v) for v in re.split(r"[\s,]+", (root.get("viewBox") or "").strip()) if v] or []
    if len(view) == 4 and view[2] > 0 and view[3] > 0:
        vx, vy, vw, vh = view
    else:
        vx, vy = 0.0, 0.0
        vw, vh = _length(root.get("width"), width), _length(root.get("height"), height)
    labels: List[Dict[str, Any]] = []

    def english(node) -> bool:
        lang = (node.get("systemLanguage") or "").lower()
        return not lang or any(part.strip().startswith("en") for part in lang.split(","))

    def walk(node, matrix, font: float, anchor: str) -> None:
        name = tag(node)
        if name in {"defs", "clipPath", "mask", "symbol", "metadata", "title", "desc", "style", "pattern", "marker"}:
            return
        if node.get("transform"):
            matrix = Matrix(node.get("transform")) * matrix
        font = _length(_style_value(node, "font-size"), font) or font
        anchor = _style_value(node, "text-anchor") or anchor
        if _style_value(node, "display") == "none" or _style_value(node, "visibility") == "hidden":
            return
        if name == "switch":
            kids = list(node)
            chosen = next((k for k in kids if (k.get("systemLanguage") or "").lower().startswith("en")), None)
            chosen = chosen if chosen is not None else next((k for k in kids if not k.get("systemLanguage")), None)
            if chosen is not None:
                walk(chosen, matrix, font, anchor)
            return
        if not english(node):
            return
        if name == "text":
            rows: Dict[float, List[str]] = {}
            x = _length(node.get("x"), float("nan"))
            y = _length(node.get("y"), float("nan"))
            cur = [y]
            sizes = []

            def collect(el, is_root: bool) -> None:
                nonlocal x
                if not is_root:
                    if el.get("x") is not None and x != x:   # first explicit x
                        x = _length(el.get("x"), 0.0)
                    if el.get("y") is not None:
                        cur[0] = _length(el.get("y"), cur[0])
                    size = _length(_style_value(el, "font-size"), 0.0)
                    if size:
                        sizes.append(size)
                if (el.text or "").strip():
                    rows.setdefault(round(cur[0] if cur[0] == cur[0] else 0.0, 1), []).append(el.text.strip())
                for child in el:
                    if tag(child) == "tspan":
                        collect(child, False)
                    if (child.tail or "").strip():
                        rows.setdefault(round(cur[0] if cur[0] == cur[0] else 0.0, 1), []).append(child.tail.strip())

            collect(node, True)
            if not _style_value(node, "font-size") and sizes:
                font = sizes[0]
            x = 0.0 if x != x else x
            y = min(rows) if rows else 0.0
            lines = [" ".join(parts) for _, parts in sorted(rows.items())]
            text = re.sub(r"\s+", " ", " ".join(lines)).strip()
            if not (2 <= len(text) <= 40) or not re.search(r"[A-Za-z]{2}", text):
                return
            if sum(ch.isascii() for ch in text) < 0.9 * len(text):
                return
            w = max(len(line) for line in lines) * font * 0.56
            h = font * (1.2 * len(lines))
            x0 = x - (w / 2 if anchor == "middle" else (w if anchor == "end" else 0.0))
            y0 = y - font * 0.95
            corners = [matrix.point_in_matrix_space((px, py)) for px, py in
                       ((x0, y0), (x0 + w, y0), (x0, y0 + h), (x0 + w, y0 + h))]
            xs, ys = [c[0] for c in corners], [c[1] for c in corners]
            labels.append({"text": text, "box": [round((min(xs) - vx) / vw, 4), round((min(ys) - vy) / vh, 4),
                                                 round((max(xs) - vx) / vw, 4), round((max(ys) - vy) / vh, 4)]})
            return
        for child in node:
            walk(child, matrix, font, anchor)

    walk(root, Matrix(), 16.0, "start")
    counts: Dict[str, int] = {}
    for label in labels:
        counts[label["text"].lower()] = counts.get(label["text"].lower(), 0) + 1
    return [l for l in labels if counts[l["text"].lower()] == 1
            and all(-0.01 <= v <= 1.01 for v in l["box"])][:24]


# ---------------------------------------------------------------------------
# LottieFiles
# ---------------------------------------------------------------------------

def _lottie_search(query: str, limit: int = 8) -> List[Dict[str, Any]]:
    gql = ("query($q:String!,$n:Int){searchPublicAnimations(query:$q,first:$n){edges{node{"
           "id name description lottieFileSize jsonUrl url createdBy{username firstName lastName}}}}}")
    body = _http(LOTTIE_API, data=json.dumps({"query": gql, "variables": {"q": query, "n": limit}}).encode(),
                 headers={"content-type": "application/json"})
    edges = (((json.loads(body).get("data") or {}).get("searchPublicAnimations") or {}).get("edges")) or []
    out = []
    for edge in edges:
        node = edge.get("node") or {}
        if not node.get("jsonUrl") or int(node.get("lottieFileSize") or 0) > MAX_LOTTIE_BYTES:
            continue
        who = node.get("createdBy") or {}
        author = " ".join(filter(None, [who.get("firstName"), who.get("lastName")])).strip() or who.get("username") or "LottieFiles creator"
        out.append({
            "source": "lottie", "key": str(node["id"]), "title": str(node.get("name") or "")[:80],
            "about": _strip_html(node.get("description") or "")[:200], "categories": "",
            "json": node["jsonUrl"], "page": node.get("url") or "",
            "credit": {"title": str(node.get("name") or "")[:80], "author": author[:80],
                       "license": LOTTIE_LICENSE, "license_url": LOTTIE_LICENSE_URL,
                       "source": "LottieFiles", "url": node.get("url") or ""},
        })
    return out


def _lottie_fetch(item: Dict[str, Any]) -> Optional[Path]:
    """Download and validate one Lottie file (None when unusable)."""
    try:
        path = _fetch_file(item["json"], f"lottie_{item['key']}.json", limit=MAX_LOTTIE_BYTES + 200_000)
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if any(isinstance(a, dict) and a.get("p") and not a.get("layers") for a in data.get("assets") or []):
        return None     # embedded raster images
    return path


def _lottie_previews(items: List[Dict[str, Any]], paths: List[Optional[Path]], deadline: float) -> List[Any]:
    """Middle-frame previews (cropped to the used area) of the downloaded files.

    rlottie runs in a child process (lottie_isolated): some third-party files
    segfault it, and that must cost one candidate, never the render worker.
    """
    from PIL import Image

    from lottie_isolated import render as render_lottie

    previews: List[Any] = [None] * len(items)
    todo = [i for i, path in enumerate(paths) if path is not None]
    if not todo:
        return previews
    tasks = [{"kind": "preview", "path": str(paths[i]), "out": str(paths[i]) + ".preview.png"} for i in todo]
    results = render_lottie(tasks, timeout=max(2.0, deadline - time.time()))
    for i, task, result in zip(todo, tasks, results):
        if result.get("error"):
            continue
        item, box = items[i], result["box"]
        side, sh = result["size"]
        w, h = result["width"], result["height"]
        pad = 0.06 * max(box[2] - box[0], box[3] - box[1])
        crop = [max(0.0, (box[0] - pad) / side), max(0.0, (box[1] - pad) / sh),
                min(1.0, (box[2] + pad) / side), min(1.0, (box[3] + pad) / sh)]
        cw, ch = (crop[2] - crop[0]) * w, (crop[3] - crop[1]) * h
        if not 0.35 <= cw / max(1.0, ch) <= 2.8:
            continue    # unusable shape
        with Image.open(task["out"]) as frame:
            plate = Image.new("RGBA", frame.size, (255, 255, 255, 255))
            plate.alpha_composite(frame.convert("RGBA"))
        item.update({"path": str(paths[i]), "frames": result["frames"], "fps": result["fps"],
                     "width": int(round(cw)), "height": int(round(ch)), "crop": [round(v, 4) for v in crop]})
        previews[i] = plate.convert("RGB").crop((int(crop[0] * side), int(crop[1] * sh),
                                                 int(crop[2] * side), int(crop[3] * sh)))
    return previews


# ---------------------------------------------------------------------------
# candidates
# ---------------------------------------------------------------------------

def _flatten(image):
    """Transparent diagrams (black labels on nothing) go on white paper."""
    from PIL import Image
    if image.mode in {"RGBA", "LA", "P"}:
        image = image.convert("RGBA")
        plate = Image.new("RGBA", image.size, (255, 255, 255, 255))
        plate.alpha_composite(image)
        return plate.convert("RGB")
    return image.convert("RGB")


def context_hits(target: str, context: str, text: str) -> int:
    """Words of the scene's narration (beyond the target phrase) that the
    picture's metadata also uses: a "glomerulus" from a cerebellum diagram
    shares nothing with narration about kidneys and blood."""
    own = {_stem(w) for w in _words(target)}
    ctx = {_stem(w) for w in _words(context) if len(w) > 3} - own
    return len(ctx & {_stem(w) for w in _words(text)})


def _gate(target: str, items: List[Dict[str, Any]], previews: List[Any], min_overlap: float,
          min_p: float, context: str = "") -> List[Dict[str, Any]]:
    def text_ok(item) -> bool:
        meta = " ".join([item["title"], item["about"], item["categories"]])
        if text_overlap(target, meta) < min_overlap:
            return False
        if not context or (item["source"] == "lottie" and len(_words(meta)) < 8):
            return True   # a terse animation name ("rocket") says too little to compare
        if _matched_words(target, meta) >= 2:
            return True   # two of the phrase's own words ("kidney" + "section") already pin the subject
        # one shared word ("glomerulus") can belong to another field (cerebellum): the
        # narration has to agree with the picture's metadata too
        return context_hits(target, context, meta) >= 1

    keep = [(item, image) for item, image in zip(items, previews) if image is not None and text_ok(item)]
    if not keep:
        return []
    scores = gate_scores(target, [image for _, image in keep])
    passed = []
    for (item, _), score in zip(keep, scores):
        item["score"] = score
        if score >= min_p:
            passed.append(item)
    return sorted(passed, key=lambda it: -it["score"])


def _commons_candidates(target: str, deadline: float, context: str = "") -> List[Dict[str, Any]]:
    from PIL import Image
    # the plain phrase finds photos of the thing; "<phrase> diagram" finds the
    # labelled textbook figure. Both run at once and are merged.
    queries = [target] if re.search(r"\b(diagram|chart|map|graph)\b", target, re.I) else [target, f"{target} diagram"]
    with ThreadPoolExecutor(max_workers=len(queries)) as pool:
        found = list(pool.map(lambda q: _commons_search(q, 8), queries))
    items, seen = [], set()
    for group in zip(*[f + [None] * (8 - len(f)) for f in found]):
        for item in group:
            if item and item["key"] not in seen:
                seen.add(item["key"])
                items.append(item)
    items = items[:14]

    def preview(item):
        if time.time() > deadline:
            return None
        try:
            body = _http(_gate_thumb(item["thumb"]), timeout=min(SEARCH_TIMEOUT, max(0.5, deadline - time.time())),
                         headers={"Accept": "image/*"})
            return _flatten(Image.open(io.BytesIO(body)))
        except Exception:  # noqa: BLE001
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        previews = list(pool.map(preview, items))
    # Commons metadata is accurate: two of every three target words must be in
    # the title, description or categories ("plant cell" never admits an animal cell)
    # and the metadata must share a word with the scene's narration (same subject, same field)
    passed = _gate(target, items, previews, 0.66, GATE_MIN_P, context)[:4]

    def labels_of(item):
        if item["mime"] != "image/svg+xml" or not item.get("original") or time.time() > deadline:
            return []
        try:
            svg = _fetch_file(item["original"], f"commons_{item['key']}.svg", timeout=SEARCH_TIMEOUT, limit=2_500_000)
            return svg_labels(svg.read_bytes(), int(item["width"]), int(item["height"]))
        except Exception:  # noqa: BLE001
            return []

    with ThreadPoolExecutor(max_workers=4) as pool:
        for item, labels in zip(passed, pool.map(labels_of, passed)):
            item["labels"] = labels
    # among pictures that clearly pass, a labelled diagram explains most
    passed.sort(key=lambda it: (-round(it["score"], 1), -min(len(it["labels"]), 6), it["mime"] == "image/jpeg"))
    passed = passed[:2]
    for item in passed:
        raw = _fetch_file(item["thumb"], f"commons_{item['key']}_{DISPLAY_WIDTH}.src")
        shown = _cache_path("files", f"commons_{item['key']}_{DISPLAY_WIDTH}.jpg")
        if not shown.is_file():
            with Image.open(raw) as image:
                _flatten(image).save(shown, quality=90)
        item["path"] = str(shown)
        with Image.open(shown) as image:
            item["width"], item["height"] = image.size
        item["kind"] = "photo" if item["mime"] == "image/jpeg" else "diagram"
    return passed


def _lottie_candidates(target: str, deadline: float, context: str = "") -> List[Dict[str, Any]]:
    items = _lottie_search(target)

    def fetch(item):
        return None if time.time() > deadline else _lottie_fetch(item)

    with ThreadPoolExecutor(max_workers=6) as pool:
        paths = list(pool.map(fetch, items))
    previews = _lottie_previews(items, paths, deadline) if time.time() < deadline else [None] * len(items)
    # LottieFiles names are terse ("rocket", "flow-1"): one shared word suffices,
    # the picture gate does the real check
    passed = _gate(target, items, previews, 0.01, GATE_MIN_P_LOTTIE, context)[:1]
    for item in passed:
        item["kind"] = "animation"
        item["labels"] = []
    return passed


def find_candidates(show: str, context: str = "") -> List[Dict[str, Any]]:
    """Gated real-media candidates for a scene (empty when nothing fits).

    ``context`` is the scene's narration; Commons metadata must share a word
    with it beyond the target phrase. LottieFiles names are too terse for
    that check, so animations rely on the picture gate's stricter threshold.
    """
    target = re.sub(r"\s+", " ", str(show or "")).strip()[:80]
    if not enabled() or len(_words(target)) == 0:
        return []
    ctx_key = " ".join(sorted({_stem(w) for w in _words(context) if len(w) > 3}))
    key = hashlib.sha1(f"v5|{GATE_MIN_P}|{GATE_MIN_P_LOTTIE}|{_ALLOW_SHARE_ALIKE}|{target.lower()}|{ctx_key}".encode()).hexdigest()[:20]
    cached = _cache_path("search", f"{key}.json")
    if cached.is_file():
        try:
            rows = json.loads(cached.read_text(encoding="utf-8"))
            if all(Path(r["path"]).is_file() for r in rows):
                return rows
        except Exception:  # noqa: BLE001
            pass
    if _clip_models() is None:
        return []
    started = time.time()
    deadline = started + TOTAL_BUDGET
    results: List[Dict[str, Any]] = []
    errors = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_commons_candidates, target, deadline - 1.0, context),
                   pool.submit(_lottie_candidates, target, deadline - 1.0, context)]
        for future in futures:
            try:
                results.extend(future.result(timeout=max(0.5, deadline - time.time())))
            except Exception as error:  # noqa: BLE001 - a source that fails or is slow offers nothing
                errors.append(type(error).__name__)
    results.sort(key=lambda it: -it["score"])
    rows = []
    for n, item in enumerate(results[:3], start=1):
        rows.append({
            "id": f"m{n}", "source": item["source"], "kind": item["kind"], "title": item["title"],
            "about": item["about"][:160], "labels": item.get("labels", []), "score": item["score"],
            "path": item["path"], "width": item["width"], "height": item["height"],
            "frames": item.get("frames", 0), "fps": item.get("fps", 0.0), "crop": item.get("crop"),
            "credit": item["credit"],
        })
    if not errors:
        cached.write_text(json.dumps(rows), encoding="utf-8")
    print(f"media candidates for {target!r}: {len(rows)} in {time.time() - started:.2f}s"
          + (f" (errors: {','.join(errors)})" if errors else ""))
    return rows


def planner_block(candidates: List[Dict[str, Any]]) -> str:
    """The candidate list as the visual planner sees it."""
    if not candidates:
        return ""
    if all(c["kind"] == "drawing" for c in candidates):
        lines = ["PICTURE for this scene: no real photo fitted, so the real object was drawn as a clean vector "
                 "illustration (checked to be recognisable). Its named parts appear one by one when the callout "
                 "that targets them is spoken:"]
    else:
        lines = ["PICTURE SEARCH RESULTS for this scene (a search can return a different subject that shares a word; "
                 "use one only if its title and description are about exactly what this narration explains):"]
    for c in candidates:
        what = {"photo": "photo", "diagram": "diagram", "animation": "animated illustration (loops)",
                "drawing": "vector drawing"}[c["kind"]]
        row = f'- "{c["id"]}": {what}: {c["title"]}'
        if c.get("about"):
            row += f' -- {c["about"][:120]}'
        if c.get("labels"):
            name = "named parts you can target" if c["kind"] == "drawing" else "labels in the picture"
            row += f" | {name}: " + "; ".join(l["text"] for l in c["labels"][:16])
        lines.append(row)
    if all(c["kind"] == "drawing" for c in candidates):
        lines.append(
            'To show it, add a part {"id":"pic","kind":"media","use":"d1","label":"optional 2-5 word caption",'
            '"callouts":[{"text":"2-5 words from the narration","target":"exact part name from the list",'
            '"at":"word spoken","beat":"b1"}]} with 1-4 callouts in narration order, each targeting the part the '
            'narration names at that moment (that part is drawn in and ringed when its word is spoken). Keep the '
            'scene simple: the drawing alone or with one small part (value, equation, list). This scene MUST show '
            'the drawing as its main part; steps or actions that happen in or to the object become callouts on '
            'its parts, not boxes. Write a normal program instead only when the narration is a flow of three or more '
            'steps between different things, a chart of numbers, a timeline of dates, code or an equation.')
        return "\n".join(lines)
    drawn = [c for c in candidates if c["kind"] == "drawing"]
    if drawn:
        lines.append(f'"{drawn[0]["id"]}" is not a search result: it is a vector drawing of exactly this scene\'s object, '
                     'made for this video (checked to be recognisable); its named parts are drawn in one by one when '
                     'a callout targets them. This scene MUST show ONE picture as its main part: a search result '
                     f'only if it shows exactly this subject, otherwise "{drawn[0]["id"]}". Steps or actions that happen '
                     'in or to the object become 1-4 callouts on its parts in narration order, not boxes.')
    lines.append(
        'To show one, add a part {"id":"pic","kind":"media","use":"<id>","label":"optional 2-5 word caption",'
        '"callouts":[{"text":"2-5 words from the narration","target":"exact label from its labels list, optional",'
        '"at":"word spoken","beat":"b1"}]} with 1-4 callouts in narration order; a callout with a target rings '
        'that label inside the picture when its word is spoken. Use a picture when the scene is about the real '
        'object, organism, machine, place or event it shows, and keep that scene simple: the media part alone or '
        'with one small part (value, equation, list). A labelled diagram of the very structure a process happens in '
        '(its labels name the parts the narration names) is better than boxes: use it and ring those labels. '
        + ('With a drawing offered, write a normal program instead only when the narration is a flow of three '
           'or more steps between different things, a chart of numbers, a timeline of dates, code or an equation.'
           if drawn else
           'Skip the pictures (write a normal program) when the scene is a comparison, numbers, code or an '
           'analogy, or when no result is exactly this subject.'))
    return "\n".join(lines)


def credit_line(credit: Dict[str, Any]) -> str:
    if credit.get("source") == "Illustration":
        return "Illustration drawn by AI for this video"
    author = re.sub(r"\s+", " ", str(credit.get("author") or "")).strip()
    author = author if len(author) <= 40 else author[:38].rstrip() + "…"
    return f"{credit.get('source', '')}: {author} · {credit.get('license', '')}".strip()
