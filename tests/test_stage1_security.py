from urllib.parse import urlsplit
from unittest.mock import MagicMock

import app as app_module
from supabase_store import SupabaseStore


JOB_ID = "abcdef123456"


def test_private_job_asset_and_log_routes_require_authentication(monkeypatch):
    monkeypatch.setattr(
        app_module.supabase_store,
        "authenticate",
        lambda _authorization: (None, "Authentication required"),
    )
    client = app_module.app.test_client()
    paths = [
        f"/api/logs/{JOB_ID}",
        f"/api/logs/{JOB_ID}/calls",
        f"/api/logs/{JOB_ID}/download",
        f"/api/videos/{JOB_ID}/download",
        f"/media/jobs/{JOB_ID}/scenes/0.png",
        f"/outputs/{JOB_ID}/final.mp4",
        f"/segments/{JOB_ID}/stream.mp4",
        f"/stream/{JOB_ID}",
    ]
    for path in paths:
        response = client.get(path)
        expected = 404 if path.startswith("/stream/") and not app_module.ENABLE_STREAMING else 401
        assert response.status_code == expected, path


def test_private_job_routes_hide_resources_owned_by_someone_else(monkeypatch):
    monkeypatch.setattr(
        app_module.supabase_store,
        "authenticate",
        lambda _authorization: ("user-a", None),
    )
    monkeypatch.setattr(app_module.supabase_store, "owns_job", lambda _user, _job: False)
    client = app_module.app.test_client()
    for path in (f"/outputs/{JOB_ID}/final.mp4", f"/api/videos/{JOB_ID}/download"):
        response = client.get(path, headers={"Authorization": "Bearer valid"})
        assert response.status_code == 404


def test_local_video_export_serves_mp4_as_attachment(monkeypatch, tmp_path):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", False)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    output_dir = tmp_path / JOB_ID
    output_dir.mkdir()
    original = b"\x00\x00\x00\x18ftypmp42"
    (output_dir / "final.mp4").write_bytes(original)
    client = app_module.app.test_client()

    response = client.get(f"/api/videos/{JOB_ID}/download")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    with client.get(response.get_json()["download_url"]) as download:
        assert download.mimetype == "video/mp4"
        assert download.headers["Content-Disposition"] == f"attachment; filename=explainora-{JOB_ID}.mp4"
        assert download.data == original
    with client.get(f"/outputs/{JOB_ID}/final.mp4") as playback:
        assert playback.headers["Content-Disposition"] == "inline; filename=final.mp4"


def test_hosted_video_export_requests_a_signed_attachment(monkeypatch):
    path = f"user-a/videos/{JOB_ID}/final.mp4"
    signed_url = f"https://storage.example.test/video?token=test&download=explainora-{JOB_ID}.mp4"
    storage_client = MagicMock()
    sign = storage_client.storage.from_.return_value.create_signed_url
    sign.return_value = {"signedURL": signed_url}
    store = SupabaseStore()
    store.client = storage_client
    store.enabled = True
    monkeypatch.setattr(app_module, "supabase_store", store)
    monkeypatch.setattr(store, "authenticate", lambda _authorization: ("user-a", None))
    monkeypatch.setattr(store, "owns_job", lambda user_id, job_id: (user_id, job_id) == ("user-a", JOB_ID))
    record = MagicMock(return_value={"video_storage_path": path})
    monkeypatch.setattr(store, "video_record", record)

    response = app_module.app.test_client().get(f"/api/videos/{JOB_ID}/download")
    assert response.status_code == 200
    assert response.get_json() == {"download_url": signed_url}
    record.assert_called_once_with("user-a", JOB_ID)
    storage_client.storage.from_.assert_called_once_with("video-assets")
    sign.assert_called_once_with(path, 900, options={"download": f"explainora-{JOB_ID}.mp4"})


def test_expiring_media_signature_is_accepted_without_bearer_token(monkeypatch):
    monkeypatch.setattr(
        app_module.supabase_store,
        "authenticate",
        lambda _authorization: (None, "Authentication required"),
    )
    signed = app_module._signed_media_url(f"/outputs/{JOB_ID}/missing.mp4")
    response = app_module.app.test_client().get(urlsplit(signed).path + "?" + urlsplit(signed).query)
    # Authorization passed; only the deliberately absent test file is missing.
    assert response.status_code == 404
    assert response.get_json()["error"] == "job output not found"


def test_legacy_generate_is_disabled_by_default():
    response = app_module.app.test_client().post("/generate", json={"text": "hello"})
    assert response.status_code == 404


def test_billing_endpoint_never_changes_a_plan_without_provider_confirmation(monkeypatch):
    monkeypatch.setattr(
        app_module.supabase_store,
        "authenticate",
        lambda _authorization: ("user-a", None),
    )
    response = app_module.app.test_client().post(
        "/api/billing/checkout",
        headers={"Authorization": "Bearer valid"},
        json={"plan": "pro"},
    )
    assert response.status_code == 503
    assert response.get_json()["code"] == "billing_not_configured"


def test_account_quota_requires_auth_and_uses_the_authenticated_account(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "authenticate", lambda authorization: (
        ("user-a", None) if authorization == "Bearer valid" else (None, "Authentication required")
    ))
    quota_status = MagicMock(return_value={"plan_id": "pro", "used": 3, "limit": 10, "reset_at": "2027-01-15T00:00:00+00:00"})
    monkeypatch.setattr(store, "quota_status", quota_status)
    client = app_module.app.test_client()

    assert client.get("/api/account/quota").status_code == 401
    quota_status.assert_not_called()
    response = client.get("/api/account/quota?user_id=user-b", headers={"Authorization": "Bearer valid"})
    quota_status.assert_called_once_with("user-a", refresh_period=False)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.get_json()["quota"] == {
        "planId": "pro", "limit": 10, "remaining": 7, "resetsAt": "2027-01-15T00:00:00+00:00",
    }


def test_reading_expired_quota_does_not_change_the_period():
    store = SupabaseStore()
    store.enabled = True
    store.client = MagicMock()
    profiles = MagicMock()
    catalog = MagicMock()
    store.client.table.side_effect = {"profiles": profiles, "plan_catalog": catalog}.__getitem__
    profiles.select.return_value.eq.return_value.single.return_value.execute.return_value.data = {
        "current_plan_id": "free", "videos_used": 5, "plan_reset_at": "2000-01-01T00:00:00+00:00",
    }
    catalog.select.return_value.eq.return_value.single.return_value.execute.return_value.data = {"video_limit": 5}

    result = store.quota_status("user-a", refresh_period=False)

    assert result["used"] == 0 and result["limit"] == 5
    assert result["reset_at"] is None
    profiles.update.assert_not_called()


def test_source_document_refuses_local_only_fallback(monkeypatch, tmp_path):
    source = tmp_path / "notes.txt"
    source.write_text("private notes", encoding="utf-8")
    store = SupabaseStore()
    store.enabled = True
    store.client = object()
    monkeypatch.setattr(store, "_upload_file", lambda *_args, **_kwargs: None)
    assert store.create_source_document(
        "user-a", "notes.txt", str(source), "text/plain", source.stat().st_size, 13
    ) is None


def test_production_queue_migration_revokes_demo_checkout():
    migration = (
        app_module.BASE_DIR
        / "supabase"
        / "migrations"
        / "20260830000000_stage1_security_architecture.sql"
    ).read_text(encoding="utf-8")
    assert "drop function public.complete_demo_checkout" in migration.lower()
    assert "for update skip locked" in migration.lower()
    assert "max_concurrent_jobs" in migration
    assert "max_duration_seconds" in migration


def test_plan_duration_migration_matches_composer_tiers():
    migration = (
        app_module.BASE_DIR
        / "supabase"
        / "migrations"
        / "20260901000000_align_plan_duration_tiers.sql"
    ).read_text(encoding="utf-8").lower()
    assert "when 'free' then 120" in migration
    assert "when 'pro' then 240" in migration
    assert "when 'pro_ultra' then 360" in migration
