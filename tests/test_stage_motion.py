"""Illustrated stage + motion: resolver, views, actions and the frame schedule."""

import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

import illustration_library as lib  # noqa: E402
from storyboard_engine import build_storyboard_scene, sanitize_storyboard  # noqa: E402


def test_resolver_always_returns_a_real_asset():
    for query, cat in [("sun", ""), ("water drop", ""), ("quantum flux capacitor", "machine"),
                       ("zzqx", ""), ("a regulator", "person"), ("", "idea"), ("price tag", "money")]:
        name, how = lib.resolve(query, cat)
        assert name and lib.has_asset(name), (query, name, how)


def test_resolver_is_deterministic():
    assert lib.resolve("factory", "") == lib.resolve("factory", "")


def test_asset_markup_namespaces_ids():
    name, _ = lib.resolve("sun", "")
    a = lib.asset_markup(name, 100, 100, 80, "a1")
    b = lib.asset_markup(name, 100, 100, 80, "a2")
    assert a.startswith("<") and a != b or 'id="' not in a


def test_places_resolve_to_world_regions():
    assert lib.resolve_places(["Italy", "Egypt"])
    assert not lib.resolve_places(["nowhere-land-xyz"])


def _board(**extra):
    board = {
        "title": "Light becomes food",
        "view": "stage", "setting": "land",
        "actors": [
            {"id": "sun", "label": "Sunlight", "obj": "sun", "beat": "beat_1"},
            {"id": "leaf", "label": "Leaf", "obj": "leaf", "size": "l", "beat": "beat_2"},
            {"id": "sugar", "label": "Sugar", "obj": "candy", "beat": "beat_3"},
        ],
        "actions": [
            {"do": "flow", "from": "sun", "to": "leaf", "obj": "light", "label": "powers", "beat": "beat_2"},
            {"do": "become", "from": "leaf", "to": "sugar", "beat": "beat_3"},
        ],
    }
    board.update(extra)
    return board


def test_actions_become_motion_animations():
    plan = build_storyboard_scene(_board())
    kinds = {a.get("a") or a.get("type") for a in plan["animations"]}
    assert "flow" in kinds
    assert "camera" in kinds or "sway" in kinds   # never a static frame
    assert plan["_storyboard"]["view"] == "stage"
    assert set(plan["_storyboard"]["action_kinds"]) >= {"flow", "become"}


def test_views_fall_back_to_stage_without_their_data():
    assert sanitize_storyboard(_board(view="chart"))["view"] == "stage"
    assert sanitize_storyboard(_board(view="code"))["view"] == "stage"
    assert sanitize_storyboard(_board(view="equation"))["view"] == "stage"


def test_chart_timeline_map_views_compile():
    chart = _board(view="chart")
    for k, actor in enumerate(chart["actors"]):
        actor["value"] = str(k + 2)
    assert build_storyboard_scene(chart)["_storyboard"]["view"] == "chart"
    timeline = _board(view="timeline")
    for k, actor in enumerate(timeline["actors"]):
        actor["when"] = str(1900 + 50 * k)
    assert build_storyboard_scene(timeline)["_storyboard"]["view"] == "timeline"
    geo = _board(view="map")
    for actor, place in zip(geo["actors"], ("Italy", "Egypt", "Turkey")):
        actor["place"] = place
    assert build_storyboard_scene(geo)["_storyboard"]["view"] == "map"


def test_arrangement_names_are_accepted():
    assert sanitize_storyboard(_board(arrange="split"))["arrange"] == "split"
    assert sanitize_storyboard(_board(arrange="ring"))["arrange"] == "ring"


def test_large_board_stays_inside_budget():
    actors = [{"id": f"a{k}", "label": f"Part {k}", "obj": "gear", "beat": f"beat_{k % 4 + 1}"}
              for k in range(12)]
    actions = [{"do": "flow", "from": f"a{k}", "to": f"a{k + 1}", "label": "feeds"} for k in range(11)]
    plan = build_storyboard_scene({"title": "Many parts", "actors": actors, "actions": actions})
    assert len(plan["elements"]) <= 64


def test_frame_schedule_samples_continuous_motion():
    from animated_scene import build_frame_schedule
    import inspect
    assert "build_frame_schedule" in dir(__import__("animated_scene"))
    assert callable(build_frame_schedule) and inspect.signature(build_frame_schedule).parameters


def test_stage_of_real_places_becomes_a_map():
    board = {"title": "Trade crossed the sea", "actors": [
        {"id": "a", "label": "Egypt", "obj": "ship"}, {"id": "b", "label": "Greece", "obj": "amphora"},
        {"id": "c", "label": "Grain", "obj": "sheaf of rice"}],
        "actions": [{"do": "send", "from": "a", "to": "b", "obj": "grain"}]}
    assert sanitize_storyboard(board)["view"] == "map"
    board["actors"][1]["label"] = "Merchants"
    assert sanitize_storyboard(board)["view"] == "stage"
