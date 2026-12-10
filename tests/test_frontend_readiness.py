import json

from runtime_health import frontend_readiness

SERVER_URL = "https://project.supabase.co"


def _dist(tmp_path, config=None):
    dist = tmp_path / "dist"
    dist.mkdir()
    if config is not None:
        (dist / "build-config.json").write_text(json.dumps(config), encoding="utf-8")
    return dist


def test_production_requires_a_built_frontend(tmp_path):
    result = frontend_readiness(tmp_path / "missing", production=True, server_supabase_url=SERVER_URL)
    assert result == {"ok": False, "detail": "not built"}


def test_production_rejects_a_bundle_without_build_settings(tmp_path):
    result = frontend_readiness(_dist(tmp_path), production=True, server_supabase_url=SERVER_URL)
    assert result["ok"] is False


def test_production_rejects_demo_sign_in_bundle(tmp_path):
    dist = _dist(tmp_path, {"supabaseAuth": False, "supabaseUrl": None})
    result = frontend_readiness(dist, production=True, server_supabase_url=SERVER_URL)
    assert result == {"ok": False, "detail": "built without browser sign-in"}


def test_production_rejects_a_different_supabase_project(tmp_path):
    dist = _dist(tmp_path, {"supabaseAuth": True, "supabaseUrl": "https://other.supabase.co"})
    result = frontend_readiness(dist, production=True, server_supabase_url=SERVER_URL)
    assert result["ok"] is False
    assert "different" in result["detail"]


def test_production_accepts_matching_browser_sign_in(tmp_path):
    dist = _dist(tmp_path, {"supabaseAuth": True, "supabaseUrl": SERVER_URL + "/"})
    result = frontend_readiness(dist, production=True, server_supabase_url=SERVER_URL)
    assert result == {"ok": True, "detail": "built with browser sign-in"}


def test_development_allows_demo_sign_in(tmp_path):
    assert frontend_readiness(tmp_path / "missing", production=False, server_supabase_url="")["ok"] is True
    dist = _dist(tmp_path, {"supabaseAuth": False, "supabaseUrl": None})
    assert frontend_readiness(dist, production=False, server_supabase_url="")["ok"] is True
