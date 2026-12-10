"""Generation request validation, retry, document reuse and upload cleanup."""
import io
import os
import time

import pytest

import app as app_module
import worker as worker_module
from supabase_store import AccountDeletionIncomplete, SupabaseStore

USER_ID = "11111111-1111-1111-1111-111111111111"
DOC_ID = "22222222-2222-4222-8222-222222222222"
AUTH = {"Authorization": "Bearer t"}


@pytest.fixture(autouse=True)
def isolated_jobs(monkeypatch):
    monkeypatch.setattr(app_module, "_jobs", {})


@pytest.fixture
def hosted(monkeypatch):
    """A hosted (Supabase) app whose external calls are recorded, queue mode."""
    store = app_module.supabase_store
    created = []
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "authenticate", lambda header: (USER_ID, None))
    monkeypatch.setattr(store, "owns_job", lambda user, job: True)
    monkeypatch.setattr(store, "consume_rate_limit", lambda *a, **k: {"allowed": True})
    monkeypatch.setattr(store, "quota_status", lambda user_id: {"allowed": True})
    monkeypatch.setattr(store, "update_job", lambda *a, **k: None)
    monkeypatch.setattr(
        store, "create_job",
        lambda user_id, job_id, payload: created.append((job_id, dict(payload))) or {"allowed": True},
    )
    monkeypatch.setattr(app_module, "JOB_EXECUTION_MODE", "queue")
    import llm_provider
    monkeypatch.setattr(llm_provider, "llm_configuration_readiness", lambda: {"ok": True})
    return store, created


# ---- #19 validation and consistent errors -------------------------------------

@pytest.mark.parametrize("body", ["[]", '"text"', "42", "{not json"])
def test_json_handlers_reject_bodies_that_are_not_objects(hosted, body):
    client = app_module.app.test_client()
    for method, path in (
        ("post", "/api/videos"),
        ("post", "/api/account/password-reset-request"),
        ("post", "/api/account/password"),
        ("delete", "/api/account"),
        ("post", "/api/billing/checkout"),
    ):
        response = getattr(client, method)(
            path, data=body, content_type="application/json", headers=AUTH,
        )
        assert response.status_code in {400, 401}, path
        if response.status_code == 400:
            assert response.get_json()["code"] == "invalid_json", path


def test_checkout_behaviour_is_unchanged_for_valid_bodies(hosted):
    client = app_module.app.test_client()
    assert client.post("/api/billing/checkout", json={"plan": "basic"}, headers=AUTH).status_code == 400
    response = client.post("/api/billing/checkout", json={"plan": "pro"}, headers=AUTH)
    assert response.status_code == 503
    assert response.get_json()["code"] == "billing_not_configured"


@pytest.mark.parametrize("duration", ["nan", "inf", "-inf", "1e309", "abc", ""])
def test_duration_must_be_a_finite_number_in_range(hosted, duration):
    _store, created = hosted
    response = app_module.app.test_client().post(
        "/api/videos", data={"prompt": "Explain gravity", "duration_seconds": duration},
        headers=AUTH, content_type="multipart/form-data",
    )
    assert response.status_code == 400
    assert response.get_json()["field"] == "duration_seconds"
    assert created == []


def test_json_nan_duration_is_rejected(hosted):
    response = app_module.app.test_client().post(
        "/api/videos", data='{"prompt": "Explain gravity", "duration_seconds": NaN}',
        content_type="application/json", headers=AUTH,
    )
    assert response.status_code == 400
    assert response.get_json()["field"] == "duration_seconds"


@pytest.mark.parametrize("field,value", [
    ("prompt", 42),
    ("prompt", ["a"]),
    ("duration_seconds", True),
    ("duration_seconds", [60]),
    ("audience", {"a": 1}),
    ("audience", "x" * 200),
    ("style", "../../etc"),
    ("quality_mode", "ultra"),
    ("mode", "turbo"),
    ("captions", "maybe"),
    ("sketch", {"on": True}),
    ("source_document_id", "not-a-uuid"),
])
def test_invalid_fields_return_a_400_naming_the_field(hosted, field, value):
    body = {"prompt": "Explain gravity", "duration_seconds": 60, field: value}
    response = app_module.app.test_client().post("/api/videos", json=body, headers=AUTH)
    assert response.status_code == 400
    assert response.get_json()["field"] == field


def test_form_booleans_are_parsed_not_truthy(hosted):
    _store, created = hosted
    response = app_module.app.test_client().post(
        "/api/videos",
        data={"prompt": "Explain gravity", "duration_seconds": "60", "sketch": "false", "captions": "true"},
        headers=AUTH, content_type="multipart/form-data",
    )
    assert response.status_code == 202
    payload = created[0][1]
    assert payload["sketch"] is False and payload["captions"] is True


def test_invalid_requests_do_not_consume_the_rate_limit(hosted, monkeypatch):
    store, _created = hosted
    consumed = []
    monkeypatch.setattr(store, "consume_rate_limit", lambda *a, **k: consumed.append(a) or {"allowed": True})
    app_module.app.test_client().post("/api/videos", json={"prompt": ""}, headers=AUTH)
    assert consumed == []


def test_api_errors_are_json_and_html_routes_are_not_affected(hosted, monkeypatch):
    client = app_module.app.test_client()
    missing = client.get("/api/does-not-exist")
    assert missing.status_code == 404 and "error" in missing.get_json()
    wrong_method = client.put("/api/videos", headers=AUTH)
    assert wrong_method.status_code == 405
    assert wrong_method.get_json()["code"] == "method_not_allowed"

    def explode(_user_id):
        raise ValueError("boom")

    monkeypatch.setattr(app_module, "_generation_blocked", explode)
    previous = app_module.app.config.get("PROPAGATE_EXCEPTIONS")
    app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
    try:
        crashed = client.post("/api/videos", json={"prompt": "Explain gravity", "duration_seconds": 60}, headers=AUTH)
    finally:
        app_module.app.config["PROPAGATE_EXCEPTIONS"] = previous
    assert crashed.status_code == 500
    assert crashed.get_json() == {"error": "The server could not complete this request", "code": "internal_error"}


# ---- #07 the request's upload copy never outlives the request ----------------

def _upload(client, **extra):
    data = {"prompt": "Explain the notes", "duration_seconds": "60",
            "document": (io.BytesIO(b"plain notes"), "notes.txt"), **extra}
    return client.post("/api/videos", data=data, headers=AUTH, content_type="multipart/form-data")


def test_upload_copy_is_removed_after_a_successful_request(hosted, monkeypatch, tmp_path):
    store, created = hosted
    monkeypatch.setattr(app_module, "DOC_UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(store, "create_source_document", lambda *a, **k: DOC_ID)
    response = _upload(app_module.app.test_client())
    assert response.status_code == 202
    assert list(tmp_path.iterdir()) == []
    assert created[0][1]["source_document_id"] == DOC_ID


def test_upload_copy_is_removed_when_storage_or_extraction_fails(hosted, monkeypatch, tmp_path):
    store, _created = hosted
    monkeypatch.setattr(app_module, "DOC_UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(store, "create_source_document", lambda *a, **k: None)
    assert _upload(app_module.app.test_client()).status_code == 503
    assert list(tmp_path.iterdir()) == []

    def broken(_path):
        raise OSError("unreadable")

    monkeypatch.setattr(app_module, "_extract_document_text", broken)
    previous = app_module.app.config.get("PROPAGATE_EXCEPTIONS")
    app_module.app.config["PROPAGATE_EXCEPTIONS"] = False
    try:
        assert _upload(app_module.app.test_client()).status_code == 500
    finally:
        app_module.app.config["PROPAGATE_EXCEPTIONS"] = previous
    assert list(tmp_path.iterdir()) == []


def test_worker_removes_orphaned_upload_copies_only_when_stale(monkeypatch, tmp_path):
    monkeypatch.setattr(worker_module, "DOC_UPLOAD_DIR", tmp_path)
    old = tmp_path / "abc123.pdf"
    fresh = tmp_path / "def456.pdf"
    old.write_bytes(b"x")
    fresh.write_bytes(b"y")
    stale = time.time() - worker_module.STALE_UPLOAD_SECONDS - 60
    os.utime(old, (stale, stale))
    assert worker_module._remove_orphaned_uploads() == 1
    assert not old.exists() and fresh.exists()


# ---- #07 account deletion is resumable ----------------------------------------

def test_partial_account_deletion_reports_pending(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(app_module, "_audit_account_event", lambda *a: None)
    monkeypatch.setattr(store, "authenticated_user", lambda _a: ({"id": USER_ID, "email": "a@b.c"}, None))
    monkeypatch.setattr(store, "reauthenticate_password", lambda *_a: (True, None))

    def incomplete(_user_id):
        raise AccountDeletionIncomplete()

    monkeypatch.setattr(store, "delete_account", incomplete)
    response = app_module.app.test_client().delete(
        "/api/account", headers=AUTH,
        json={"current_password": "pw", "confirmation": "DELETE MY ACCOUNT"},
    )
    assert response.status_code == 202
    assert response.get_json()["pending"] is True


class _Storage:
    def __init__(self, fail_bucket=None):
        self.fail_bucket = fail_bucket
        self.removed = []

    def from_(self, bucket):
        storage = self

        class Bucket:
            def remove(self, paths):
                if bucket == storage.fail_bucket:
                    raise RuntimeError("storage down")
                storage.removed.append((bucket, paths))

        return Bucket()


class _DeletionClient:
    def __init__(self, storage, auth_error=None):
        self.storage = storage
        self.deleted_users = []
        client = self

        class Admin:
            def delete_user(self, user_id, should_soft_delete):
                if auth_error:
                    raise auth_error
                client.deleted_users.append(user_id)

        class Auth:
            admin = Admin()

        self.auth = Auth()

    def rpc(self, name, params):
        class Call:
            def execute(self):
                return type("R", (), {"data": True})()

        return Call()


def _deletion_store(client):
    store = SupabaseStore()
    store.enabled = True
    store.client = client
    store.account_job_ids = lambda _user: ["abcdef123456"]
    store._storage_paths_below = lambda bucket, user: [f"{user}/{bucket}.bin"]
    return store


def test_storage_failure_leaves_a_resumable_deletion():
    store = _deletion_store(_DeletionClient(_Storage(fail_bucket="video-assets")))
    with pytest.raises(AccountDeletionIncomplete):
        store.delete_account(USER_ID)
    assert store.client.deleted_users == []


def test_resumed_deletion_treats_an_already_deleted_auth_user_as_done():
    class NotFound(Exception):
        status = 404

    store = _deletion_store(_DeletionClient(_Storage(), auth_error=NotFound("User not found")))
    assert store.delete_account(USER_ID) == ["abcdef123456"]


def test_pending_deletions_are_resumed_and_failures_are_retried_later(monkeypatch):
    store = SupabaseStore()
    store.enabled = True
    monkeypatch.setattr(store, "pending_account_deletions", lambda older_than_seconds=600: ["u1", "u2"])

    def delete(user_id):
        if user_id == "u1":
            raise AccountDeletionIncomplete()
        return ["abcdef123456"]

    monkeypatch.setattr(store, "delete_account", delete)
    assert store.resume_pending_account_deletions() == ["abcdef123456"]


def test_worker_sweep_resumes_deletions_and_cleans_their_local_jobs(monkeypatch, tmp_path):
    removed = []
    monkeypatch.setattr(worker_module.supabase_store, "recover_stale_jobs", lambda _s: 0)
    monkeypatch.setattr(worker_module.supabase_store, "resume_pending_account_deletions", lambda: ["abcdef123456"])
    monkeypatch.setattr(worker_module, "_remove_local_account_jobs", lambda ids: removed.extend(ids))
    monkeypatch.setattr(worker_module, "DOC_UPLOAD_DIR", tmp_path)
    worker_module._maintenance_sweep()
    assert removed == ["abcdef123456"]


def test_resumable_deletion_migration_records_the_request_time():
    migration = (
        app_module.BASE_DIR / "supabase" / "migrations" / "20261210000000_resumable_account_deletion.sql"
    ).read_text(encoding="utf-8").lower()
    assert "account_deletion_requested_at" in migration
    assert "coalesce(account_deletion_requested_at, now())" in migration
    assert "to service_role" in migration


# ---- #05 retry re-runs the selected job's stored request ----------------------

def test_hosted_retry_reuses_the_stored_request_and_document(hosted, monkeypatch):
    store, created = hosted
    record = {
        "id": "abcdef123456", "status": "failed", "prompt": "Explain tides",
        "audience": "developer", "style": "ocean", "requested_duration_seconds": 240,
        "mode": "streaming", "quality_mode": "rich", "source_document_id": DOC_ID,
        "request_payload": {"duration_seconds": 240.0, "style": "ocean", "captions": True, "sketch": False},
    }
    monkeypatch.setattr(store, "job_record", lambda user, job: record)
    monkeypatch.setattr(store, "source_document", lambda user, doc: {"id": doc, "original_filename": "notes.pdf"})
    deleted = []
    monkeypatch.setattr(store, "delete_source_document", lambda *a: deleted.append(a))

    response = app_module.app.test_client().post("/api/jobs/abcdef123456/retry", headers=AUTH)
    assert response.status_code == 202
    body = response.get_json()
    assert body["retry_of"] == "abcdef123456" and body["job_id"] != "abcdef123456"
    payload = created[0][1]
    assert payload["prompt"] == "Explain tides"
    assert payload["audience"] == "developer"
    assert payload["style"] == "ocean"
    assert payload["duration_seconds"] == 240.0
    assert payload["quality_mode"] == "rich"
    assert payload["captions"] is True
    assert payload["source_document_id"] == DOC_ID
    assert deleted == []


def test_retry_rejects_jobs_that_are_not_failed_or_canceled(hosted, monkeypatch):
    store, created = hosted
    monkeypatch.setattr(store, "job_record", lambda user, job: {"status": "running", "prompt": "x"})
    response = app_module.app.test_client().post("/api/jobs/abcdef123456/retry", headers=AUTH)
    assert response.status_code == 409
    assert created == []


def test_retry_refuses_when_the_attached_document_is_gone(hosted, monkeypatch):
    store, created = hosted
    monkeypatch.setattr(store, "job_record", lambda user, job: {
        "status": "failed", "prompt": "Explain", "requested_duration_seconds": 60,
        "source_document_id": DOC_ID, "request_payload": {},
    })
    monkeypatch.setattr(store, "source_document", lambda user, doc: None)
    response = app_module.app.test_client().post("/api/jobs/abcdef123456/retry", headers=AUTH)
    assert response.status_code == 409
    assert created == []


def test_retry_of_a_rejected_reservation_never_deletes_the_shared_document(hosted, monkeypatch):
    store, _created = hosted
    monkeypatch.setattr(store, "job_record", lambda user, job: {
        "status": "canceled", "prompt": "Explain", "requested_duration_seconds": 60,
        "source_document_id": DOC_ID, "request_payload": {},
    })
    monkeypatch.setattr(store, "source_document", lambda user, doc: {"id": doc})
    monkeypatch.setattr(store, "create_job", lambda *a: {"allowed": False, "reason": "quota_limit"})
    deleted = []
    monkeypatch.setattr(store, "delete_source_document", lambda *a: deleted.append(a))
    response = app_module.app.test_client().post("/api/jobs/abcdef123456/retry", headers=AUTH)
    assert response.status_code == 429
    assert deleted == []


def test_local_retry_reuses_the_in_memory_request_with_its_source_text(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", False)
    monkeypatch.setattr(app_module, "JOB_EXECUTION_MODE", "queue")
    import llm_provider
    monkeypatch.setattr(llm_provider, "llm_configuration_readiness", lambda: {"ok": True})
    client = app_module.app.test_client()
    first = client.post("/api/videos", json={
        "prompt": "Explain volcanoes", "duration_seconds": 90, "audience": "intermediate", "style": "mono",
    })
    job_id = first.get_json()["job_id"]
    app_module._jobs[job_id]["request_payload"]["source_text"] = "notes"
    app_module._set_job(job_id, status="failed")
    retried = client.post(f"/api/jobs/{job_id}/retry")
    assert retried.status_code == 202
    new_id = retried.get_json()["job_id"]
    request_payload = app_module._jobs[new_id]["request_payload"]
    assert request_payload["prompt"] == "Explain volcanoes"
    assert request_payload["audience"] == "intermediate"
    assert request_payload["style"] == "mono"
    assert request_payload["duration_seconds"] == 90
    assert request_payload["source_text"] == "notes"


# ---- #23 reuse of an owned stored document ------------------------------------

def test_create_video_reuses_an_owned_document(hosted, monkeypatch):
    store, created = hosted
    monkeypatch.setattr(store, "source_document", lambda user, doc: {"id": doc} if user == USER_ID else None)
    deleted = []
    monkeypatch.setattr(store, "delete_source_document", lambda *a: deleted.append(a))
    response = app_module.app.test_client().post("/api/videos", json={
        "prompt": "Explain the notes", "duration_seconds": 60, "source_document_id": DOC_ID,
    }, headers=AUTH)
    assert response.status_code == 202
    assert created[0][1]["source_document_id"] == DOC_ID
    assert created[0][1]["source_text"] == ""


def test_create_video_refuses_a_document_the_user_does_not_own(hosted, monkeypatch):
    store, created = hosted
    monkeypatch.setattr(store, "source_document", lambda user, doc: None)
    response = app_module.app.test_client().post("/api/videos", json={
        "prompt": "Explain", "duration_seconds": 60, "source_document_id": DOC_ID,
    }, headers=AUTH)
    assert response.status_code == 404
    assert created == []


def test_inline_render_hydrates_a_reused_document_with_the_worker_hydration(monkeypatch, tmp_path):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "update_job", lambda *a, **k: None)
    monkeypatch.setattr(store, "job_record", lambda user, job: {"id": job, "source_document_id": DOC_ID})
    downloaded = tmp_path / "worker-copy.txt"
    downloaded.write_text("doc")

    def hydrate(record):
        return {"source_text": "anchor", "full_source_text": "full text"}, downloaded

    monkeypatch.setattr(worker_module, "_hydrate_payload", hydrate)
    seen = []
    monkeypatch.setattr(app_module, "run_owned_job", lambda job_id, payload, worker: seen.append(payload))
    app_module._run_inline_job("abcdef654321", {"user_id": USER_ID, "source_document_id": DOC_ID})
    assert seen[0]["full_source_text"] == "full text" and seen[0]["source_text"] == "anchor"
    assert not downloaded.exists()
