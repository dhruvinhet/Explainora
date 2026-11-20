"""An opaque shape must never hide the smaller content it encloses."""
from freeform_repair import repair_post_continuity_plan


def _ids(plan):
    return [element["id"] for element in plan["elements"]]


def test_large_sky_shape_moves_under_the_arrows_it_covered():
    # Real baseline output (sky30 scene 3): the arrows were invisible.
    plan = {"elements": [
        {"id": "blue_arrow1", "type": "arrow", "layer": 1, "x1": 300, "y1": 250,
         "x2": 580, "y2": 460, "stroke": "#0000ff"},
        {"id": "red_arrow1", "type": "arrow", "layer": 1, "x1": 200, "y1": 150,
         "x2": 1080, "y2": 150, "stroke": "#ff4500"},
        {"id": "sky_ellipse", "type": "ellipse", "layer": 2, "x": 640, "y": 200,
         "rx": 600, "ry": 300, "fill": "#87ceeb", "opacity": 1},
        {"id": "label", "type": "text", "layer": 3, "x": 150, "y": 540, "text": "Rayleigh scattering"},
    ], "animations": [{"e": 2, "type": "fade_in"}]}
    repaired = repair_post_continuity_plan(plan)
    order = _ids(repaired)
    assert order.index("sky_ellipse") < order.index("blue_arrow1")
    assert order.index("sky_ellipse") < order.index("red_arrow1")
    # Animation indices follow the element they referred to.
    assert repaired["elements"][repaired["animations"][0]["e"]]["id"] == "sky_ellipse"
    assert repaired["_freeform_repair"]["occluding_layer_repaired_ids"] == ["sky_ellipse"]


def test_same_layer_zero_shape_is_painted_before_covered_content():
    plan = {"elements": [
        {"id": "node", "type": "circle", "layer": 0, "x": 400, "y": 300, "radius": 40, "fill": "#f97316"},
        {"id": "panel", "type": "rect", "layer": 0, "x": 200, "y": 150, "width": 500,
         "height": 300, "fill": "#e0f2fe", "opacity": 1},
    ]}
    order = _ids(repair_post_continuity_plan(plan))
    assert order == ["panel", "node"]


def test_small_shape_drawn_on_a_large_one_is_left_alone():
    plan = {"elements": [
        {"id": "panel", "type": "rect", "layer": 1, "x": 200, "y": 150, "width": 500,
         "height": 300, "fill": "#e0f2fe"},
        {"id": "node", "type": "circle", "layer": 2, "x": 400, "y": 300, "radius": 40, "fill": "#f97316"},
    ]}
    repaired = repair_post_continuity_plan(plan)
    assert _ids(repaired) == ["panel", "node"]
    assert repaired["_freeform_repair"]["occluding_layers_lowered"] == 0


def test_full_canvas_background_is_not_treated_as_covered_content():
    plan = {"elements": [
        {"id": "bg", "type": "rect", "layer": 0, "x": 0, "y": 0, "width": 1280, "height": 720, "fill": "#f8fafc"},
        {"id": "card", "type": "rect", "layer": 1, "x": 100, "y": 100, "width": 400, "height": 300, "fill": "#fff7ed"},
    ]}
    assert _ids(repair_post_continuity_plan(plan)) == ["bg", "card"]


def test_white_connector_on_light_canvas_gets_a_visible_stroke():
    from graphics_style import apply_graphic_style

    plan = {"elements": [
        {"id": "e1", "type": "line", "layer": 1, "x1": 100, "y1": 100, "x2": 400, "y2": 100,
         "stroke": "#FFFFFF", "stroke_width": 1},
    ]}
    styled = apply_graphic_style(plan)
    line = styled["elements"][0]
    assert line["stroke"].upper() != "#FFFFFF"
    assert line["stroke_width"] >= 2.25


def test_emoji_are_removed_from_rendered_text():
    from visual_engine import _sanitize_elements

    elements = _sanitize_elements({"elements": [
        {"id": "light", "type": "text", "text": "\u2600\ufe0f Light", "x": 100, "y": 100},
        {"id": "globe", "type": "text", "text": "\U0001F30D", "x": 200, "y": 100},
        {"id": "eq", "type": "text", "text": "A \u2192 B \u2713", "x": 300, "y": 100},
    ]})
    texts = {element["id"]: element["text"] for element in elements if element["type"] == "text"}
    assert texts == {"light": "Light", "eq": "A \u2192 B \u2713"}


def test_small_composition_is_enlarged_for_video_scale(monkeypatch):
    from visual_engine import _compute_layout_transform

    monkeypatch.delenv("FOREGROUND_MAX_SCALE_BOOST", raising=False)
    # A 600x300 composition (about 20% of the frame) used to stay at 1.0x.
    elements = [
        {"type": "rect", "id": "a", "x": 300, "y": 200, "width": 600, "height": 300, "layer": 2},
    ]
    layout = _compute_layout_transform(elements)
    assert 1.4 <= layout["scale"] <= 1.5
    monkeypatch.setenv("FOREGROUND_MAX_SCALE_BOOST", "1.2")
    assert _compute_layout_transform(elements)["scale"] == 1.2


def test_fade_ends_at_the_elements_own_opacity():
    """Measured: a 0.6-opacity sky tint faded in to fully opaque and hid the
    sun and rays beneath it (sky30 scene 3). Animations now drive a wrapper
    group's opacity, which multiplies the element's own opacity, so a finished
    reveal can never exceed it."""
    from animated_scene import element_attrs_progress

    tint = {"type": "rect", "opacity": 0.6}
    for kind in ("fade", "pop", "pulse"):
        attrs = element_attrs_progress({"a": kind}, 1.0, tint)
        assert float(attrs.get("opacity", 1.0)) <= 1.0 + 1e-6, kind
        assert "fill-opacity" not in attrs and "stroke-opacity" not in attrs, kind
    assert float(element_attrs_progress({"a": "fade"}, 0.0, tint)["opacity"]) == 0.0
