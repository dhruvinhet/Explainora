"""Answer-first API: script review, interactive video fields, scene redo,
scene questions, feedback and the admin feedback view (local mode)."""

import json
import threading

import pytest

import app as app_module
import answer_pipeline as ap

JOB_ID = "abcabcabc123"


@pytest.fixture(autouse=True)
def local_mode(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module.supabase_store, "enabled", False)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path / "out")
    monkeypatch.setattr(app_module, "WORK_DIR", tmp_path / "work")
    app_module._local_redos.clear()
    app_module._local_feedback.clear()
    yield
    with app_module._jobs_lock:
        app_module._jobs.pop(JOB_ID, None)


def _manifest(pipeline="answer_first"):
    scenes = [{"id": i + 1, "index": i, "title": f"Scene {i + 1}", "narration": f"Narration number {i + 1} here.",
               "template": "keyterm", "visual": {"term": "Term", "definition": "Meaning."}} for i in range(3)]
    return {
        "pipeline": pipeline,
        "request": {"prompt": "Why?", "target_duration_seconds": 40, "audience": "beginner", "style": "clean"},
        "plan": {"title": "Why", "scenes": scenes},
        "segments": [{"scene_id": i + 1, "duration_seconds": 5.0} for i in range(3)],
        "answer": {"title": "Why", "direct_answer": "Because.", "markdown": "## Why\nBecause."},
        "takeaways": ["One.", "Two."],
        "transcript": [{"scene_index": 0, "title": "Scene 1", "start_seconds": 0, "words": [{"w": "Narration", "s": 0.1, "e": 0.4}]}],
        "final_duration_seconds": 15.0,
    }


def _write_manifest(manifest):
    out = app_module.OUTPUT_DIR / JOB_ID
    out.mkdir(parents=True, exist_ok=True)
    (out / "final.mp4").write_bytes(b"x")
    (out / "manifest.json").write_text(json.dumps(manifest))


client = app_module.app.test_client


# ---- script review -----------------------------------------------------------

def _waiting_job(**extra):
    board = {"title": "Why", "budget": {"scene_words_range": [5, 40]},
             "scenes": [{"index": 0, "title": "Answer", "narration": "A short narration with enough words.", "template": "keyterm"}]}
    with app_module._jobs_lock:
        app_module._jobs[JOB_ID] = {"status": "running", "stage": "review",
                                    "script": {"answer": {}, "storyboard": board, "awaiting_review": True}, **extra}


def test_script_approval_with_edits_is_stored_once():
    _waiting_job()
    edits = {"scenes": [{"index": 0, "title": "The answer"}]}
    response = client().post(f"/api/jobs/{JOB_ID}/script", json={"edits": edits})
    assert response.status_code == 200
    assert app_module._jobs[JOB_ID]["script_review"]["edits"] == edits
    assert client().post(f"/api/jobs/{JOB_ID}/script", json={}).status_code == 409


def test_bad_script_edits_are_rejected():
    _waiting_job()
    response = client().post(f"/api/jobs/{JOB_ID}/script", json={"edits": {"scenes": [{"index": 5, "title": "x"}]}})
    assert response.status_code == 400 and "does not exist" in response.get_json()["error"]
    assert "script_review" not in app_module._jobs[JOB_ID]


def test_script_approval_needs_a_waiting_job():
    _waiting_job(stage="rendering")
    assert client().post(f"/api/jobs/{JOB_ID}/script", json={}).status_code == 409


def test_review_wait_applies_approved_edits(monkeypatch):
    monkeypatch.setattr(app_module, "REVIEW_WAIT_SECONDS", 30)
    with app_module._jobs_lock:
        app_module._jobs[JOB_ID] = {"status": "running"}
    board = {"title": "Why", "budget": {"scene_words_range": [5, 40]},
             "scenes": [{"title": "Answer", "narration": "A short narration with enough words.", "template": "keyterm"}]}

    def approve():
        with app_module._jobs_lock:
            app_module._jobs[JOB_ID]["script_review"] = {"approved": True, "edits": {"title": "Edited"}}

    threading.Timer(0.2, approve).start()
    result = app_module._await_script_review(JOB_ID, {"title": "Why"}, board)
    assert result["title"] == "Edited"
    assert app_module._jobs[JOB_ID]["script"]["awaiting_review"] is True


def test_review_wait_continues_unchanged_after_the_deadline(monkeypatch):
    monkeypatch.setattr(app_module, "REVIEW_WAIT_SECONDS", 0)
    with app_module._jobs_lock:
        app_module._jobs[JOB_ID] = {"status": "running"}
    board = {"title": "Why", "scenes": []}
    assert app_module._await_script_review(JOB_ID, {}, board) is board


def test_video_request_accepts_review_flag():
    with app_module.app.app_context():
        fields, error = app_module._validated_video_request({"prompt": "Explain tides", "duration_seconds": 60, "review": True})
        assert error is None and fields["review"] is True
        _, error = app_module._validated_video_request({"prompt": "Explain tides", "duration_seconds": 60, "review": "maybe"})
        assert error is not None


# ---- interactive detail --------------------------------------------------------

def test_detail_carries_answer_takeaways_transcript_and_feedback():
    _write_manifest(_manifest())
    client().post(f"/api/videos/{JOB_ID}/feedback", json={"rating": -1, "unclear": "Scene 2 was fast"})
    body = client().get(f"/api/videos/{JOB_ID}").get_json()
    assert body["interactive"] is True
    assert body["answer"]["markdown"].startswith("## Why")
    assert body["takeaways"] == ["One.", "Two."]
    assert body["transcript"][0]["words"][0]["w"] == "Narration"
    assert body["sceneRedo"] == {"limit": 3}
    assert body["feedback"] == {"rating": -1, "unclear": "Scene 2 was fast"}


def test_legacy_video_is_not_interactive():
    _write_manifest(_manifest(pipeline=None))
    body = client().get(f"/api/videos/{JOB_ID}").get_json()
    assert body["interactive"] is False and body["feedback"] is None
    assert client().post(f"/api/videos/{JOB_ID}/scenes/0/simplify").status_code == 409


# ---- feedback ------------------------------------------------------------------

@pytest.mark.parametrize("body", [{"rating": 0}, {"rating": True}, {"rating": 1, "unclear": 5},
                                  {"rating": 1, "unclear": "x" * 1001}])
def test_feedback_validation(body):
    _write_manifest(_manifest())
    assert client().post(f"/api/videos/{JOB_ID}/feedback", json=body).status_code == 400


def test_feedback_for_a_missing_video_is_404():
    assert client().post(f"/api/videos/{JOB_ID}/feedback", json={"rating": 1}).status_code == 404


def test_admin_feedback_is_gated_and_summarised(monkeypatch):
    _write_manifest(_manifest())
    client().post(f"/api/videos/{JOB_ID}/feedback", json={"rating": 1})
    monkeypatch.setenv("ALLOW_LOCAL_DEBUG_ENDPOINTS", "0")
    assert client().get("/api/admin/feedback").status_code == 404
    monkeypatch.setenv("ALLOW_LOCAL_DEBUG_ENDPOINTS", "1")
    body = client().get("/api/admin/feedback").get_json()
    assert body["summary"] == {"total": 1, "up": 1, "down": 0, "withNotes": 0}
    assert body["items"][0]["videoId"] == JOB_ID


# ---- scene redo ----------------------------------------------------------------

def test_scene_redo_runs_and_counts_toward_the_limit(monkeypatch):
    _write_manifest(_manifest())
    ran = []

    def fake_redo(manifest, scene_index, **kwargs):
        ran.append(scene_index)
        return dict(manifest, segments=manifest["segments"])

    monkeypatch.setattr(ap, "redo_scene", fake_redo)
    for attempt in range(3):
        response = client().post(f"/api/videos/{JOB_ID}/scenes/1/simplify")
        assert response.status_code == 202, response.get_json()
        assert response.get_json()["remaining"] == 2 - attempt
        for _ in range(100):
            if all(r["status"] != "running" for r in app_module._local_redos.values()):
                break
            threading.Event().wait(0.02)
    assert ran == [1, 1, 1]
    assert client().post(f"/api/videos/{JOB_ID}/scenes/1/simplify").status_code == 429
    redos = client().get(f"/api/videos/{JOB_ID}/redos").get_json()
    assert [r["status"] for r in redos["redos"]] == ["completed"] * 3 and redos["limit"] == 3


def test_failed_redo_is_not_counted(monkeypatch):
    _write_manifest(_manifest())

    def broken(*args, **kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(ap, "redo_scene", broken)
    assert client().post(f"/api/videos/{JOB_ID}/scenes/0/simplify").status_code == 202
    for _ in range(100):
        if all(r["status"] != "running" for r in app_module._local_redos.values()):
            break
        threading.Event().wait(0.02)
    redo = next(iter(app_module._local_redos.values()))
    assert redo["status"] == "failed" and "model unavailable" in redo["error_message"]
    assert client().post(f"/api/videos/{JOB_ID}/scenes/0/simplify").get_json()["remaining"] == 2


def test_redo_of_a_missing_scene_is_404():
    _write_manifest(_manifest())
    assert client().post(f"/api/videos/{JOB_ID}/scenes/9/simplify").status_code == 404


# ---- ask about this scene -------------------------------------------------------

def test_scene_question_uses_the_scene_context(monkeypatch):
    _write_manifest(_manifest())
    seen = {}

    def fake_call(system, payload, max_tokens, stage, job_id, validator, attempts):
        seen.update(payload)
        reply = {"reply": "It means this."}
        validator(reply)
        return reply

    import director
    monkeypatch.setattr(director, "_call_json", fake_call)
    response = client().post(f"/api/videos/{JOB_ID}/ask", json={"scene_index": 1, "question": "What does it mean?"})
    assert response.status_code == 200 and response.get_json()["reply"] == "It means this."
    assert seen["scene"]["title"] == "Scene 2" and seen["question"] == "What does it mean?"
    assert seen["written_answer"].startswith("## Why")


@pytest.mark.parametrize("body", [{"scene_index": 0, "question": ""}, {"question": "hi"},
                                  {"scene_index": 0, "question": "x" * 501}])
def test_scene_question_validation(body):
    _write_manifest(_manifest())
    assert client().post(f"/api/videos/{JOB_ID}/ask", json=body).status_code == 400
