"""Build the bundled illustration library (run once; output is committed).

Inputs (npm tarballs unpacked under SRC, default /tmp/assets):
  @iconify-json/fluent-emoji-flat  - Microsoft Fluent Emoji Flat, MIT
  emojibase-data                   - CLDR labels, tags and shortcodes, MIT
  @svg-maps/world                  - world map (MapSVG), CC BY 4.0

Outputs in assets/illustrations/:
  library.json.gz  {"assets": {name: body}, "keywords": {name: [words]},
                    "groups": {name: group}}  (32x32 viewBox bodies)
  world.json.gz    {"viewBox": [w, h], "countries": {id: {name, d, box}}}
"""
from __future__ import annotations

import gzip
import json
import math
import re
import sys
from pathlib import Path

SRC = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/assets")
OUT = Path(__file__).resolve().parent.parent / "assets" / "illustrations"
SKIN = re.compile(r"-(light|medium|dark|medium-light|medium-dark)$")


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def build_library() -> None:
    fluent = json.loads((SRC / "iconify-json-fluent-emoji-flat-1.2.6/package/icons.json").read_text())
    meta = json.loads((SRC / "iconify-json-fluent-emoji-flat-1.2.6/package/metadata.json").read_text())
    icons = fluent["icons"]
    names = [n for n in icons if not (SKIN.search(n) and SKIN.sub("", n) in icons)]
    group_of = {}
    for group, subgroups in meta.get("categories", {}).items():
        for name in subgroups:
            group_of[name] = group
    base = SRC / "emojibase-data-18.0.0/package/en"
    data = json.loads((base / "data.json").read_text())
    shortcodes = {}
    for source in ("cldr", "emojibase", "github"):
        path = base / "shortcodes" / f"{source}.json"
        if path.exists():
            for hexcode, codes in json.loads(path.read_text()).items():
                codes = codes if isinstance(codes, list) else [codes]
                shortcodes.setdefault(hexcode, set()).update(codes)
    by_label = {}
    for row in data:
        by_label[slug(row.get("label", ""))] = row
    keywords = {}
    for name in names:
        words = set(name.split("-"))
        row = by_label.get(name)
        if row:
            words.update(t.lower() for t in row.get("tags", []) or [])
            for code in shortcodes.get(row.get("hexcode"), ()):
                words.update(code.lower().split("_"))
        keywords[name] = sorted(w for w in words if w and len(w) > 1)
    assets = {name: icons[name]["body"] for name in names}
    extras = json.loads((OUT / "extras.json").read_text())
    for name, row in extras.items():
        assets[name] = row["body"]
        keywords[name] = sorted(set(name.split("-")) | set(row.get("keywords", [])))
        group_of[name] = row.get("group", "Science")
    groups = {name: group_of.get(name, "Objects") for name in assets}
    payload = {"assets": assets, "keywords": keywords, "groups": groups}
    with gzip.open(OUT / "library.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"))
    print("assets", len(assets))


# --- world map: absolute, simplified outlines --------------------------------

TOKEN = re.compile(r"[MmLlHhVvZzCcSsQqTtAa]|-?\d*\.?\d+(?:e-?\d+)?")


def parse_rings(d: str):
    """Absolute point rings of a path made of m/l/h/v/z (the map uses these)."""
    rings, ring = [], []
    x = y = 0.0
    tokens = TOKEN.findall(d)
    i, cmd = 0, "M"
    while i < len(tokens):
        tok = tokens[i]
        if re.fullmatch(r"[A-Za-z]", tok):
            cmd = tok
            i += 1
            if cmd in "Zz":
                if ring:
                    rings.append(ring)
                    x, y = ring[0]
                ring = []
            continue
        if cmd in "Mm":
            nx, ny = float(tokens[i]), float(tokens[i + 1])
            i += 2
            if ring:
                rings.append(ring)
            x, y = (x + nx, y + ny) if cmd == "m" else (nx, ny)
            ring = [(x, y)]
            cmd = "l" if cmd == "m" else "L"
        elif cmd in "Ll":
            nx, ny = float(tokens[i]), float(tokens[i + 1])
            i += 2
            x, y = (x + nx, y + ny) if cmd == "l" else (nx, ny)
            ring.append((x, y))
        elif cmd in "Hh":
            v = float(tokens[i]); i += 1
            x = x + v if cmd == "h" else v
            ring.append((x, y))
        elif cmd in "Vv":
            v = float(tokens[i]); i += 1
            y = y + v if cmd == "v" else v
            ring.append((x, y))
        else:  # curves are not used by this map; skip their numbers
            i += 1
    if ring:
        rings.append(ring)
    return rings


def simplify(points, tolerance):
    if len(points) < 3:
        return points
    def rdp(pts):
        if len(pts) < 3:
            return pts
        (x1, y1), (x2, y2) = pts[0], pts[-1]
        dx, dy = x2 - x1, y2 - y1
        norm = math.hypot(dx, dy) or 1e-9
        best, index = 0.0, 0
        for k in range(1, len(pts) - 1):
            px, py = pts[k]
            dist = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / norm
            if dist > best:
                best, index = dist, k
        if best > tolerance:
            return rdp(pts[: index + 1])[:-1] + rdp(pts[index:])
        return [pts[0], pts[-1]]
    # A closed ring starts and ends at the same point: split it at the vertex
    # farthest from the start so both halves have a real baseline.
    x0, y0 = points[0]
    far = max(range(len(points)), key=lambda k: math.hypot(points[k][0] - x0, points[k][1] - y0))
    return rdp(points[: far + 1])[:-1] + rdp(points[far:])


def build_world() -> None:
    text = (SRC / "svg-maps-world-2.0.0/package/index.js").read_text()
    data = json.loads(text[text.index("{"): text.rindex("}") + 1])
    width, height = [float(v) for v in data["viewBox"].split()[2:]]
    countries = {}
    for location in data["locations"]:
        rings = parse_rings(location["path"])
        parts, xs, ys, area_best, main = [], [], [], 0.0, None
        for ring in rings:
            xs_r = [p[0] for p in ring]; ys_r = [p[1] for p in ring]
            extent = (max(xs_r) - min(xs_r)) * (max(ys_r) - min(ys_r))
            if extent < 0.6 and len(rings) > 1:
                continue  # drop specks (tiny islands) that cost raster time
            pts = simplify(ring, 0.45)
            if len(pts) < 3:
                continue
            parts.append("M" + " ".join(f"{px:.1f} {py:.1f}" for px, py in pts) + "Z")
            xs += xs_r; ys += ys_r
            if extent > area_best:
                area_best, main = extent, (min(xs_r), min(ys_r), max(xs_r), max(ys_r))
        if not parts:
            continue
        countries[location["id"]] = {
            "name": location["name"], "d": "".join(parts),
            "box": [round(v, 1) for v in (min(xs), min(ys), max(xs), max(ys))],
            "main": [round(v, 1) for v in main],
        }
    with gzip.open(OUT / "world.json.gz", "wt", encoding="utf-8") as handle:
        json.dump({"viewBox": [width, height], "countries": countries}, handle, separators=(",", ":"))
    print("countries", len(countries), "chars", sum(len(c["d"]) for c in countries.values()))


if __name__ == "__main__":
    build_library()
    build_world()
