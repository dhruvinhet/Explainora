"""Real pictures: licence filter, label extraction, the media part, compositing."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

import asset_library
import scene_program
from scene_program import compile_scene_program


def test_licence_filter_keeps_free_licences_only(monkeypatch):
    ok = asset_library.commons_license_ok
    assert ok("Public domain") and ok("CC0") and ok("CC BY 4.0") and ok("CC BY-SA 3.0")
    assert not ok("GFDL") and not ok("CC BY-NC 4.0") and not ok("CC BY-ND 2.0") and not ok("")
    monkeypatch.setattr(asset_library, "_ALLOW_SHARE_ALIKE", False)
    assert not ok("CC BY-SA 4.0") and ok("CC BY 2.0")


def test_text_relevance_and_language_filters():
    assert asset_library.text_overlap("plant cell", "Animal cell cycle") == 0.5
    assert asset_library.text_overlap("plant cell", "Plant cells, diagram") == 1.0
    assert asset_library._LANG_SUFFIX.search("Heart diagram-fa.svg")
    assert asset_library._LANG_SUFFIX.search("Heart ru (cropped).svg")
    assert not asset_library._LANG_SUFFIX.search("Plant cell structure-en.svg")
    assert asset_library._GENERATED.search("Neural network - Midjourney and Grok")


def test_svg_labels_follow_english_switch_branch_and_transforms():
    svg = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">
      <g transform="translate(10,0)">
        <switch>
          <text systemLanguage="fr" x="20" y="30" font-size="10">Oreillette</text>
          <text systemLanguage="en" x="20" y="30" font-size="10">Left atrium</text>
        </switch>
        <text x="100" y="80" style="font-size:10px;text-anchor:middle"><tspan x="100" y="80">Aorta</tspan></text>
        <text x="5" y="90" font-size="10">7</text>
      </g>
    </svg>'''
    labels = {l["text"]: l["box"] for l in asset_library.svg_labels(svg, 400, 200)}
    assert set(labels) == {"Left atrium", "Aorta"}
    x0, y0, x1, y1 = labels["Left atrium"]
    assert abs(x0 - 30 / 200) < 0.01 and y0 < 30 / 100 < y1
    ax0, _, ax1, _ = labels["Aorta"]
    assert abs((ax0 + ax1) / 2 - 110 / 200) < 0.01      # centred on x=110 after the translate


@pytest.fixture
def picture(tmp_path, monkeypatch):
    from PIL import Image
    monkeypatch.setattr(asset_library, "CACHE_DIR", tmp_path)
    path = tmp_path / "files" / "commons_1_960.jpg"
    path.parent.mkdir(parents=True)
    Image.new("RGB", (800, 600), (200, 40, 40)).save(path)
    return {"id": "m1", "source": "commons", "kind": "diagram", "title": "Test heart", "about": "",
            "labels": [{"text": "Left ventricle", "box": [0.55, 0.6, 0.75, 0.66]}], "score": 1.0,
            "path": str(path), "width": 800, "height": 600, "frames": 0, "fps": 0.0,
            "credit": {"title": "Test heart.svg", "author": "Someone", "license": "CC BY-SA 4.0",
                       "source": "Wikimedia Commons", "url": "https://commons.wikimedia.org/wiki/File:Test"}}


BEATS = [{"id": "b1", "text": "The heart has four chambers."},
         {"id": "b2", "text": "The left ventricle pumps blood to the whole body."}]


def _program(**extra):
    part = {"id": "pic", "kind": "media", "use": "m1",
            "callouts": [{"text": "Left ventricle pumps", "target": "left ventricle", "at": "left ventricle",
                          "beat": "b2"}, {"text": "Four chambers", "at": "chambers", "beat": "b1"}]}
    return {"title": "The heart pumps", "parts": [part] + extra.pop("more", []), **extra}


def test_media_part_compiles_with_ring_on_label_and_drift(picture):
    plan = compile_scene_program(_program(), BEATS, media=[picture])
    assert plan["_storyboard"]["alignment"]["overlaps"] == 0
    assert plan["_storyboard"]["alignment"]["out_of_bounds"] == 0
    media = [e for e in plan["elements"] if e.get("__media")]
    assert len(media) == 1 and media[0]["__media"]["path"] == picture["path"]
    ring = next(e for e in plan["elements"] if e["id"] == "pic_ring0")
    m = media[0]
    # the ring surrounds the label's position inside the picture
    assert m["x"] + 0.55 * m["width"] - 8 <= ring["x"] <= m["x"] + 0.55 * m["width"]
    kinds = {(a["a"], plan["elements"][a["e"]]["id"]) for a in plan["animations"]}
    assert ("kenburns", m["id"]) in kinds and ("kenburns", "pic_ring0") in kinds
    assert not any(a["a"] == "camera" for a in plan["animations"])
    assert plan["media_credits"][0]["license"] == "CC BY-SA 4.0"
    credit = next(e for e in plan["elements"] if e["id"] == "pic_credit")
    assert "Someone" in credit["text"] and "CC BY-SA 4.0" in credit["text"]


def test_media_part_needs_an_offered_picture_and_stays_simple(picture):
    assert compile_scene_program({"parts": [{"kind": "media", "use": "m9"}]}, BEATS, media=[picture]) == {}
    more = [{"id": "a", "kind": "box", "label": "Left ventricle"}, {"id": "v", "kind": "value", "value": "4",
                                                                     "label": "chambers"}]
    plan = compile_scene_program(_program(more=more), BEATS, media=[picture])
    kinds = [p["kind"] for p in plan["scene_program"]["parts"]]
    assert kinds == ["media", "value"]
    assert scene_program._MEDIA.candidates == []          # nothing leaks into the next compile


def test_composited_frame_shows_picture_under_callouts(picture, tmp_path):
    from PIL import Image
    from animated_scene import extract_media
    from visual_engine import render_visual_plan
    plan = compile_scene_program(_program(), BEATS, media=[picture])
    svg, _ = render_visual_plan(plan)
    vector, spec = extract_media(svg)
    assert spec and spec["kind"] == "image" and "data-media" not in vector
    (tmp_path / "f.svg").write_text(vector)
    (tmp_path / "m.txt").write_text(f"{tmp_path / 'f.svg'}\t{tmp_path / 'f.png'}\t{json.dumps({**spec, 'o': 1.0})}\n")
    script = Path(__file__).resolve().parents[1] / "frame_raster.py"
    subprocess.run([sys.executable, str(script), str(tmp_path / "m.txt"), "1280", "720"], check=True)
    frame = Image.open(tmp_path / "f.png").convert("RGB")
    bx, by, bw, bh = spec["box"]
    assert frame.getpixel((int(bx + bw * 0.3), int(by + bh * 0.3))) == pytest.approx((200, 40, 40), abs=6)
    assert frame.getpixel((5, 5)) != (200, 40, 40)


def test_planner_block_lists_candidates_and_usage(picture):
    block = asset_library.planner_block([picture])
    assert '"m1"' in block and "Left ventricle" in block and '"kind":"media"' in block
    assert asset_library.planner_block([]) == ""


def test_lookup_is_off_when_disabled(monkeypatch):
    monkeypatch.setenv("MEDIA_ASSETS", "0")
    assert asset_library.find_candidates("anatomical human heart") == []


def test_credit_line_is_short():
    line = asset_library.credit_line({"source": "Wikimedia Commons", "author": "A" * 90, "license": "CC BY 4.0"})
    assert line.startswith("Wikimedia Commons: ") and line.endswith("CC BY 4.0") and len(line) < 80


def test_metadata_must_share_the_narrations_subject():
    narration = "Blood enters the glomerulus in each kidney nephron, where pressure pushes water out."
    cerebellum = "Cerebellar glomerulus. Diagram of the cerebellar glomerulus in the layers of the cerebellum."
    kidney = "Kidney Nephron Cells. The cells of a renal corpuscle of the nephron: glomerulus, lumen."
    assert asset_library.context_hits("glomerulus diagram", narration, cerebellum) == 0
    assert asset_library.context_hits("glomerulus diagram", narration, kidney) >= 1


def test_context_rule_only_guards_single_word_matches(monkeypatch):
    import asset_library as a
    monkeypatch.setattr(a, "gate_scores", lambda target, images: [0.99] * len(images))
    item = lambda title: {"source": "commons", "title": title, "about": "", "categories": ""}
    items = [item("Kidney Cross Section"), item("Glomerulus of the cerebellum"), item("Glomerulus in kidney")]
    nar = "Blood enters the kidney and tiny capillaries filter plasma."
    two = a._gate("kidney cross-section", items[:1], [object()], 0.66, 0.5, nar)
    assert [x["title"] for x in two] == ["Kidney Cross Section"]          # two own words: no context needed
    one = a._gate("glomerulus", items[1:], [object(), object()], 0.66, 0.5, nar)
    assert [x["title"] for x in one] == ["Glomerulus in kidney"]          # one word: narration must agree
