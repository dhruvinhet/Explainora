"""Soft delete of videos: hidden from the owner, kept in the database, and
never a change to plan usage (profiles.videos_used is a separate counter)."""
import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import app as app_module
from supabase_store import SoftDeleteUnavailable, SupabaseStore

OWNER = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
VIDEO = "abcdef123456"
KEPT = "bbbbbb123456"


class MissingColumn(Exception):
    """What PostgREST raises for an unknown column (42703)."""


class _Query:
    """A small in-memory PostgREST query: enough of the builder for the store."""

    def __init__(self, db, table):
        self.db, self.table, self.filters, self.columns = db, table, [], None
        self.change, self._one = None, False
        self._range = None

    def _check(self, column):
        if column == "deleted_at" and not self.db.has_deleted_at:
            raise MissingColumn("column videos.deleted_at does not exist")

    def select(self, columns="*", count=None):
        for column in columns.split(","):
            self._check(column.strip())
        self.columns = columns
        return self

    def update(self, change):
        for column in change:
            self._check(column)
        self.change = change
        return self

    def eq(self, column, value):
        self.filters.append(lambda row, c=column, v=value: row.get(c) == v)
        return self

    def is_(self, column, value):
        self._check(column)
        assert value == "null"
        self.filters.append(lambda row, c=column: row.get(c) is None)
        return self

    def in_(self, column, values):
        self.filters.append(lambda row, c=column, v=tuple(values): row.get(c) in v)
        return self

    def ilike(self, column, pattern):
        needle = pattern.strip("%").lower()
        self.filters.append(lambda row, c=column: needle in str(row.get(c, "")).lower())
        return self

    def order(self, column, desc=False):
        return self

    def limit(self, n):
        return self

    def range(self, start, end):
        self._range = (start, end)
        return self

    def maybe_single(self):
        self._one = True
        return self

    def execute(self):
        rows = [row for row in self.db.tables.setdefault(self.table, []) if all(f(row) for f in self.filters)]
        # An update that matches no row writes nothing, as in Postgres.
        if self.change is None or rows:
            self.db.calls.append((self.table, "select" if self.change is None else "update", dict(self.change or {})))
        if self.change is not None:
            for row in rows:
                row.update(self.change)
            return SimpleNamespace(data=copy.deepcopy(rows), count=None)
        total = len(rows)
        if self._range:
            rows = rows[self._range[0]:self._range[1] + 1]
        if self._one:
            return SimpleNamespace(data=copy.deepcopy(rows[0]) if rows else None)
        return SimpleNamespace(data=copy.deepcopy(rows), count=total)


class _Table(_Query):
    def single(self):
        self._one = True
        return self


class FakeDb:
    def __init__(self, has_deleted_at=True):
        self.has_deleted_at = has_deleted_at
        self.calls = []
        reset = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()
        video = {"title": "Video", "audience": "beginner", "duration_seconds": 60,
                 "poster_storage_path": None, "created_at": "2026-12-01T00:00:00Z"}
        self.tables = {
            "videos": [
                {**video, "id": VIDEO, "user_id": OWNER, "title": "How GPS works"},
                {**video, "id": KEPT, "user_id": OWNER, "title": "Why the sky is blue"},
                {**video, "id": "cccccc123456", "user_id": OTHER, "title": "Someone else's"},
            ],
            "profiles": [{"id": OWNER, "current_plan_id": "free", "videos_used": 2, "plan_reset_at": reset}],
            "plan_catalog": [{"id": "free", "video_limit": 5}],
            "video_jobs": [],
        }
        if has_deleted_at:
            for row in self.tables["videos"]:
                row["deleted_at"] = None

    def table(self, name):
        return _Table(self, name)

    def rpc(self, *_args, **_kwargs):  # pragma: no cover - must never be called
        raise AssertionError("soft delete must not call any database function")

    def writes(self):
        return [call for call in self.calls if call[1] == "update"]


def _store(db):
    store = SupabaseStore()
    store.enabled = True
    store.client = db
    return store


def _ids(rows):
    return {row["id"] for row in rows}


# --- store -------------------------------------------------------------------

def test_soft_delete_hides_the_video_but_keeps_the_row():
    db = FakeDb()
    store = _store(db)
    assert store.soft_delete_video(OWNER, VIDEO) is True
    row = next(r for r in db.tables["videos"] if r["id"] == VIDEO)
    assert row["deleted_at"]  # kept, only marked
    assert len(db.tables["videos"]) == 3
    rows, total = store.list_video_page(OWNER, limit=24, offset=0)
    assert _ids(rows) == {KEPT} and total == 1
    assert _ids(store.list_video_records(OWNER)) == {KEPT}
    assert store.video_record(OWNER, VIDEO) is None
    assert store.video_record(OWNER, KEPT)["id"] == KEPT


def test_soft_delete_writes_only_the_video_row_and_never_usage():
    db = FakeDb()
    store = _store(db)
    before = store.quota_status(OWNER)
    store.soft_delete_video(OWNER, VIDEO)
    assert db.writes() == [("videos", "update", {"deleted_at": db.tables["videos"][0]["deleted_at"]})]
    assert db.tables["profiles"][0]["videos_used"] == 2
    assert store.quota_status(OWNER) == before


def test_soft_delete_is_owner_only_and_not_repeatable():
    db = FakeDb()
    store = _store(db)
    assert store.soft_delete_video(OTHER, VIDEO) is False
    assert store.soft_delete_video(OWNER, "cccccc123456") is False
    assert store.soft_delete_video(OWNER, VIDEO) is True
    assert store.soft_delete_video(OWNER, VIDEO) is False
    assert store.soft_delete_video(None, KEPT) is False


def test_before_the_migration_nothing_breaks_and_delete_is_unavailable():
    db = FakeDb(has_deleted_at=False)
    store = _store(db)
    rows, total = store.list_video_page(OWNER, limit=24, offset=0)
    assert _ids(rows) == {VIDEO, KEPT} and total == 2
    assert store.video_record(OWNER, VIDEO)["id"] == VIDEO
    with pytest.raises(SoftDeleteUnavailable):
        store.soft_delete_video(OWNER, VIDEO)
    assert db.writes() == []


def test_column_is_picked_up_after_the_migration_without_a_restart(monkeypatch):
    db = FakeDb(has_deleted_at=False)
    store = _store(db)
    assert store.soft_delete_ready() is False
    db.has_deleted_at = True
    for row in db.tables["videos"]:
        row["deleted_at"] = None
    assert store.soft_delete_ready() is False  # cached for the recheck window
    monkeypatch.setattr(store, "SOFT_DELETE_RECHECK_SECONDS", 0.0)
    assert store.soft_delete_ready() is True
    probes = len(db.calls)
    assert store.soft_delete_ready() is True
    assert len(db.calls) == probes  # a present column is never probed again


# --- API (hosted) ------------------------------------------------------------

@pytest.fixture
def hosted(monkeypatch):
    db = FakeDb()
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "_soft_delete_probe", None)
    monkeypatch.setattr(SupabaseStore, "client", property(lambda self: db))
    monkeypatch.setattr(store, "authenticate", lambda header: (OWNER, None) if header == "Bearer owner"
                        else (OTHER, None) if header == "Bearer other" else (None, "Authentication required"))
    monkeypatch.setattr(store, "signed_storage_urls", lambda bucket, paths, **kw: {})
    return SimpleNamespace(db=db, client=app_module.app.test_client())


def _get(client, path, who="owner"):
    return client.get(path, headers={"Authorization": f"Bearer {who}"})


def test_delete_requires_a_signed_in_user(hosted):
    response = hosted.client.delete(f"/api/videos/{VIDEO}")
    assert response.status_code == 401
    assert hosted.db.writes() == []


def test_delete_of_someone_elses_video_is_not_found(hosted):
    response = hosted.client.delete(f"/api/videos/{VIDEO}", headers={"Authorization": "Bearer other"})
    assert response.status_code == 404
    assert hosted.db.writes() == []


def test_delete_hides_the_video_everywhere_and_keeps_usage(hosted):
    quota_before = _get(hosted.client, "/api/account/quota").get_json()
    listed = _get(hosted.client, "/api/videos").get_json()
    assert {v["id"] for v in listed["videos"]} == {VIDEO, KEPT} and listed["total"] == 2

    response = hosted.client.delete(f"/api/videos/{VIDEO}", headers={"Authorization": "Bearer owner"})
    assert response.status_code == 200 and response.get_json() == {"id": VIDEO, "deleted": True}

    listed = _get(hosted.client, "/api/videos").get_json()
    assert {v["id"] for v in listed["videos"]} == {KEPT} and listed["total"] == 1
    assert _get(hosted.client, f"/api/videos/{VIDEO}/download").status_code == 404
    assert _get(hosted.client, "/api/account/quota").get_json() == quota_before
    assert quota_before["quota"]["remaining"] == 3
    assert any(r["id"] == VIDEO and r["deleted_at"] for r in hosted.db.tables["videos"])
    assert hosted.client.delete(f"/api/videos/{VIDEO}", headers={"Authorization": "Bearer owner"}).status_code == 404


def test_delete_before_the_migration_answers_unavailable(hosted):
    hosted.db.has_deleted_at = False
    for row in hosted.db.tables["videos"]:
        row.pop("deleted_at", None)
    listed = _get(hosted.client, "/api/videos").get_json()
    assert listed["total"] == 2
    response = hosted.client.delete(f"/api/videos/{VIDEO}", headers={"Authorization": "Bearer owner"})
    assert response.status_code == 503 and response.get_json()["code"] == "delete_unavailable"
    assert hosted.db.writes() == []


# --- API (local mode) --------------------------------------------------------

def test_local_delete_hides_the_video_and_keeps_its_files(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module.supabase_store, "enabled", False)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    for job_id in (VIDEO, KEPT):
        job_dir = tmp_path / job_id
        job_dir.mkdir()
        (job_dir / "final.mp4").write_bytes(b"x")
        (job_dir / "manifest.json").write_text(json.dumps({"request": {"prompt": job_id}, "plan": {"title": job_id, "scenes": []}}))
    client = app_module.app.test_client()

    def ready_ids():
        # Only finished videos: renders started by other tests may still be running in memory.
        return {v["id"] for v in client.get("/api/videos").get_json()["videos"] if v["status"] == "ready"}

    assert ready_ids() == {VIDEO, KEPT}
    stats_before = app_module._local_public_stats()

    assert client.delete(f"/api/videos/{VIDEO}").status_code == 200
    assert ready_ids() == {KEPT}
    assert client.get(f"/api/videos/{VIDEO}").status_code == 404
    assert client.get(f"/api/videos/{VIDEO}/download").status_code == 404
    assert (tmp_path / VIDEO / "final.mp4").is_file() and (tmp_path / VIDEO / "manifest.json").is_file()
    assert app_module._local_public_stats() == stats_before
    assert client.delete(f"/api/videos/{VIDEO}").status_code == 404
