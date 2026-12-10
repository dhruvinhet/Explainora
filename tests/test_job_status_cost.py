"""#18: job polling is one owner-scoped query; signing happens only when done."""
from types import SimpleNamespace

import app as app_module
from supabase_store import SupabaseStore

USER_ID = "11111111-1111-1111-1111-111111111111"
JOB_ID = "abcdef123456"


def _forbid(*_args, **_kwargs):
    raise AssertionError("job status must not make this extra call")


def _hosted(monkeypatch, record):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "authenticate", lambda _h: (USER_ID, None))
    for name in ("owns_job", "job_record", "scene_records", "video_record"):
        monkeypatch.setattr(store, name, _forbid)
    calls = []
    monkeypatch.setattr(store, "job_status_record", lambda user, job: calls.append((user, job)) or record)
    return store, calls


def test_running_job_status_is_a_single_query_and_signs_nothing(monkeypatch):
    store, calls = _hosted(monkeypatch, {
        "status": "running", "stage": "visuals", "progress": 40, "prompt": "Explain",
        "video_scenes": [
            {"scene_index": 1, "title": "Two", "status": "pending"},
            {"scene_index": 0, "title": "One", "status": "done", "duration_seconds": 4.2},
        ],
        "videos": None,
    })
    monkeypatch.setattr(store, "signed_storage_url", _forbid)
    response = app_module.app.test_client().get(f"/api/jobs/{JOB_ID}", headers={"Authorization": "Bearer t"})
    assert response.status_code == 200
    body = response.get_json()
    assert calls == [(USER_ID, JOB_ID)]
    assert [scene["title"] for scene in body["scenes"]] == ["One", "Two"]
    assert "output_url" not in body


def test_completed_job_signs_its_embedded_video_once(monkeypatch):
    store, _calls = _hosted(monkeypatch, {
        "status": "completed", "progress": 100, "video_scenes": [],
        "videos": {
            "video_storage_path": f"{USER_ID}/videos/{JOB_ID}/final.mp4", "duration_seconds": 31.5,
            "quality": {"visual_warnings": [{"code": "small_text", "message": "m", "scene_ids": [1]}]},
        },
    })
    signed = []
    monkeypatch.setattr(store, "signed_storage_url", lambda bucket, path: signed.append(path) or "https://signed")
    body = app_module.app.test_client().get(f"/api/jobs/{JOB_ID}", headers={"Authorization": "Bearer t"}).get_json()
    assert body["output_url"] == "https://signed" and body["final_duration_seconds"] == 31.5
    assert len(signed) == 1
    assert body["visual_warnings"][0]["code"] == "small_text"


def test_someone_elses_job_is_not_found(monkeypatch):
    _hosted(monkeypatch, None)
    response = app_module.app.test_client().get(f"/api/jobs/{JOB_ID}", headers={"Authorization": "Bearer t"})
    assert response.status_code == 404


def test_store_embeds_scenes_and_video_with_explicit_foreign_keys():
    recorder = {}

    class Query:
        def select(self, columns):
            recorder["select"] = columns
            return self

        def eq(self, column, value):
            recorder.setdefault("eq", []).append((column, value))
            return self

        def maybe_single(self):
            return self

        def execute(self):
            return SimpleNamespace(data={"id": JOB_ID})

    class Client:
        def table(self, name):
            recorder.setdefault("tables", []).append(name)
            return Query()

    store = SupabaseStore()
    store.enabled = True
    store.client = Client()
    assert store.job_status_record(USER_ID, JOB_ID) == {"id": JOB_ID}
    assert recorder["tables"] == ["video_jobs"]
    assert "video_scenes!video_scenes_job_id_fkey(" in recorder["select"]
    assert "videos!videos_id_fkey(" in recorder["select"]
    assert "quality:manifest->quality" in recorder["select"]
    assert ("user_id", USER_ID) in recorder["eq"] and ("id", JOB_ID) in recorder["eq"]


# ---- library pagination and batched poster signing ----------------------------

def test_library_pages_in_the_database_and_signs_posters_in_one_batch(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "authenticate", lambda _h: (USER_ID, None))
    monkeypatch.setattr(store, "owned_job_ids", _forbid)
    monkeypatch.setattr(store, "signed_storage_url", _forbid)
    pages = []
    rows = [
        {"id": f"{index:012x}", "title": f"Video {index}", "audience": "beginner",
         "duration_seconds": 60, "poster_storage_path": f"p/{index}.png", "created_at": "2026-12-01"}
        for index in range(2)
    ]

    def page(user_id, **kwargs):
        pages.append(kwargs)
        return rows, 5

    monkeypatch.setattr(store, "list_video_page", page)
    batches = []
    monkeypatch.setattr(
        store, "signed_storage_urls",
        lambda bucket, paths: batches.append(paths) or {path: f"https://s/{path}" for path in paths},
    )
    monkeypatch.setattr(store, "active_job_records", lambda _u: [])
    client = app_module.app.test_client()
    body = client.get(
        "/api/videos?limit=2&offset=2&sort=title&q=gra&audience=beginner",
        headers={"Authorization": "Bearer t"},
    ).get_json()
    assert pages == [{"limit": 2, "offset": 2, "sort": "title", "audience": "beginner", "search": "gra"}]
    assert batches == [["p/0.png", "p/1.png"]]
    assert body["total"] == 5 and body["next_offset"] == 4
    assert body["videos"][0]["posterUrl"] == "https://s/p/0.png"


def test_library_rejects_invalid_paging(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "authenticate", lambda _h: (USER_ID, None))
    client = app_module.app.test_client()
    for query in ("limit=0", "limit=1000", "offset=-1", "limit=x", "sort=random", "audience=kids"):
        assert client.get(f"/api/videos?{query}", headers={"Authorization": "Bearer t"}).status_code == 400, query


def test_local_library_filters_sorts_and_pages(monkeypatch, tmp_path):
    import json

    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", False)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(app_module, "_jobs", {})
    for index, (title, duration) in enumerate([("Gravity", 90), ("Tides", 30), ("Gravity waves", 200)]):
        job_dir = tmp_path / f"{index:012x}"
        job_dir.mkdir()
        (job_dir / "final.mp4").write_bytes(b"x")
        (job_dir / "manifest.json").write_text(json.dumps({
            "request": {"prompt": title, "audience": "beginner"},
            "plan": {"title": title, "scenes": []},
            "final_duration_seconds": duration,
        }))
    client = app_module.app.test_client()
    body = client.get("/api/videos?q=grav&sort=duration&limit=1").get_json()
    assert body["total"] == 2 and body["next_offset"] == 1
    assert [video["title"] for video in body["videos"]] == ["Gravity waves"]
    body = client.get("/api/videos?q=grav&sort=duration&limit=1&offset=1").get_json()
    assert [video["title"] for video in body["videos"]] == ["Gravity"] and body["next_offset"] is None


def test_store_batch_signing_uses_one_storage_request():
    calls = []

    class Bucket:
        def create_signed_urls(self, paths, expires_in):
            calls.append(paths)
            return [{"path": path, "signedURL": f"https://s/{path}", "error": None} for path in paths]

    class Storage:
        def from_(self, bucket):
            return Bucket()

    store = SupabaseStore()
    store.client = SimpleNamespace(storage=Storage())
    store.url = "https://example.supabase.co"
    signed = store.signed_storage_urls("video-assets", ["a.png", None, "b.png", "a.png"])
    assert calls == [["a.png", "b.png"]]
    assert signed == {"a.png": "https://s/a.png", "b.png": "https://s/b.png"}
