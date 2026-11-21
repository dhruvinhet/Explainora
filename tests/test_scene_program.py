"""Scene programs: schema, sandboxing, layout without collisions, choreography."""
import json
import random
import unittest

from scene_program import (CANVAS_SAFE, COMPILER_NAME, ELEMENT_BUDGET, PROGRAM_EXAMPLE, SCENE_PROGRAM_PROMPT,
                           _solve, compile_scene_program, has_scene_program, sanitize_program)

WORDS = ("data model token server user cache queue market price energy cell protein river empire tax vote "
         "signal packet neuron weight layer gradient loss review policy contract engine battery orbit planet").split()


def _label(rng, lo=1, hi=4):
    return " ".join(rng.choice(WORDS).capitalize() if i == 0 else rng.choice(WORDS) for i in range(rng.randint(lo, hi)))


def random_program(rng):
    kinds = ["box"] * 6 + ["value", "list", "layers", "grid", "chart", "timeline", "equation", "code", "table",
                           "sequence", "group", "map"]
    parts = []
    for i in range(rng.randint(1, 7)):
        kind = rng.choice(kinds)
        part = {"id": f"p{i}", "kind": kind, "label": _label(rng, 1, 6 if rng.random() < 0.2 else 3)}
        if rng.random() < 0.4:
            part["note"] = _label(rng, 2, 8)
        part["shape"] = rng.choice(["card", "pill", "circle", "diamond", "cylinder", "doc", "cloud", "chip",
                                    "screen", "server", "person"])
        if kind == "value":
            part["value"] = rng.choice(["2%", "175B", "1,200", "30 min", "$4.5T", "6 months"])
        elif kind == "list":
            part["items"] = [_label(rng, 2, 9) for _ in range(rng.randint(1, 6))]
        elif kind == "layers":
            part["sizes"] = [rng.randint(1, 9) for _ in range(rng.randint(2, 6))]
            part["names"] = [_label(rng, 1, 2) for _ in part["sizes"]]
        elif kind == "grid":
            part["n"] = rng.randint(2, 20)
            if rng.random() < 0.5:
                part["items"] = [rng.choice(WORDS) for _ in range(rng.randint(2, 12))]
        elif kind == "chart":
            part["type"] = rng.choice(["bar", "line", "pie"])
            part["values"] = [round(rng.uniform(0, 500), 1) for _ in range(rng.randint(2, 7))]
            part["labels"] = [_label(rng, 1, 2) for _ in part["values"]]
        elif kind == "timeline":
            part["events"] = [{"when": str(1900 + 10 * j), "label": _label(rng, 1, 5)} for j in range(rng.randint(2, 6))]
        elif kind == "equation":
            part["tex"] = rng.choice(["E = mc^2", "a^2 + b^2 = c^2", "6CO2 + 6H2O -> C6H12O6 + 6O2", "loss = (y - y_hat)^2"])
        elif kind == "code":
            part["lines"] = ["for x in items:", "    total += x * weight_of(x)", "return total"][: rng.randint(1, 3)]
        elif kind == "table":
            part["rows"] = [[_label(rng, 1, 2) for _ in range(3)] for _ in range(rng.randint(2, 6))]
        elif kind == "sequence":
            part["actors"] = ["Client", "Server", "Database"][: rng.randint(2, 3)]
            part["messages"] = [{"from": part["actors"][0], "to": part["actors"][1], "label": _label(rng, 1, 3)}
                                for _ in range(rng.randint(1, 6))]
        elif kind == "map":
            part["places"] = rng.sample(["India", "France", "Brazil", "Japan", "Kenya", "Canada", "Egypt"], rng.randint(1, 4))
        elif kind == "group":
            part["layout"] = rng.choice(["row", "column"])
            part["parts"] = [{"id": f"p{i}c{j}", "kind": "box", "label": _label(rng)} for j in range(rng.randint(1, 4))]
        parts.append(part)
    ids = [p["id"] for p in parts] + [c["id"] for p in parts for c in p.get("parts", [])]
    links = [{"from": rng.choice(ids), "to": rng.choice(ids), "label": _label(rng, 1, 3) if rng.random() < 0.5 else "",
              "kind": rng.choice(["arrow", "flow", "line", "dashed", "both"])} for _ in range(rng.randint(0, 7))]
    beats = [f"b{n}" for n in range(1, rng.randint(2, 5))]
    steps = [{"do": rng.choice(["show", "draw", "flow", "send", "highlight", "count", "grow", "next", "become",
                                "mark", "zoom"]),
              "on": rng.choice(ids + [f"{l['from']}>{l['to']}" for l in links]),
              "at": rng.choice(WORDS), "beat": rng.choice(beats)} for _ in range(rng.randint(0, 10))]
    return {"scene": {"title": _label(rng, 2, 10), "parts": parts, "links": links, "steps": steps,
                      "layout": rng.choice(["row", "column", "grid", "flow", "cycle", "hub", "compare", "stack", "x"]),
                      "sides": ["Before", "After"], "takeaway": _label(rng, 3, 12) if rng.random() < 0.5 else ""}}, beats


class SceneProgramTests(unittest.TestCase):
    def test_example_compiles_cleanly(self):
        plan = compile_scene_program(PROGRAM_EXAMPLE, [{"id": "b1", "text": "users send requests"},
                                                       {"id": "b2", "text": "the least busy server is served"}])
        self.assertEqual(plan["_storyboard"]["compiler"], COMPILER_NAME)
        self.assertTrue(plan["_storyboard"]["compiler"].startswith("scene_kit"))
        self.assertEqual(plan["source"], "semantic_storyboard")
        self.assertEqual(plan["_storyboard"]["alignment"]["overlaps"], 0)
        self.assertEqual(plan["_storyboard"]["alignment"]["out_of_bounds"], 0)
        self.assertTrue({a["beat_id"] for a in plan["animations"] if "beat_id" in a} <= {"b1", "b2"})
        self.assertTrue(any(a["a"] == "flow" for a in plan["animations"]))
        self.assertTrue(any(a["a"] == "glide" for a in plan["animations"]))
        self.assertIn("{\"scene\"", SCENE_PROGRAM_PROMPT)

    def test_sanitizer_is_data_only(self):
        raw = {"scene": {"parts": [{"id": "a", "label": "<script>alert(1)</script>", "x": 9999, "y": -50,
                                    "onclick": "evil()"}, "junk", {"kind": "rocket", "label": "B"}],
                         "links": [{"from": "a", "to": "missing"}], "steps": [{"do": "explode", "on": "a"}]}}
        prog = sanitize_program(raw)
        self.assertEqual(len(prog["parts"]), 2)
        self.assertNotIn("x", prog["parts"][0])
        self.assertEqual(prog["links"], [])
        self.assertEqual(prog["steps"], [])
        plan = compile_scene_program(raw)
        self.assertTrue(plan)
        self.assertEqual(plan["_storyboard"]["coordinate_fields_from_llm"], 0)
        self.assertFalse(sanitize_program({"scene": {"parts": []}}))
        self.assertFalse(has_scene_program({"scene": "not a dict"}))
        self.assertEqual(compile_scene_program(None), {})

    def test_picture_only_program_counts_when_its_picture_is_offered(self):
        # A scene that is just the offered drawing used to read as "missing
        # scene program": the check ran without the offered candidates.
        plan = {"scene": {"layout": "center", "parts": [
            {"id": "pic", "kind": "media", "use": "d1", "label": "GPS satellite",
             "callouts": [{"text": "solar panel"}]}]}}
        media = [{"id": "d1", "kind": "drawing", "source": "drawing", "title": "GPS satellite",
                  "labels": [], "credit": {}}]
        self.assertFalse(has_scene_program(plan))
        self.assertTrue(has_scene_program(plan, media))

    def test_random_programs_never_overlap_or_overflow(self):
        rng = random.Random(1234)
        rejected = 0
        for _ in range(250):
            raw, beats = random_program(rng)
            plan = compile_scene_program(raw, [{"id": b, "text": ""} for b in beats])
            if not plan:
                rejected += 1
                continue
            align = plan["_storyboard"]["alignment"]
            self.assertEqual((align["overlaps"], align["out_of_bounds"]), (0, 0), json.dumps(raw)[:400])
            self.assertLessEqual(len(plan["elements"]), ELEMENT_BUDGET)
            for element in plan["elements"]:
                if element["type"] == "text":
                    self.assertGreaterEqual(element["font_size"], 16)
            animated = {a["e"] for a in plan["animations"]}
            for i, element in enumerate(plan["elements"]):
                if element.get("owner_id") not in {"title", "bg", "sides", "divider"}:
                    self.assertIn(i, animated, element["id"])
        self.assertLess(rejected, 5)

    def test_rect_and_text_bounds_inside_canvas(self):
        from visual_engine import element_bounds_raw
        rng = random.Random(99)
        for _ in range(60):
            raw, beats = random_program(rng)
            plan = compile_scene_program(raw, [{"id": b, "text": ""} for b in beats])
            for element in plan.get("elements", []):
                if element["type"] in {"rect", "circle"} and element.get("owner_id") != "bg":
                    box = element_bounds_raw(element)
                    if box:
                        x0, y0, x1, y1 = box if len(box) == 4 else (0, 0, 0, 0)
                        self.assertGreaterEqual(x0, CANVAS_SAFE[0] - 2)
                        self.assertLessEqual(x1, CANVAS_SAFE[2] + 2)

    def test_words_and_beats_anchor_entrances(self):
        raw = {"scene": {"layout": "row", "parts": [{"id": "sun", "label": "Sunlight"}, {"id": "leaf", "label": "Leaf"},
                                                    {"id": "sugar", "label": "Sugar"}],
                         "links": [{"from": "sun", "to": "leaf"}, {"from": "leaf", "to": "sugar"}], "steps": []}}
        beats = [{"id": "b1", "text": "Sunlight hits the leaf."}, {"id": "b2", "text": "It makes sugar."}]
        plan = compile_scene_program(raw, beats)
        by_owner = {}
        for a in plan["animations"]:
            owner = plan["elements"][a["e"]].get("owner_id")
            by_owner.setdefault(owner, set()).add(a.get("beat_id"))
        self.assertEqual(by_owner["sun"], {"b1"})
        self.assertEqual(by_owner["sugar"], {"b2"})
        sugar_words = [a.get("w") for a in plan["animations"] if plan["elements"][a["e"]].get("owner_id") == "sugar"]
        self.assertIn(["sugar"], sugar_words)

    def test_links_never_start_before_their_endpoints(self):
        import animated_scene
        raw = {"scene": {"layout": "row", "parts": [{"id": "a", "label": "Values"}, {"id": "b", "label": "Output"}],
                         "links": [{"from": "a", "to": "b"}], "steps": [{"do": "show", "on": "a", "beat": "b1"}]}}
        beats = [{"id": "b1", "text": "Values are summed into the output"}]
        plan = compile_scene_program(raw, beats)
        anims = animated_scene.parse_animations_from_plan(plan, 6.0)
        for a in anims:
            a["_beat_start_fraction"], a["_beat_end_fraction"] = 0.0, 1.0
        words = [{"word": w, "start": i * 0.9, "end": i * 0.9 + 0.5}
                 for i, w in enumerate("Values are summed into the output".split())]
        aligned = animated_scene.narrate_align_animations(anims, 6.0, beats[0]["text"], words)
        owner = lambda a: plan["elements"][a["e"]].get("owner_id", "")  # noqa: E731
        output_start = min(a["t"] for a in aligned if owner(a) == "b")
        link_start = min(a["t"] for a in aligned if owner(a).startswith("link:"))
        self.assertGreaterEqual(link_start, output_start)
        self.assertLess(min(a["t"] for a in aligned), 0.5)   # never an empty opening

    def test_style_only_notes_are_dropped(self):
        prog = sanitize_program({"scene": {"parts": [{"id": "a", "label": "Encryption", "note": "glowing"},
                                                     {"id": "b", "label": "Key", "note": "kept secret"}]}})
        self.assertEqual([p["note"] for p in prog["parts"]], ["", "kept secret"])

    def test_unsourced_numbers_never_reach_the_screen(self):
        raw = {"scene": {"layout": "row", "parts": [
            {"id": "c", "kind": "chart", "type": "line", "label": "Capability growth", "values": [1, 2, 3, 4, 5],
             "labels": ["1", "2", "3", "4", "5"], "unit": "x"},
            {"id": "t", "kind": "timeline", "events": [{"when": "1960", "label": "Calculator"},
                                                       {"when": "2020", "label": "Chatbot"}]},
            {"id": "v", "kind": "value", "value": "7.2", "label": "Perplexity"},
            {"id": "b", "label": "Score 0.5", "note": "about 40% better"}]}}
        beats = [{"id": "b1", "text": "Capability grows faster and faster, an explosion of skill since 2020."}]
        plan = compile_scene_program(raw, beats)
        texts = " ".join(e["text"] if isinstance(e.get("text"), str) else " ".join(map(str, e.get("text") or []))
                         for e in plan["elements"] if e["type"] == "text")
        for bad in ("1960", "7.2", "0.5", "40%", "5x"):
            self.assertNotIn(bad, texts)
        self.assertIn("2020", texts)                  # stated in the narration
        chart = next(p for p in plan["scene_program"]["parts"] if p["id"] == "c")
        self.assertTrue(chart["qualitative"])
        v = chart["values"]                           # narrated shape: accelerating
        self.assertTrue(all(v[i + 2] - v[i + 1] > v[i + 1] - v[i] for i in range(len(v) - 2)))
        self.assertGreater(plan["_storyboard"]["unsourced_numbers_removed"], 0)

    def test_drawing_words_are_filtered_from_every_label(self):
        prog = sanitize_program({"scene": {"title": "Risk icons", "parts": [
            {"id": "g", "kind": "group", "label": "Icons", "parts": [{"id": "x", "label": "Economy"}]},
            {"id": "a", "label": "Leadership badge"}, {"id": "z", "label": "Glowing icon"}]}})
        self.assertEqual(prog["parts"][0]["label"], "")
        self.assertEqual(prog["parts"][1]["label"], "Leadership")
        self.assertEqual(len(prog["parts"]), 2)       # a label made only of drawing words is no part
        self.assertEqual(prog["title"], "Risk")

    def test_code_written_in_a_card_becomes_code(self):
        prog = sanitize_program({"scene": {"parts": [{"id": "a", "label": "initial_score = 0.5",
                                                      "note": "while improvement:", "shape": "screen"}]}})
        self.assertEqual(prog["parts"][0]["kind"], "code")
        self.assertEqual(prog["parts"][0]["lines"], ["initial_score = 0.5", "while improvement:"])

    def test_no_scale_oscillation_and_every_beat_moves(self):
        raw = {"scene": {"layout": "column", "parts": [
            {"id": "s", "label": "Singularity", "note": "AI surpasses humans"},
            {"id": "e", "label": "Intelligence explosion"}, {"id": "r", "label": "Recursive improvement"}],
            "steps": [{"do": "show", "on": "s", "beat": "b1"}, {"do": "highlight", "on": "e", "beat": "b1"},
                      {"do": "zoom", "on": "r", "beat": "b1"}]}}
        beats = [{"id": f"b{i}", "text": text} for i, text in enumerate([
            "The singularity is the moment AI surpasses humans at almost everything we do every day.",
            "Then an intelligence explosion could follow, each system designing a smarter successor quickly.",
            "That recursive improvement loop is the engine, and it may not stop on its own once it starts."], 1)]
        plan = compile_scene_program(raw, beats)
        kinds = {a["a"] for a in plan["animations"]}
        self.assertFalse(kinds & {"pulse", "breathe", "zoom"})
        beats_with_motion = {a.get("beat_id") or a.get("_beat_id") for a in plan["animations"]}
        self.assertTrue({"b1", "b2", "b3"} <= beats_with_motion)

    def test_fallback_plan_from_contract(self):
        from visual_quality import semantic_fallback_plan
        contract = {"claim": "Rate hikes slow spending", "required_entities": ["Interest rate", "Loans", "Spending"],
                    "state_facts": ["borrowing costs more"]}
        beats = [{"id": "b1", "text": "x"}, {"id": "b2", "text": "y"}]
        plan = semantic_fallback_plan("", contract, beats)
        self.assertEqual(plan["source"], "semantic_fallback")
        self.assertTrue(plan["_storyboard"]["compiler"].startswith("scene_kit"))
        self.assertEqual(plan["_storyboard"]["alignment"]["overlaps"], 0)
        self.assertTrue(semantic_fallback_plan("Plants make food from light. Then they grow.")["elements"])

    def test_dense_scene_shrinks_then_falls_back_to_other_layouts(self):
        parts = [{"id": f"p{i}", "label": "A rather long label that keeps going", "note": "with an extra note line"}
                 for i in range(7)]
        prog = sanitize_program({"scene": {"layout": "row", "parts": parts,
                                           "links": [{"from": f"p{i}", "to": f"p{i + 1}", "label": "then next"} for i in range(6)]}})
        comp, tried = _solve(prog)
        self.assertEqual(comp.violations["overlaps"] + comp.violations["out_of_bounds"], 0)
        self.assertNotEqual(comp.layout, "row")


if __name__ == "__main__":
    unittest.main()


def test_multi_series_chart_draws_the_subject_series_in_the_narrated_shape():
    raw = {"scene": {"title": "Simple vs compound", "parts": [
        {"id": "g", "kind": "chart", "type": "line", "values": [[0, 1, 2, 3], [0, 1, 2, 4]],
         "labels": ["Simple Interest", "Compound Interest"], "unit": "%"}],
        "steps": [{"do": "show", "on": "g"}, {"do": "grow", "on": "g"}]}}
    beats = [{"id": "b1", "text": "Compound interest accelerates; it grows faster and faster."}]
    prog = compile_scene_program(raw, beats)["scene_program"]
    chart = next(p for p in prog["parts"] if p["kind"] == "chart")
    assert len(chart["values"]) == 4 and chart.get("qualitative")
    v = chart["values"]
    assert v[3] - v[2] > v[1] - v[0] > 0          # accelerating, not a straight line
    assert chart["label"] == "Compound Interest"


def test_invented_table_column_is_dropped_not_left_blank():
    raw = {"scene": {"title": "Balance grows", "parts": [
        {"id": "t", "kind": "table", "rows": [["Year", "Balance"], ["one", "1000"], ["two", "1100"]]}],
        "steps": [{"do": "show", "on": "t"}]}}
    beats = [{"id": "b1", "text": "Each year the balance grows a little more than the year before."}]
    prog = compile_scene_program(raw, beats)["scene_program"]
    table = next(p for p in prog["parts"] if p["kind"] == "table")
    assert table["rows"] == [["Year"], ["one"], ["two"]]
