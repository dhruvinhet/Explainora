"""Durable Supabase-backed video render worker.

Run this as a process separate from the Flask web service:

    python worker.py

The database claim function uses ``FOR UPDATE SKIP LOCKED``, so multiple
workers can poll safely. Web deployments should set JOB_EXECUTION_MODE=queue.
"""

from __future__ import annotations

import os
import logging
import signal
import socket
import threading
import time
import uuid
from pathlib import Path

from app import (
    DOC_DIRECTOR_ANCHOR_CHARS,
    run_scene_redo,
    DOC_MAX_CHARS,
    DOC_UPLOAD_DIR,
    _extract_document_text,
    _job_lease,
    _remove_local_account_jobs,
    _set_job,
    run_owned_job,
)
from supabase_store import supabase_store


POLL_SECONDS = max(0.5, float(os.environ.get("WORKER_POLL_SECONDS", "2")))
HEARTBEAT_SECONDS = max(10, int(os.environ.get("WORKER_HEARTBEAT_SECONDS", "30")))
# A running job's owner heartbeats every HEARTBEAT_SECONDS; three missed beats
# mean the owner died (crash, OOM kill, host restart). Every idle worker sweeps
# for such jobs each RECOVER_EVERY_SECONDS and requeues them (or fails them
# with a clear message once max_attempts is used up), so no job can sit in
# "running" forever after its worker dies.
STALE_AFTER_SECONDS = max(60, int(os.environ.get("WORKER_STALE_AFTER_SECONDS", "90")))
RECOVER_EVERY_SECONDS = max(10, int(os.environ.get("WORKER_RECOVER_EVERY_SECONDS", "30")))
# Upload copies are request-scoped and deleted as soon as they are parsed; a
# copy older than this was orphaned by a crashed process and is removed.
STALE_UPLOAD_SECONDS = max(600, int(os.environ.get("WORKER_STALE_UPLOAD_SECONDS", "3600")))
WORKER_ID = os.environ.get(
    "WORKER_ID", f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
)
_stop = threading.Event()
LOGGER = logging.getLogger(__name__)
_worker_status_lock = threading.Lock()
_last_worker_status: tuple[float, str, str | None] | None = None
_last_status_error_log_at = 0.0
WORKER_HEALTH_FILE = Path(
    os.environ.get(
        "WORKER_HEALTH_FILE",
        "/tmp/pencilvid-worker-heartbeat" if os.name != "nt" else "work/worker-heartbeat",
    )
)


def _request_stop(_signum=None, _frame=None) -> None:
    _stop.set()


def _touch_health(status: str, job_id: str | None = None) -> None:
    global _last_worker_status, _last_status_error_log_at
    WORKER_HEALTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    now = time.monotonic()
    with _worker_status_lock:
        if (
            _last_worker_status
            and _last_worker_status[1:] == (status, job_id)
            and now - _last_worker_status[0] < HEARTBEAT_SECONDS
        ):
            WORKER_HEALTH_FILE.write_text(str(time.time()), encoding="ascii")
            return
        try:
            supabase_store.set_worker_status(WORKER_ID, status, job_id)
            _last_worker_status = (now, status, job_id)
            WORKER_HEALTH_FILE.write_text(str(time.time()), encoding="ascii")
        except Exception as exc:
            if now - _last_status_error_log_at >= HEARTBEAT_SECONDS:
                LOGGER.warning(
                    "worker_status_update_failed",
                    extra={"error_type": type(exc).__name__},
                )
                _last_status_error_log_at = now


def _hydrate_payload(job: dict) -> tuple[dict, Path | None]:
    request_payload = job.get("request_payload")
    payload = dict(request_payload) if isinstance(request_payload, dict) else {}
    payload.update({
        "prompt": str(job.get("prompt") or ""),
        "duration_seconds": float(job.get("requested_duration_seconds") or 0),
        "audience": str(job.get("audience") or "general learner"),
        "style": str(job.get("style") or "default"),
        "mode": str(job.get("mode") or "batch"),
        "quality_mode": str(job.get("quality_mode") or "balanced"),
        "user_id": str(job.get("user_id") or ""),
        "source_document_id": job.get("source_document_id"),
    })
    downloaded_path: Path | None = None
    if job.get("source_document_id"):
        source = supabase_store.source_document_blob(str(job["source_document_id"]))
        if not source:
            raise RuntimeError("The source document could not be restored from durable storage")
        original_name, body = source
        suffix = Path(original_name).suffix.lower() or ".txt"
        downloaded_path = DOC_UPLOAD_DIR / f"worker-{uuid.uuid4().hex[:12]}{suffix}"
        downloaded_path.write_bytes(body)
        full_text = _extract_document_text(downloaded_path)[:DOC_MAX_CHARS]
        payload["full_source_text"] = full_text
        payload["source_text"] = full_text[:DOC_DIRECTOR_ANCHOR_CHARS]
    else:
        payload["full_source_text"] = ""
        payload["source_text"] = ""
    return payload, downloaded_path


def run_once() -> bool:
    job = supabase_store.claim_job(WORKER_ID)
    if not job:
        return run_redo_once()
    job_id = str(job["id"])
    _touch_health("busy", job_id)
    # Every status write for this claim is conditional on the worker's lease.
    with _job_lease(job_id, WORKER_ID):
        _run_claimed_job(job, job_id)
    return True


def run_redo_once() -> bool:
    """Claim and render one "explain this part simpler" scene redo."""
    try:
        redo = supabase_store.claim_scene_redo(WORKER_ID, STALE_AFTER_SECONDS)
    except Exception as exc:  # noqa: BLE001 - e.g. before the migration; retried next poll
        LOGGER.warning("scene_redo_claim_failed", extra={"error": type(exc).__name__})
        return False
    if not redo:
        return False
    _touch_health("busy", str(redo.get("video_id")))
    try:
        run_scene_redo(redo)
    finally:
        _touch_health("idle")
    return True


def _run_claimed_job(job: dict, job_id: str) -> None:
    downloaded_path: Path | None = None
    try:
        payload, downloaded_path = _hydrate_payload(job)
        _set_job(
            job_id,
            status="running",
            stage="starting",
            progress=max(1, int(job.get("progress") or 0)),
            detail="Render worker started",
            prompt=payload["prompt"],
            audience=payload["audience"],
            style=payload["style"],
            created_at=str(job.get("created_at") or ""),
            scenes=[],
            target_duration_seconds=payload["duration_seconds"],
            user_id=payload["user_id"],
            error=None,
        )
        run_owned_job(
            job_id, payload, WORKER_ID,
            on_heartbeat=lambda current: _touch_health("busy", current),
        )
    except Exception as exc:
        _set_job(
            job_id,
            status="failed",
            stage="failed",
            detail="Video generation failed",
            error=str(exc),
        )
    finally:
        if downloaded_path:
            downloaded_path.unlink(missing_ok=True)
        _touch_health("idle")


def _remove_orphaned_uploads(now: float | None = None) -> int:
    cutoff = (time.time() if now is None else now) - STALE_UPLOAD_SECONDS
    removed = 0
    for path in DOC_UPLOAD_DIR.glob("*"):
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def _maintenance_sweep() -> None:
    """Periodic recovery: stale jobs, interrupted account deletions, orphaned uploads."""
    try:
        recovered = supabase_store.recover_stale_jobs(STALE_AFTER_SECONDS)
        if recovered:
            LOGGER.warning("stale_jobs_recovered", extra={"count": recovered})
    except Exception:  # noqa: BLE001 - retried on the next sweep
        pass
    try:
        removed_job_ids = supabase_store.resume_pending_account_deletions()
        if removed_job_ids:
            _remove_local_account_jobs(removed_job_ids)
    except Exception:  # noqa: BLE001 - retried on the next sweep
        LOGGER.warning("account_deletion_resume_failed")
    try:
        _remove_orphaned_uploads()
    except Exception:  # noqa: BLE001 - retried on the next sweep
        pass


def main() -> None:
    if not supabase_store.enabled:
        raise SystemExit("The durable worker requires Supabase server credentials")
    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)
    _touch_health("idle")
    from tts_engine import prewarm_narrator
    prewarm_narrator()
    from asset_library import warm as warm_media_gate
    warm_media_gate()
    last_recovery = 0.0
    while not _stop.is_set():
        if time.monotonic() - last_recovery >= RECOVER_EVERY_SECONDS:
            last_recovery = time.monotonic()
            _maintenance_sweep()
        try:
            _touch_health("idle")
            worked = run_once()
        except Exception:
            worked = False
        if not worked:
            _stop.wait(POLL_SECONDS)
    try:
        _touch_health("stopped")
    except Exception:
        pass


if __name__ == "__main__":
    main()
