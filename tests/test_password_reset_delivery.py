import pytest

import app as app_module

ENDPOINT = "/api/account/password-reset-request"


@pytest.fixture
def store(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    sent = []
    events = []
    monkeypatch.setattr(store, "send_password_recovery", lambda email, redirect_to: sent.append((email, redirect_to)))
    monkeypatch.setattr(app_module, "_audit_account_event", lambda *args: events.append(args[2]))
    monkeypatch.setattr(app_module, "_configured_origins", ["https://explainora.example"])
    return store, sent, events


def test_allowed_request_is_sent_by_the_server(monkeypatch, store):
    supabase, sent, events = store
    monkeypatch.setattr(supabase, "consume_rate_limit", lambda *a, **k: {"allowed": True})
    response = app_module.app.test_client().post(
        ENDPOINT, json={"email": " Person@Example.com "}, headers={"Origin": "https://explainora.example"},
    )
    assert response.status_code == 202
    assert sent == [("person@example.com", "https://explainora.example/auth/recovery")]
    assert events == ["requested"]


def test_blocked_request_sends_nothing_but_looks_the_same(monkeypatch, store):
    supabase, sent, events = store
    monkeypatch.setattr(supabase, "consume_rate_limit", lambda *a, **k: {"allowed": False})
    response = app_module.app.test_client().post(ENDPOINT, json={"email": "a@example.com"})
    assert response.status_code == 202
    assert response.get_json() == {"accepted": True}
    assert sent == []
    assert events == ["blocked"]


def test_limiter_failure_fails_closed(monkeypatch, store):
    supabase, sent, events = store

    def broken(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(supabase, "consume_rate_limit", broken)
    response = app_module.app.test_client().post(ENDPOINT, json={"email": "a@example.com"})
    assert response.status_code == 202
    assert sent == []
    assert events == ["failed"]


def test_delivery_failure_is_audited_and_not_revealed(monkeypatch, store):
    supabase, _sent, events = store
    monkeypatch.setattr(supabase, "consume_rate_limit", lambda *a, **k: {"allowed": True})

    def failing(*_args, **_kwargs):
        raise RuntimeError("smtp")

    monkeypatch.setattr(supabase, "send_password_recovery", failing)
    response = app_module.app.test_client().post(ENDPOINT, json={"email": "a@example.com"})
    assert response.status_code == 202
    assert events == ["failed"]


def test_untrusted_origin_never_becomes_the_redirect(monkeypatch, store):
    supabase, sent, _events = store
    monkeypatch.setattr(supabase, "consume_rate_limit", lambda *a, **k: {"allowed": True})
    app_module.app.test_client().post(ENDPOINT, json={"email": "a@example.com"}, headers={"Origin": "https://evil.example"})
    assert sent[0][1] == "https://explainora.example/auth/recovery"


def test_invalid_email_is_rejected(store):
    response = app_module.app.test_client().post(ENDPOINT, json={"email": "not-an-email"})
    assert response.status_code == 400
    assert response.get_json()["field"] == "email"
