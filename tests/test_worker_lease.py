"""A render attempt writes, publishes and keeps running only while it owns the job."""
from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import app as app_module
from supabase_store import SupabaseStore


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
        return _Query(self.recorder, self.data)


def _store(data):
    store = SupabaseStore()
    store.enabled = True
    store.client = _Client(data)
    return store


def test_owned_status_write_requires_the_running_lease():
    store = _store([{"id": "abc"}])
    assert store.update_job("abc", {"progress": 40}, owner="worker-1") is True
    filters = store.client.recorder["filters"]
    assert ("eq", "status", "running") in filters
    assert ("eq", "locked_by", "worker-1") in filters
    # Zero rows updated: another worker or a cancellation holds the row now.
    assert _store([]).update_job("abc", {"progress": 40}, owner="worker-1") is False


def test_unowned_status_write_is_not_lease_filtered():
    store = _store([{"id": "abc"}])
    store.update_job("abc", {"status": "queued"})
    assert ("eq", "locked_by", "worker-1") not in store.client.recorder.get("filters", [])


def test_rejected_write_stops_the_render_and_suppresses_later_writes(monkeypatch):
    store = app_module.supabase_store
    writes = []

    def update_job(job_id, changes, owner=None):
        writes.append(changes)
        return False

    monkeypatch.setattr(store, "update_job", update_job)
    monkeypatch.setattr(store, "update_scene", MagicMock())
    with app_module._job_lease("feedfeedfeed", "worker-1"):
        app_module._set_job("feedfeedfeed", progress=10)
        assert app_module._job_lease_lost("feedfeedfeed")
        assert app_module._job_cancel_requested("feedfeedfeed")
        app_module._set_job("feedfeedfeed", progress=20)
        app_module._update_job_scene("feedfeedfeed", 0, status="done")
    assert writes == [{"progress": 10}]
    store.update_scene.assert_not_called()
    app_module._clear_job_cancellation("feedfeedfeed")


def test_rejected_heartbeat_stops_the_render(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "heartbeat_job", lambda job_id, worker_id: False)
    monkeypatch.setattr(store, "is_job_canceled", lambda job_id: False)
    monkeypatch.setattr(store, "update_job", lambda *a, **k: None)
    monkeypatch.setattr(app_module, "JOB_HEARTBEAT_SECONDS", 0.01)
    stopped = threading.Event()

    def render(job_id, payload):
        for _ in range(500):
            if app_module._job_cancel_requested(job_id):
                stopped.set()
                raise app_module.JobCanceled("stopped")
            threading.Event().wait(0.01)

    monkeypatch.setattr(app_module, "_run_answer_video_job", render)
    app_module.run_owned_job("beefbeefbeef", {"mode": "batch"}, "worker-1")
    assert stopped.is_set()


def test_publication_is_refused_without_the_lease(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "job_lease_active", lambda job_id, owner: False)
    monkeypatch.setattr(store, "complete_video", MagicMock())
    with app_module._job_lease("cafecafecafe", "worker-1"):
        with pytest.raises(app_module.JobCanceled):
            app_module._publish_completed_video("cafecafecafe", {"user_id": "u"}, {})
    store.complete_video.assert_not_called()
    app_module._clear_job_cancellation("cafecafecafe")


def test_late_cancellation_withdraws_the_published_video(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "job_lease_active", lambda job_id, owner: True)
    monkeypatch.setattr(store, "complete_video", MagicMock())
    # The guarded "completed" write matches no row: the job was canceled
    # while its files were uploading.
    monkeypatch.setattr(store, "update_job", lambda *a, **k: False)
    monkeypatch.setattr(store, "withdraw_unowned_video", MagicMock())
    with app_module._job_lease("dadadadadada", "worker-1"):
        with pytest.raises(app_module.JobCanceled):
            app_module._publish_completed_video("dadadadadada", {"user_id": "u"}, {"m": 1})
    store.complete_video.assert_called_once()
    store.withdraw_unowned_video.assert_called_once_with("u", "dadadadadada")
    app_module._clear_job_cancellation("dadadadadada")


def test_owned_publication_completes(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "job_lease_active", lambda job_id, owner: True)
    monkeypatch.setattr(store, "complete_video", MagicMock())
    monkeypatch.setattr(store, "update_job", lambda *a, **k: True)
    monkeypatch.setattr(store, "withdraw_unowned_video", MagicMock())
    with app_module._job_lease("abababababab", "worker-1"):
        app_module._publish_completed_video("abababababab", {"user_id": "u"}, {}, output_url="/x")
    assert app_module._get_job("abababababab")["status"] == "completed"
    store.withdraw_unowned_video.assert_not_called()


def _withdraw_store(status):
    store = SupabaseStore()
    store.enabled = True
    client = MagicMock()
    store.client = client
    client.table.return_value.select.return_value.eq.return_value.maybe_single.return_value.execute.return_value.data = (
        {"status": status} if status else None
    )
    store._storage_paths_below = MagicMock(return_value=["u/videos/j/final.mp4"])
    return store, client


def test_withdraw_keeps_a_video_its_current_owner_completed():
    store, client = _withdraw_store("completed")
    store.withdraw_unowned_video("u", "j")
    client.table.return_value.delete.assert_not_called()
    client.storage.from_.return_value.remove.assert_not_called()


def test_withdraw_after_cancellation_removes_rows_and_files():
    store, client = _withdraw_store("canceled")
    store.withdraw_unowned_video("u", "j")
    assert client.table.return_value.delete.call_count == 2
    client.storage.from_.return_value.remove.assert_called_once_with(["u/videos/j/final.mp4"])


def test_withdraw_while_a_replacement_runs_keeps_shared_files():
    store, client = _withdraw_store("running")
    store.withdraw_unowned_video("u", "j")
    assert client.table.return_value.delete.call_count == 2
    client.storage.from_.return_value.remove.assert_not_called()
