"""Generic semantic-storyboard composition regression checks."""

import sys
from pathlib import Path


ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from storyboard_engine import build_storyboard_scene, sanitize_storyboard  # noqa: E402


def _storyboard(layout="flow"):
    return {
        "title": "A general transformation",
        "layout": layout,
        "items": [
            {"id": "input_state", "label": "Input", "kind": "object", "representation": "icon", "icon": "document"},
            {"id": "process", "label": "Transform", "detail": "Apply the rule", "kind": "concept", "representation": "circle", "emphasis": True},
            {"id": "output_state", "label": "Output", "kind": "value", "representation": "pill"},
        ],
        "relations": [
            {"from": "input_state", "to": "process"},
            {"from": "process", "to": "output_state", "label": "produces"},
        ],
    }


def test_compiler_owns_all_geometry() -> None:
    semantic = _storyboard()
    assert not any(key in item for item in semantic["items"] for key in ("x", "y", "width", "height"))
    plan = build_storyboard_scene(semantic)
    assert plan["source"] == "semantic_storyboard"
    assert plan["_storyboard"]["coordinate_fields_from_llm"] == 0
    assert plan["_storyboard"]["item_count"] == 3
    assert all(element.get("id") for element in plan["elements"])
    assert plan["_storyboard"]["compiler"] == "scene_kit_v4"
    assert plan["_storyboard"]["card_only"] is False
    assert plan["_storyboard"]["node_overlap_count"] == 0
    # every actor is an illustration, never a letter badge or a bare box
    assert sum(1 for e in plan["elements"] if e["type"] == "icon" and e.get("__asset")) >= 3


def test_semantic_ids_are_stable_and_duplicate_items_are_removed() -> None:
    raw = _storyboard()
    raw["items"].append({"id": "input-state", "label": "Duplicate"})
    clean = sanitize_storyboard(raw)
    ids = [item["id"] for item in clean["items"]]
    assert ids.count("input_state") == 1
    plan = build_storyboard_scene(clean)
    assert any(element["id"] == "input_state_art" for element in plan["elements"])
    assert any(element.get("text") == "Input" for element in plan["elements"])


def test_every_layout_compiles_inside_a_normalizable_plan() -> None:
    expected = {"flow": "chain", "cycle": "ring", "comparison": "split", "hierarchy": "tree",
                "grid": "row", "focus": "hub", "cells": "row"}
    for layout in ("flow", "cycle", "comparison", "timeline", "hierarchy", "grid", "focus",
                   "sequence", "chart", "equation", "cells", "stage", "map", "code"):
        raw = _storyboard(layout)
        if layout == "comparison":
            raw["items"][0]["group"] = "before"
            raw["items"][1]["group"] = "after"
            raw["items"][2]["group"] = "after"
        plan = build_storyboard_scene(raw)
        assert plan["canvas"] == {"width": 1280, "height": 720}
        assert plan["source"] == "semantic_storyboard"
        assert plan["_storyboard"]["layout"] in {layout, expected.get(layout, layout), "stage"}
        assert plan["_storyboard"]["node_overlap_count"] == 0
        assert plan["elements"]
        assert len(plan["elements"]) <= 64

def test_pipeline_and_evaluation_integration() -> None:
    visual_source = (ROOT / "visual_engine.py").read_text(encoding="utf-8")
    report_source = (ROOT / "quality_report.py").read_text(encoding="utf-8")
    assert "build_storyboard_scene" in visual_source
    assert "missing semantic storyboard" in visual_source
    assert '"problem_3_status"' in report_source
    assert '"coordinate_free_storyboard_scene_ids"' in report_source
    assert '"fail_uniform_card_only_video"' in report_source
    assert '"storyboard_representation_totals"' in report_source


def test_connectors_are_not_reused_as_persistent_objects() -> None:
    from continuity_engine import reconcile_visual_plan

    previous = build_storyboard_scene(_storyboard("flow"))
    current = build_storyboard_scene(_storyboard("focus"))
    scene = {
        "id": 2,
        "visual_state": {"mode": "continue", "group": "general", "keep": ["input state"]},
    }
    reconciled = reconcile_visual_plan(scene, current, 1, previous)
    assert not any(
        element.get("persistent") and str(element.get("id", "")).startswith("relation_")
        for element in reconciled["elements"]
    )


def test_compiled_scene_never_inherits_another_scenes_geometry() -> None:
    from continuity_engine import reconcile_visual_plan

    previous = build_storyboard_scene(_storyboard())
    current = build_storyboard_scene(_storyboard())
    scene = {"id": 2, "visual_state": {"mode": "continue", "group": "g", "keep": ["input_state"]}}
    resolved = reconcile_visual_plan(scene, current, 1, previous)
    assert resolved["_continuity"]["reason"] == "compiled_scene_self_contained"
    assert [e["id"] for e in resolved["elements"]] == [e["id"] for e in current["elements"]]
    assert resolved["animations"] == current["animations"]


def test_dense_storyboard_stays_inside_the_element_budget() -> None:
    import storyboard_engine
    import visual_engine

    assert storyboard_engine.ELEMENT_BUDGET == visual_engine.MAX_ELEMENTS
    raw = {
        "title": "Six linked stages", "layout": "flow",
        "items": [{"id": f"s{i}", "label": f"Stage {i}", "detail": "what happens here",
                   "beat": f"beat_{i}"} for i in range(1, 7)],
        "relations": [{"from": f"s{i}", "to": f"s{i + 1}", "label": "feeds", "beat": f"beat_{i}"}
                      for i in range(1, 6)],
        "takeaway": {"text": "Each stage feeds the next", "beat": "beat_6"},
    }
    plan = build_storyboard_scene(raw)
    assert len(plan["elements"]) <= visual_engine.MAX_ELEMENTS
    assert visual_engine.normalize_visual_plan(plan)["elements"]


def test_chemical_formulas_get_real_subscripts_but_names_do_not() -> None:
    from storyboard_engine import rich_text

    assert rich_text("CO2 and O2") == "CO₂ and O₂"
    assert rich_text("C6H12O6") == "C₆H₁₂O₆"
    assert rich_text("H_2O") == "H₂O"
    for name in ("F1", "V8", "MP3", "B2B", "NADPH", "DNA"):
        assert rich_text(name) == name


def test_rendered_text_keeps_subscripts_and_gate_matches_them() -> None:
    import explanation_quality
    import visual_engine

    assert visual_engine._sanitize_text_content("CO₂ and x²") == "CO₂ and x²"
    assert visual_engine._sanitize_text_content("ＡＢＣ") == "ABC"
    assert explanation_quality._anchor_tokens("CO₂") == explanation_quality._anchor_tokens("CO2")
