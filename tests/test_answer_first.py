"""Answer writer, storyboard and answer-first pipeline (no network: the
model is a scripted fake and narration is a silent WAV with even timings)."""

import json
import wave
from pathlib import Path

import pytest

import answer_pipeline as ap
import answer_writer as aw
import storyboard as sb

ANSWER = {
    "title": "Why compound interest grows faster",
    "direct_answer": "Compound interest pays interest on earlier interest, so the balance grows faster every year it is left alone.",
    "steps": [
        {"heading": "Interest is added", "explanation": "Each year the bank adds interest to the balance."},
        {"heading": "Interest earns interest", "explanation": "Next year the rate applies to the bigger balance."},
    ],
    "example": "Say you invest $1,000 at 10% a year. After 1 year you have $1,100 and after 2 years you have $1,210.",
    "numbers": ["$1,000 at 10% becomes $1,210 after 2 years"],
    "analogy": "It is like a snowball rolling downhill, picking up more snow the bigger it gets.",
    "misconception": "",
    "key_terms": [{"term": "Principal", "definition": "The money you first put in."}],
    "takeaways": ["Start early.", "Leave the interest in."],
}


def fake_call(responses):
    """call_json stand-in that validates each scripted response like the real one."""
    calls = []

    def call(system, payload, max_tokens, stage, job_id, validator, attempts, **kwargs):
        calls.append(stage)
        last = None
        for _ in range(attempts):
            if not responses.get(stage):
                raise RuntimeError(f"no scripted response for {stage}")
            data = responses[stage].pop(0)
            try:
                validator(data)
                return data
            except Exception as exc:  # noqa: BLE001 - mirrors director retries
                last = exc
        raise RuntimeError(f"{stage} failed: {last}")

    call.calls = calls
    return call


# ----------------------------------------------------------------------------
# answer_writer
# ----------------------------------------------------------------------------

def test_normalize_answer_names_every_missing_part():
    with pytest.raises(ValueError) as error:
        aw.normalize_answer({"title": "x", "direct_answer": "too short", "steps": [], "example": "there are no numbers anywhere in this example sentence, which is a long one about saving money",
                             "analogy": "", "key_terms": [], "takeaways": []}, aw.answer_limits(60))
    message = str(error.value)
    for part in ("direct_answer", "steps", "analogy", "key_terms", "takeaways"):
        assert part in message


def test_calculations_are_checked_deterministically():
    assert aw.evaluate_expression("1000 * (1 + 0.1) ^ 2") == pytest.approx(1210)
    assert aw.check_calculations([{"expression": "1000 * 1.1 ^ 2", "result": 1210}])[0]["result"] == pytest.approx(1210)
    with pytest.raises(ValueError, match="1,210.00"):
        aw.check_calculations([{"expression": "1000 * 1.1 ^ 2", "result": 1100}])
    with pytest.raises(ValueError):
        aw.evaluate_expression("__import__('os').system('true')")


DRAFT = dict(ANSWER, calculations=[{"expression": "1000*1.1^2", "result": 1210}])
ISSUE = {"type": "comparison", "severity": "major", "quote": "grows faster every year",
         "problem": "overstated", "fix": "grows by a larger amount each year"}
CLEAN = {"issues": [], "key_numbers": [{"index": 0, "verdict": "correct"}]}


def test_a_clean_review_keeps_the_draft_with_one_review():
    call = fake_call({"answer_draft": [DRAFT], "answer_review": [CLEAN]})
    answer = aw.write_answer("Why does compound interest grow faster?", "beginner", 60, call_json=call)
    assert call.calls == ["answer_draft", "answer_review"]
    assert answer["reviewed"] is True and answer["fact_check"]["complete"] is True
    assert answer["numbers"] == ANSWER["numbers"] and answer["issues_fixed"] == []
    assert answer["calculations"][0]["result"] == pytest.approx(1210)
    assert "## " in answer["markdown"] and "$1,210" in answer["markdown"]


def test_major_issues_are_revised_then_re_reviewed_once():
    revised = dict(DRAFT, direct_answer=DRAFT["direct_answer"].replace("grows faster every year",
                                                                       "grows by a larger amount each year"))
    call = fake_call({"answer_draft": [DRAFT], "answer_review": [{"issues": [ISSUE], "key_numbers": []}],
                      "answer_revise": [revised], "answer_review_again": [CLEAN]})
    answer = aw.write_answer("q", "beginner", 60, call_json=call)
    assert call.calls == ["answer_draft", "answer_review", "answer_revise", "answer_review_again"]
    assert "larger amount" in answer["direct_answer"]
    assert answer["fact_check"]["review_rounds"] == 2 and answer["fact_check"]["remaining"] == []
    assert answer["issues_fixed"] and answer["issues_fixed"][0].startswith("comparison:")
    assert answer["numbers"] == ANSWER["numbers"]  # judged correct on the re-review


def test_minor_issues_are_revised_without_a_re_review():
    minor = dict(ISSUE, severity="minor")
    call = fake_call({"answer_draft": [DRAFT], "answer_review": [{"issues": [minor], "key_numbers": []}],
                      "answer_revise": [DRAFT]})
    answer = aw.write_answer("q", "beginner", 60, call_json=call)
    assert call.calls == ["answer_draft", "answer_review", "answer_revise"]
    assert answer["numbers"] == []  # never judged correct, so not promoted


def test_wrong_arithmetic_is_rejected_in_the_draft():
    wrong = dict(ANSWER, calculations=[{"expression": "1000*1.1^2", "result": 1500}])
    call = fake_call({"answer_draft": [wrong, DRAFT], "answer_review": [CLEAN]})
    answer = aw.write_answer("q", "beginner", 60, call_json=call)
    assert answer["calculations"][0]["result"] == pytest.approx(1210)


def test_a_revision_may_not_add_unchecked_figures():
    invented = dict(DRAFT, direct_answer=DRAFT["direct_answer"] + " Banks paid 7.5% in 1981.")
    call = fake_call({"answer_draft": [DRAFT], "answer_review": [{"issues": [ISSUE], "key_numbers": []}],
                      "answer_revise": [invented, invented]})
    answer = aw.write_answer("q", "beginner", 60, call_json=call)
    # The failed revision keeps the draft and records the issue as unresolved.
    assert answer["title"] == ANSWER["title"] and "1981" not in answer["markdown"]
    assert answer["fact_check"]["complete"] is False and answer["fact_check"]["remaining"] == [ISSUE]
    assert "1981" in answer["fact_check"]["unresolved"]


def test_a_failed_review_keeps_the_draft_unreviewed():
    call = fake_call({"answer_draft": [DRAFT], "answer_review": [{"verdict": "fine"}, {"oops": 1}]})
    answer = aw.write_answer("q", "beginner", 60, call_json=call)
    assert answer["reviewed"] is False and answer["numbers"] == [] and "Key numbers" not in answer["markdown"]


def test_the_reviewer_is_a_separate_configurable_model(monkeypatch):
    import llm_provider

    monkeypatch.setenv("CEREBRAS_API_KEY", "test-key")
    monkeypatch.delenv("REVIEWER_PROVIDER", raising=False)
    monkeypatch.delenv("REVIEWER_MODEL", raising=False)
    config = llm_provider.reviewer_config()
    assert (config.provider, config.model) == ("cerebras", "qwen-3.8-27b")
    monkeypatch.setenv("REVIEWER_MODEL", "other-model")
    assert llm_provider.reviewer_config().model == "other-model"
    monkeypatch.setenv("REVIEWER_PROVIDER", "none")
    assert llm_provider.reviewer_config() is None


def test_review_issues_are_cleaned():
    review = aw.check_review({"issues": [ISSUE, {"quote": "x"}, dict(ISSUE, type="weird", severity="")],
                              "key_numbers": [{"index": 0, "verdict": "Correct"}, {"index": 9, "verdict": "correct"}]}, 1)
    assert [i["type"] for i in review["issues"]] == ["comparison", "fact"]
    assert review["issues"][1]["severity"] == "major" and review["verdicts"] == {0: "correct"}
    with pytest.raises(ValueError):
        aw.check_review({"issues": [{"quote": "x"}]}, 0)


def test_number_tokens_pick_out_specific_figures():
    assert aw.number_tokens("In June 2022 inflation peaked at 9.1%; a $200,000 loan at 4 % costs $8,000.") == \
        ["2022", "9.1", "200000", "4", "8000"]
    # Counting words, ordinals and digits inside names are not claims.
    assert aw.number_tokens("Two of 3 steps, the 2nd one, H2O, COVID‑19, AES-256") == []
    assert aw.number_tokens("8000.0 and 5.250") == ["8000", "5.25"]


def test_narration_may_not_add_numbers_the_answer_lacks():
    board = good_storyboard()
    board["scenes"][2]["narration"] += " Banks paid 7.5% in 1981."
    result = sb.check_storyboard(board, ANSWER, sb.scene_budget(56))
    assert any("1981, 7.5" in p for p in result["global_problems"])


def test_calculations_support_functions_and_scientific_notation():
    assert aw.evaluate_expression("exp(2.3)/(exp(2.3)+exp(1.8))") == pytest.approx(0.6225, abs=1e-3)
    with pytest.raises(ValueError, match="must use only"):
        aw.evaluate_expression("__import__('os')")
    assert aw.evaluate_expression("1e12 * 0.10") == pytest.approx(1e11)
    assert aw.evaluate_expression("2.5E-3 * 4") == pytest.approx(0.01)


# ----------------------------------------------------------------------------
# storyboard
# ----------------------------------------------------------------------------

def scene(title, narration, template, visual, covers):
    return {"title": title, "narration": narration, "template": template, "visual": visual, "covers": covers}


FILLER = (" This matters because the effect keeps growing every single year you wait and leave the money"
          " invested for the long run.")


def good_storyboard():
    return {"title": "Compound interest", "scenes": [
        scene("The answer", "Compound interest pays interest on earlier interest so the balance keeps growing faster." + FILLER,
              "keyterm", {"term": "Compound interest", "definition": "Interest on interest."}, ["answer"]),
        scene("How it works", "First [[interest is added]] to the balance, then [[interest earns interest]] the next year." + FILLER,
              "process", {"steps": [{"label": "Interest is added"}, {"label": "Interest earns interest"}]}, ["step:1", "step:2"]),
        scene("An example", "Start with [[$1,000]] at ten percent and after two years you hold [[$1,210]] in the account." + FILLER,
              "stat", {"stats": [{"value": "$1,000", "label": "$1,000"}, {"value": "$1,210", "label": "$1,210"}]}, ["example"]),
        scene("Remember", "Think of a snowball. Start early, leave the interest in, and let the [[principal]] grow." + FILLER,
              "keyterm", {"term": "Principal", "definition": "The money you first put in."}, ["analogy", "takeaways"]),
    ]}


def test_marks_are_stripped_and_unsaid_labels_found():
    assert sb.strip_marks("the [[ Nucleus ]] holds [[DNA]]") == "the Nucleus holds DNA"
    s = {"template": "process", "narration": "first evaporation then rain",
         "visual": {"steps": [{"label": "Evaporation"}, {"label": "Condensation"}, {"label": "Rain"}]}}
    assert sb.unsaid_labels(s) == ["Condensation"]


def test_unwrap_accepts_a_wrapped_storyboard():
    inner = {"scenes": [{"narration": "x", "template": "keyterm"}]}
    assert sb._unwrap({"storyboard": inner}) is inner
    assert sb._unwrap(inner) is inner
    with pytest.raises(ValueError):
        sb._shape_validator({"scenes": [{"narration": "x", "template": "pie"}]})


def test_repair_trims_unsaid_items_or_falls_back():
    s = {"title": "Water", "narration": "evaporation then condensation then rain falls down", "template": "process",
         "visual": {"steps": [{"label": "Evaporation"}, {"label": "Condensation"}, {"label": "Snow melts"}]}}
    repaired, kind = sb.repair_scene(s)
    assert kind == "trimmed" and [x["label"] for x in repaired["visual"]["steps"]] == ["Evaporation", "Condensation"]
    broken = dict(s, visual={"steps": []})
    repaired, kind = sb.repair_scene(broken)
    assert kind == "fallback" and repaired["template"] == "keyterm"


def test_build_storyboard_repairs_then_reports(monkeypatch):
    bad = good_storyboard()
    bad["scenes"][1]["narration"] = "First the bank adds money to the balance, then it grows again the next year." + FILLER
    relabelled = good_storyboard()
    relabelled["scenes"][1] = dict(bad["scenes"][1], visual={"steps": [{"label": "bank adds money"}, {"label": "grows again"}]})
    call = fake_call({"storyboard": [{"storyboard": bad}], "storyboard_repair": [relabelled]})
    result = sb.build_storyboard(ANSWER, "q", "beginner", 56, call_json=call)
    assert call.calls == ["storyboard", "storyboard_repair"]
    assert result["quality"]["first_pass_scenes_with_problems"] >= 1
    assert result["quality"]["repairs"] == []
    assert [s["visual"]["steps"][0]["label"] for s in result["scenes"][1:2]] == ["bank adds money"]
    assert [s["index"] for s in result["scenes"]] == list(range(len(result["scenes"])))
    assert all("marked_narration" not in s and "[[" not in s["narration"] for s in result["scenes"])


def test_an_unsaid_label_is_never_fixed_by_splicing_it_into_the_narration():
    bad = good_storyboard()
    natural = "First the bank adds money, then it grows again the next year." + FILLER
    bad["scenes"][1]["narration"] = natural
    spliced = good_storyboard()
    spliced["scenes"][1]["narration"] = ("First the bank adds money, interest is added, then it grows again, "
                                         "interest earns interest, the next year." + FILLER)
    call = fake_call({"storyboard": [bad], "storyboard_repair": [spliced, spliced]})
    result = sb.build_storyboard(ANSWER, "q", "beginner", 56, call_json=call)
    assert result["scenes"][1]["narration"] == natural
    assert {r["scene"] for r in result["quality"]["repairs"]} == {2}


def test_a_rewrite_for_length_never_splices_an_unsaid_label_into_a_sentence():
    # The scene has an unsaid label AND another problem (too short), so the model may rewrite its
    # narration; if the rewrite makes the unsaid label said it is a splice and the old narration stays.
    budget = sb.scene_budget(56)
    low = budget["scene_words_range"][0]
    natural = "First the bank adds money, then it grows again."
    assert len(natural.split()) < low
    bad = good_storyboard()
    bad["scenes"][1]["narration"] = natural
    before = sb.check_storyboard(bad, ANSWER, budget)
    kinds = before["scene_problems"][1]
    assert any(p.startswith(sb._LABEL_PROBLEM) for p in kinds) and len(kinds) > 1
    spliced = good_storyboard()
    spliced["scenes"][1]["narration"] = ("First the bank adds money, interest is added, then it grows again, "
                                         "interest earns interest." + FILLER)
    assert sb._pin_narration(spliced, before)["scenes"][1]["narration"] == natural
    honest = good_storyboard()
    honest["scenes"][1]["narration"] = "First the bank adds money to the balance, then it grows again the next year." + FILLER
    assert sb._pin_narration(honest, before)["scenes"][1]["narration"] == honest["scenes"][1]["narration"]


def test_prompts_ask_for_narration_first_and_no_markup():
    for prompt in (sb.STORYBOARD_SYSTEM_PROMPT, sb.REPAIR_SYSTEM_PROMPT, sb.SIMPLIFY_SYSTEM_PROMPT):
        assert "[[" not in prompt and "double square" not in prompt
        assert "narration" in prompt and "label" in prompt
    assert "never bent to fit" in sb.STORYBOARD_SYSTEM_PROMPT or "never bend" in sb.STORYBOARD_SYSTEM_PROMPT


def test_build_storyboard_keeps_best_and_marks_unsynced_when_repair_fails():
    bad = good_storyboard()
    bad["scenes"][1]["narration"] = "First the bank adds money to the balance, then it grows again the next year." + FILLER
    call = fake_call({"storyboard": [bad], "storyboard_repair": []})
    result = sb.build_storyboard(ANSWER, "q", "beginner", 56, call_json=call)
    kinds = {r["scene"]: r["kind"] for r in result["quality"]["repairs"]}
    assert kinds[2] in {"unsynced", "fallback", "trimmed"}


# ----------------------------------------------------------------------------
# answer_pipeline
# ----------------------------------------------------------------------------

def built_storyboard():
    call = fake_call({"storyboard": [good_storyboard()]})
    return sb.build_storyboard(ANSWER, "q", "beginner", 56, call_json=call)


def test_script_edits_are_validated_and_applied():
    board = built_storyboard()
    edited = ap.apply_script_edits(board, {"title": "New title", "scenes": [{"index": 0, "title": "Short answer"}]})
    assert edited["title"] == "New title" and edited["scenes"][0]["title"] == "Short answer"
    assert edited["scenes"][0]["edited"] is True and board["scenes"][0]["title"] == "The answer"
    for bad in ({"scenes": [{"index": 99, "title": "x"}]}, {"scenes": [{"index": 0, "title": ""}]},
                {"scenes": [{"index": 0, "narration": "too short"}]}, {"scenes": "nope"}, []):
        with pytest.raises(ValueError):
            ap.apply_script_edits(board, bad)


def test_quality_report_flags_fallbacks_and_unspoken_labels():
    board = built_storyboard()
    board["quality"]["repairs"] = [{"scene": 2, "kind": "fallback", "problems": []}]
    records = [{"index": i, "scene_id": i + 1, "template": s["template"], "cues_total": 2, "cues_said": 2 if i else 1,
                "cues_missed": [] if i else ["x"]} for i, s in enumerate(board["scenes"])]
    report = ap.quality_report(board, records)
    codes = {w["code"]: w["scene_ids"] for w in report["visual_warnings"]}
    assert codes == {"fallback_visual": [2], "visual_not_narrated": [1]}
    assert report["visual_narration_match"] == pytest.approx(7 / 8)


def _silent_wav(path: Path, seconds: float) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(24000)
        out.writeframes(b"\x00\x00" * int(24000 * seconds))


def test_run_renders_every_scene_in_order_with_word_timed_transcript(tmp_path, monkeypatch):
    import tts_engine
    import word_timing

    def fake_synthesize(text, wav, job_id=None):
        words = text.split()
        _silent_wav(Path(wav), 0.3 * len(words) + 0.4)
        spans = [{"word": w, "start": 0.2 + 0.3 * i, "end": 0.45 + 0.3 * i} for i, w in enumerate(words)]
        Path(str(wav)[:-4] + ".words.json").write_text(json.dumps({"source": "kokoro_durations", "words": spans}))

    monkeypatch.setattr(tts_engine, "synthesize", fake_synthesize)
    assert word_timing.read_timings  # the pipeline reads the sidecar through word_timing
    board = built_storyboard()
    events = []
    hooks = ap.Hooks(script_ready=lambda s: events.append("script"),
                     scene_ready=lambda i, info: events.append(("scene", i)),
                     review=lambda s: ap.apply_script_edits(s, {"scenes": [{"index": 3, "title": "Remember this"}]}))
    result = ap.run({"prompt": "q", "duration_seconds": 56, "style": "clean"}, job_id="testjob00001",
                    job_dir=tmp_path / "work", output_dir=tmp_path / "out", captions=True, hooks=hooks,
                    planned={"answer": dict(ANSWER, markdown="m"), "storyboard": board})
    assert events[0] == "script" and sorted(e[1] for e in events[1:]) == [0, 1, 2, 3]
    assert result["final_path"].is_file() and result["final_duration_seconds"] > 10
    assert result["storyboard"]["scenes"][3]["title"] == "Remember this"
    assert result["report"]["visual_narration_match"] == 1.0
    starts = [r["start_seconds"] for r in result["scenes"]]
    assert starts == sorted(starts) and starts[0] == 0
    transcript = ap.transcript(result["scenes"])
    assert [t["scene_index"] for t in transcript] == [0, 1, 2, 3]
    assert transcript[1]["words"][0]["s"] >= transcript[1]["start_seconds"]
    assert all("[[" not in w["w"] for t in transcript for w in t["words"])


@pytest.fixture
def fake_tts(monkeypatch):
    import tts_engine

    def fake_synthesize(text, wav, job_id=None):
        words = text.split()
        _silent_wav(Path(wav), 0.3 * len(words) + 0.4)
        spans = [{"word": w, "start": 0.2 + 0.3 * i, "end": 0.45 + 0.3 * i} for i, w in enumerate(words)]
        Path(str(wav)[:-4] + ".words.json").write_text(json.dumps({"source": "kokoro_durations", "words": spans}))

    monkeypatch.setattr(tts_engine, "synthesize", fake_synthesize)


def test_full_job_publishes_answer_scenes_and_transcript(tmp_path, monkeypatch, fake_tts):
    import app as app_module

    job_id = "feedfeed0001"
    monkeypatch.setattr(app_module.supabase_store, "enabled", False)
    monkeypatch.setattr(app_module, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(app_module, "resolve_backend", lambda: "kokoro")
    call = fake_call({"answer_draft": [ANSWER], "answer_review": [{"issues": []}], "storyboard": [good_storyboard()]})
    import director
    monkeypatch.setattr(director, "_call_json", call)
    published = []
    monkeypatch.setattr(app_module, "_publish_completed_video",
                        lambda jid, payload, manifest, **done: published.append((manifest, done)))
    with app_module._jobs_lock:
        app_module._jobs[job_id] = {"status": "running", "scenes": []}
    app_module._run_answer_video_job(job_id, {"prompt": "Why does compound interest grow faster?",
                                              "duration_seconds": 56, "audience": "beginner", "style": "clean"})
    job = app_module._get_job(job_id)
    assert job.get("status") != "failed", job.get("error")
    manifest, done = published[0]
    assert manifest["pipeline"] == "answer_first" and manifest["answer"]["title"] == ANSWER["title"]
    assert [s["index"] for s in manifest["plan"]["scenes"]] == [0, 1, 2, 3]
    assert len(manifest["transcript"]) == 4 and manifest["takeaways"] == ANSWER["takeaways"]
    assert manifest["quality"]["visual_warnings"] == []
    assert manifest["timings"]["first_outline_seconds"] <= manifest["timings"]["script_ready_seconds"]
    assert job["script"]["answer"]["direct_answer"] == ANSWER["direct_answer"]
    assert [s["status"] for s in job["scenes"]] == ["done"] * 4
    assert job["scenes"][0]["video_url"] == f"/segments/{job_id}/scene_001/segment.mp4"
    assert done["final_duration_seconds"] > 10

    # Explain scene 2 more simply: only that scene changes, the video is rebuilt.
    simpler = {"title": "Interest on interest", "narration": "Each year the bank pays you a little extra. Then "
               "[[interest earns interest]] because the extra money also gets paid. So [[the pile grows faster]] each year." + FILLER,
               "template": "process", "visual": {"steps": [{"label": "interest earns interest"}, {"label": "the pile grows faster"}]},
               "covers": ["step:2"]}
    before = (tmp_path / "work" / job_id / "segments" / "scene_001" / "segment.mp4").stat().st_mtime_ns
    redo_call = fake_call({"scene_simplify": [simpler]})
    updated = ap.redo_scene(manifest, 1, job_id=job_id, job_dir=tmp_path / "work" / job_id,
                            output_dir=tmp_path / "out" / job_id, call_json=redo_call)
    assert updated["plan"]["scenes"][1]["title"] == "Interest on interest" and updated["plan"]["scenes"][1]["simplified"]
    assert updated["plan"]["scenes"][0] == manifest["plan"]["scenes"][0]
    assert (tmp_path / "work" / job_id / "segments" / "scene_001" / "segment.mp4").stat().st_mtime_ns == before
    assert updated["transcript"][1]["words"][0]["w"] == "Each"
    assert updated["scene_redos"][0]["scene_index"] == 1
    on_disk = json.loads((tmp_path / "out" / job_id / "manifest.json").read_text())
    assert on_disk["final_duration_seconds"] == updated["final_duration_seconds"] > 10


# ----------------------------------------------------------------------------
# Length: each scene keeps its share of the requested duration
# ----------------------------------------------------------------------------

def test_allowances_split_the_requested_length_by_speaking_time():
    scenes = [{"narration": "one two three four"}, {"narration": "one two three four five six seven eight"}]
    allowed = ap.with_allowances(scenes, 13.2)
    assert sum(s["allow_seconds"] for s in allowed) == pytest.approx(12.0)  # 13.2 s minus two 0.6 s holds
    assert allowed[1]["allow_seconds"] > allowed[0]["allow_seconds"]


def test_storyboard_length_is_checked_by_estimated_speaking_time():
    budget = sb.scene_budget(56)
    board = good_storyboard()
    assert not any("must run" in p for p in sb.check_storyboard(board, ANSWER, budget)["global_problems"])
    long = good_storyboard()
    for scene in long["scenes"]:
        scene["narration"] += FILLER * 2
    problems = sb.check_storyboard(long, ANSWER, budget)["global_problems"]
    assert any("must run" in p and "cut about" in p for p in problems)


def test_a_scene_off_its_allowance_is_paced_within_a_natural_range(tmp_path, fake_tts):
    scene = {"title": "T", "template": "keyterm", "visual": {"term": "balance", "definition": "d"},
             "narration": " ".join(["the balance grows"] * 10), "allow_seconds": 9.0}
    wav = tmp_path / "narration.wav"
    voice = ap.narrate(scene["narration"], wav, job_id="j")
    paced = ap._fit_pace(scene, voice, wav)
    tempo = scene["length_fit"]["tempo"]
    assert scene["length_fit"]["result"] == "paced" and 1 < tempo <= ap.PACE_MAX
    assert paced["seconds"] == pytest.approx(voice["seconds"] / tempo, rel=0.03)
    assert paced["words"][-1]["end"] == pytest.approx(voice["words"][-1]["end"] / tempo, abs=0.01)
    assert scene["narration"] == " ".join(["the balance grows"] * 10)  # never rewritten
    # Far off: the pace changes by at most the natural range.
    far = dict(scene, allow_seconds=1.0)
    ap._fit_pace(far, paced, wav)
    assert far["length_fit"]["tempo"] == ap.PACE_MAX
    # Within the allowance nothing changes; an owner-edited scene keeps its pace.
    within = dict(scene, allow_seconds=paced["seconds"])
    assert ap._fit_pace(within, paced, wav) is paced
    edited = dict(scene, edited=True, allow_seconds=1.0)
    assert ap._fit_pace(edited, paced, wav) is paced


def test_repair_salvages_drawable_data_before_any_fallback():
    s = {"title": "HTTPS", "narration": "HTTPS means the URL and the cookies are encrypted.", "template": "keyterm",
         "visual": {"term": "HTTPS", "definition": "HTTP inside TLS.", "symbols": [{"symbol": "URL", "label": "the URL"}]}}
    repaired, kind = sb.repair_scene(s)
    assert repaired["template"] == "keyterm" and repaired["visual"]["symbols"] == [] and kind == "trimmed"
    long_detail = {"title": "Steps", "narration": "first evaporation then condensation", "template": "process",
                   "visual": {"steps": [{"label": "evaporation", "detail": "word " * 40}, {"label": "condensation"}]}}
    repaired, kind = sb.repair_scene(long_detail)
    assert kind == "trimmed" and repaired["visual"]["steps"][0]["detail"].endswith("…")


def test_unsaid_comparison_points_and_symbols_are_trimmed():
    s = {"title": "Drill", "template": "comparison",
         "narration": "A drill uses a simulated alarm while a real fire brings an actual alarm and real flames.",
         "visual": {"left": {"title": "Drill", "points": [{"label": "simulated alarm"}, {"label": "firefighters train"}]},
                    "right": {"title": "Fire", "points": [{"label": "actual alarm"}]}}}
    repaired, kind = sb.repair_scene(s)
    assert kind == "trimmed" and [p["label"] for p in repaired["visual"]["left"]["points"]] == ["simulated alarm"]
    words = [{"word": w} for w in "the immune cells—learn fast; the antigen—dead or weakened".split()]
    from word_timing import find_phrase
    assert find_phrase(words, "immune cells") == 1 and find_phrase(words, "antigen") == 5


def test_one_template_may_not_fill_most_of_the_video():
    assert sb.template_overuse([{"template": "process"}] * 3) == ""
    scenes = [{"template": "process"}] * 5 + [{"template": "chart"}, {"template": "comparison"}, {"template": "parts"}]
    assert "template process is used in 5 of 8 scenes (at most 3)" in sb.template_overuse(scenes)
    assert sb.template_overuse([{"template": "process"}] * 3 + [{"template": "chart"}] * 3 + [{"template": "stat"}] * 2) == ""


def test_example_values_are_not_promoted_and_unused_calculations_are_dropped():
    extra = dict(DRAFT, calculations=DRAFT["calculations"] + [{"expression": "2 + 2", "result": 4}])
    review = {"issues": [], "key_numbers": [{"index": 0, "verdict": "example"}]}
    answer = aw.write_answer("q", "beginner", 60, call_json=fake_call({"answer_draft": [extra], "answer_review": [review]}))
    assert answer["numbers"] == []
    assert [c["expression"] for c in answer["calculations"]] == ["1000*1.1^2"]
