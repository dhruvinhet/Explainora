"""Inline renders must own their durable job row exactly once."""
from types import SimpleNamespace

import app as app_module
from supabase_store import SupabaseStore

USER_ID = "11111111-1111-1111-1111-111111111111"


class _Query:
    def __init__(self, recorder, data):
        self.recorder, self.data = recorder, data

    def update(self, row):
        self.recorder["row"] = row
        return self

    def eq(self, column, value):
        self.recorder.setdefault("filters", []).append(("eq", column, value))
        return self

    def neq(self, column, value):
        self.recorder.setdefault("filters", []).append(("neq", column, value))
        return self

    def execute(self):
        return SimpleNamespace(data=self.data)


class _Client:
    def __init__(self, data):
        self.recorder = {}
        self.data = data

    def table(self, name):
        self.recorder["table"] = name
        return _Query(self.recorder, self.data)


def _store(data):
    store = SupabaseStore()
    store.enabled = True
    store.client = _Client(data)
    return store


def test_claim_specific_job_is_conditional_on_queued_status():
    store = _store([{"id": "abc"}])
    assert store.claim_specific_job("abc", "inline-1") is True
    rec = store.client.recorder
    assert rec["table"] == "video_jobs"
    assert ("eq", "status", "queued") in rec["filters"]
    assert rec["row"]["status"] == "running" and rec["row"]["locked_by"] == "inline-1"
    # A worker already claimed it: zero rows updated means "not ours".
    assert _store([]).claim_specific_job("abc", "inline-1") is False


def test_completion_clears_error_left_by_an_earlier_attempt():
    store = _store([{}])
    store.update_job("abc", {"status": "completed", "stage": "completed", "error": None})
    row = store.client.recorder["row"]
    assert row["error_message"] is None and row["error_code"] is None


def test_error_none_is_not_stored_as_the_string_none():
    store = _store([{}])
    store.update_job("abc", {"status": "canceled", "error": None})
    assert store.client.recorder["row"]["error_message"] is None


def test_inline_mode_does_not_render_a_job_a_worker_already_claimed(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "authenticate", lambda header: (USER_ID, None))
    monkeypatch.setattr(store, "consume_rate_limit", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(store, "quota_status", lambda user_id: {"allowed": True})
    monkeypatch.setattr(store, "create_job", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(store, "update_job", lambda *a, **k: None)
    monkeypatch.setattr(store, "claim_specific_job", lambda job_id, worker_id: False)
    monkeypatch.setattr(app_module, "JOB_EXECUTION_MODE", "inline")
    import llm_provider
    monkeypatch.setattr(llm_provider, "llm_configuration_readiness", lambda: {"ok": True})
    started = []
    monkeypatch.setattr(app_module, "run_owned_job", lambda *a, **k: started.append(a))

    response = app_module.app.test_client().post(
        "/api/videos", json={"prompt": "Explain gravity", "duration_seconds": 30},
        headers={"Authorization": "Bearer t"},
    )
    assert response.status_code == 202
    assert response.get_json()["queued"] is True
    assert started == []


def test_inline_mode_renders_a_job_it_claimed(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "authenticate", lambda header: (USER_ID, None))
    monkeypatch.setattr(store, "consume_rate_limit", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(store, "quota_status", lambda user_id: {"allowed": True})
    monkeypatch.setattr(store, "create_job", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(store, "update_job", lambda *a, **k: None)
    monkeypatch.setattr(store, "claim_specific_job", lambda job_id, worker_id: True)
    monkeypatch.setattr(app_module, "JOB_EXECUTION_MODE", "inline")
    import llm_provider
    monkeypatch.setattr(llm_provider, "llm_configuration_readiness", lambda: {"ok": True})
    started = []
    monkeypatch.setattr(app_module, "run_owned_job", lambda *a, **k: started.append(a))

    response = app_module.app.test_client().post(
        "/api/videos", json={"prompt": "Explain gravity", "duration_seconds": 30, "mode": "batch"},
        headers={"Authorization": "Bearer t"},
    )
    assert response.status_code == 202
    body = response.get_json()
    assert body["mode"] == "batch" and "queued" not in body
    for _ in range(50):
        if started:
            break
        import time; time.sleep(0.01)
    assert started and started[0][2] == app_module.INLINE_WORKER_ID


def test_password_reset_request_works_in_inline_mode(monkeypatch):
    # Regression: the handler referenced an undefined `job` variable, so with
    # Supabase enabled and JOB_EXECUTION_MODE=inline (the default) every
    # "forgot password" request returned HTTP 500.
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(app_module, "JOB_EXECUTION_MODE", "inline")
    monkeypatch.setattr(store, "consume_rate_limit", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(store, "send_password_recovery", lambda *a, **k: None)
    events = []
    monkeypatch.setattr(app_module, "_audit_account_event", lambda *a: events.append(a))
    response = app_module.app.test_client().post(
        "/api/account/password-reset-request", json={"email": "a@example.com"}
    )
    assert response.status_code == 202
    assert events and events[0][2] == "requested"
