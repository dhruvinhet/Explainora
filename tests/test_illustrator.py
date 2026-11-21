import json
import subprocess
import sys
from pathlib import Path

import pytest

import illustrator

GOOD = """Sure! <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600" width="10">
<!-- plan: a chip -->
<script>alert(1)</script><style>*{fill:red}</style>
<defs><filter id="f"><feGaussianBlur/></filter></defs>
<g id="body" data-label="Package">
  <rect x="200" y="150" width="400" height="300" fill="#123456" stroke="black" stroke-width="4" filter="url(#f)"/>
  <circle cx="400" cy="300" r="60" style="fill: orange; stroke: #000"/>
  <ellipse cx="300" cy="200" rx="20" ry="10" fill="url(http://evil/x)"/>
  <text x="10" y="10">CPU</text>
  <image href="http://evil/x.png"/>
</g>
<g id="pins" data-label="Pins">""" + "".join(
    f'<circle cx="{220 + i * 40}" cy="140" r="6" fill="#D97706"/><circle cx="{220 + i * 40}" cy="460" r="6" fill="gold"/>'
    for i in range(9)) + """</g>
<a href="javascript:x"><path d="M0 0 L10 10"/></a>
</svg> hope this helps"""


def test_sanitize_strips_unsafe_and_snaps_palette():
    svg, parts, shapes = illustrator.sanitize(GOOD)
    for bad in ("script", "style", "filter", "text", "image", "url(", "javascript", "evil", "<a"):
        assert bad not in svg
    assert [p["id"] for p in parts] == ["body", "pins"] and parts[0]["label"] == "Package"
    assert shapes >= 12
    fills = {v for v in __import__("re").findall(r'fill="([^"]+)"', svg)}
    assert fills <= set(illustrator.PALETTE) | {"none"}
    assert 'viewBox="0 0 800 600"' in svg


@pytest.mark.parametrize("text,err", [
    ("no svg here", "no svg"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><g id="a" data-label="A"><rect width="5" height="5"/></g></svg>', "too simple"),
    ('<!DOCTYPE x [<!ENTITY a "b">]><svg xmlns="http://www.w3.org/2000/svg"></svg>', "doctype"),
])
def test_sanitize_rejects(text, err):
    with pytest.raises(ValueError, match=err):
        illustrator.sanitize(text)


def test_boxes_only_drawing_rejected():
    rects = "".join(f'<rect x="{i * 30}" y="10" width="20" height="20"/>' for i in range(14))
    text = (f'<svg xmlns="http://www.w3.org/2000/svg"><g id="a" data-label="A">{rects}</g>'
            f'<g id="b" data-label="B"><rect x="1" y="1" width="5" height="5"/></g></svg>')
    with pytest.raises(ValueError, match="boxes only"):
        illustrator.sanitize(text)


def test_layers_labels_and_reveal_compositing(tmp_path, monkeypatch):
    import asset_library
    monkeypatch.setattr(asset_library, "CACHE_DIR", tmp_path)
    svg, parts, _ = illustrator.sanitize(GOOD)
    image, bbox = illustrator.structure_check(svg)
    built = illustrator.build_layers(svg, parts, bbox, tmp_path / "d")
    assert [l["part"] for l in built["layers"]] == ["body", "pins"]
    pins = next(l for l in built["labels"] if l["part"] == "pins")
    assert pins["box"][1] < 0.1 and pins["box"][3] > 0.9          # pins span the top and bottom rows
    from frame_raster import _Media
    spec = {"kind": "drawing", "path": built["path"], "layers": built["layers"], "reveal": ["pins"]}
    hidden = _Media()._drawing({**spec, "r": [0.0]})
    shown = _Media()._drawing({**spec, "r": [1.0]})
    w, h = hidden.size
    py = int(pins["box"][1] * h + 3)
    px = int((pins["box"][0] + 0.01) * w + 3)
    assert hidden.getpixel((px, py))[:3] == (255, 255, 255)
    assert shown.getpixel((px, py))[:3] != (255, 255, 255)


def test_drawing_media_part_compiles_with_reveal(tmp_path, monkeypatch):
    import asset_library
    from scene_program import compile_scene_program
    monkeypatch.setattr(asset_library, "CACHE_DIR", tmp_path)
    svg, parts, _ = illustrator.sanitize(GOOD)
    _, bbox = illustrator.structure_check(svg)
    built = illustrator.build_layers(svg, parts, bbox, tmp_path / "d")
    cand = illustrator._candidate({"object": "CPU chip", "score": 5, "model": "m", **built})
    beats = [{"id": "b1", "text": "The chip talks to the board through its pins."}]
    prog = {"parts": [{"id": "pic", "kind": "media", "use": "d1",
                       "callouts": [{"text": "Pins", "target": "Pins", "at": "pins", "beat": "b1"}]}]}
    plan = compile_scene_program(prog, beats, media=[cand])
    assert plan["_storyboard"]["alignment"]["overlaps"] == 0
    media = next(e for e in plan["elements"] if e.get("__media"))
    assert media["__media"]["kind"] == "drawing" and media["__media"]["reveal"] == ["pins"]
    assert any(a["a"] == "reveal" for a in plan["animations"])
    assert plan["media_credits"][0]["source"] == "Illustration"
    credit = next(e for e in plan["elements"] if e["id"] == "pic_credit")
    assert "drawn by AI" in credit["text"]


def test_planner_block_for_drawing():
    import asset_library
    block = asset_library.planner_block([{"id": "d1", "kind": "drawing", "title": "steam locomotive",
                                          "labels": [{"text": "Boiler"}, {"text": "Wheels"}]}])
    assert "drawn" in block and "Boiler; Wheels" in block and '"use":"d1"' in block


def test_draw_disabled_and_object_key(monkeypatch):
    monkeypatch.setenv("ILLUSTRATIONS", "0")
    cands, stats = illustrator.draw("steam locomotive")
    assert cands == [] and stats["skipped"] == "disabled"
    assert illustrator.object_key("Microprocessor CPU chips") == illustrator.object_key("cpu chip microprocessor")


def test_draw_retries_once_then_gives_up(monkeypatch, tmp_path):
    import asset_library
    monkeypatch.setattr(asset_library, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("CEREBRAS_API_KEY", "x")
    calls = []
    monkeypatch.setattr(illustrator, "_draw_call", lambda t, c, j, f="": (calls.append(f) or GOOD, {"usage": {}}))
    monkeypatch.setattr(illustrator, "look_check", lambda im, t, j: (2, "a box", "no detail", {"usage": {}}))
    cands, stats = illustrator.draw("cpu chip")
    assert cands == [] and len(calls) == illustrator.DRAFTS + 1 and calls[-1]   # one retry, with feedback
    cands2, stats2 = illustrator.draw("cpu chip")                               # failure is remembered
    assert cands2 == [] and stats2["skipped"] == "failed recently" and len(calls) == illustrator.DRAFTS + 1


def test_reveal_rank_survives_animation_sanitizer():
    from animated_scene import _sanitize_fx
    assert _sanitize_fx({"rank": 2}) == {"rank": 2}


def test_picture_first_replaces_box_program_but_keeps_charts():
    from visual_engine import picture_first
    drawn = [{"id": "d1", "kind": "drawing", "title": "steam engine",
              "labels": [{"text": "Boiler", "box": [0, 0, 1, 1]}, {"text": "Piston", "box": [0, 0, 1, 1]}]}]
    boxes = {"title": "t", "parts": [{"id": "a", "kind": "box", "label": "Kettle"}]}
    out = picture_first(boxes, drawn, "Steam from the boiler pushes the piston.")
    assert out["parts"][0]["kind"] == "media" and [c["target"] for c in out["parts"][0]["callouts"]] == ["Boiler", "Piston"]
    chart = {"parts": [{"id": "c", "kind": "chart", "values": [1, 2]}]}
    assert picture_first(chart, drawn, "x") is chart
    assert picture_first(boxes, [], "x") is boxes
