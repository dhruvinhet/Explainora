"""Dependency-aware health checks shared by HTTP and container probes."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any


_cache_lock = threading.Lock()
_cache: tuple[float, dict[str, Any]] | None = None


def _writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix="ready-", delete=True):
            pass
        return True
    except OSError:
        return False


def _normalized_url(value: Any) -> str:
    return str(value or "").strip().rstrip("/").lower()


def frontend_readiness(frontend_dist: Path, *, production: bool, server_supabase_url: str) -> dict[str, Any]:
    """The built bundle exists and was built with working browser sign-in.

    A bundle built without the public Supabase settings falls back to demo
    sign-in, while production API routes require a real Supabase session,
    so such a release would look healthy but nobody could reach their data.
    """
    if not frontend_dist.is_dir():
        return {"ok": not production, "detail": "not built" if production else "development fallback"}
    try:
        config = json.loads((frontend_dist / "build-config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"ok": not production, "detail": "build settings missing"}
    if not isinstance(config, dict) or config.get("supabaseAuth") is not True:
        return {"ok": not production, "detail": "built without browser sign-in"}
    server_url = _normalized_url(server_supabase_url)
    if server_url and _normalized_url(config.get("supabaseUrl")) != server_url:
        return {"ok": False, "detail": "browser and server use different Supabase projects"}
    return {"ok": True, "detail": "built with browser sign-in"}


def check_readiness(
    *, store, frontend_dist: Path, work_dir: Path, output_dir: Path,
    production: bool, cache_seconds: float = 10.0,
) -> dict[str, Any]:
    global _cache
    now = time.monotonic()
    with _cache_lock:
        if _cache and now - _cache[0] < cache_seconds:
            return dict(_cache[1])

    from animated_scene import fast_svg_animation_available
    from tts_engine import resolve_backend

    checks: dict[str, dict[str, Any]] = {
        "frontend": frontend_readiness(
            frontend_dist,
            production=production,
            server_supabase_url=getattr(store, "url", "") if store.enabled else "",
        ),
        "work_directory": {"ok": _writable(work_dir), "detail": "writable"},
        "output_directory": {"ok": _writable(output_dir), "detail": "writable"},
        "ffmpeg": {"ok": bool(shutil.which(os.environ.get("FFMPEG_BIN", "ffmpeg"))), "detail": "available"},
        "ffprobe": {"ok": bool(shutil.which(os.environ.get("FFPROBE_BIN", "ffprobe"))), "detail": "available"},
    }
    try:
        checks["tts"] = {"ok": True, "detail": resolve_backend()}
    except Exception:
        checks["tts"] = {"ok": False, "detail": "unavailable"}
    try:
        renderer_ready = bool(fast_svg_animation_available())
        checks["svg_renderer"] = {
            "ok": renderer_ready,
            "detail": "available" if renderer_ready else "unavailable",
        }
    except Exception:
        checks["svg_renderer"] = {"ok": False, "detail": "unavailable"}
    if production:
        from llm_provider import llm_configuration_readiness

        checks["llm"] = llm_configuration_readiness()

    persistence = store.readiness()
    if store.enabled:
        checks.update(persistence)
        if production:
            checks["worker"] = store.worker_readiness(
                int(os.environ.get("WORKER_HEALTH_MAX_AGE_SECONDS", "90"))
            )
    else:
        checks["database"] = {
            "ok": not production,
            "detail": "not required in development" if not production else "not configured",
        }
        checks["storage"] = dict(checks["database"])

    result = {
        "status": "ready" if all(item["ok"] for item in checks.values()) else "not_ready",
        "checks": checks,
    }
    with _cache_lock:
        _cache = (now, result)
    return dict(result)
