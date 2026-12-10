import pytest

import app as app_module


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(app_module, "_public_stats_cache", None)


def test_public_stats_are_counted_from_the_store_and_cached(monkeypatch):
    calls = []

    def counts():
        calls.append(1)
        return {"videos": 4, "scenes": 30}

    monkeypatch.setattr(app_module.supabase_store, "enabled", True)
    monkeypatch.setattr(app_module.supabase_store, "public_stats", counts)
    client = app_module.app.test_client()

    first = client.get("/api/public/stats")
    second = client.get("/api/public/stats")

    assert first.status_code == 200
    assert first.get_json() == {"explanations": 4, "scenesRendered": 30, "averageScenes": 7.5}
    assert "max-age=600" in first.headers["Cache-Control"]
    assert second.get_json() == first.get_json()
    assert len(calls) == 1


def test_public_stats_refresh_after_the_cache_expires(monkeypatch):
    values = iter([{"videos": 1, "scenes": 5}, {"videos": 2, "scenes": 9}])
    monkeypatch.setattr(app_module.supabase_store, "enabled", True)
    monkeypatch.setattr(app_module.supabase_store, "public_stats", lambda: next(values))
    client = app_module.app.test_client()

    assert client.get("/api/public/stats").get_json()["explanations"] == 1
    cached_at, payload = app_module._public_stats_cache
    monkeypatch.setattr(app_module, "_public_stats_cache", (cached_at - app_module.PUBLIC_STATS_TTL_SECONDS, payload))
    assert client.get("/api/public/stats").get_json()["explanations"] == 2


def test_public_stats_report_unavailable_instead_of_inventing_numbers(monkeypatch):
    def broken():
        raise RuntimeError("database down")

    monkeypatch.setattr(app_module.supabase_store, "enabled", True)
    monkeypatch.setattr(app_module.supabase_store, "public_stats", broken)
    response = app_module.app.test_client().get("/api/public/stats")

    assert response.status_code == 503
    assert response.get_json()["code"] == "stats_unavailable"
    assert app_module._public_stats_cache is None


def test_public_stats_without_videos_have_no_average(monkeypatch):
    monkeypatch.setattr(app_module.supabase_store, "enabled", True)
    monkeypatch.setattr(app_module.supabase_store, "public_stats", lambda: {"videos": 0, "scenes": 0})
    body = app_module.app.test_client().get("/api/public/stats").get_json()
    assert body == {"explanations": 0, "scenesRendered": 0, "averageScenes": None}


def test_local_mode_counts_finished_local_videos(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module.supabase_store, "enabled", False)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    body = app_module.app.test_client().get("/api/public/stats").get_json()
    assert body == {"explanations": 0, "scenesRendered": 0, "averageScenes": None}
