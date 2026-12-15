import copy
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from dotenv import load_dotenv
from flask import Flask, Response, g, jsonify, render_template, request, send_from_directory
from flask_socketio import SocketIO, disconnect, join_room
from werkzeug.exceptions import HTTPException
from werkzeug.utils import secure_filename

from observability import configure_logging, install_request_logging

# Windows services and redirected processes commonly expose a legacy CP1252
# console. LLM output is Unicode, so diagnostic prints must never be able to
# abort an otherwise successful generation request.
for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if callable(_reconfigure):
        try:
            _reconfigure(encoding="utf-8", errors="backslashreplace")
        except (OSError, ValueError):
            pass

load_dotenv()
configure_logging()

ENABLE_STREAMING = (
    os.environ.get("USE_STREAMING", "1").strip().lower()
    in {"1", "true", "yes", "on"}
)

from director import create_video_plan, narration_word_count
from tts_engine import (
    audio_duration_seconds, pad_wav_to_duration, resolve_backend, scene_speech_target,
    synthesize, synthesize_to_duration,
)
MAX_SCENE_BOUNDARY_PAUSE_SECONDS = max(0.0, float(os.environ.get("MAX_SCENE_BOUNDARY_PAUSE_SECONDS", "0.9")))
from video_engine import (
    concat_scene_videos, render_scene_video, render_scene_video_sequence,
    svg_to_png, write_manifest,
)
from quality_report import visual_quality_from_evaluation, write_canvas_evaluation
from explanation_quality import assess_visual_anchor_coverage
from continuity_engine import ContinuityCoordinator, continuity_planner_instruction
from graphics_style import apply_graphic_style
from freeform_repair import repair_post_continuity_plan
from visual_engine import (
    PLAN_REVIEW_MODE,
    PLANNER_MODEL,
    create_visual_plan,
    compile_static_beat_states,
    materialize_static_visual_state,
    normalize_visual_plan,
    render_visual_plan,
    beat_visual_timeline_instruction,
    evaluate_pre_render_quality_gate,
)
from job_runtime import JobRuntimeConfig, activate_runtime
from duration_calibrator import record_text_sample
from animated_scene import (
    ANIM_ENABLED,
    FALLBACK_DURATIONS,
    MAX_ANIMATIONS_PER_SCENE,
    parse_animations_from_plan,
    render_animated_segment,
    fast_svg_animation_available,
)
from visual_quality import CandidateRegistry, semantic_fallback_plan
from run_log import log_local_transform
from supabase_store import AccountDeletionIncomplete, SoftDeleteUnavailable, supabase_store
from chat_api import chat_api


BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", BASE_DIR / "outputs"))
WORK_DIR = Path(os.environ.get("WORK_DIR", BASE_DIR / "work"))
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
WORK_DIR.mkdir(parents=True, exist_ok=True)

MAX_WORKERS = max(
    1,
    int(os.environ.get("MAX_WORKERS", "4"))
)

MAX_VISUAL_WORKERS = max(
    1,
    int(os.environ.get("MAX_VISUAL_WORKERS", "2"))
)


def _salvage_single_render_element(
    plan: Dict[str, Any], *, sketch: bool,
) -> Optional[Tuple[Dict[str, Any], str, List[str], Dict[str, Any]]]:
    """Isolate one broken element while preserving the surrounding composition.

    A semantic label is substituted at the same location.  The search is
    bounded so a malformed decorative path cannot force replacement of an
    otherwise strong illustration.
    """
    elements = plan.get("elements") if isinstance(plan, dict) else None
    if not isinstance(elements, list):
        return None
    for index, offending in enumerate(elements[:24]):
        if not isinstance(offending, dict):
            continue
        candidate = copy.deepcopy(plan)
        candidate_elements = candidate.get("elements", [])
        removed = candidate_elements.pop(index)
        label = str(
            removed.get("text") or removed.get("query") or removed.get("id") or "item"
        ).replace("_", " ").strip()[:42]
        if label:
            candidate_elements.append({
                "type": "text", "id": f"salvaged_{removed.get('id', index)}",
                "text": label, "x": removed.get("x", 640),
                "y": removed.get("y", 360), "font_size": 18,
                "font_weight": "bold", "align": "center", "layer": 8,
                "semantic_refs": copy.deepcopy(removed.get("semantic_refs", [])),
                "label_for": removed.get("label_for"),
            })
        try:
            svg, icons = render_visual_plan(candidate, sketch=sketch)
        except Exception:
            continue
        candidate["_render_salvage"] = {
            "strategy": "single_element_semantic_substitution",
            "offending_element": copy.deepcopy(offending),
            "replacement_label": label,
        }
        return candidate, svg, icons, offending
    return None
try:
    from api_key_pool import recommended_provider_workers
    from llm_provider import get_llm_config

    MAX_VISUAL_WORKERS = recommended_provider_workers(
        get_llm_config("planner").provider, MAX_VISUAL_WORKERS
    )
except Exception:
    pass

DURATION_TOLERANCE_SECONDS = float(
    os.environ.get(
        "DURATION_TOLERANCE_SECONDS",
        "20",
    )
)

MAX_SCRIPT_REVISIONS = int(
    os.environ.get(
        "MAX_SCRIPT_REVISIONS",
        "3",
    )
)

app = Flask(__name__, template_folder="templates")
install_request_logging(app)
app.register_blueprint(chat_api)

APP_ENV = os.environ.get("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"
MAINTENANCE_MODE = os.environ.get("MAINTENANCE_MODE", "0").strip().lower() in {
    "1", "true", "yes", "on",
}
MAX_UPLOAD_BYTES = max(1, int(os.environ.get("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024))))
MAX_PROMPT_CHARS = max(100, int(os.environ.get("MAX_PROMPT_CHARS", "4000")))
MAX_VIDEO_DURATION_SECONDS = max(20, int(os.environ.get("MAX_VIDEO_DURATION_SECONDS", "1800")))
GENERATION_RATE_LIMIT = max(1, int(os.environ.get("GENERATION_RATE_LIMIT", "10")))
GENERATION_RATE_WINDOW_SECONDS = max(1, int(os.environ.get("GENERATION_RATE_WINDOW_SECONDS", "3600")))
PASSWORD_RESET_RATE_LIMIT = max(1, int(os.environ.get("PASSWORD_RESET_RATE_LIMIT", "3")))
PASSWORD_RESET_RATE_WINDOW_SECONDS = max(
    60, int(os.environ.get("PASSWORD_RESET_RATE_WINDOW_SECONDS", "3600"))
)
JOB_EXECUTION_MODE = os.environ.get(
    "JOB_EXECUTION_MODE", "queue" if IS_PRODUCTION else "inline"
).strip().lower()
if JOB_EXECUTION_MODE not in {"inline", "queue"}:
    raise RuntimeError("JOB_EXECUTION_MODE must be 'inline' or 'queue'")
if IS_PRODUCTION and JOB_EXECUTION_MODE != "queue":
    raise RuntimeError("Production requires JOB_EXECUTION_MODE=queue")
if IS_PRODUCTION and not supabase_store.enabled:
    raise RuntimeError("Production requires SUPABASE_URL and SUPABASE_SECRET_KEY")

app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES + (256 * 1024)

_configured_origins = [
    value.strip() for value in os.environ.get(
        "ALLOWED_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173"
    ).split(",") if value.strip()
]
if IS_PRODUCTION and not _configured_origins:
    raise RuntimeError("ALLOWED_ORIGINS is required in production")

_media_signing_key = os.environ.get("MEDIA_SIGNING_KEY", "").encode("utf-8")
if IS_PRODUCTION and len(_media_signing_key) < 32:
    raise RuntimeError("MEDIA_SIGNING_KEY must contain at least 32 characters in production")
if not _media_signing_key:
    _media_signing_key = uuid.uuid4().hex.encode("ascii")


@app.before_request
def maintenance_gate():
    """Stop user traffic while preserving operational health endpoints."""
    if not MAINTENANCE_MODE or request.path in {"/healthz", "/readyz"}:
        return None

    wants_json = (
        request.path.startswith(("/api/", "/media/", "/outputs/", "/segments/"))
        or request.is_json
        or request.accept_mimetypes.best == "application/json"
    )
    if wants_json:
        response = jsonify({
            "error": "maintenance",
            "message": "PencilVid is temporarily unavailable while an update is applied.",
        })
    else:
        response = Response(render_template("maintenance.html"), mimetype="text/html")
    response.status_code = 503
    response.headers["Cache-Control"] = "no-store"
    response.headers["Retry-After"] = "300"
    return response

socketio = SocketIO(
    app,
    cors_allowed_origins=_configured_origins,
    async_mode="threading",
    logger=False,
    engineio_logger=False,
) if ENABLE_STREAMING else None

_jobs: Dict[str, Dict[str, Any]] = {}
_jobs_lock = threading.Lock()
_job_cancel_events: Dict[str, threading.Event] = {}
_job_cancel_lock = threading.Lock()


class JobCanceled(RuntimeError):
    """Raised cooperatively when a user cancels an active render."""


def _request_job_cancellation(job_id: str) -> None:
    with _job_cancel_lock:
        _job_cancel_events.setdefault(job_id, threading.Event()).set()


def _clear_job_cancellation(job_id: str) -> None:
    with _job_cancel_lock:
        _job_cancel_events.pop(job_id, None)


def _job_cancel_requested(job_id: str) -> bool:
    with _job_cancel_lock:
        return bool(
            job_id in _job_cancel_events and _job_cancel_events[job_id].is_set()
        )


def _raise_if_job_canceled(job_id: str) -> None:
    if _job_cancel_requested(job_id):
        raise JobCanceled("Video generation was canceled")


# Render leases. A worker (or the inline web renderer) owns a running job while
# its id is in ``video_jobs.locked_by``. Every durable write made during the
# render is conditional on that lease; the first rejected write or heartbeat
# marks the lease lost and stops the render cooperatively, so a stale attempt
# can neither overwrite its replacement nor publish after a cancellation.
_job_leases: Dict[str, str] = {}
_lost_job_leases: set = set()
_job_lease_lock = threading.Lock()


@contextmanager
def _job_lease(job_id: str, worker_id: str):
    with _job_lease_lock:
        previous = _job_leases.get(job_id)
        _job_leases[job_id] = worker_id
        if previous is None:
            _lost_job_leases.discard(job_id)
    try:
        yield
    finally:
        with _job_lease_lock:
            if previous is None:
                _job_leases.pop(job_id, None)
                _lost_job_leases.discard(job_id)
            else:
                _job_leases[job_id] = previous


def _job_lease_owner(job_id: str) -> Optional[str]:
    with _job_lease_lock:
        return _job_leases.get(job_id)


def _job_lease_lost(job_id: str) -> bool:
    with _job_lease_lock:
        return job_id in _lost_job_leases


def _lose_job_lease(job_id: str) -> None:
    with _job_lease_lock:
        if job_id not in _job_leases:
            return
        _lost_job_leases.add(job_id)
    app.logger.warning("Render lease lost for job %s; stopping this attempt", job_id)
    _request_job_cancellation(job_id)


import llm_provider as _llm_provider_module  # noqa: E402

_llm_provider_module.set_cancel_hook(_raise_if_job_canceled)


def _set_local_job_canceled(job_id: str) -> None:
    with _jobs_lock:
        _jobs.setdefault(job_id, {}).update({
            "status": "canceled",
            "stage": "canceled",
            "detail": "Canceled by user",
            "error": None,
        })

# Streaming-mode bookkeeping (segments queue + per-job plan cache).
_segment_state: Dict[str, Dict[str, Any]] = {}
_segment_state_lock = threading.Lock()

STREAM_PLAYER_ROUTE = "/stream" if ENABLE_STREAMING else None


def _auth_error_status(message: Optional[str]) -> int:
    return 503 if message and "temporarily unavailable" in message.lower() else 401


def _account_subject_hash(value: str) -> str:
    normalized = value.strip().lower().encode("utf-8")
    return hmac.new(_media_signing_key, normalized, hashlib.sha256).hexdigest()


def _audit_account_event(
    subject: str, event_type: str, outcome: str, metadata: Optional[Dict[str, Any]] = None,
) -> None:
    supabase_store.record_security_event(
        _account_subject_hash(subject),
        event_type,
        outcome,
        str(getattr(g, "request_id", "")),
        metadata,
    )


def _remove_local_account_jobs(job_ids: List[str]) -> None:
    """Remove only validated per-job directories beneath configured roots."""
    with _jobs_lock:
        for job_id in job_ids:
            _jobs.pop(job_id, None)
    with _segment_state_lock:
        for job_id in job_ids:
            _segment_state.pop(job_id, None)
    for job_id in job_ids:
        if not re.fullmatch(r"[0-9a-f]{12}", job_id):
            continue
        for root in (WORK_DIR, OUTPUT_DIR):
            root_path = root.resolve()
            target = (root_path / job_id).resolve()
            if target.parent == root_path and target.is_dir():
                shutil.rmtree(target)


def _authorized_job(job_id: str) -> Tuple[Optional[str], Optional[Tuple[Any, int]]]:
    user_id, error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if error:
        return None, (jsonify({"error": error}), _auth_error_status(error))
    if not supabase_store.owns_job(user_id, job_id):
        return user_id, (jsonify({"error": "resource not found"}), 404)
    return user_id, None


def _signed_media_url(path: str, ttl_seconds: int = 900) -> str:
    expires = int(time.time()) + max(30, ttl_seconds)
    # The signature covers the path only (as checked against request.path),
    # so a version query such as ``?v=2`` can ride along.
    payload = f"{path.split('?', 1)[0]}|{expires}".encode("utf-8")
    signature = hmac.new(_media_signing_key, payload, hashlib.sha256).hexdigest()
    separator = "&" if "?" in path else "?"
    return f"{path}{separator}expires={expires}&signature={signature}"


def _valid_media_signature() -> bool:
    try:
        expires = int(request.args.get("expires", "0"))
    except ValueError:
        return False
    if expires < int(time.time()) or expires > int(time.time()) + 3600:
        return False
    payload = f"{request.path}|{expires}".encode("utf-8")
    expected = hmac.new(_media_signing_key, payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, request.args.get("signature", ""))


def _authorize_media(job_id: str) -> Optional[Tuple[Any, int]]:
    if _valid_media_signature():
        return None
    _, response = _authorized_job(job_id)
    return response


def _require_admin() -> Tuple[Optional[str], Optional[Tuple[Any, int]]]:
    user_id, error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if error:
        return None, (jsonify({"error": error}), _auth_error_status(error))
    if not supabase_store.enabled:
        if os.environ.get("ALLOW_LOCAL_DEBUG_ENDPOINTS", "0") != "1":
            return None, (jsonify({"error": "not found"}), 404)
        return user_id, None
    admins = {
        item.strip() for item in os.environ.get("ADMIN_USER_IDS", "").split(",")
        if item.strip()
    }
    if not user_id or user_id not in admins:
        return user_id, (jsonify({"error": "not found"}), 404)
    return user_id, None


def _secure_local_media_urls(job: Dict[str, Any]) -> Dict[str, Any]:
    secured = copy.deepcopy(job)
    for key in ("output_url", "manifest_url", "evaluation_url", "stream_url"):
        value = secured.get(key)
        if isinstance(value, str) and value.startswith("/"):
            secured[key] = _signed_media_url(value)
    for scene in secured.get("scenes", []):
        for key in ("image_url", "imageUrl", "video_url", "videoUrl"):
            value = scene.get(key)
            if isinstance(value, str) and value.startswith("/"):
                scene[key] = _signed_media_url(value)
    return secured


@app.errorhandler(413)
def request_too_large(_error):
    return jsonify({"error": f"Upload exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"}), 413


def _is_api_request() -> bool:
    return request.path == "/api" or request.path.startswith("/api/")


@app.errorhandler(HTTPException)
def api_http_error(error: HTTPException):
    """Every /api error is JSON with the same shape: {"error", "code"}."""
    if not _is_api_request():
        return error
    code = re.sub(r"[^a-z0-9]+", "_", str(error.name or "error").lower()).strip("_")
    return jsonify({"error": error.description or error.name, "code": code}), error.code or 500


@app.errorhandler(Exception)
def api_unhandled_error(error: Exception):
    if isinstance(error, HTTPException):
        return api_http_error(error)
    app.logger.error(
        "Unhandled error on %s %s: %s", request.method, request.path, type(error).__name__,
        exc_info=error,
    )
    if _is_api_request():
        return jsonify({"error": "The server could not complete this request", "code": "internal_error"}), 500
    return "Internal Server Error", 500


def _json_object() -> Tuple[Dict[str, Any], Optional[Tuple[Any, int]]]:
    """The request's JSON body as a dict; an empty body is ``{}``.

    Anything else (malformed JSON, an array, a string, a number) is rejected
    with a 400 instead of failing later on ``.get``.
    """
    if not request.get_data(cache=True):
        return {}, None
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return {}, (jsonify({"error": "Request body must be a JSON object", "code": "invalid_json"}), 400)
    return data, None


_TRUE_FORM_VALUES = {"1", "true", "yes", "on"}
_FALSE_FORM_VALUES = {"0", "false", "no", "off", ""}
VIDEO_QUALITY_MODES = {"fast", "balanced", "rich"}
VIDEO_MODES = {"", "streaming", "stream", "batch"}
MAX_AUDIENCE_CHARS = 80


def _bool_field(value: Any) -> Optional[bool]:
    """A JSON boolean or a form-style boolean string; ``ValueError`` otherwise."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUE_FORM_VALUES:
            return True
        if normalized in _FALSE_FORM_VALUES:
            return False
    raise ValueError


def _video_request_error(message: str, field: str) -> Tuple[Any, int]:
    return jsonify({"error": message, "code": "invalid_request", "field": field}), 400


def _validated_video_request(data: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[Tuple[Any, int]]]:
    """Validate every generation field once; returns normalized values."""
    prompt = data.get("prompt", "")
    if not isinstance(prompt, str):
        return {}, _video_request_error("prompt must be text", "prompt")
    prompt = prompt.strip()
    if not prompt:
        return {}, _video_request_error("prompt is required", "prompt")
    if len(prompt) > MAX_PROMPT_CHARS:
        return {}, _video_request_error(f"prompt must be at most {MAX_PROMPT_CHARS} characters", "prompt")

    raw_duration = data.get("duration_seconds", 120)
    try:
        if isinstance(raw_duration, bool) or not isinstance(raw_duration, (int, float, str)):
            raise ValueError
        duration_seconds = float(raw_duration)
    except (TypeError, ValueError):
        return {}, _video_request_error("duration_seconds must be a number", "duration_seconds")
    if not math.isfinite(duration_seconds) or duration_seconds < 20 or duration_seconds > MAX_VIDEO_DURATION_SECONDS:
        return {}, _video_request_error(
            f"duration_seconds must be between 20 and {MAX_VIDEO_DURATION_SECONDS}", "duration_seconds"
        )

    audience = data.get("audience", "general learner")
    if audience is None or audience == "":
        audience = "general learner"
    if not isinstance(audience, str) or len(audience.strip()) > MAX_AUDIENCE_CHARS:
        return {}, _video_request_error(
            f"audience must be text of at most {MAX_AUDIENCE_CHARS} characters", "audience"
        )

    style = data.get("style", "")
    if style is None:
        style = ""
    if not isinstance(style, str) or not re.fullmatch(r"[A-Za-z0-9_-]{0,40}", style.strip()):
        return {}, _video_request_error("style must be a short style name", "style")

    quality_mode = data.get("quality_mode") or "balanced"
    if not isinstance(quality_mode, str) or quality_mode.strip().lower() not in VIDEO_QUALITY_MODES:
        return {}, _video_request_error("quality_mode must be fast, balanced or rich", "quality_mode")

    mode = data.get("mode", "")
    if mode is None:
        mode = ""
    if not isinstance(mode, str) or mode.strip().lower() not in VIDEO_MODES:
        return {}, _video_request_error("mode must be streaming or batch", "mode")

    try:
        captions = _bool_field(data.get("captions"))
    except ValueError:
        return {}, _video_request_error("captions must be true or false", "captions")
    try:
        sketch = bool(_bool_field(data.get("sketch", False)))
    except ValueError:
        return {}, _video_request_error("sketch must be true or false", "sketch")

    try:
        review = bool(_bool_field(data.get("review", False)))
    except ValueError:
        return {}, _video_request_error("review must be true or false", "review")

    source_document_id = data.get("source_document_id")
    if source_document_id in (None, ""):
        source_document_id = None
    elif not isinstance(source_document_id, str) or not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", source_document_id
    ):
        return {}, _video_request_error("source_document_id is not a valid document id", "source_document_id")

    return {
        "prompt": prompt,
        "duration_seconds": duration_seconds,
        "audience": audience.strip() or "general learner",
        "style": style.strip().lower(),
        "quality_mode": quality_mode.strip().lower(),
        "mode": mode.strip().lower(),
        "captions": captions,
        "sketch": sketch,
        "review": review,
        "source_document_id": source_document_id,
    }, None


def _recovery_redirect_url() -> str:
    """Recovery links return to the requesting site only when it is allow-listed."""
    origin = (request.headers.get("Origin") or "").rstrip("/")
    allowed = [value.rstrip("/") for value in _configured_origins]
    base = origin if origin in allowed else (allowed[0] if allowed else request.host_url.rstrip("/"))
    return f"{base}/auth/recovery"


@app.route("/api/account/password-reset-request", methods=["POST"])
def account_password_reset_request():
    """Rate-limit, audit and send a recovery email without revealing account existence.

    The server is the only sender: the email goes out through Supabase Auth
    only after this limiter allows it, so the limit is enforced here rather
    than depending on the browser or Supabase's separate throttling.
    """
    data, invalid = _json_object()
    if invalid:
        return invalid
    email = str(data.get("email") or "").strip().lower()
    if not email or len(email) > 320 or "@" not in email:
        return jsonify({"error": "Enter a valid email address", "code": "invalid_request", "field": "email"}), 400
    if supabase_store.enabled:
        try:
            rate = supabase_store.consume_rate_limit(
                f"password-reset:{_account_subject_hash(email)}",
                PASSWORD_RESET_RATE_LIMIT,
                PASSWORD_RESET_RATE_WINDOW_SECONDS,
            )
        except Exception as exc:
            # Fail closed: without a working limiter no email is sent.
            app.logger.warning("Password reset limiter unavailable: %s", type(exc).__name__)
            rate = None
        if rate is None:
            _audit_account_event(email, "password_reset", "failed")
        elif not rate.get("allowed"):
            _audit_account_event(email, "password_reset", "blocked")
        else:
            try:
                supabase_store.send_password_recovery(email, _recovery_redirect_url())
                _audit_account_event(email, "password_reset", "requested")
            except Exception as exc:
                app.logger.warning("Password recovery email failed: %s", type(exc).__name__)
                _audit_account_event(email, "password_reset", "failed")
    return jsonify({"accepted": True}), 202


@app.route("/api/account/password-reset-complete", methods=["POST"])
def account_password_reset_complete():
    user_id, error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if error:
        return jsonify({"error": error}), _auth_error_status(error)
    if user_id:
        _audit_account_event(user_id, "password_reset", "succeeded")
    return jsonify({"recorded": True})


@app.route("/api/account/password", methods=["POST"])
def account_password_change():
    user, error = supabase_store.authenticated_user(request.headers.get("Authorization", ""))
    if error or not user:
        return jsonify({"error": error or "Authentication required"}), _auth_error_status(error)
    user_id = str(user.get("id") or "")
    email = str(user.get("email") or "")
    data, invalid = _json_object()
    if invalid:
        return invalid
    current_password = str(data.get("current_password") or "")
    new_password = str(data.get("new_password") or "")
    confirmation = str(data.get("new_password_confirmation") or "")
    if len(current_password) < 1:
        return jsonify({"error": "Enter your current password"}), 400
    if len(new_password) < 8:
        return jsonify({"error": "New password must contain at least 8 characters"}), 400
    if new_password != confirmation:
        return jsonify({"error": "New passwords do not match"}), 400
    if new_password == current_password:
        return jsonify({"error": "Choose a password different from your current password"}), 400
    verified, reauth_error = supabase_store.reauthenticate_password(user_id, email, current_password)
    if not verified:
        _audit_account_event(user_id, "password_change", "rejected", {"reason": "reauthentication"})
        return jsonify({"error": reauth_error or "Current password is incorrect"}), _auth_error_status(reauth_error)
    try:
        supabase_store.update_account_password(user_id, new_password)
    except Exception:
        _audit_account_event(user_id, "password_change", "failed")
        return jsonify({"error": "Password could not be changed right now"}), 503
    _audit_account_event(user_id, "password_change", "succeeded")
    return jsonify({"changed": True, "reauthentication_required": True})


@app.route("/api/account", methods=["DELETE"])
def account_delete():
    user, error = supabase_store.authenticated_user(request.headers.get("Authorization", ""))
    if error or not user:
        return jsonify({"error": error or "Authentication required"}), _auth_error_status(error)
    user_id = str(user.get("id") or "")
    email = str(user.get("email") or "")
    data, invalid = _json_object()
    if invalid:
        return invalid
    password = str(data.get("current_password") or "")
    if data.get("confirmation") != "DELETE MY ACCOUNT":
        return jsonify({"error": "Type DELETE MY ACCOUNT to confirm"}), 400
    if not password:
        return jsonify({"error": "Enter your current password"}), 400
    _audit_account_event(user_id, "account_deletion", "requested")
    verified, reauth_error = supabase_store.reauthenticate_password(user_id, email, password)
    if not verified:
        _audit_account_event(user_id, "account_deletion", "rejected", {"reason": "reauthentication"})
        return jsonify({"error": reauth_error or "Current password is incorrect"}), _auth_error_status(reauth_error)
    try:
        job_ids = supabase_store.delete_account(user_id)
    except AccountDeletionIncomplete:
        # The account is locked and its deletion is resumed automatically by
        # the render worker, so the user is told it is under way, not failed.
        _audit_account_event(user_id, "account_deletion", "failed", {"resumable": True})
        return jsonify({
            "deleted": False,
            "pending": True,
            "message": "Your account deletion has started and will finish automatically within a few minutes.",
        }), 202
    except RuntimeError as exc:
        if str(exc) == "active_jobs":
            _audit_account_event(user_id, "account_deletion", "blocked", {"reason": "active_jobs"})
            return jsonify({"error": "Wait for active video generations to finish before deleting your account"}), 409
        _audit_account_event(user_id, "account_deletion", "failed")
        return jsonify({"error": "Account deletion could not be completed safely"}), 503
    except Exception:
        _audit_account_event(user_id, "account_deletion", "failed")
        return jsonify({"error": "Account deletion could not be completed safely"}), 503
    _remove_local_account_jobs(job_ids)
    _audit_account_event(user_id, "account_deletion", "succeeded", {"jobs_removed": len(job_ids)})
    return jsonify({"deleted": True})


@app.route("/healthz")
def health_check():
    """Liveness only: this process can accept and return HTTP."""
    return jsonify({
        "status": "ok",
        "service": "pencilvid-web",
        "version": os.environ.get("APP_VERSION", "development"),
    })


@app.route("/readyz")
def readiness_check():
    """Readiness: required database, storage, and render tools are usable."""
    if MAINTENANCE_MODE:
        return jsonify({
            "status": "maintenance",
            "service": "pencilvid-web",
            "version": os.environ.get("APP_VERSION", "development"),
            "checks": {"maintenance_mode": {"ok": False, "detail": "enabled"}},
        }), 503

    from runtime_health import check_readiness

    result = check_readiness(
        store=supabase_store,
        frontend_dist=FRONTEND_DIST,
        work_dir=WORK_DIR,
        output_dir=OUTPUT_DIR,
        production=IS_PRODUCTION,
    )
    result.update({
        "service": "pencilvid-web",
        "version": os.environ.get("APP_VERSION", "development"),
    })
    return jsonify(result), 200 if result["status"] == "ready" else 503


def _set_job(job_id: str, **changes: Any) -> None:
    with _jobs_lock:
        _jobs.setdefault(job_id, {}).update(changes)
    owner = _job_lease_owner(job_id)
    if owner and _job_lease_lost(job_id):
        return
    written = supabase_store.update_job(job_id, changes, owner=owner)
    if owner and written is False:
        _lose_job_lease(job_id)


def _get_job(job_id: str) -> Dict[str, Any]:
    with _jobs_lock:
        return dict(_jobs.get(job_id, {}))


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _job_scene_from_plan(scene: Dict[str, Any]) -> Dict[str, Any]:
    scene_id = max(1, int(scene.get("id", 1)))
    return {
        "index": scene_id - 1,
        "title": str(
            scene.get("teaching_beat")
            or scene.get("title")
            or f"Scene {scene_id}"
        ),
        "narration": str(scene.get("narration", "")),
        "status": "pending",
        "image_url": None,
        "video_url": None,
    }


def _set_job_plan(job_id: str, plan: Dict[str, Any]) -> None:
    scenes = [
        _job_scene_from_plan(scene)
        for scene in plan.get("scenes", [])
        if isinstance(scene, dict)
    ]
    _set_job(
        job_id,
        title=str(plan.get("title") or ""),
        description=str(
            plan.get("scope_summary")
            or plan.get("learning_goal")
            or ""
        ),
        coverage=list(plan.get("must_cover", [])),
        scenes=scenes,
    )
    if _job_lease_lost(job_id):
        return
    supabase_store.replace_scenes(_get_job(job_id).get("user_id"), job_id, scenes)


def _update_job_scene(job_id: str, scene_index: int, **changes: Any) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return
        scenes = [dict(scene) for scene in job.get("scenes", [])]
        for scene in scenes:
            if int(scene.get("index", -1)) == scene_index:
                scene.update(changes)
                break
        job["scenes"] = scenes
    if _job_lease_lost(job_id):
        return
    supabase_store.update_scene(job_id, scene_index, changes)


def _scene_image_path(job_id: str, scene_index: int) -> Optional[Path]:
    scene_number = scene_index + 1
    candidates = (
        WORK_DIR / job_id / "segments" / f"scene_{scene_number:03d}" / "scene.png",
        WORK_DIR / job_id / "scenes" / f"scene_{scene_number:03d}.png",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _scene_image_url(job_id: str, scene_index: int, media_version: int = 0) -> Optional[str]:
    if _scene_image_path(job_id, scene_index) is None:
        return None
    return _versioned(f"/media/jobs/{job_id}/scenes/{scene_index}.png", media_version)


def _versioned(url: str, media_version: Any) -> str:
    """Add the video's media version (bumped by every scene redo) to a link,
    so a browser never shows a cached copy of replaced media for it."""
    try:
        version = int(media_version or 0)
    except (TypeError, ValueError):
        version = 0
    return f"{url}{'&' if '?' in url else '?'}v={version}" if version > 0 else url


def _write_preflight_failure_evaluation(
    job_id: str, output_dir: Path, payload: Dict[str, Any], exc: Exception,
) -> Optional[Path]:
    diagnostics = getattr(exc, "diagnostics", None)
    if not isinstance(diagnostics, dict):
        return None
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "evaluation.json"
    path.write_text(json.dumps({
        "report_version": "2.1",
        "job_id": job_id,
        "status": "rejected_before_tts_visuals_and_encoding",
        "request": {
            "prompt": str(payload.get("prompt", "")),
            "target_duration_seconds": float(payload.get("duration_seconds", 0)),
            "audience": str(payload.get("audience", "general learner")),
        },
        "duration_preflight": diagnostics,
        "quality_gate": {
            "pass": False,
            "reason": diagnostics.get("reason"),
            "tts_calls_prevented": True,
            "visual_calls_prevented": True,
            "encoding_prevented": True,
            "silence_padding_prevented": True,
        },
        "error": str(exc),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _parallel_map(items, fn: Callable, workers: int = MAX_WORKERS):
    results = [None] * len(items)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as pool:
        future_to_index = {pool.submit(fn, item): i for i, item in enumerate(items)}
        for future in as_completed(future_to_index):
            i = future_to_index[future]
            results[i] = future.result()
    return results


def _duration_within_tolerance(actual_seconds: float, target_seconds: float) -> bool:
    return abs(actual_seconds - target_seconds) <= DURATION_TOLERANCE_SECONDS


def _generate_tts_pass(
    plan: Dict[str, Any], pass_dir: Path, job_id: Optional[str] = None,
) -> Tuple[List[Path], List[float]]:
    pass_dir.mkdir(parents=True, exist_ok=True)
    scenes = plan["scenes"]

    def worker(scene):
        if job_id:
            _raise_if_job_canceled(job_id)
        scene_id = int(scene["id"])
        wav = pass_dir / f"scene_{scene_id:03d}.wav"
        goal = scene_speech_target(scene, MAX_SCENE_BOUNDARY_PAUSE_SECONDS)
        fit = synthesize_to_duration(
            scene["narration"], wav, goal["target_seconds"], job_id=job_id,
            accept_under_seconds=goal["accept_under_seconds"],
        )
        scene["tts_fit"] = {k: round(float(v), 4) for k, v in fit.items()}
        if job_id:
            _raise_if_job_canceled(job_id)
        return wav, float(fit["duration_seconds"])

    pairs = _parallel_map(scenes, worker, workers=min(MAX_WORKERS, 4))
    audio_files = [p[0] for p in pairs]
    durations = [float(p[1]) for p in pairs]
    return audio_files, durations


def _fit_narration_duration(
    job_id: str,
    plan: Dict[str, Any],
    target_seconds: float,
    job_dir: Path,
):
    _set_job(job_id, stage="tts_duration_check", progress=18,
             detail="Generating one natural narration pass")
    raw_files, raw_durations = _generate_tts_pass(plan, job_dir / "audio_raw", job_id=job_id)
    from narration_compiler import allocate_final_scene_durations

    planned_targets = [float(scene.get("target_scene_seconds", 0)) for scene in plan["scenes"]]
    allocated_targets = allocate_final_scene_durations(raw_durations, target_seconds, planned_targets)
    final_dir = job_dir / "audio_final"
    final_files, final_durations, pauses = [], [], []
    for scene, raw_file, measured, allocated in zip(plan["scenes"], raw_files, raw_durations, allocated_targets):
        final_file = final_dir / raw_file.name
        padding = pad_wav_to_duration(raw_file, final_file, allocated)
        scene["allocated_scene_seconds"] = round(allocated, 4)
        scene["raw_audio_duration_seconds"] = round(float(measured), 4)
        scene["boundary_pause_seconds"] = padding["boundary_pause_seconds"]
        scene["audio_duration_seconds"] = padding["final_duration_seconds"]
        scene["duration_overshoot_seconds"] = padding["overshoot_seconds"]
        final_files.append(final_file)
        final_durations.append(float(padding["final_duration_seconds"]))
        pauses.append(float(padding["boundary_pause_seconds"]))
    raw_total, final_total = sum(raw_durations), sum(final_durations)
    history = [{
        "attempt": 1,
        "tts_passes": sum(int((s.get("tts_fit") or {}).get("passes", 1)) for s in plan["scenes"]),
        "semantic_revisions": 0,
        "words": narration_word_count(plan), "raw_speech_seconds": round(raw_total, 4),
        "boundary_pause_seconds": round(sum(pauses), 4), "duration_seconds": round(final_total, 4),
        "target_seconds": round(float(target_seconds), 4),
        "target_error_seconds": round(final_total - target_seconds, 4),
        "audio_source": "raw_tts_plus_boundary_silence", "tempo_adjustment_applied": False,
    }]
    return plan, final_files, final_durations, history

def _generate_visual_assets(
    job_id: str,
    plan: Dict[str, Any],
    job_dir: Path,
    sketch: bool,
    runtime: Optional[JobRuntimeConfig] = None,
):
    scenes_dir = job_dir / "scenes"
    scenes_dir.mkdir(
        parents=True,
        exist_ok=True,
    )

    scenes = plan["scenes"]

    completed = 0
    completed_lock = threading.Lock()
    continuity = ContinuityCoordinator()

    def worker(scene):
        nonlocal completed

        if runtime is not None:
            with activate_runtime(runtime):
                return build_scene(scene)
        return build_scene(scene)

    def build_scene(scene):
        nonlocal completed

        _raise_if_job_canceled(job_id)
        scene_id = int(scene["id"])
        _update_job_scene(job_id, scene_id - 1, status="active")

        visual_prompt = str(
            scene.get(
                "visual_prompt",
                scene.get(
                    "narration",
                    "Main idea",
                ),
            )
        ).strip()

        print(
            f"\n========== GENERATING SCENE "
            f"{scene_id} =========="
        )

        try:
            # create_visual_plan itself now has retries
            # and a deterministic fallback.
            continuity_instruction = continuity_planner_instruction(scene)
            beat_instruction = beat_visual_timeline_instruction(scene)
            visual_plan = create_visual_plan(
                visual_prompt,
                anim_prompt="\n\n".join(
                    part for part in (continuity_instruction, beat_instruction) if part
                ) or None,
                job_id=job_id,
                semantic_constraints=scene.get("semantic_contract"),
                scene_id=scene_id,
            )
            _raise_if_job_canceled(job_id)

        except Exception as error:
            # This theoretically should almost never be
            # reached now, but keep an app-level safety net.
            print(
                f"Scene {scene_id} visual generation "
                f"unexpectedly failed:",
                error,
            )

            visual_plan = semantic_fallback_plan(
                visual_prompt, scene.get("semantic_contract")
            )
            log_local_transform(
                job_id, "visual_generation_exception", scene_id=scene_id,
                candidate_id="semantic_fallback", after=visual_plan,
                details={"error": str(error)[:2000]}, status="repaired",
            )

        # LLM planning above still runs in parallel. Only this cheap local
        # reconciliation commits plans in scene order so recurring objects keep
        # their previous on-screen geometry.
        pre_continuity_plan = visual_plan
        visual_plan = continuity.submit(scene, visual_plan)
        log_local_transform(
            job_id, "continuity_reconciliation", scene_id=scene_id,
            candidate_id="post_continuity", before=pre_continuity_plan,
            after=visual_plan,
            details={"decision": copy.deepcopy(visual_plan.get("_continuity", {}))},
            status="ok",
        )
        pre_static_state = visual_plan
        visual_plan = materialize_static_visual_state(visual_plan)
        log_local_transform(
            job_id, "static_visual_state", scene_id=scene_id,
            candidate_id="declared_final_state", before=pre_static_state,
            after=visual_plan,
            details=copy.deepcopy(visual_plan.get("_static_state", {})),
            status="ok",
        )
        visual_plan = repair_post_continuity_plan(
            visual_plan, spoken_context=str(scene.get("narration", ""))
        )
        visual_plan = normalize_visual_plan(visual_plan)
        visual_plan = apply_graphic_style(visual_plan)
        visual_plan["_explanation"] = assess_visual_anchor_coverage(
            visual_plan, scene
        )
        visual_plan["_quality_gate"] = evaluate_pre_render_quality_gate(
            visual_plan, scene
        )
        if visual_plan["_quality_gate"].get("status") == "fail":
            quality_shadow_mode = os.environ.get(
                "VISUAL_QUALITY_SHADOW_MODE", "false"
            ).strip().lower() in {"1", "true", "yes", "on"}
            active_gate_enabled = os.environ.get(
                "VISUAL_ACTIVE_QUALITY_GATE", "true"
            ).strip().lower() in {"1", "true", "yes", "on"}
            original = visual_plan
            independent = materialize_static_visual_state(pre_continuity_plan)
            independent = repair_post_continuity_plan(
                independent, spoken_context=str(scene.get("narration", ""))
            )
            independent = normalize_visual_plan(independent)
            independent = apply_graphic_style(independent)
            independent["_continuity"] = {
                "applied": False,
                "reason": "continuity_removed_to_preserve_rich_scene",
            }
            independent["_explanation"] = assess_visual_anchor_coverage(
                independent, scene
            )
            independent["_quality_gate"] = evaluate_pre_render_quality_gate(
                independent, scene
            )
            fallback = semantic_fallback_plan(
                visual_prompt, scene.get("semantic_contract")
            )
            fallback = repair_post_continuity_plan(
                fallback, spoken_context=str(scene.get("narration", ""))
            )
            fallback = normalize_visual_plan(fallback)
            fallback = apply_graphic_style(fallback)
            fallback["_explanation"] = assess_visual_anchor_coverage(fallback, scene)
            fallback["_quality_gate"] = evaluate_pre_render_quality_gate(fallback, scene)
            registry = CandidateRegistry(
                scene.get("semantic_contract")
                if isinstance(scene.get("semantic_contract"), dict) else {}
            )
            registry.add("post_continuity", "post_continuity", original)
            registry.add(
                "rich_without_continuity", "continuity_rollback", independent
            )
            registry.add("semantic_fallback", "active_gate_repair", fallback)
            selected = registry.best()
            if selected and active_gate_enabled and not quality_shadow_mode:
                visual_plan = selected["plan"]
                visual_plan["_candidate_selection"] = {
                    "selected": selected["candidate_id"],
                    "quality": selected["quality"], "candidate_count": 3,
                    "reason": "active_post_continuity_gate",
                }
            log_local_transform(
                job_id, "active_post_continuity_gate", scene_id=scene_id,
                candidate_id=str(
                    visual_plan.get("_candidate_selection", {}).get(
                        "selected", "post_continuity"
                    )
                ), before=original, after=visual_plan,
                details={
                    "issues_before": original.get("_quality_gate", {}).get("issues", []),
                    "issues_after": visual_plan.get("_quality_gate", {}).get("issues", []),
                    "scores": [item["quality"] for item in registry.candidates],
                    "shadow_mode": quality_shadow_mode,
                    "active_gate_enabled": active_gate_enabled,
                    "would_select": selected["candidate_id"] if selected else None,
                }, status=(
                    "shadow" if quality_shadow_mode or not active_gate_enabled else "repaired"
                ),
            )
        if runtime is not None:
            runtime_meta = runtime.diagnostics()
            visual_plan["_runtime"] = {
                key: runtime_meta[key]
                for key in (
                    "fingerprint", "quality_mode", "planner_model", "style",
                    "audience",
                    "captions", "word_timestamps", "diagrams", "camera_enabled",
                    "camera_seed", "isolation_scope",
                )
            }

        try:
            svg, icons = render_visual_plan(
                visual_plan,
                sketch=sketch,
            )

        except Exception as render_error:
            print(
                f"Scene {scene_id} SVG rendering failed:",
                render_error,
            )

            failed_plan = visual_plan
            salvaged = _salvage_single_render_element(
                failed_plan, sketch=sketch,
            )
            if salvaged is not None:
                visual_plan, svg, icons, offending = salvaged
                log_local_transform(
                    job_id, "svg_render_element_isolation", scene_id=scene_id,
                    candidate_id="single_element_salvage", before=failed_plan,
                    after=visual_plan,
                    details={
                        "error": str(render_error)[:2000],
                        "offending_element": offending,
                    }, status="repaired",
                )
            else:
                # No single element explained the failure. Compile a safe
                # semantic composition as the final renderable candidate.
                visual_plan = semantic_fallback_plan(
                    visual_prompt, scene.get("semantic_contract")
                )
                visual_plan = repair_post_continuity_plan(
                    visual_plan, spoken_context=str(scene.get("narration", ""))
                )
                visual_plan = normalize_visual_plan(visual_plan)
                visual_plan = apply_graphic_style(visual_plan)
                visual_plan["_explanation"] = assess_visual_anchor_coverage(
                    visual_plan, scene
                )
                visual_plan["_quality_gate"] = evaluate_pre_render_quality_gate(
                    visual_plan, scene
                )
                if runtime is not None:
                    runtime_meta = runtime.diagnostics()
                    visual_plan["_runtime"] = {
                        key: runtime_meta[key]
                        for key in (
                            "fingerprint", "quality_mode", "planner_model", "style",
                            "audience",
                            "captions", "word_timestamps", "diagrams", "camera_enabled",
                            "camera_seed", "isolation_scope",
                        )
                    }

                svg, icons = render_visual_plan(
                    visual_plan,
                    sketch=False,
                )
                log_local_transform(
                    job_id, "svg_render_exception", scene_id=scene_id,
                    candidate_id="semantic_fallback", before=failed_plan,
                    after=visual_plan,
                    details={"error": str(render_error)[:2000]}, status="repaired",
                )

        icon_provenance = copy.deepcopy(
            visual_plan.get("_graphic_style", {}).get("icon_resolutions", [])
            if isinstance(visual_plan.get("_graphic_style"), dict) else []
        )
        if icon_provenance or icons:
            log_local_transform(
                job_id, "icon_resolution", scene_id=scene_id,
                candidate_id=str(
                    visual_plan.get("_candidate_selection", {}).get("selected", "final")
                ), after={"resolved_icons": icons, "provenance": icon_provenance},
                details={"resolved_count": len(icons)}, status="ok",
            )

        svg_path = (
            scenes_dir
            / f"scene_{scene_id:03d}.svg"
        )

        visual_plan_path = (
            scenes_dir
            / f"scene_{scene_id:03d}.visual_plan.json"
        )

        png_path = (
            scenes_dir
            / f"scene_{scene_id:03d}.png"
        )

        svg_path.write_text(
            svg,
            encoding="utf-8",
        )

        visual_plan_path.write_text(
            json.dumps(visual_plan, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        svg_to_png(
            svg,
            png_path,
        )

        _update_job_scene(
            job_id,
            scene_id - 1,
            status="done",
            image_url=f"/media/jobs/{job_id}/scenes/{scene_id - 1}.png",
        )

        with completed_lock:
            completed += 1

            _set_job(
                job_id,
                progress=55
                + round(
                    23
                    * completed
                    / len(scenes)
                ),
                detail=(
                    f"Rendered visual "
                    f"{completed}/{len(scenes)}"
                ),
            )

        return {
            "scene_id": scene_id,
            "visual_plan": visual_plan,
            "icons": icons,
            "visual_plan_path": visual_plan_path,
            "svg_path": svg_path,
            "png_path": png_path,
            "beat_source_plan": pre_static_state,
        }

    return _parallel_map(
        scenes,
        worker,
        workers=MAX_VISUAL_WORKERS,
    )


def _render_scene_segments(job_id: str, visual_assets, audio_files, durations, job_dir: Path, plan: Dict[str, Any], captions: Optional[bool] = None, runtime: Optional[JobRuntimeConfig] = None):
    video_dir = job_dir / "video_scenes"
    video_dir.mkdir(parents=True, exist_ok=True)
    scene_by_id = {int(s.get("id")): s for s in plan.get("scenes", [])}
    items = list(zip(visual_assets, audio_files, durations))
    completed = 0
    completed_lock = threading.Lock()
    def worker(item):
        nonlocal completed
        if runtime is not None:
            with activate_runtime(runtime):
                return render_item(item)
        return render_item(item)

    def render_item(item):
        nonlocal completed
        _raise_if_job_canceled(job_id)
        visual, audio_path, duration = item
        scene_id = int(visual["scene_id"])
        output = video_dir / f"scene_{scene_id:03d}.mp4"
        scene = scene_by_id.get(scene_id, {})
        narration = str(scene.get("narration", "")).strip()
        visual_plan = visual.get("visual_plan", {})
        beats = [
            beat for beat in scene.get("narration_beats", [])
            if isinstance(beat, dict) and str(beat.get("narration", "")).strip()
        ]
        animations = []
        if ANIM_ENABLED:
            try:
                animations = parse_animations_from_plan(visual_plan, float(duration))
            except Exception:  # noqa: BLE001 - deterministic path below
                animations = []
        if ANIM_ENABLED and len(animations) < max(1, len(beats)):
            animations = []
            candidates = [
                (index, element)
                for index, element in enumerate(visual_plan.get("elements", []))
                if isinstance(element, dict) and not bool(element.get("persistent"))
            ][:min(MAX_ANIMATIONS_PER_SCENE, max(1, len(beats)) * 2)]
            beat_count = max(1, len(beats))
            for order, (element_index, element) in enumerate(candidates):
                phase = min(beat_count - 1, int(order / max(1, len(candidates)) * beat_count))
                phase_start = phase / beat_count * float(duration)
                kind = str(element.get("type", "")).lower()
                animation_type = "draw" if kind in {"line", "arrow", "path", "polyline"} else "fade"
                animations.append({
                    "t": round(min(max(0.1, phase_start + order * 0.04), max(0.1, float(duration) - 0.8)), 3),
                    "e": element_index,
                    "a": animation_type,
                    "d": FALLBACK_DURATIONS.get(animation_type, 0.5),
                    "_beat_id": str(beats[phase].get("beat_id", f"beat_{phase + 1}"))
                    if beats else f"beat_{phase + 1}",
                })
        for order, animation in enumerate(animations):
            if "_beat_id" not in animation:
                phase = min(max(0, len(beats) - 1), int(order / max(1, len(animations)) * max(1, len(beats))))
                animation["_beat_id"] = str(beats[phase].get("beat_id", f"beat_{phase + 1}")) if beats else f"beat_{phase + 1}"
        covered = sorted({str(animation.get("_beat_id", "")) for animation in animations if animation.get("_beat_id")})
        visual_plan["_beat_sync"] = {
            "version": 1,
            "narration_beat_count": len(beats),
            "animation_count": len(animations),
            "covered_beat_ids": covered,
            "coverage_pass": not beats or len(covered) >= len(beats),
            "strategy": "batch_deterministic_beat_windows",
        }
        animation_renderer_ready = bool(
            ANIM_ENABLED and animations and fast_svg_animation_available()
        )
        visual_plan["_beat_sync"]["rendered"] = animation_renderer_ready
        if ANIM_ENABLED and animations and not animation_renderer_ready:
            visual_plan["_beat_sync"]["fallback_reason"] = (
                "fast_svg_rasterizer_unavailable_static_render_used"
            )
        visual["visual_plan_path"].write_text(
            json.dumps(visual_plan, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        static_state_paths = []
        if not animation_renderer_ready and len(beats) > 1:
            try:
                source_plan = visual.get("beat_source_plan")
                states = compile_static_beat_states(
                    source_plan if isinstance(source_plan, dict) else visual_plan,
                    beats,
                )
                beat_dir = video_dir / f"scene_{scene_id:03d}_beats"
                if states:
                    beat_dir.mkdir(parents=True, exist_ok=True)
                for index, state in enumerate(states, start=1):
                    state = repair_post_continuity_plan(
                        state,
                        spoken_context=" ".join(filter(None, (
                            narration, str(scene.get("visual_prompt", "")),
                        ))),
                    )
                    state = normalize_visual_plan(state)
                    state = apply_graphic_style(state)
                    state_svg, _ = render_visual_plan(state, sketch=False)
                    state_svg_path = beat_dir / f"beat_{index:02d}.svg"
                    state_png_path = beat_dir / f"beat_{index:02d}.png"
                    state_svg_path.write_text(state_svg, encoding="utf-8")
                    svg_to_png(state_svg, state_png_path)
                    static_state_paths.append(state_png_path)
                if len(static_state_paths) > 1:
                    weights = [
                        max(1, len(str(beat.get("narration", "")).split()))
                        for beat in beats
                    ]
                    weight_total = sum(weights)
                    state_durations = [float(duration) * weight / weight_total for weight in weights]
                    render_scene_video_sequence(
                        static_state_paths, state_durations, audio_path, output,
                        caption_text=narration, captions=captions,
                    )
                    visual_plan["_beat_sync"].update({
                        "rendered": True,
                        "strategy": "cumulative_static_beat_states",
                        "rendered_static_state_count": len(static_state_paths),
                        "fallback_reason": None,
                    })
            except Exception as static_state_error:  # noqa: BLE001
                print(
                    f"Scene {scene_id} static beat-state render failed "
                    f"({static_state_error}); using final static render."
                )
                static_state_paths = []
                visual_plan["_beat_sync"]["static_state_error"] = str(static_state_error)[:1000]
        if animation_renderer_ready:
            try:
                render_animated_segment(
                    visual["svg_path"].read_text(encoding="utf-8"),
                    visual_plan.get("elements", []),
                    animations,
                    audio_path,
                    output,
                    narration=narration,
                    caption_text=narration,
                    camera_spec=visual_plan.get("camera"),
                    job_seed=scene_id,
                )
            except Exception as animation_error:  # noqa: BLE001
                print(f"Scene {scene_id} batch animation failed ({animation_error}); using static render.")
                render_scene_video(visual["png_path"], audio_path, output, caption_text=narration, captions=captions)
        elif len(static_state_paths) <= 1:
            render_scene_video(visual["png_path"], audio_path, output, caption_text=narration, captions=captions)
        visual["visual_plan_path"].write_text(
            json.dumps(visual_plan, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with completed_lock:
            completed += 1
            _set_job(
                job_id,
                progress=80 + round(13 * completed / len(items)),
                detail=f"Encoded scene {completed}/{len(items)}",
            )
        return output

    return _parallel_map(items, worker, workers=min(MAX_VISUAL_WORKERS, 3))


def _manifest_visual_warnings(manifest: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    quality = (manifest or {}).get("quality")
    warnings = quality.get("visual_warnings") if isinstance(quality, dict) else None
    return [item for item in warnings if isinstance(item, dict)] if isinstance(warnings, list) else []


def _captions_burned_in(payload: Dict[str, Any]) -> bool:
    """Whether captions were rendered into the frames (per-job flag or env default)."""
    from job_runtime import parse_optional_bool

    requested = parse_optional_bool(payload.get("captions"))
    if requested is not None:
        return requested
    return str(os.environ.get("CAPTIONS_ENABLED", "0")).strip().lower() in {"1", "true", "yes", "on"}


def _published_video_metadata(payload: Dict[str, Any], evaluation_path: Path) -> Dict[str, Any]:
    """Facts the player needs that only the render knows.

    ``quality.visual_warnings`` carries the evaluator's known visual issues so
    they are shown with the video instead of being published silently.
    """
    return {
        "quality": visual_quality_from_evaluation(evaluation_path),
        "captions_burned_in": _captions_burned_in(payload),
    }


def _publish_completed_video(
    job_id: str, payload: Dict[str, Any], manifest: Dict[str, Any], **completed: Any,
) -> None:
    """Publish a finished render and mark it completed, only while owned.

    The lease is confirmed before any upload. Marking the job completed is a
    lease-guarded write, so a cancellation or stale recovery that lands while
    the files upload makes that write fail; the attempt then withdraws what it
    published instead of leaving a video behind for a job it no longer owns.
    """
    user_id = payload.get("user_id")
    owner = _job_lease_owner(job_id)
    _raise_if_job_canceled(job_id)
    if owner and supabase_store.enabled and not supabase_store.job_lease_active(job_id, owner):
        _lose_job_lease(job_id)
        raise JobCanceled("This render no longer owns the job")
    supabase_store.complete_video(user_id, job_id, manifest)
    if not _job_cancel_requested(job_id):
        _set_job(
            job_id,
            status="completed",
            stage="completed",
            error=None,
            progress=100,
            detail="Video ready",
            visual_warnings=_manifest_visual_warnings(manifest),
            **completed,
        )
    if _job_cancel_requested(job_id) or (owner and _job_lease_lost(job_id)):
        supabase_store.withdraw_unowned_video(user_id, job_id)
        raise JobCanceled("The job was canceled or reassigned while it was published")


def _run_video_job(job_id: str, payload: Dict[str, Any]) -> None:
    job_dir = WORK_DIR / job_id
    output_dir = OUTPUT_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        _raise_if_job_canceled(job_id)
        from run_log import get_summary, log_stage_ts
        log_stage_ts(job_id, "started", "batch video generation")
        prompt = str(payload["prompt"]).strip()
        target_seconds = float(payload["duration_seconds"])
        audience = str(payload.get("audience", "general learner")).strip() or "general learner"
        sketch = bool(payload.get("sketch", False))
        raw_captions = payload.get("captions")
        if raw_captions is None:
            captions = None
        elif isinstance(raw_captions, bool):
            captions = raw_captions
        else:
            captions = str(raw_captions).strip().lower() in {"1", "true", "yes", "on"} \
                if str(raw_captions).strip().lower() in {"1", "true", "yes", "on", "0", "false", "no", "off"} \
                else None
        runtime = JobRuntimeConfig.from_payload(
            job_id,
            payload,
            style=str(payload.get("style", "")).strip().lower() or None,
            default_planner_model=PLANNER_MODEL,
        )
        (job_dir / "runtime_diagnostics.json").write_text(
            json.dumps(runtime.diagnostics(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        _set_job(job_id, status="running", stage="planning", progress=5, detail="Locking topic scope and writing the complete explanation")
        plan = create_video_plan(prompt, target_seconds, audience, job_id=job_id)
        _raise_if_job_canceled(job_id)
        _set_job_plan(job_id, plan)

        _set_job(job_id, stage="tts", progress=16, detail="Generating local narration and measuring real speech duration")
        plan, audio_files, durations, duration_history = _fit_narration_duration(
            job_id, plan, target_seconds, job_dir
        )
        _raise_if_job_canceled(job_id)
        for scene in plan.get("scenes", []):
            record_text_sample(
                str(scene.get("narration", "")),
                float((scene.get("tts_fit") or {}).get("base_seconds")
                      or scene.get("raw_audio_duration_seconds", 0)),
                raw_tts=True,
                tempo_factor=1.0,
            )

        _set_job(job_id, stage="visuals", progress=52, detail="Generating SVG scenes in parallel")
        visual_assets = _generate_visual_assets(job_id, plan, job_dir, sketch, runtime=runtime)
        _raise_if_job_canceled(job_id)

        _set_job(job_id, stage="encoding", progress=79, detail="Combining each scene with its narration")
        scene_videos = _render_scene_segments(
            job_id, visual_assets, audio_files, durations, job_dir,
            plan=plan, captions=captions, runtime=runtime,
        )
        _raise_if_job_canceled(job_id)

        _set_job(job_id, stage="finalizing", progress=95, detail="Concatenating scene videos")
        final_mp4 = output_dir / "final.mp4"
        concat_scene_videos(scene_videos, final_mp4)
        _raise_if_job_canceled(job_id)
        final_duration = audio_duration_seconds(final_mp4)
        log_stage_ts(job_id, "completed", "batch video generation completed")
        llm_usage = get_summary(job_id)

        manifest = {
            "job_id": job_id,
            "request": {
                "prompt": prompt,
                "target_duration_seconds": target_seconds,
                "audience": audience,
                "sketch": sketch,
                "style": str(payload.get("style", "")).strip().lower(),
            },
            "tts_backend": resolve_backend(),
            "duration_history": duration_history,
            "final_duration_seconds": final_duration,
            "llm_usage": llm_usage,
            "runtime_config": runtime.diagnostics(),
            "duration_integrity": {
                "audio_source": "raw_tts_plus_boundary_silence",
                "tempo_adjustment_applied": False,
                "calibration_samples_raw_only": True,
                "tts_passes": [
                    int((scene.get("tts_fit") or {}).get("passes", 1)) for scene in plan["scenes"]
                ],
                "tts_rate_scale_per_scene": [
                    float((scene.get("tts_fit") or {}).get("rate_scale", 1.0)) for scene in plan["scenes"]
                ],
                "semantic_revisions": 0,
                "boundary_pause_seconds": round(sum(float(s.get("boundary_pause_seconds", 0)) for s in plan["scenes"]), 3),
                "target_error_seconds": round(final_duration - target_seconds, 3),
                "target_error_ratio": round(abs(final_duration - target_seconds) / max(0.1, target_seconds), 6),
            },
            "plan": plan,
            "scenes": [
                {
                    "id": scene["id"],
                    "teaching_beat": scene["teaching_beat"],
                    "narration": scene["narration"],
                    "visual_prompt": scene["visual_prompt"],
                    "audio_duration_seconds": durations[i],
                    "raw_audio_duration_seconds": scene.get("raw_audio_duration_seconds"),
                    "boundary_pause_seconds": scene.get("boundary_pause_seconds", 0),
                    "selected_beat_ids": scene.get("selected_beat_ids", []),
                    "icons": visual_assets[i]["icons"],
                }
                for i, scene in enumerate(plan["scenes"])
            ],
        }
        (job_dir / "duration_diagnostics.json").write_text(
            json.dumps({
                **duration_history[-1],
                "duration_compiler": plan.get("duration_compiler", {}),
                "scene_audio": [{
                    "scene_id": scene.get("id"),
                    "selected_beat_ids": scene.get("selected_beat_ids", []),
                    "raw_speech_seconds": scene.get("raw_audio_duration_seconds"),
                    "boundary_pause_seconds": scene.get("boundary_pause_seconds", 0),
                    "final_audio_seconds": scene.get("audio_duration_seconds"),
                } for scene in plan.get("scenes", [])],
            }, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        evaluation_path = write_canvas_evaluation(
            job_id=job_id,
            mode="batch",
            job_dir=job_dir,
            output_dir=output_dir,
            final_video=final_mp4,
            request_data=manifest["request"],
            plan_data=plan,
        )
        manifest["evaluation_url"] = f"/outputs/{job_id}/{evaluation_path.name}"
        manifest.update(_published_video_metadata(payload, evaluation_path))
        manifest_path = output_dir / "manifest.json"
        write_manifest(manifest_path, manifest)
        _publish_completed_video(
            job_id,
            payload,
            manifest,
            final_duration_seconds=final_duration,
            output_url=f"/outputs/{job_id}/final.mp4",
            manifest_url=f"/outputs/{job_id}/manifest.json",
            evaluation_url=f"/outputs/{job_id}/evaluation.json",
            llm_usage=llm_usage,
            llm_cost_usd=llm_usage.get("estimated_usd_cost"),
            llm_cost_inr=llm_usage.get("estimated_inr_cost"),
            plan_summary={
                "title": plan.get("title"),
                "scope_summary": plan.get("scope_summary"),
                "must_cover": plan.get("must_cover", []),
                "out_of_scope": plan.get("out_of_scope", []),
                "scene_count": len(plan.get("scenes", [])),
                "narration_words": narration_word_count(plan),
            },
        )

    except JobCanceled:
        _set_local_job_canceled(job_id)
    except Exception as exc:
        if _job_cancel_requested(job_id):
            # A cancel raised inside an LLM call can surface wrapped (e.g.
            # "Director failed after N attempts"); it is still a cancel.
            _set_local_job_canceled(job_id)
            return
        evaluation = _write_preflight_failure_evaluation(job_id, output_dir, payload, exc)
        try:
            from run_log import log_stage_ts
            log_stage_ts(job_id, "failed", str(exc)[:300])
        except Exception:
            pass
        traceback.print_exc()
        _set_job(
            job_id,
            status="failed",
            stage="failed",
            detail=str(exc),
            error=str(exc),
            evaluation_url=f"/outputs/{job_id}/evaluation.json" if evaluation else None,
        )


def _pick_streaming_mode(data: Dict[str, Any]) -> bool:
    """Choose streaming mode: explicit field, or default when enabled."""
    mode = str(data.get("mode", "")).strip().lower()
    if mode == "streaming" or mode == "stream":
        return True
    if mode == "batch":
        return False
    return bool(ENABLE_STREAMING)


DOC_UPLOAD_DIR = Path(os.environ.get("DOC_UPLOAD_DIR", str(WORK_DIR / "uploads")))
DOC_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
# Full extracted text is stored for excerpt selection, but only a small
# TPM-safe anchor is sent to the director (developer plan TPM limit ~8k).
DOC_MAX_CHARS = 200_000
DOC_DIRECTOR_ANCHOR_CHARS = 4_000


def _extract_document_text(path: Path) -> str:
    """Extract plain text from an uploaded document.

    Supports .txt/.md directly, .pdf via pdftotext, .docx via python-docx
    (best effort), .pptx via python-pptx (best effort). Returns at most
    DOC_MAX_CHARS. Constant token cost: the director receives only a
    truncated excerpt anchor, not the whole document.
    """
    name = str(path.name).lower()
    try:
        if name.endswith((".txt", ".md", ".markdown")):
            return path.read_text(encoding="utf-8", errors="replace")
        if name.endswith(".pdf"):
            try:
                res = subprocess.run(
                    ["pdftotext", "-layout", str(path), "-"],
                    capture_output=True, timeout=180,
                )
            except FileNotFoundError:
                # pdftotext not installed at all — try a pure-Python fallback
                import pypdf as _pypdf
                text = ""
                try:
                    reader = _pypdf.PdfReader(str(path))
                    text = "\n\n".join(
                        page.extract_text() or "" for page in reader.pages
                    )
                except Exception:
                    pass
                if text.strip():
                    return text
                raise
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.decode("utf-8", errors="replace")
            if res.returncode != 0:
                # pdftotext failed (e.g. encrypted/scan-like PDF): fall back
                # to pure-Python extraction instead of giving up entirely.
                import pypdf as _pypdf
                reader = _pypdf.PdfReader(str(path))
                text = "\n\n".join(
                    page.extract_text() or "" for page in reader.pages
                )
                if text.strip():
                    return text
        if name.endswith((".docx",)):
            import docx

            doc = docx.Document(str(path))
            return "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())
        if name.endswith((".pptx",)):
            from pptx import Presentation

            prs = Presentation(str(path))
            parts = []
            for slide in prs.slides:
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        t = "\n".join(
                            r.text for r in shape.text_frame.paragraphs
                            if r.text.strip()
                        )
                        if t.strip():
                            parts.append(t)
            return "\n\n".join(parts)
    except Exception as exc:  # pylint: disable=broad-except
        # Log at ERROR level with the filename so the failure is visible in
        # the server log and per-run logs instead of a silent 0-char result.
        import logging
        logging.getLogger(__name__).error(
            "Document extraction failed for %s: %s; continuing without source "
            "text.", path.name, exc,
        )
    return ""


LOCAL_DELETED_MARKER = "deleted.json"


def _locally_deleted(job_id: str) -> bool:
    """Local mode's soft delete: a marker file beside the kept video files."""
    return bool(re.fullmatch(r"[0-9a-f]{12}", job_id)) and (OUTPUT_DIR / job_id / LOCAL_DELETED_MARKER).is_file()


def _load_video_manifest(job_id: str, include_deleted: bool = False) -> Optional[Dict[str, Any]]:
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return None
    if not include_deleted and _locally_deleted(job_id):
        return None
    manifest_path = OUTPUT_DIR / job_id / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return manifest if isinstance(manifest, dict) else None


def _manifest_created_at(job_id: str) -> str:
    manifest_path = OUTPUT_DIR / job_id / "manifest.json"
    timestamp = manifest_path.stat().st_mtime if manifest_path.is_file() else 0
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def _manifest_scene_timeline(manifest: Dict[str, Any]) -> Dict[int, Tuple[float, float]]:
    """Measured start/duration of every scene in the final video, by index.

    Streaming manifests list each encoded segment's measured duration;
    batch manifests list each scene's final (padded) audio duration, which is
    the length of its video segment. Scenes are concatenated in order, so the
    running sum is each scene's start. Returns {} when timings are missing or
    invalid; chapter positions are never guessed.
    """
    segments = manifest.get("segments")
    batch_scenes = manifest.get("scenes")
    if isinstance(segments, list) and segments:
        items, id_key, duration_key = segments, "scene_id", "duration_seconds"
    elif isinstance(batch_scenes, list) and batch_scenes:
        items, id_key, duration_key = batch_scenes, "id", "audio_duration_seconds"
    else:
        return {}
    measured: List[Tuple[int, float]] = []
    for position, item in enumerate(items):
        if not isinstance(item, dict):
            return {}
        try:
            number = int(item.get(id_key, position + 1))
            duration = float(item.get(duration_key))
        except (TypeError, ValueError):
            return {}
        if not math.isfinite(duration) or duration <= 0:
            return {}
        measured.append((number, duration))
    timeline: Dict[int, Tuple[float, float]] = {}
    start = 0.0
    for number, duration in sorted(measured):
        timeline[max(0, number - 1)] = (round(start, 3), round(duration, 3))
        start += duration
    return timeline


def _with_scene_timing(scenes: List[Dict[str, Any]], manifest: Dict[str, Any]) -> List[Dict[str, Any]]:
    timeline = _manifest_scene_timeline(manifest)
    if not timeline or any(scene["index"] not in timeline for scene in scenes):
        return scenes
    return [
        {**scene, "startSec": timeline[scene["index"]][0], "durationSec": timeline[scene["index"]][1]}
        for scene in scenes
    ]


def _video_request_summary(
    prompt: Any, audience: Any, style: Any, duration: Any, document: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """The inputs a video was made from, so Edit/Duplicate can reuse all of them."""
    try:
        duration_seconds = max(0, round(float(duration or 0)))
    except (TypeError, ValueError):
        duration_seconds = 0
    return {
        "prompt": str(prompt or ""),
        "audience": str(audience or "beginner"),
        "style": str(style or "default"),
        "durationSec": duration_seconds,
        "sourceDocument": (
            {"id": str(document["id"]), "name": str(document.get("original_filename") or "Attached document")}
            if document and document.get("id") else None
        ),
    }


def _manifest_scene_payloads(
    job_id: str, manifest: Dict[str, Any], *, status: str = "done",
) -> List[Dict[str, Any]]:
    plan = manifest.get("plan") if isinstance(manifest.get("plan"), dict) else {}
    plan_scenes = plan.get("scenes") if isinstance(plan, dict) else []
    manifest_scenes = manifest.get("scenes")
    segments = manifest.get("segments")
    source_scenes = (
        plan_scenes if isinstance(plan_scenes, list) and plan_scenes
        else manifest_scenes if isinstance(manifest_scenes, list) and manifest_scenes
        else segments if isinstance(segments, list) else []
    )
    scenes = []
    for fallback_index, scene in enumerate(source_scenes):
        if not isinstance(scene, dict):
            continue
        raw_id = scene.get("id", scene.get("scene_id", fallback_index + 1))
        try:
            index = max(0, int(raw_id) - 1)
        except (TypeError, ValueError):
            index = fallback_index
        title = str(
            scene.get("teaching_beat")
            or scene.get("title")
            or scene.get("visual_prompt")
            or f"Scene {index + 1}"
        )
        scenes.append({
            "index": index,
            "title": title,
            "narration": str(scene.get("narration", "")),
            "status": status,
            "imageUrl": _scene_image_url(job_id, index, manifest.get("media_version")),
        })
    return sorted(scenes, key=lambda scene: scene["index"])


def _manifest_video_detail(job_id: str, manifest: Dict[str, Any]) -> Dict[str, Any]:
    request_data = manifest.get("request") if isinstance(manifest.get("request"), dict) else {}
    plan = manifest.get("plan") if isinstance(manifest.get("plan"), dict) else {}
    scenes = _manifest_scene_payloads(job_id, manifest)
    coverage = plan.get("must_cover") if isinstance(plan, dict) else []
    coverage = [str(item) for item in coverage] if isinstance(coverage, list) else []
    scene_count = len(scenes)
    coverage_count = len(coverage)
    coverage_map = [
        min(
            max(0, scene_count - 1),
            round(index * max(0, scene_count - 1) / max(1, coverage_count - 1)),
        )
        for index in range(coverage_count)
    ]
    prompt = str(request_data.get("prompt", ""))
    scenes = _with_scene_timing(scenes, manifest)
    title = str(plan.get("title") or prompt or "Untitled explanation")
    duration = manifest.get(
        "final_duration_seconds",
        request_data.get("target_duration_seconds", 0),
    )
    try:
        duration_seconds = max(0, round(float(duration)))
    except (TypeError, ValueError):
        duration_seconds = 0
    return {
        "id": job_id,
        "title": title,
        "description": str(
            plan.get("scope_summary")
            or plan.get("learning_goal")
            or prompt
        ),
        "audience": str(request_data.get("audience", "beginner")),
        "durationSec": duration_seconds,
        "style": str(request_data.get("style") or "clean-diagrams"),
        "scenes": scenes,
        "coverage": coverage,
        "coverageSceneMap": coverage_map,
        "videoUrl": _versioned(f"/outputs/{job_id}/final.mp4", manifest.get("media_version")),
        "posterUrl": scenes[0].get("imageUrl") if scenes else None,
        "captionsBurnedIn": manifest.get("captions_burned_in"),
        "visualWarnings": _manifest_visual_warnings(manifest),
        "request": _video_request_summary(
            prompt, request_data.get("audience"), request_data.get("style"),
            request_data.get("target_duration_seconds"),
        ),
    }


def _database_video_detail(
    row: Dict[str, Any],
    scenes: List[Dict[str, Any]],
    job: Optional[Dict[str, Any]] = None,
    document: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    job_id = str(row["id"])
    video_url = supabase_store.signed_storage_url("video-assets", row.get("video_storage_path"))
    if not video_url:
        return None
    manifest = row.get("manifest") if isinstance(row.get("manifest"), dict) else {}
    coverage = row.get("coverage") if isinstance(row.get("coverage"), list) else []
    scene_payloads = []
    for scene in scenes:
        image_url = supabase_store.signed_storage_url("video-assets", scene.get("image_storage_path"))
        scene_payloads.append({
            "index": int(scene.get("scene_index", len(scene_payloads))),
            "title": str(scene.get("title") or f"Scene {len(scene_payloads) + 1}"),
            "narration": str(scene.get("narration") or ""),
            "status": str(scene.get("status") or "done"),
            "imageUrl": image_url,
        })
    scene_payloads = _with_scene_timing(scene_payloads, manifest)
    scene_count = len(scene_payloads)
    coverage_map = [
        min(max(0, scene_count - 1), round(index * max(0, scene_count - 1) / max(1, len(coverage) - 1)))
        for index in range(len(coverage))
    ]
    request_data = manifest.get("request") if isinstance(manifest.get("request"), dict) else {}
    job = job or {}
    return {
        "id": job_id,
        "title": str(row.get("title") or "Untitled explanation"),
        "description": str(row.get("description") or ""),
        "audience": str(row.get("audience") or "beginner"),
        "durationSec": max(0, round(float(row.get("duration_seconds") or 0))),
        "style": str(row.get("style") or "default"),
        "scenes": scene_payloads,
        "coverage": [str(item) for item in coverage],
        "coverageSceneMap": coverage_map,
        "videoUrl": video_url,
        "posterUrl": supabase_store.signed_storage_url("video-assets", row.get("poster_storage_path")),
        "manifest": manifest,
        "captionsBurnedIn": manifest.get("captions_burned_in"),
        "visualWarnings": _manifest_visual_warnings(manifest),
        "request": _video_request_summary(
            job.get("prompt") or request_data.get("prompt"),
            job.get("audience") or row.get("audience"),
            job.get("style") or row.get("style"),
            job.get("requested_duration_seconds") or request_data.get("target_duration_seconds"),
            document,
        ),
    }


@app.route("/media/jobs/<job_id>/scenes/<int:scene_index>.png")
def generated_scene_image(job_id: str, scene_index: int):
    if not re.fullmatch(r"[0-9a-f]{12}", job_id) or scene_index < 0:
        return jsonify({"error": "invalid scene path"}), 404
    denied = _authorize_media(job_id)
    if denied:
        return denied
    image_path = _scene_image_path(job_id, scene_index)
    if image_path is None:
        return jsonify({"error": "scene image not found"}), 404
    return send_from_directory(image_path.parent, image_path.name)


LIBRARY_PAGE_SIZE = 24
LIBRARY_MAX_PAGE_SIZE = 60
LIBRARY_SORTS = {"newest", "oldest", "title", "duration"}
LIBRARY_AUDIENCES = {"beginner", "intermediate", "developer"}


def _library_query() -> Tuple[Dict[str, Any], Optional[Tuple[Any, int]]]:
    """Parse ?limit&offset&sort&q&audience for the library."""
    try:
        limit = int(request.args.get("limit", LIBRARY_PAGE_SIZE))
        offset = int(request.args.get("offset", 0))
    except ValueError:
        return {}, (jsonify({"error": "limit and offset must be integers", "code": "invalid_request"}), 400)
    if not 1 <= limit <= LIBRARY_MAX_PAGE_SIZE or offset < 0:
        return {}, (jsonify({
            "error": f"limit must be between 1 and {LIBRARY_MAX_PAGE_SIZE} and offset must not be negative",
            "code": "invalid_request",
        }), 400)
    sort = str(request.args.get("sort") or "newest").lower()
    if sort not in LIBRARY_SORTS:
        return {}, (jsonify({"error": "sort must be newest, oldest, title or duration", "code": "invalid_request"}), 400)
    audience = str(request.args.get("audience") or "").lower()
    if audience and audience not in LIBRARY_AUDIENCES:
        return {}, (jsonify({"error": "audience is not a known audience", "code": "invalid_request"}), 400)
    search = str(request.args.get("q") or "").strip()[:120]
    return {"limit": limit, "offset": offset, "sort": sort, "audience": audience, "q": search}, None


def _library_sort_key(sort: str):
    if sort == "title":
        return lambda item: str(item.get("title") or "").lower()
    if sort == "duration":
        return lambda item: (-float(item.get("durationSec") or 0), str(item.get("createdAt") or ""))
    return lambda item: str(item.get("createdAt") or "")


def _library_matches(item: Dict[str, Any], query: Dict[str, Any]) -> bool:
    if query["audience"] and str(item.get("audience") or "").lower() != query["audience"]:
        return False
    return not query["q"] or query["q"].lower() in str(item.get("title") or "").lower()


PUBLIC_STATS_TTL_SECONDS = 600
_public_stats_lock = threading.Lock()
_public_stats_cache: Optional[Tuple[float, Dict[str, Any]]] = None


def _local_public_stats() -> Dict[str, int]:
    videos = scenes = 0
    if OUTPUT_DIR.is_dir():
        for manifest_path in OUTPUT_DIR.glob("*/manifest.json"):
            manifest = _load_video_manifest(manifest_path.parent.name, include_deleted=True)
            if manifest is None or not (manifest_path.parent / "final.mp4").is_file():
                continue
            videos += 1
            scenes += len(_manifest_video_detail(manifest_path.parent.name, manifest)["scenes"])
    return {"videos": videos, "scenes": scenes}


@app.route("/api/public/stats", methods=["GET"])
def public_stats():
    """Real product totals for the public site, counted from stored videos.

    Cached in process and by browsers for ten minutes so the homepage never
    puts per-visit load on the database.
    """
    global _public_stats_cache
    now = time.monotonic()
    with _public_stats_lock:
        cached = _public_stats_cache
    if cached is None or now - cached[0] >= PUBLIC_STATS_TTL_SECONDS:
        try:
            counts = supabase_store.public_stats() if supabase_store.enabled else _local_public_stats()
        except Exception as exc:
            app.logger.warning("Public stats unavailable: %s", type(exc).__name__)
            return jsonify({"error": "Statistics are temporarily unavailable", "code": "stats_unavailable"}), 503
        videos, scenes = int(counts["videos"]), int(counts["scenes"])
        cached = (now, {
            "explanations": videos,
            "scenesRendered": scenes,
            "averageScenes": round(scenes / videos, 1) if videos else None,
        })
        with _public_stats_lock:
            _public_stats_cache = cached
    response = jsonify(cached[1])
    response.headers["Cache-Control"] = f"public, max-age={PUBLIC_STATS_TTL_SECONDS}"
    return response


@app.route("/api/videos", methods=["GET"])
def list_videos():
    """One page of the library: {videos, total, next_offset}.

    Hosted mode filters, sorts and pages in the database and signs every
    poster on the page with one batched Storage request. Renders still in
    progress are listed at the top of the first page.
    """
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    query, invalid = _library_query()
    if invalid:
        return invalid
    limit, offset = query["limit"], query["offset"]

    if supabase_store.enabled:
        try:
            rows, total = supabase_store.list_video_page(
                user_id, limit=limit, offset=offset, sort=query["sort"],
                audience=query["audience"] or None, search=query["q"] or None,
            )
            posters = supabase_store.signed_storage_urls(
                "video-assets", [row.get("poster_storage_path") for row in rows],
            )
            videos = [{
                "id": str(row["id"]),
                "title": str(row.get("title") or "Untitled explanation"),
                "durationSec": max(0, round(float(row.get("duration_seconds") or 0))),
                "audience": str(row.get("audience") or "beginner"),
                "createdAt": str(row.get("created_at") or _utc_now_iso()),
                "posterUrl": posters.get(str(row.get("poster_storage_path") or "")),
                "status": "ready",
            } for row in rows]
            active = []
            if offset == 0:
                listed = {video["id"] for video in videos}
                for job in supabase_store.active_job_records(user_id):
                    item = {
                        "id": str(job["id"]),
                        "title": str(job.get("prompt") or "Creating explanation"),
                        "durationSec": max(0, round(float(job.get("requested_duration_seconds") or 0))),
                        "audience": str(job.get("audience") or "beginner"),
                        "createdAt": str(job.get("created_at") or _utc_now_iso()),
                        "posterUrl": None,
                        "status": "generating",
                        "progressPercent": int(job.get("progress") or 0),
                    }
                    if item["id"] not in listed and _library_matches(item, query):
                        active.append(item)
            next_offset = offset + len(rows) if offset + len(rows) < total else None
            return jsonify({"videos": active + videos, "total": total, "next_offset": next_offset})
        except Exception as exc:
            app.logger.error("Unable to list durable videos: %s", type(exc).__name__)
            return jsonify({"error": "Video library is temporarily unavailable"}), 503

    ready: List[Dict[str, Any]] = []
    if OUTPUT_DIR.is_dir():
        for manifest_path in OUTPUT_DIR.glob("*/manifest.json"):
            job_id = manifest_path.parent.name
            manifest = _load_video_manifest(job_id)
            if manifest is None or not (manifest_path.parent / "final.mp4").is_file():
                continue
            detail = _manifest_video_detail(job_id, manifest)
            item = {
                "id": job_id,
                "title": detail["title"],
                "durationSec": detail["durationSec"],
                "audience": detail["audience"],
                "createdAt": _manifest_created_at(job_id),
                "posterUrl": detail["posterUrl"],
                "status": "ready",
            }
            if _library_matches(item, query):
                ready.append(item)
    ready.sort(key=_library_sort_key(query["sort"]), reverse=query["sort"] == "newest")
    total = len(ready)
    page = ready[offset:offset + limit]
    active = []
    if offset == 0:
        listed = {item["id"] for item in ready}
        with _jobs_lock:
            current_jobs = [(job_id, dict(job)) for job_id, job in _jobs.items()]
        for job_id, job in current_jobs:
            if job_id in listed or job.get("status") not in {"queued", "running"}:
                continue
            item = {
                "id": job_id,
                "title": str(job.get("title") or job.get("prompt") or "Creating explanation"),
                "durationSec": round(float(job.get("target_duration_seconds", 0))),
                "audience": str(job.get("audience", "beginner")),
                "createdAt": str(job.get("created_at") or _utc_now_iso()),
                "posterUrl": next(
                    (scene.get("image_url") for scene in job.get("scenes", []) if scene.get("image_url")),
                    None,
                ),
                "status": "generating",
                "progressPercent": int(job.get("progress", 0)),
            }
            if _library_matches(item, query):
                active.append(item)
        active.sort(key=lambda item: item["createdAt"], reverse=True)
    next_offset = offset + len(page) if offset + len(page) < total else None
    return jsonify({"videos": active + page, "total": total, "next_offset": next_offset})


@app.route("/api/videos/<job_id>", methods=["GET"])
def video_detail(job_id: str):
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    if not supabase_store.owns_job(user_id, job_id):
        return jsonify({"error": "video not found"}), 404
    if supabase_store.enabled:
        try:
            row = supabase_store.video_record(user_id, job_id)
            if not row:
                return jsonify({"error": "video not found"}), 404
            job = supabase_store.job_record(user_id, job_id) or {}
            document = supabase_store.source_document(user_id, job.get("source_document_id"))
            detail = _database_video_detail(row, supabase_store.scene_records(user_id, job_id), job, document)
            if not detail:
                return jsonify({"error": "Video storage is temporarily unavailable"}), 503
            detail.update(_interactive_video_fields(detail.get("manifest") or {}))
            detail["feedback"] = _video_feedback_for(user_id, job_id)
            return jsonify(detail)
        except Exception as exc:
            app.logger.error("Unable to load durable video %s: %s", job_id, type(exc).__name__)
            return jsonify({"error": "Video is temporarily unavailable"}), 503
    manifest = _load_video_manifest(job_id)
    if manifest is None:
        return jsonify({"error": "video not found"}), 404
    detail = _manifest_video_detail(job_id, manifest)
    detail.update(_interactive_video_fields(manifest))
    detail["feedback"] = _video_feedback_for(user_id, job_id)
    return jsonify(detail)


@app.route("/api/videos/<job_id>", methods=["DELETE"])
def delete_video(job_id: str):
    """Soft delete: hide the caller's own finished video from them.

    The video row and its files are kept, and the plan usage count is not
    changed (it is profiles.videos_used, reserved when a render starts and
    independent of which videos are listed).
    """
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", job_id):
        return jsonify({"error": "video not found"}), 404
    if supabase_store.enabled:
        try:
            deleted = supabase_store.soft_delete_video(user_id, job_id)
        except SoftDeleteUnavailable:
            return jsonify({"error": "Deleting videos is not available yet. Try again later.",
                            "code": "delete_unavailable"}), 503
        except Exception as exc:
            app.logger.error("Unable to delete video %s: %s", job_id, type(exc).__name__)
            return jsonify({"error": "The video could not be deleted. Try again."}), 503
        if not deleted:
            return jsonify({"error": "video not found"}), 404
    else:
        if _load_video_manifest(job_id) is None:
            return jsonify({"error": "video not found"}), 404
        (OUTPUT_DIR / job_id / LOCAL_DELETED_MARKER).write_text(
            json.dumps({"deleted_at": _utc_now_iso()}), encoding="utf-8",
        )
    return jsonify({"id": job_id, "deleted": True}), 200


@app.get("/api/videos/<job_id>/download")
def video_download(job_id: str):
    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", job_id):
        return jsonify({"error": "video not found"}), 404

    if supabase_store.enabled:
        try:
            row = supabase_store.video_record(user_id, job_id)
            if not row:
                return jsonify({"error": "video not found"}), 404
            download_url = supabase_store.signed_storage_url(
                "video-assets", row.get("video_storage_path"),
                download_name=f"explainora-{job_id}.mp4",
            )
        except Exception as exc:
            app.logger.error("Unable to prepare export for %s: %s", job_id, type(exc).__name__)
            download_url = None
        if not download_url:
            return jsonify({"error": "Video export is temporarily unavailable."}), 503
    else:
        if not re.fullmatch(r"[0-9a-f]{12}", job_id) or _locally_deleted(job_id)                 or not (OUTPUT_DIR / job_id / "final.mp4").is_file():
            return jsonify({"error": "video not found"}), 404
        download_url = _signed_media_url(f"/outputs/{job_id}/final.mp4") + "&download=1"

    response = jsonify(download_url=download_url)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/account/quota")
def account_quota():
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    if not supabase_store.enabled:
        return jsonify(quota=None)

    status = supabase_store.quota_status(user_id)
    if not status or status.get("error"):
        return jsonify(error="Plan usage is temporarily unavailable."), 503
    response = jsonify(quota={
        "planId": status["plan_id"],
        "limit": status["limit"],
        "remaining": max(0, status["limit"] - status["used"]),
        "resetsAt": status["reset_at"],
    })
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/billing/checkout", methods=["POST"])
def create_billing_checkout():
    """Server boundary for a future verified payment-provider checkout.

    Paid plans are deliberately unavailable until a provider adapter and
    signed webhook are configured. The browser can no longer mutate plans.
    """
    _user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    data, invalid = _json_object()
    if invalid:
        return invalid
    if data.get("plan") not in {"pro", "pro_ultra"}:
        return jsonify({"error": "Unknown paid plan"}), 400
    return jsonify({
        "error": "Secure billing is not configured yet. No plan change was made.",
        "code": "billing_not_configured",
    }), 503


def _generation_blocked(user_id: Optional[str]) -> Optional[Tuple[Any, int]]:
    """Admission checks shared by new videos and retries: provider, rate, quota."""
    from llm_provider import llm_configuration_readiness

    llm_readiness = llm_configuration_readiness()
    if not llm_readiness["ok"]:
        return jsonify({
            "error": "Video generation is temporarily unavailable because its AI provider is not configured",
            "code": "llm_provider_not_configured",
        }), 503
    try:
        rate = supabase_store.consume_rate_limit(
            f"generation:{user_id or request.remote_addr or 'local'}",
            GENERATION_RATE_LIMIT,
            GENERATION_RATE_WINDOW_SECONDS,
        )
    except Exception as exc:
        app.logger.error("Generation rate limit failed: %s", type(exc).__name__)
        return jsonify({"error": "Request protection is temporarily unavailable"}), 503
    if not rate.get("allowed", False):
        retry_after = int(rate.get("retry_after_seconds") or GENERATION_RATE_WINDOW_SECONDS)
        response = jsonify({"error": "Too many generation requests", "retry_after_seconds": retry_after})
        response.headers["Retry-After"] = str(retry_after)
        return response, 429
    quota = supabase_store.quota_status(user_id)
    if quota and not quota.get("allowed"):
        status = 503 if quota.get("error") else 429
        return jsonify({"error": quota.get("error") or "Video limit reached", "quota": quota}), status
    return None


def _video_payload(
    user_id: Optional[str],
    fields: Dict[str, Any],
    source_document_id: Optional[str],
    source_text: str = "",
    full_text: str = "",
) -> Dict[str, Any]:
    return {
        "prompt": fields["prompt"],
        "duration_seconds": fields["duration_seconds"],
        "audience": fields["audience"],
        "sketch": fields["sketch"],
        "mode": "streaming" if _pick_streaming_mode(fields) else "batch",
        "source_text": source_text or "",
        "full_source_text": full_text or "",
        "style": fields["style"],
        "captions": fields["captions"],
        # Feature E: token-economy quality dial (fast / balanced / rich).
        # Fast mode switches the scene planner to the smaller 20b model and
        # cuts the per-scene element budget; the director always stays on
        # the strong 120b model.
        "quality_mode": fields["quality_mode"],
        # Answer-first pipeline: wait for the owner to approve the script.
        "review": bool(fields.get("review")),
        "user_id": user_id,
        "source_document_id": source_document_id,
    }


@app.route("/api/videos", methods=["POST"])
def create_video():
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    # Accept both JSON bodies (existing clients) and multipart form uploads
    # (document attachments). Multipart fields arrive in request.form.
    is_multipart = request.content_type is not None and "multipart" in request.content_type
    if is_multipart:
        data: Dict[str, Any] = request.form.to_dict()
        doc_file = request.files.get("document")
    else:
        data, invalid = _json_object()
        if invalid:
            return invalid
        doc_file = None
    fields, invalid = _validated_video_request(data)
    if invalid:
        return invalid
    has_upload = doc_file is not None and bool(getattr(doc_file, "filename", None))
    if has_upload and fields["source_document_id"]:
        return _video_request_error("Attach a new document or reuse an existing one, not both", "document")
    blocked = _generation_blocked(user_id)
    if blocked:
        return blocked

    # ---- optional document input ---------------------------------------------
    source_text = ""
    full_text = ""
    source_document_id = None
    doc_path: Optional[Path] = None
    try:
        if has_upload:
            suffix = Path(str(doc_file.filename)).suffix.lower()
            if suffix not in {".txt", ".md", ".markdown", ".pdf", ".docx", ".pptx"}:
                return jsonify({"error": f"unsupported document type: {suffix}"}), 400
            safe_name = secure_filename(str(doc_file.filename)) or f"source{suffix}"
            doc_path = DOC_UPLOAD_DIR / f"{uuid.uuid4().hex[:12]}{suffix}"
            doc_file.save(str(doc_path))
            if doc_path.stat().st_size > MAX_UPLOAD_BYTES:
                return jsonify({"error": f"document must be no larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB"}), 413
            # Full extraction (up to DOC_MAX_CHARS) feeds the per-scene
            # visual-planner excerpts; only a small TPM-safe anchor goes to
            # the director so the planning call never breaches the TPM limit.
            full_text = _extract_document_text(doc_path)[:DOC_MAX_CHARS]
            source_text = full_text[:DOC_DIRECTOR_ANCHOR_CHARS]
            source_document_id = supabase_store.create_source_document(
                user_id,
                safe_name,
                str(doc_path),
                getattr(doc_file, "mimetype", None),
                doc_path.stat().st_size,
                len(full_text),
            )
            if supabase_store.enabled and not source_document_id:
                return jsonify({"error": "Document storage is temporarily unavailable"}), 503
            print(f"Document uploaded: {doc_file.filename} ({len(full_text)} chars; "
                  f"{len(source_text)} char anchor to director)")
        elif fields["source_document_id"]:
            # Edit / Duplicate reuse a document already stored for this user.
            if not supabase_store.source_document(user_id, fields["source_document_id"]):
                return jsonify({"error": "The attached document is no longer available"}), 404
            source_document_id = fields["source_document_id"]
    finally:
        # The request's copy is only needed while it is parsed and stored;
        # the durable copy lives in the private source-documents bucket.
        if doc_path is not None:
            doc_path.unlink(missing_ok=True)

    payload = _video_payload(user_id, fields, source_document_id, source_text, full_text)
    return _start_video_job(user_id, payload, discard_document_on_rejection=has_upload)


@app.route("/api/jobs/<job_id>/retry", methods=["POST"])
def retry_job(job_id: str):
    """Start a new render from the exact stored request of a failed/canceled job."""
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return jsonify({"error": "job not found"}), 404
    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied
    if supabase_store.enabled:
        try:
            record = supabase_store.job_record(user_id, job_id)
        except Exception as exc:
            app.logger.error("Unable to load job %s for retry: %s", job_id, type(exc).__name__)
            return jsonify({"error": "Job status is temporarily unavailable"}), 503
        if not record:
            return jsonify({"error": "job not found"}), 404
        status = record.get("status")
        stored = _stored_job_request(record)
    else:
        local_job = _get_job(job_id)
        if not local_job:
            return jsonify({"error": "job not found"}), 404
        status = local_job.get("status")
        stored = local_job.get("request_payload")
    if status not in {"failed", "canceled"}:
        return jsonify({"error": "Only a failed or canceled video can be retried", "status": status}), 409
    if not isinstance(stored, dict):
        return jsonify({"error": "The original request for this video is no longer available"}), 409
    fields, invalid = _validated_video_request(stored)
    if invalid:
        return jsonify({"error": "The original request for this video can no longer be used"}), 409
    source_document_id = fields["source_document_id"]
    if source_document_id and supabase_store.enabled and not supabase_store.source_document(user_id, source_document_id):
        return jsonify({"error": "The attached document is no longer available"}), 409
    blocked = _generation_blocked(user_id)
    if blocked:
        return blocked
    payload = _video_payload(
        user_id, fields, source_document_id,
        str(stored.get("source_text") or ""), str(stored.get("full_source_text") or ""),
    )
    return _start_video_job(user_id, payload, discard_document_on_rejection=False, retry_of=job_id)


def _stored_job_request(record: Dict[str, Any]) -> Dict[str, Any]:
    """The request a durable job was created with (row columns are authoritative)."""
    stored = record.get("request_payload")
    request_data = dict(stored) if isinstance(stored, dict) else {}
    request_data.update({
        "prompt": record.get("prompt") or request_data.get("prompt") or "",
        "audience": record.get("audience") or request_data.get("audience"),
        "quality_mode": record.get("quality_mode") or request_data.get("quality_mode"),
        "mode": record.get("mode") or request_data.get("mode"),
        "source_document_id": record.get("source_document_id"),
    })
    if request_data.get("duration_seconds") in (None, ""):
        request_data["duration_seconds"] = record.get("requested_duration_seconds")
    if request_data.get("style") in (None, "") and record.get("style") not in (None, "default"):
        request_data["style"] = record.get("style")
    return request_data


def _start_video_job(
    user_id: Optional[str],
    payload: Dict[str, Any],
    *,
    discard_document_on_rejection: bool,
    retry_of: Optional[str] = None,
):
    """Reserve quota atomically, record the job, then queue or render it."""
    job_id = uuid.uuid4().hex[:12]
    reservation = supabase_store.create_job(user_id, job_id, payload)
    if not reservation.get("allowed", False):
        if discard_document_on_rejection:
            supabase_store.delete_source_document(user_id, payload.get("source_document_id"))
        status = 503 if reservation.get("error") else 429
        reason = reservation.get("reason")
        message = reservation.get("error") or {
            "duration_limit": f"Your plan supports videos up to {reservation.get('max_duration_seconds')} seconds",
            "concurrency_limit": "Finish an active video before starting another",
            "quota_limit": "Video limit reached",
        }.get(reason, "Video limit reached")
        return jsonify({
            "error": message,
            "quota": reservation,
        }), status

    if not supabase_store.enabled:
        # Local mode has no durable row; keep the request so Retry can reuse it.
        with _jobs_lock:
            _jobs.setdefault(job_id, {})["request_payload"] = dict(payload)
    _set_job(
        job_id,
        status="queued",
        stage="queued",
        progress=0,
        detail="Queued",
        prompt=payload["prompt"],
        audience=str(payload["audience"]).strip().lower(),
        style=payload["style"],
        created_at=_utc_now_iso(),
        scenes=[],
        target_duration_seconds=payload["duration_seconds"],
        user_id=user_id,
    )
    accepted: Dict[str, Any] = {
        "job_id": job_id,
        "status_url": f"/api/jobs/{job_id}",
        "mode": payload["mode"],
    }
    if retry_of:
        accepted["retry_of"] = retry_of

    if JOB_EXECUTION_MODE == "queue":
        return jsonify({**accepted, "queued": True}), 202

    # Inline mode renders in this process, but the durable row was created as
    # "queued" like every other job. Claim it atomically first; if a queue
    # worker already took it, let the worker own it instead of rendering twice.
    try:
        owned = supabase_store.claim_specific_job(job_id, INLINE_WORKER_ID)
    except Exception as exc:  # noqa: BLE001 - leave the job for a worker
        app.logger.error("Inline job claim failed for %s: %s", job_id, type(exc).__name__)
        owned = False
    if not owned:
        return jsonify({**accepted, "queued": True}), 202

    thread = threading.Thread(target=_run_inline_job, args=(job_id, payload), daemon=True)
    thread.start()
    if payload["mode"] == "streaming" and ENABLE_STREAMING:
        accepted.update({"mode": "streaming", "stream_url": f"/stream/{job_id}"})
    else:
        accepted["mode"] = "batch"
    return jsonify(accepted), 202


def _run_inline_job(job_id: str, payload: Dict[str, Any]) -> None:
    """Inline-mode counterpart of the worker's claimed-job runner.

    A job that reuses a stored document carries only its id; the text is
    restored here with the worker's own hydration, never in the request.
    """
    downloaded_path: Optional[Path] = None
    with _job_lease(job_id, INLINE_WORKER_ID):
        try:
            if payload.get("source_document_id") and not payload.get("full_source_text"):
                from worker import _hydrate_payload

                record = supabase_store.job_record(payload.get("user_id"), job_id)
                if not record:
                    raise RuntimeError("The job could not be loaded")
                hydrated, downloaded_path = _hydrate_payload(record)
                payload = {
                    **payload,
                    "source_text": hydrated["source_text"],
                    "full_source_text": hydrated["full_source_text"],
                }
            run_owned_job(job_id, payload, INLINE_WORKER_ID)
        except Exception as exc:  # noqa: BLE001 - recorded on the job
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


INLINE_WORKER_ID = f"inline-{os.getpid()}-{uuid.uuid4().hex[:8]}"
JOB_HEARTBEAT_SECONDS = max(10, int(os.environ.get("WORKER_HEARTBEAT_SECONDS", "30")))


def run_owned_job(
    job_id: str,
    payload: Dict[str, Any],
    worker_id: str,
    on_heartbeat: Optional[Callable[[str], None]] = None,
) -> None:
    """Render one job this process owns: the single execution path.

    Both inline mode (web process) and ``worker.py`` call this, so heartbeat,
    durable-cancellation bridging and failure recording behave identically.
    Without the heartbeat an inline render longer than the stale timeout would
    be re-queued by ``recover_stale_video_jobs`` and rendered again.
    """
    _clear_job_cancellation(job_id)
    job_done = threading.Event()

    def heartbeat() -> None:
        while not job_done.wait(JOB_HEARTBEAT_SECONDS):
            try:
                if on_heartbeat is not None:
                    on_heartbeat(job_id)
                if not supabase_store.heartbeat_job(job_id, worker_id) and supabase_store.enabled:
                    # The row is no longer running under this worker (stale
                    # recovery or cancellation). Stop the render as well.
                    _lose_job_lease(job_id)
                    return
            except Exception:  # noqa: BLE001 - stale recovery is the safety net
                continue

    def watch_cancellation() -> None:
        while not job_done.wait(1.0):
            try:
                if supabase_store.is_job_canceled(job_id):
                    _request_job_cancellation(job_id)
                    return
            except Exception:  # noqa: BLE001 - retry on the next poll
                continue

    threads = [
        threading.Thread(target=heartbeat, daemon=True),
        threading.Thread(target=watch_cancellation, daemon=True),
    ]
    with _job_lease(job_id, worker_id):
        if _job_lease_lost(job_id):
            return  # Lost before rendering began (canceled or recovered).
        if supabase_store.enabled:
            for thread in threads:
                thread.start()
        try:
            if VIDEO_PIPELINE == "answer":
                _run_answer_video_job(job_id, payload)
            elif payload.get("mode") == "streaming" and ENABLE_STREAMING:
                _run_streaming_video_job(job_id, payload)
            else:
                _run_video_job(job_id, payload)
        except Exception as exc:  # noqa: BLE001 - the runners normally record this
            _set_job(job_id, status="failed", stage="failed",
                     detail="Video generation failed", error=str(exc))
        finally:
            job_done.set()
            for thread in threads:
                if thread.is_alive():
                    thread.join(timeout=1)
            _clear_job_cancellation(job_id)


def _run_streaming_video_job(job_id: str, payload: Dict[str, Any]) -> None:
    """Wrap the overlapped segment pipeline so the legacy job store and the
    browser SocketIO receive progress, and the final MP4 lands in outputs/."""
    import shutil

    from duration_calibrator import calibration_summary

    job_dir = WORK_DIR / job_id
    output_dir = OUTPUT_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Per-job segment event replay buffer so late-connecting browsers
    # can see segments that already became ready.
    with _segment_state_lock:
        _segment_state[job_id] = {"segments": [], "plan": None}

    def on_plan(plan: Dict[str, Any]) -> None:
        with _segment_state_lock:
            state = _segment_state.get(job_id)
            if state is not None:
                state["plan"] = copy.deepcopy(plan)
        _set_job_plan(job_id, plan)
        if plan.get("scenes"):
            _update_job_scene(job_id, 0, status="active")
        _set_job(
            job_id,
            status="running",
            stage="tts",
            progress=14,
            detail="Preparing narration while the first scenes are built",
        )

    def on_segment(seg_info: Dict[str, Any]) -> None:
        with _segment_state_lock:
            state = _segment_state.get(job_id)
            if state is not None:
                state["segments"].append(copy.deepcopy(seg_info))
                completed = len(state["segments"])
                plan = state.get("plan") or {}
                total = max(1, len(plan.get("scenes", [])))
            else:
                completed, total = 1, 1
        scene_index = max(0, int(seg_info.get("scene_id", 1)) - 1)
        _update_job_scene(
            job_id,
            scene_index,
            status="done",
            image_url=seg_info.get("png_url"),
            video_url=seg_info.get("mp4_url"),
            duration_seconds=seg_info.get("duration_seconds"),
        )
        next_index = scene_index + 1
        if next_index < total:
            _update_job_scene(job_id, next_index, status="active")
        _set_job(
            job_id,
            status="running",
            stage="streaming",
            progress=min(92, 20 + round(70 * completed / total)),
            detail=f"{completed}/{total} scenes ready to watch",
        )

    try:
        _raise_if_job_canceled(job_id)
        from run_log import get_summary, log_stage_ts
        log_stage_ts(job_id, "started", "streaming video generation")
        target_seconds = float(payload["duration_seconds"])
        source_text = str(payload.get("source_text", "")).strip()
        full_source_text = str(payload.get("full_source_text", "")).strip() or source_text
        style = str(payload.get("style", "")).strip().lower() or None

        _set_job(job_id, status="running", stage="planning", progress=4, detail="Locking scope and writing the explanation")
        from segment_pipeline import run_streaming_pipeline

        result = run_streaming_pipeline(
            job_id, payload, socketio=socketio, segment_cb=on_segment,
            plan_cb=on_plan,
            source_text=source_text, full_source_text=full_source_text, style=style,
            cancel_check=lambda: _raise_if_job_canceled(job_id),
        )
        _raise_if_job_canceled(job_id)

        # Copy the assembled final.mp4 into the outputs dir for the legacy
        # player and download links (manifest included for batch mode parity).
        final_src = Path(result.get("final_path") or (job_dir / "final.mp4"))
        if final_src.exists():
            shutil.copy2(final_src, output_dir / "final.mp4")

        # Live stream.mp4 also lands in outputs so the video player and the
        # download link always point at a stable location.
        stream_src = job_dir / "stream.mp4"
        if stream_src.exists():
            shutil.copy2(stream_src, output_dir / "stream.mp4")

        log_stage_ts(job_id, "completed", "streaming video generation completed")
        llm_usage = get_summary(job_id)

        manifest = {
            "job_id": job_id,
            "mode": "streaming",
            "request": {
                "prompt": payload["prompt"],
                "target_duration_seconds": target_seconds,
                "audience": payload.get("audience", "general learner"),
                "sketch": payload.get("sketch", False),
                "source_document": bool(payload.get("source_text", "").strip()),
                "style": style,
            },
            "tts_backend": resolve_backend(),
            "final_duration_seconds": result["final_duration_seconds"],
            "llm_usage": llm_usage,
            "calibration": result.get("calibration"),
            "runtime_config": result.get("runtime_config"),
            "duration_integrity": result.get("duration_integrity"),
            "scene_count": result.get("scene_count"),
            "stream_url": result.get("stream_url", f"/segments/{job_id}/stream.mp4"),
            "stream_path": str(job_dir / "stream.mp4"),
            "segments": [
                {
                    "scene_id": s["scene_id"],
                    "duration_seconds": s["duration_seconds"],
                    "narration": s["narration"],
                    "visual_prompt": s["visual_prompt"],
                    "predicted_seconds": s.get("predicted_seconds"),
                    "raw_duration_seconds": s.get("raw_duration_seconds"),
                    "boundary_pause_seconds": s.get("boundary_pause_seconds", 0),
                    "selected_beat_ids": s.get("selected_beat_ids", []),
                }
                for s in result.get("segments", [])
            ],
            "plan": result.get("plan"),
        }
        evaluation_path = write_canvas_evaluation(
            job_id=job_id,
            mode="streaming",
            job_dir=job_dir,
            output_dir=output_dir,
            final_video=output_dir / "final.mp4",
            request_data=manifest["request"],
            plan_data=manifest.get("plan"),
        )
        manifest["evaluation_url"] = f"/outputs/{job_id}/{evaluation_path.name}"
        manifest.update(_published_video_metadata(payload, evaluation_path))
        manifest_path = output_dir / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        _publish_completed_video(
            job_id,
            payload,
            manifest,
            mode="streaming",
            final_duration_seconds=result["final_duration_seconds"],
            output_url=f"/outputs/{job_id}/final.mp4",
            manifest_url=f"/outputs/{job_id}/manifest.json",
            evaluation_url=f"/outputs/{job_id}/evaluation.json",
            llm_usage=llm_usage,
            llm_cost_usd=llm_usage.get("estimated_usd_cost"),
            llm_cost_inr=llm_usage.get("estimated_inr_cost"),
            plan_summary=manifest["plan"]
            and {
                "title": manifest["plan"].get("title"),
                "scope_summary": manifest["plan"].get("scope_summary"),
                "must_cover": manifest["plan"].get("must_cover", []),
                "out_of_scope": manifest["plan"].get("out_of_scope", []),
                "scene_count": len(manifest["plan"].get("scenes", [])),
                "narration_words": narration_word_count(manifest["plan"]),
            },
        )
        if socketio is not None:
            socketio.emit(
                "job_completed",
                {
                    "job_id": job_id,
                    "final_duration_seconds": result["final_duration_seconds"],
                    "target_duration_seconds": target_seconds,
                    "scene_count": result.get("scene_count", 0),
                    "segment_count": result.get("scene_count", 0),
                    "output_url": f"/outputs/{job_id}/final.mp4",
                    "evaluation_url": f"/outputs/{job_id}/evaluation.json",
                    "calibration": result.get("calibration"),
                    "llm_usage": llm_usage,
                    "llm_cost_usd": llm_usage.get("estimated_usd_cost"),
                    "llm_cost_inr": llm_usage.get("estimated_inr_cost"),
                },
                to=f"job:{job_id}",
            )

    except JobCanceled:
        _set_local_job_canceled(job_id)
    except Exception as exc:
        if _job_cancel_requested(job_id):
            # A cancel raised inside an LLM call can surface wrapped (e.g.
            # "Director failed after N attempts"); it is still a cancel.
            _set_local_job_canceled(job_id)
            return
        evaluation = _write_preflight_failure_evaluation(job_id, output_dir, payload, exc)
        try:
            from run_log import log_stage_ts
            log_stage_ts(job_id, "failed", str(exc)[:300])
        except Exception:
            pass
        traceback.print_exc()
        _set_job(
            job_id,
            status="failed",
            stage="failed",
            detail=str(exc),
            error=str(exc),
            evaluation_url=f"/outputs/{job_id}/evaluation.json" if evaluation else None,
        )
        try:
            if socketio is not None:
                socketio.emit(
                    "job_failed",
                    {
                        "job_id": job_id,
                        "error": str(exc),
                        "evaluation_url": f"/outputs/{job_id}/evaluation.json" if evaluation else None,
                    },
                    to=f"job:{job_id}",
                )
        except Exception:
            pass


# ----------------------------------------------------------------------------
# Answer-first pipeline (default). VIDEO_PIPELINE=legacy restores the earlier
# director/visual-planner runners for a rollback without a deploy of code.
# ----------------------------------------------------------------------------

VIDEO_PIPELINE = os.environ.get("VIDEO_PIPELINE", "answer").strip().lower()
if VIDEO_PIPELINE not in {"answer", "legacy"}:
    VIDEO_PIPELINE = "answer"
# When the owner asks to review the script, the job is parked (back in the
# queue, its worker freed) for up to this long; it resumes on approval, or
# with the script as written once the time is up.
REVIEW_WAIT_SECONDS = max(30, int(os.environ.get("REVIEW_WAIT_SECONDS", "600")))
# "Explain this part simpler": at most this many redos per video (failed ones
# do not count) and one at a time per user; enforced by create_scene_redo in
# the database and mirrored here for local mode. Redos use no video credit.
SCENE_REDO_LIMIT = 3
SCENE_REDO_RATE_LIMIT = max(1, int(os.environ.get("SCENE_REDO_RATE_LIMIT", "6")))
SCENE_ASK_RATE_LIMIT = max(1, int(os.environ.get("SCENE_ASK_RATE_LIMIT", "30")))
_local_redos: Dict[str, Dict[str, Any]] = {}
_local_feedback: Dict[Tuple[str, str], Dict[str, Any]] = {}
_local_redos_lock = threading.Lock()

_ANSWER_VIEW_KEYS = ("title", "direct_answer", "steps", "example", "numbers", "analogy", "misconception",
                     "key_terms", "takeaways", "markdown", "reviewed")


def _answer_view(answer: Dict[str, Any]) -> Dict[str, Any]:
    return {key: answer.get(key) for key in _ANSWER_VIEW_KEYS if key in answer}


def _script_view(
    answer: Dict[str, Any], storyboard: Optional[Dict[str, Any]] = None, *,
    awaiting_review: bool = False, review_deadline: Optional[str] = None,
) -> Dict[str, Any]:
    """What the owner sees while the video is made: the answer, then the script."""
    view: Dict[str, Any] = {"answer": _answer_view(answer), "storyboard": None,
                            "awaiting_review": awaiting_review, "review_deadline": review_deadline}
    if storyboard:
        view["storyboard"] = {
            "title": storyboard.get("title"),
            "budget": {"scene_words_range": (storyboard.get("budget") or {}).get("scene_words_range")},
            "scenes": [
                {"index": index, "title": scene["title"], "narration": scene["narration"],
                 "template": scene.get("template")}
                for index, scene in enumerate(storyboard.get("scenes") or [])
            ],
        }
    return view


def _plan_from_storyboard(storyboard: Dict[str, Any], answer: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "title": storyboard.get("title") or answer.get("title"),
        "scope_summary": answer.get("direct_answer", ""),
        "must_cover": [step["heading"] for step in answer.get("steps") or []],
        "scenes": [
            {"id": index + 1, "index": index, "title": scene["title"], "narration": scene["narration"],
             "template": scene.get("template"), "visual": scene.get("visual"), "covers": scene.get("covers", [])}
            for index, scene in enumerate(storyboard.get("scenes") or [])
        ],
    }


def _publish_outline(job_id: str, answer: Dict[str, Any]) -> None:
    """The written answer is the first useful thing: show it within seconds."""
    _set_job(
        job_id,
        title=str(answer.get("title") or ""),
        description=str(answer.get("direct_answer") or ""),
        coverage=[step["heading"] for step in answer.get("steps") or []],
        script=_script_view(answer),
        stage="planning", progress=9, detail="Answer written; turning it into scenes",
    )


class ScriptParked(Exception):
    """The job went back to the queue to wait for the owner's script review."""


# Inline mode: payloads of jobs parked by this process, resumed by approval or
# by the review deadline timer (queue workers pick parked jobs up themselves).
_parked_inline: Dict[str, Dict[str, Any]] = {}


def _park_for_review(job_id: str, payload: Dict[str, Any], answer: Dict[str, Any],
                     storyboard: Dict[str, Any]) -> None:
    """Give the worker back while the owner reviews the script.

    The full plan is stored on the job, which returns to the queue as stage
    "review" and becomes claimable at the deadline or on approval; whoever
    claims it renders the stored plan without planning again. Raises
    ScriptParked so the current run ends without touching the job further.
    """
    deadline = time.time() + REVIEW_WAIT_SECONDS
    until = datetime.fromtimestamp(deadline, timezone.utc).isoformat().replace("+00:00", "Z")
    script = _script_view(answer, storyboard, awaiting_review=True, review_deadline=until)
    plan = {"answer": answer, "storyboard": storyboard}
    if supabase_store.enabled:
        owner = _job_lease_owner(job_id)
        if not owner or not supabase_store.park_job_for_review(job_id, owner, script, plan, until):
            _lose_job_lease(job_id)
            raise JobCanceled("The job is no longer owned by this worker")
    with _jobs_lock:
        job = _jobs.setdefault(job_id, {})
        job.update(status="queued", stage="review", progress=12, detail="Waiting for you to review the script",
                   script=script, review_plan=plan)
        job.pop("script_review", None)
        if JOB_EXECUTION_MODE != "queue":
            _parked_inline[job_id] = dict(payload)
    if JOB_EXECUTION_MODE != "queue":
        timer = threading.Timer(REVIEW_WAIT_SECONDS, _resume_parked_job, args=(job_id,))
        timer.daemon = True
        timer.start()
    raise ScriptParked(job_id)


def _resume_parked_job(job_id: str) -> None:
    """Inline mode: render a parked job after approval or at its deadline (once)."""
    with _jobs_lock:
        payload = _parked_inline.pop(job_id, None)
        local = dict(_jobs.get(job_id) or {})
    if payload is None:
        return
    if not supabase_store.enabled and (local.get("status"), local.get("stage")) != ("queued", "review"):
        return  # canceled while waiting
    try:
        owned = supabase_store.claim_specific_job(job_id, INLINE_WORKER_ID)
    except Exception as exc:  # noqa: BLE001 - a queue worker takes it at the deadline
        app.logger.error("Resuming parked job %s failed: %s", job_id, type(exc).__name__)
        return
    if owned:
        threading.Thread(target=_run_inline_job, args=(job_id, payload), daemon=True).start()


def _parked_review(job_id: str) -> Optional[Dict[str, Any]]:
    """The stored plan (and the owner's review, if any) of a parked job."""
    if supabase_store.enabled:
        return supabase_store.parked_review(job_id)
    job = _get_job(job_id)
    plan = job.get("review_plan")
    if not isinstance(plan, dict):
        return None
    review = job.get("script_review")
    return {"plan": plan, "review": review if isinstance(review, dict) else None}


def _reviewed_storyboard(job_id: str, storyboard: Dict[str, Any], review: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The owner's approved edits applied, or the script as written."""
    import answer_pipeline as ap

    if review and review.get("approved"):
        try:
            return ap.apply_script_edits(storyboard, review.get("edits") or {})
        except ValueError as exc:
            app.logger.warning("Ignoring unusable script edits for %s: %s", job_id, exc)
    return storyboard


def _scene_media_url(job_id: str, index: int, name: str) -> str:
    return f"/segments/{job_id}/scene_{index + 1:03d}/{name}"


def _run_answer_video_job(job_id: str, payload: Dict[str, Any]) -> None:
    """Answer first, then the video: write and review the answer, turn it into
    a storyboard, and render word-cued scenes that appear in Studio as each is
    finished."""
    import answer_pipeline as ap
    from run_log import get_summary, log_stage_ts

    job_dir = WORK_DIR / job_id
    output_dir = OUTPUT_DIR / job_id
    captions = _captions_burned_in(payload)
    started = time.time()
    timings: Dict[str, float] = {}
    state: Dict[str, Any] = {"answer": {}, "done": 0, "total": 1}
    state_lock = threading.Lock()

    def stage(name: str, progress: int, detail: str) -> None:
        _set_job(job_id, status="running", stage=name, progress=progress, detail=detail)

    def answer_ready(answer: Dict[str, Any]) -> None:
        state["answer"] = answer
        timings["first_outline_seconds"] = round(time.time() - started, 2)
        _publish_outline(job_id, answer)

    def script_ready(storyboard: Dict[str, Any]) -> None:
        timings["script_ready_seconds"] = round(time.time() - started, 2)
        state["total"] = max(1, len(storyboard.get("scenes") or []))
        _set_job_plan(job_id, _plan_from_storyboard(storyboard, state["answer"]))
        _set_job(job_id, script=_script_view(state["answer"], storyboard))

    def review(storyboard: Dict[str, Any]) -> Dict[str, Any]:
        _park_for_review(job_id, payload, state["answer"], storyboard)
        return storyboard  # not reached: parking ends this run

    def scene_started(index: int) -> None:
        _update_job_scene(job_id, index, status="active")

    def scene_ready(index: int, info: Dict[str, Any]) -> None:
        with state_lock:
            state["done"] += 1
            done, total = state["done"], state["total"]
        if done == 1:
            timings["first_scene_seconds"] = round(time.time() - started, 2)
        _update_job_scene(
            job_id, index, status="done",
            image_url=_scene_media_url(job_id, index, "scene.png"),
            video_url=_scene_media_url(job_id, index, "segment.mp4"),
            duration_seconds=info.get("duration_seconds"),
        )
        _set_job(job_id, status="running", stage="rendering", progress=min(92, 14 + round(78 * done / total)),
                 detail=f"{done}/{total} scenes ready to watch")

    hooks = ap.Hooks(
        stage=stage, answer_ready=answer_ready, script_ready=script_ready,
        scene_started=scene_started, scene_ready=scene_ready,
        cancel_check=lambda: _raise_if_job_canceled(job_id), timings=timings,
    )
    try:
        _raise_if_job_canceled(job_id)
        # A job parked for its script review resumes from the stored plan.
        parked = _parked_review(job_id) if payload.get("review") else None
        planned = None
        if parked:
            state["answer"] = parked["plan"]["answer"]
            planned = {"answer": state["answer"],
                       "storyboard": _reviewed_storyboard(job_id, parked["plan"]["storyboard"], parked["review"])}
        elif payload.get("review"):
            hooks.review = review
        log_stage_ts(job_id, "resumed" if parked else "started", "answer-first video generation")
        result = ap.run(payload, job_id=job_id, job_dir=job_dir, output_dir=output_dir, captions=captions,
                        hooks=hooks, planned=planned)
        _raise_if_job_canceled(job_id)
        log_stage_ts(job_id, "completed", "answer-first video generation completed")
        llm_usage = get_summary(job_id)
        answer, storyboard, records = result["answer"], result["storyboard"], result["scenes"]
        target_seconds = float(payload["duration_seconds"])
        request_data = {
            "prompt": payload["prompt"],
            "target_duration_seconds": target_seconds,
            "audience": payload.get("audience", "general learner"),
            "source_document": bool(str(payload.get("source_text", "")).strip()),
            "style": str(payload.get("style", "")).strip().lower() or None,
            "review": bool(payload.get("review")),
        }
        plan = _plan_from_storyboard(storyboard, answer)
        manifest: Dict[str, Any] = {
            "job_id": job_id,
            "mode": "answer_first",
            "pipeline": "answer_first",
            "request": request_data,
            "tts_backend": resolve_backend(),
            "final_duration_seconds": result["final_duration_seconds"],
            "llm_usage": llm_usage,
            "scene_count": len(records),
            "stream_url": f"/segments/{job_id}/stream.mp4",
            "segments": [
                {"scene_id": r["index"] + 1, "duration_seconds": r["duration_seconds"], "narration": r["narration"],
                 "template": r["template"], "timing_source": r.get("timing_source")}
                for r in records
            ],
            "plan": plan,
            "answer": answer,
            "takeaways": answer.get("takeaways", []),
            "transcript": ap.transcript(records),
            "storyboard_budget": storyboard.get("budget"),
            "timings": result["timings"],
        }
        evaluation_path = ap.write_evaluation(
            output_dir / "evaluation.json", job_id=job_id, request=request_data, answer=answer,
            storyboard=storyboard, records=records, report=result["report"], timings=result["timings"],
            final_duration=result["final_duration_seconds"],
        )
        manifest.update(_published_video_metadata(payload, evaluation_path))
        manifest["quality_details"] = result["report"]
        manifest["evaluation_url"] = f"/outputs/{job_id}/evaluation.json"
        (output_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        _publish_completed_video(
            job_id, payload, manifest,
            mode="answer_first",
            final_duration_seconds=result["final_duration_seconds"],
            output_url=f"/outputs/{job_id}/final.mp4",
            manifest_url=f"/outputs/{job_id}/manifest.json",
            evaluation_url=f"/outputs/{job_id}/evaluation.json",
            llm_usage=llm_usage,
            llm_cost_usd=llm_usage.get("estimated_usd_cost"),
            llm_cost_inr=llm_usage.get("estimated_inr_cost"),
            plan_summary={
                "title": plan["title"], "scope_summary": plan["scope_summary"], "must_cover": plan["must_cover"],
                "out_of_scope": [], "scene_count": len(records),
                "narration_words": sum(len(r["narration"].split()) for r in records),
            },
        )
        if socketio is not None:
            socketio.emit("job_completed", {
                "job_id": job_id,
                "final_duration_seconds": result["final_duration_seconds"],
                "target_duration_seconds": target_seconds,
                "scene_count": len(records),
                "segment_count": len(records),
                "output_url": f"/outputs/{job_id}/final.mp4",
                "evaluation_url": f"/outputs/{job_id}/evaluation.json",
                "llm_usage": llm_usage,
                "llm_cost_usd": llm_usage.get("estimated_usd_cost"),
                "llm_cost_inr": llm_usage.get("estimated_inr_cost"),
            }, to=f"job:{job_id}")
    except ScriptParked:
        log_stage_ts(job_id, "parked", "waiting for the script review")
    except JobCanceled:
        _set_local_job_canceled(job_id)
    except Exception as exc:
        if _job_cancel_requested(job_id):
            _set_local_job_canceled(job_id)
            return
        evaluation = _write_preflight_failure_evaluation(job_id, output_dir, payload, exc)
        try:
            log_stage_ts(job_id, "failed", str(exc)[:300])
        except Exception:
            pass
        traceback.print_exc()
        _set_job(job_id, status="failed", stage="failed", detail=str(exc), error=str(exc),
                 evaluation_url=f"/outputs/{job_id}/evaluation.json" if evaluation else None)
        try:
            if socketio is not None:
                socketio.emit("job_failed", {
                    "job_id": job_id, "error": str(exc),
                    "evaluation_url": f"/outputs/{job_id}/evaluation.json" if evaluation else None,
                }, to=f"job:{job_id}")
        except Exception:
            pass


def _job_review_state(job_id: str, user_id: Optional[str]) -> Optional[Dict[str, Any]]:
    if supabase_store.enabled:
        record = supabase_store.job_status_record(user_id, job_id)
        return {"stage": record.get("stage"), "status": record.get("status"), "script": record.get("script"),
                "script_review": record.get("script_review")} if record else None
    job = _get_job(job_id)
    return job or None


@app.route("/api/jobs/<job_id>/script", methods=["POST"])
def approve_job_script(job_id: str):
    """Approve the script (optionally with title/narration edits) so rendering starts."""
    import answer_pipeline as ap

    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied
    data, invalid = _json_object()
    if invalid:
        return invalid
    edits = data.get("edits") if data.get("edits") is not None else {}
    try:
        job = _job_review_state(job_id, user_id)
    except Exception as exc:
        app.logger.error("Unable to load job %s for review: %s", job_id, type(exc).__name__)
        return jsonify({"error": "Job status is temporarily unavailable"}), 503
    script = (job or {}).get("script") or {}
    storyboard = script.get("storyboard") if isinstance(script, dict) else None
    if not job or job.get("status") != "queued" or job.get("stage") != "review" or not storyboard \
            or not script.get("awaiting_review"):
        return jsonify({"error": "This script is no longer waiting for review"}), 409
    if job.get("script_review"):
        return jsonify({"error": "This script was already approved"}), 409
    try:
        ap.apply_script_edits({"title": storyboard.get("title"), "scenes": storyboard.get("scenes") or [],
                               "budget": storyboard.get("budget") or {}}, edits)
    except (ValueError, KeyError, TypeError) as exc:
        return jsonify({"error": str(exc) or "Those edits cannot be used", "field": "edits"}), 400
    review = {"approved": True, "edits": edits, "approved_at": _utc_now_iso()}
    if supabase_store.enabled:
        try:
            if not supabase_store.set_script_review(user_id, job_id, review):
                return jsonify({"error": "This script is no longer waiting for review"}), 409
        except Exception as exc:
            app.logger.error("Unable to store script review for %s: %s", job_id, type(exc).__name__)
            return jsonify({"error": "The approval could not be saved. Try again."}), 503
    else:
        with _jobs_lock:
            _jobs.setdefault(job_id, {})["script_review"] = review
    if JOB_EXECUTION_MODE != "queue":
        _resume_parked_job(job_id)  # queue workers claim it now that it is available
    return jsonify({"approved": True}), 200


# ---- Interactive video: video context, scene redo, questions, feedback -----

def _owned_video_manifest(user_id: Optional[str], job_id: str) -> Optional[Dict[str, Any]]:
    if supabase_store.enabled:
        row = supabase_store.video_record(user_id, job_id)
        manifest = (row or {}).get("manifest")
        return manifest if isinstance(manifest, dict) else None
    return _load_video_manifest(job_id)


def _interactive_video_fields(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """Answer, takeaways and word-timed transcript for the video page."""
    if manifest.get("pipeline") != "answer_first":
        return {"interactive": False}
    answer = manifest.get("answer") if isinstance(manifest.get("answer"), dict) else {}
    used = len(manifest.get("scene_redos") or [])
    return {
        "interactive": True,
        "answer": {"title": answer.get("title"), "directAnswer": answer.get("direct_answer"),
                   "markdown": answer.get("markdown")},
        "takeaways": [str(t) for t in manifest.get("takeaways") or []],
        "transcript": manifest.get("transcript") or [],
        "sceneRedo": {"limit": SCENE_REDO_LIMIT},
        "sceneRedosUsed": used,
    }


def _local_redo_view(redo: Dict[str, Any]) -> Dict[str, Any]:
    return {key: redo.get(key) for key in ("id", "scene_index", "status", "detail", "error_message",
                                           "created_at", "completed_at")}


def _update_redo(redo: Dict[str, Any], **changes: Any) -> None:
    if supabase_store.enabled:
        # Written only while the claiming worker still holds the redo, so an
        # attempt that lost its lease cannot overwrite its replacement.
        supabase_store.update_scene_redo(str(redo["id"]), changes, worker_id=str(redo.get("locked_by") or "") or None)
        return
    with _local_redos_lock:
        stored = _local_redos.get(str(redo["id"]))
        if stored is not None:
            stored.update(changes)
            if changes.get("status") in {"completed", "failed"}:
                stored["completed_at"] = _utc_now_iso()


class RedoLeaseLost(RuntimeError):
    """The redo was handed to another worker after this one missed heartbeats."""


def run_scene_redo(redo: Dict[str, Any]) -> None:
    """Render one claimed scene redo and publish the updated video.

    Like a main render, the claiming worker heartbeats the redo while it works
    (``heartbeat_scene_redo``); a redo whose heartbeat stops is requeued by the
    next claim, and this attempt stops as soon as it learns it lost the lease.
    """
    import answer_pipeline as ap

    video_id, scene_index = str(redo["video_id"]), int(redo["scene_index"])
    user_id = redo.get("user_id")
    owner = str(redo.get("locked_by") or "") if supabase_store.enabled else ""
    lease_lost, finished = threading.Event(), threading.Event()

    def heartbeat() -> None:
        while not finished.wait(JOB_HEARTBEAT_SECONDS):
            try:
                if not supabase_store.heartbeat_scene_redo(str(redo["id"]), owner):
                    lease_lost.set()
                    return
            except Exception:  # noqa: BLE001 - a missed beat is retried; the lease covers three
                continue

    def check_lease() -> None:
        if lease_lost.is_set():
            raise RedoLeaseLost("This redo was handed to another worker")

    if owner:
        threading.Thread(target=heartbeat, daemon=True).start()
    try:
        manifest = _owned_video_manifest(user_id, video_id)
        if not manifest or manifest.get("pipeline") != "answer_first":
            raise RuntimeError("This video can no longer be changed")
        _update_redo(redo, detail="Writing a simpler version")
        output_dir = OUTPUT_DIR / video_id
        output_dir.mkdir(parents=True, exist_ok=True)
        updated = ap.redo_scene(manifest, scene_index, job_id=video_id, job_dir=WORK_DIR / video_id,
                                output_dir=output_dir, cancel_check=check_lease)
        check_lease()
        _update_redo(redo, detail="Publishing the new scene")
        scene = dict(updated["plan"]["scenes"][scene_index])
        scene["duration_seconds"] = updated["segments"][scene_index]["duration_seconds"]
        supabase_store.replace_video_scene(user_id, video_id, updated, scene)
        _update_redo(redo, status="completed", detail="Scene updated")
    except RedoLeaseLost:
        app.logger.warning("Scene redo %s lost its lease; leaving it to its new worker", redo.get("id"))
    except Exception as exc:  # noqa: BLE001 - recorded on the redo; a failed redo is not counted
        traceback.print_exc()
        _update_redo(redo, status="failed", detail="Scene redo failed",
                     error_message=str(exc)[:500] or "The scene could not be redone")
    finally:
        finished.set()


def _drain_scene_redos() -> None:
    """Inline mode: run queued redos in this process."""
    if supabase_store.enabled:
        while True:
            redo = supabase_store.claim_scene_redo(INLINE_WORKER_ID)
            if not redo:
                return
            run_scene_redo(redo)


@app.route("/api/videos/<job_id>/scenes/<int:scene_index>/simplify", methods=["POST"])
def simplify_video_scene(job_id: str, scene_index: int):
    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied
    try:
        manifest = _owned_video_manifest(user_id, job_id)
    except Exception as exc:
        app.logger.error("Unable to load video %s: %s", job_id, type(exc).__name__)
        return jsonify({"error": "Video is temporarily unavailable"}), 503
    if not manifest:
        return jsonify({"error": "video not found"}), 404
    if manifest.get("pipeline") != "answer_first":
        return jsonify({"error": "Scenes of this video cannot be redone"}), 409
    if not 0 <= scene_index < len((manifest.get("plan") or {}).get("scenes") or []):
        return jsonify({"error": "That scene does not exist"}), 404
    try:
        rate = supabase_store.consume_rate_limit(f"scene-redo:{user_id or request.remote_addr or 'local'}",
                                                 SCENE_REDO_RATE_LIMIT, 3600)
    except Exception as exc:
        app.logger.error("Scene redo rate limit failed: %s", type(exc).__name__)
        return jsonify({"error": "Request protection is temporarily unavailable"}), 503
    if not rate.get("allowed", False):
        return jsonify({"error": "Too many scene redos. Try again later."}), 429
    redo_id = uuid.uuid4().hex[:12]
    if supabase_store.enabled:
        try:
            result = supabase_store.create_scene_redo(user_id, job_id, scene_index, redo_id)
        except Exception as exc:
            app.logger.error("Scene redo creation failed: %s", type(exc).__name__)
            return jsonify({"error": "Scene redo is temporarily unavailable"}), 503
        if not result.get("allowed"):
            reason = result.get("reason")
            status, message = {
                "not_found": (404, "video not found"),
                "bad_scene": (404, "That scene does not exist"),
                "busy": (409, "Another scene is being redone. Try again when it finishes."),
                "limit": (429, f"This video has used its {SCENE_REDO_LIMIT} scene redos"),
            }.get(reason, (503, "Scene redo is temporarily unavailable"))
            return jsonify({"error": message, "reason": reason}), status
        remaining = int(result.get("remaining", 0))
        if JOB_EXECUTION_MODE != "queue":
            threading.Thread(target=_drain_scene_redos, daemon=True).start()
    else:
        with _local_redos_lock:
            mine = [r for r in _local_redos.values() if r["user_id"] == user_id]
            if any(r["status"] in {"queued", "running"} for r in mine):
                return jsonify({"error": "Another scene is being redone. Try again when it finishes.",
                                "reason": "busy"}), 409
            used = sum(1 for r in mine if r["video_id"] == job_id and r["status"] != "failed")
            if used >= SCENE_REDO_LIMIT:
                return jsonify({"error": f"This video has used its {SCENE_REDO_LIMIT} scene redos",
                                "reason": "limit"}), 429
            redo = {"id": redo_id, "video_id": job_id, "user_id": user_id, "scene_index": scene_index,
                    "status": "running", "detail": "Rewriting the scene", "created_at": _utc_now_iso()}
            _local_redos[redo_id] = redo
            remaining = SCENE_REDO_LIMIT - used - 1
        threading.Thread(target=run_scene_redo, args=(dict(redo),), daemon=True).start()
    return jsonify({"redo": {"id": redo_id, "scene_index": scene_index, "status": "queued"},
                    "remaining": remaining}), 202


@app.route("/api/videos/<job_id>/redos", methods=["GET"])
def video_scene_redos(job_id: str):
    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied
    if supabase_store.enabled:
        redos = supabase_store.scene_redos(user_id, job_id)
    else:
        with _local_redos_lock:
            redos = sorted((_local_redo_view(r) for r in _local_redos.values() if r["video_id"] == job_id),
                           key=lambda r: str(r.get("created_at")), reverse=True)
    return jsonify({"redos": redos, "limit": SCENE_REDO_LIMIT})


SCENE_ASK_SYSTEM_PROMPT = """You are Eko, the tutor inside an explainer video. The viewer paused on one scene and
asked a question. Answer it clearly for their level in 2-5 sentences, using the scene and the written answer as
your source. If the question is outside the video's topic, say briefly that you can only help with this video.
Return exactly {"reply": "..."}."""


@app.route("/api/videos/<job_id>/ask", methods=["POST"])
def ask_about_scene(job_id: str):
    """Eko answers a question about one scene of the viewer's video."""
    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied
    data, invalid = _json_object()
    if invalid:
        return invalid
    question = data.get("question")
    if not isinstance(question, str) or not 1 <= len(question.strip()) <= 500:
        return jsonify({"error": "Enter a question of up to 500 characters", "field": "question"}), 400
    try:
        scene_index = int(data.get("scene_index"))
    except (TypeError, ValueError):
        return jsonify({"error": "scene_index is required", "field": "scene_index"}), 400
    try:
        manifest = _owned_video_manifest(user_id, job_id)
    except Exception as exc:
        app.logger.error("Unable to load video %s: %s", job_id, type(exc).__name__)
        return jsonify({"error": "Video is temporarily unavailable"}), 503
    scenes = ((manifest or {}).get("plan") or {}).get("scenes") or []
    if not manifest or not 0 <= scene_index < len(scenes):
        return jsonify({"error": "That scene does not exist"}), 404
    try:
        rate = supabase_store.consume_rate_limit(f"scene-ask:{user_id or request.remote_addr or 'local'}",
                                                 SCENE_ASK_RATE_LIMIT, 3600)
    except Exception as exc:
        app.logger.error("Scene question rate limit failed: %s", type(exc).__name__)
        return jsonify({"error": "Request protection is temporarily unavailable"}), 503
    if not rate.get("allowed", False):
        return jsonify({"error": "Too many questions. Try again later."}), 429
    scene = scenes[scene_index]
    answer = manifest.get("answer") if isinstance(manifest.get("answer"), dict) else {}
    context = {
        "audience": (manifest.get("request") or {}).get("audience"),
        "video_question": (manifest.get("request") or {}).get("prompt"),
        "scene": {"number": scene_index + 1, "title": scene.get("title"), "narration": scene.get("narration")},
        "written_answer": answer.get("markdown") or answer.get("direct_answer") or "",
        "question": question.strip(),
    }

    def valid(reply: Dict[str, Any]) -> None:
        if not isinstance(reply.get("reply"), str) or not reply["reply"].strip():
            raise ValueError("reply must be a non-empty string")

    try:
        from director import _call_json

        reply = _call_json(SCENE_ASK_SYSTEM_PROMPT, context, 1200, "scene_question", job_id, valid, 2)
    except Exception as exc:  # noqa: BLE001 - provider trouble is reported, not raised
        app.logger.warning("Scene question failed for %s: %s", job_id, type(exc).__name__)
        return jsonify({"error": "Eko couldn't answer just now. Try again in a moment."}), 503
    return jsonify({"reply": reply["reply"].strip()[:2000], "scene_index": scene_index})


@app.route("/api/videos/<job_id>/feedback", methods=["POST"])
def video_feedback(job_id: str):
    """Thumbs up/down with an optional note on what was unclear."""
    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied
    data, invalid = _json_object()
    if invalid:
        return invalid
    rating = data.get("rating")
    if rating not in (1, -1) or isinstance(rating, bool):
        return jsonify({"error": "rating must be 1 or -1", "field": "rating"}), 400
    unclear = data.get("unclear")
    if unclear is not None and not isinstance(unclear, str):
        return jsonify({"error": "unclear must be text", "field": "unclear"}), 400
    unclear = (unclear or "").strip() or None
    if unclear and len(unclear) > 1000:
        return jsonify({"error": "Keep the note under 1000 characters", "field": "unclear"}), 400
    if supabase_store.enabled:
        try:
            if not supabase_store.save_feedback(user_id, job_id, int(rating), unclear):
                return jsonify({"error": "video not found"}), 404
        except Exception as exc:
            app.logger.error("Unable to store feedback for %s: %s", job_id, type(exc).__name__)
            return jsonify({"error": "Feedback could not be saved. Try again."}), 503
    else:
        if _load_video_manifest(job_id) is None:
            return jsonify({"error": "video not found"}), 404
        with _local_redos_lock:
            _local_feedback[(job_id, str(user_id))] = {"video_id": job_id, "rating": int(rating), "unclear": unclear,
                                                       "updated_at": _utc_now_iso()}
    return jsonify({"rating": int(rating), "unclear": unclear}), 200


def _video_feedback_for(user_id: Optional[str], job_id: str) -> Optional[Dict[str, Any]]:
    if supabase_store.enabled:
        try:
            return supabase_store.feedback_for_video(user_id, job_id)
        except Exception as exc:  # noqa: BLE001 - the video page works without it
            app.logger.warning("Unable to load feedback for %s: %s", job_id, type(exc).__name__)
            return None
    with _local_redos_lock:
        stored = _local_feedback.get((job_id, str(user_id)))
    return {"rating": stored["rating"], "unclear": stored["unclear"]} if stored else None


@app.route("/api/admin/feedback", methods=["GET"])
def admin_feedback():
    """Admin view: newest viewer feedback with simple totals."""
    _, denied = _require_admin()
    if denied:
        return denied
    if supabase_store.enabled:
        try:
            rows = supabase_store.feedback_records(500)
        except Exception as exc:
            app.logger.error("Unable to load feedback: %s", type(exc).__name__)
            return jsonify({"error": "Feedback is temporarily unavailable"}), 503
    else:
        with _local_redos_lock:
            rows = list(_local_feedback.values())
    items = []
    for row in rows:
        video = row.get("videos") if isinstance(row.get("videos"), dict) else {}
        items.append({"videoId": row.get("video_id"), "title": video.get("title"), "audience": video.get("audience"),
                      "rating": row.get("rating"), "unclear": row.get("unclear"),
                      "updatedAt": row.get("updated_at") or row.get("created_at")})
    up = sum(1 for item in items if item["rating"] == 1)
    down = sum(1 for item in items if item["rating"] == -1)
    return jsonify({"summary": {"total": len(items), "up": up, "down": down,
                                "withNotes": sum(1 for item in items if item["unclear"])},
                    "items": items})


@app.route("/api/jobs/<job_id>", methods=["DELETE"])
def cancel_job(job_id: str):
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return jsonify({"error": "job not found"}), 404
    user_id, denied = _authorized_job(job_id)
    if denied:
        return denied

    if not supabase_store.enabled:
        local_job = _get_job(job_id)
        if not local_job:
            return jsonify({"error": "job not found"}), 404
        if local_job.get("status") not in {"queued", "running"}:
            if local_job.get("status") == "canceled":
                return jsonify({"job_id": job_id, "status": "canceled"})
            return jsonify({"error": "This job can no longer be canceled"}), 409

    try:
        result = supabase_store.cancel_job(user_id, job_id)
    except Exception as exc:
        app.logger.error("Unable to cancel job %s: %s", job_id, type(exc).__name__)
        return jsonify({"error": "Cancellation is temporarily unavailable"}), 503

    outcome = str(result.get("outcome") or "")
    if outcome == "not_found":
        return jsonify({"error": "job not found"}), 404
    if outcome == "not_cancelable":
        return jsonify({
            "error": "This job can no longer be canceled",
            "status": result.get("status"),
        }), 409
    if outcome not in {"canceled", "already_canceled"}:
        return jsonify({"error": "Cancellation is temporarily unavailable"}), 503

    _request_job_cancellation(job_id)
    _set_local_job_canceled(job_id)
    return jsonify({"job_id": job_id, "status": "canceled"})


@app.route("/api/jobs/<job_id>/credits", methods=["GET"])
def job_credits(job_id: str):
    """Attribution for the real pictures (Wikimedia Commons, LottieFiles) a video shows."""
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", job_id) or not supabase_store.owns_job(user_id, job_id):
        return jsonify({"error": "job not found"}), 404
    from segment_pipeline import collect_media_credits
    credits_path = WORK_DIR / job_id / "credits.json"
    if credits_path.is_file():
        credits = json.loads(credits_path.read_text(encoding="utf-8"))
    else:
        credits = collect_media_credits(WORK_DIR / job_id / "segments")
    notice = ("Pictures are used under their own licences, credited on screen and listed here. "
              "Wikimedia Commons files keep their Creative Commons or public-domain terms; "
              "LottieFiles animations are used under the Lottie Simple License "
              "(https://lottiefiles.com/page/license).")
    return jsonify({"job_id": job_id, "credits": credits, "notice": notice})


def _durable_job_status(job_id: str, record: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Shape a durable job row (with embedded scenes/video) for the client.

    In queue mode the web and render worker are separate processes, so the
    database row is authoritative for every hosted job. The final video URL
    is signed only once the job is completed.
    """
    scene_rows = sorted(
        (row for row in record.get("video_scenes") or [] if isinstance(row, dict)),
        key=lambda row: int(row.get("scene_index") or 0),
    )
    job: Dict[str, Any] = {
        "job_id": job_id,
        "status": record.get("status"),
        "stage": record.get("stage"),
        "progress": record.get("progress"),
        "detail": record.get("detail"),
        "error": record.get("error_message"),
        "prompt": record.get("prompt"),
        "audience": record.get("audience"),
        "style": record.get("style"),
        "target_duration_seconds": record.get("requested_duration_seconds"),
        "created_at": record.get("created_at"),
        "script": record.get("script") if isinstance(record.get("script"), dict) else None,
        "review_submitted": bool(record.get("script_review")),
        "scenes": [
            {
                "index": int(scene.get("scene_index", index)),
                "title": str(scene.get("title") or f"Scene {index + 1}"),
                "narration": str(scene.get("narration") or ""),
                "status": str(scene.get("status") or "pending"),
                "image_url": scene.get("image_url"),
                "video_url": (
                    (scene.get("scene_manifest") or {}).get("live", {}).get("video_url")
                    if isinstance(scene.get("scene_manifest"), dict) else None
                ),
                "duration_seconds": scene.get("duration_seconds"),
            }
            for index, scene in enumerate(scene_rows)
        ],
    }
    if record.get("status") == "completed":
        video = record.get("videos")
        if isinstance(video, list):
            video = video[0] if video else None
        if isinstance(video, dict):
            signed_video = supabase_store.signed_storage_url("video-assets", video.get("video_storage_path"))
            if not signed_video:
                return None
            job.update({
                "output_url": signed_video,
                "final_duration_seconds": video.get("duration_seconds"),
                "visual_warnings": _manifest_visual_warnings({"quality": video.get("quality")}),
            })
    return job


@app.route("/api/jobs/<job_id>", methods=["GET"])
def job_status(job_id: str):
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    if supabase_store.enabled:
        # One owner-scoped query returns the job, its scenes and its video
        # row; ownership is part of the filter, so no separate check is made.
        try:
            record = supabase_store.job_status_record(user_id, job_id)
        except Exception as exc:
            app.logger.error("Unable to load durable job %s: %s", job_id, type(exc).__name__)
            return jsonify({"error": "Job status is temporarily unavailable"}), 503
        if not record:
            return jsonify({"error": "job not found"}), 404
        job = _durable_job_status(job_id, record)
        if job is None:
            return jsonify({"error": "Video storage is temporarily unavailable"}), 503
    else:
        job = _get_job(job_id)
        if job:
            job["review_submitted"] = bool(job.pop("script_review", None))
            job.pop("review_plan", None)  # the full plan stays server-side
    if not job:
        # In-memory job state is intentionally lightweight and disappears when
        # the development server reloads. Completed artifacts are authoritative;
        # reconstruct the response so a refreshed UI can still play/download a
        # video instead of exposing only static JSON files.
        if re.fullmatch(r"[0-9a-f]{12}", job_id):
            output_dir = (OUTPUT_DIR / job_id).resolve()
            final_path = output_dir / "final.mp4"
            manifest_path = output_dir / "manifest.json"
            if final_path.is_file() and manifest_path.is_file():
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    request_data = manifest.get("request", {})
                    plan_data = manifest.get("plan", {})
                    job = {
                        "job_id": job_id,
                        "status": "completed", "stage": "completed",
                        "mode": manifest.get("mode") or request_data.get("mode") or "batch",
                        "progress": 100, "detail": "Video ready",
                        "target_duration_seconds": request_data.get("target_duration_seconds"),
                        "final_duration_seconds": manifest.get("final_duration_seconds"),
                        "output_url": f"/outputs/{job_id}/final.mp4",
                        "manifest_url": f"/outputs/{job_id}/manifest.json",
                        "evaluation_url": f"/outputs/{job_id}/evaluation.json",
                        "llm_usage": manifest.get("llm_usage", {}),
                        "visual_warnings": _manifest_visual_warnings(manifest),
                        "plan_summary": {
                            "title": plan_data.get("title"),
                            "scope_summary": plan_data.get("scope_summary"),
                            "must_cover": plan_data.get("must_cover", []),
                            "out_of_scope": plan_data.get("out_of_scope", []),
                            "scene_count": len(plan_data.get("scenes", [])),
                            "narration_words": narration_word_count(plan_data),
                        },
                        "prompt": str(request_data.get("prompt", "")),
                        "audience": str(request_data.get("audience", "beginner")),
                        "style": str(request_data.get("style") or "clean-diagrams"),
                        "created_at": _manifest_created_at(job_id),
                        "scenes": [
                            {
                                "index": scene["index"],
                                "title": scene["title"],
                                "narration": scene["narration"],
                                "status": scene["status"],
                                "image_url": scene.get("imageUrl"),
                            }
                            for scene in _manifest_scene_payloads(job_id, manifest)
                        ],
                    }
                except (OSError, ValueError, TypeError):
                    job = None
        if not job:
            return jsonify({"error": "job not found"}), 404
    created_at = str(job.get("created_at", ""))
    if created_at:
        try:
            created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            job["elapsed_sec"] = max(
                0, int((datetime.now(timezone.utc) - created).total_seconds())
            )
        except ValueError:
            job["elapsed_sec"] = 0
    else:
        job["elapsed_sec"] = 0
    return jsonify(_secure_local_media_urls(job))


@app.route("/api/logs/<job_id>")
def job_logs_summary(job_id: str):
    """Per-run logging: totals, per-call tokens, latency, cost estimate."""
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return jsonify({"error": "invalid job id"}), 404
    _, denied = _authorized_job(job_id)
    if denied:
        return denied
    try:
        from run_log import get_summary

        return jsonify(get_summary(job_id))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/logs/<job_id>/calls")
def job_logs_calls(job_id: str):
    """Per-run logging: raw call-by-call records."""
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return jsonify({"error": "invalid job id"}), 404
    _, denied = _authorized_job(job_id)
    if denied:
        return denied
    try:
        from run_log import get_calls

        return jsonify({"job_id": job_id, "calls": get_calls(job_id)})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/logs/<job_id>/download")
def job_logs_download(job_id: str):
    """Download every recorded LLM input/output plus usage metadata."""
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return jsonify({"error": "invalid job id"}), 404
    _, denied = _authorized_job(job_id)
    if denied:
        return denied
    try:
        from run_log import get_download_bundle

        body = json.dumps(get_download_bundle(job_id), ensure_ascii=False, indent=2)
        return Response(
            body,
            mimetype="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="{job_id}-pipeline-trace.json"',
                "Cache-Control": "no-store",
            },
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@app.route("/api/keys")
def key_pool_status():
    """Read-only live state of the multi-key API pool (debugging aid)."""
    _, denied = _require_admin()
    if denied:
        return denied
    try:
        from api_key_pool import pool_status
        status = pool_status()
        ok = bool(status)
        return jsonify({"keys": status, "pool_ok": ok})
    except Exception as exc:
        status = [{"error": str(exc)}]
        ok = False
        return jsonify({"keys": status, "pool_ok": ok})


@app.route("/segments/<job_id>/<path:filename>")
def segment_file(job_id: str, filename: str):
    """Serve per-scene streaming assets, the live stream.mp4, and offsets."""
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return jsonify({"error": "invalid job id"}), 404
    denied = _authorize_media(job_id)
    if denied:
        return denied
    clean = filename.replace("\\", "/")
    if ".." in clean or clean.startswith("."):
        return jsonify({"error": "invalid path"}), 404
    parts = [p for p in clean.split("/") if p and p != "."]
    base_dir = (WORK_DIR / job_id / "segments").resolve()

    if not parts:
        return jsonify({"error": "invalid path"}), 404

    if len(parts) == 1:
        # Top-level live assets: stream.mp4 (grows scene by scene),
        # scene_offsets.json (where each scene starts in the timeline),
        # and manifest.json (live per-scene playlist for the chunked player).
        asset = parts[0]
        if asset == "manifest":
            manifest_path = (base_dir.parent / "manifest.json").resolve()
            base = base_dir.parent
            if manifest_path.is_file():
                resp = send_from_directory(base, "manifest.json", mimetype="application/json")
            else:
                # Legacy job without a manifest: empty live playlist.
                resp = jsonify({"version": 0, "total_seconds": 0.0, "fps_uniform": True, "scenes": []})
            resp.headers["Cache-Control"] = "no-cache"
            return resp
        if asset not in {"stream.mp4", "scene_offsets.json"}:
            return jsonify({"error": "invalid segment path"}), 404
        asset_path = (base_dir.parent / asset).resolve()
        base = base_dir.parent
        if not str(asset_path).startswith(str(base)) or not asset_path.is_file():
            return jsonify({"error": "segment asset not found"}), 404
        resp = send_from_directory(base, asset, as_attachment=False)
        if asset == "stream.mp4":
            resp.headers["Accept-Ranges"] = "bytes"
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    scene_dir, asset = parts[0], parts[1]
    if not re.fullmatch(r"scene_\d{3}", scene_dir):
        return jsonify({"error": "invalid segment path"}), 404
    directory = (base_dir / scene_dir).resolve()
    if not str(directory).startswith(str(base_dir)) or not directory.is_dir():
        return jsonify({"error": "segment not found"}), 404
    asset_path = (directory / asset).resolve()
    if not str(asset_path).startswith(str(directory)) or not asset_path.is_file():
        return jsonify({"error": "segment asset not found"}), 404
    return send_from_directory(directory, asset, as_attachment=False)


if ENABLE_STREAMING:

    @app.route("/stream/<job_id>")
    def stream_player(job_id: str):
        if not re.fullmatch(r"[0-9a-f]{12}", job_id):
            return jsonify({"error": "invalid job id"}), 404
        denied = _authorize_media(job_id)
        if denied:
            return denied
        job = _get_job(job_id)
        return render_template(
            "stream_player.html",
            job_id=job_id,
            mode=job.get("mode", "streaming"),
            target_seconds=job.get("target_duration_seconds"),
        )

    @socketio.on("connect")
    def on_socketio_connect(auth=None):
        token = str((auth or {}).get("token") or "").strip()
        user_id, error = supabase_store.authenticate(f"Bearer {token}" if token else "")
        if error or (supabase_store.enabled and not user_id):
            return False
        return True

    @socketio.on("rejoin")
    def on_rejoin(data):
        """Late-connecting browser asks for replay of already-ready segments."""
        job_id = str(data.get("job_id", ""))
        token = str(data.get("token") or "").strip()
        user_id, error = supabase_store.authenticate(f"Bearer {token}" if token else "")
        if error or not supabase_store.owns_job(user_id, job_id):
            disconnect()
            return
        room = f"job:{job_id}"
        join_room(room)
        with _segment_state_lock:
            state = _segment_state.get(job_id)
        if state is None:
            return
        for seg in state["segments"]:
            socketio.emit("segment_ready", {"job_id": job_id, "segment": seg}, to=room)
        if state.get("plan"):
            socketio.emit("plan_ready", {"job_id": job_id, "plan_summary": state["plan"]}, to=room)


@app.route("/outputs/<job_id>/<path:filename>")
def output_file(job_id: str, filename: str):
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        return jsonify({"error": "invalid job id"}), 404
    denied = _authorize_media(job_id)
    if denied:
        return denied
    directory = (OUTPUT_DIR / job_id).resolve()
    if not directory.is_dir():
        return jsonify({"error": "job output not found"}), 404
    download = filename == "final.mp4" and request.args.get("download") == "1"
    return send_from_directory(
        directory, filename, as_attachment=download,
        download_name=f"explainora-{job_id}.mp4" if download else None,
    )


# Backward-compatible single-scene endpoint from your original app.
@app.route("/generate", methods=["POST"])
def generate_single_svg():
    if IS_PRODUCTION or os.environ.get("ENABLE_LEGACY_GENERATE", "0") != "1":
        return jsonify({"error": "not found"}), 404
    user_id, auth_error = supabase_store.authenticate(request.headers.get("Authorization", ""))
    if auth_error:
        return jsonify({"error": auth_error}), _auth_error_status(auth_error)
    try:
        data, invalid = _json_object()
        if invalid:
            return invalid
        text = str(data.get("text", "")).strip()
        sketch = bool(data.get("sketch", False))
        if not text:
            return jsonify({"error": "Text is required."}), 400
        plan = create_visual_plan(text)
        plan = repair_post_continuity_plan(plan)
        plan = normalize_visual_plan(plan)
        plan = apply_graphic_style(plan)
        svg, used_icons = render_visual_plan(plan, sketch=sketch)
        return jsonify(
            {
                "plan": plan,
                "scene": plan,
                "icons": used_icons,
                "svg": svg,
                "review_mode": PLAN_REVIEW_MODE,
            }
        )
    except Exception as error:
        traceback.print_exc()
        return jsonify({"error": str(error)}), 500


# Keep this route after every API, generated-asset, streaming, and legacy
# endpoint. Flask's specific routes win; this fallback exists solely so React
# Router deep links resolve to the same application shell on a single port.
@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def serve_react_app(path: str):
    protected_prefixes = (
        "api", "media", "outputs", "segments", "socket.io", "stream", "generate",
    )
    first_segment = path.split("/", 1)[0] if path else ""
    if first_segment in protected_prefixes:
        return jsonify({"error": "not found"}), 404

    if FRONTEND_DIST.is_dir():
        requested = (FRONTEND_DIST / path).resolve()
        try:
            requested.relative_to(FRONTEND_DIST.resolve())
        except ValueError:
            return jsonify({"error": "invalid path"}), 404
        if path and requested.is_file():
            return send_from_directory(FRONTEND_DIST, path)
        return send_from_directory(FRONTEND_DIST, "index.html")

    # Preserve the previous development UI until the first frontend build.
    return render_template("index.html")


if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG", "0").strip() == "1"
    if os.environ.get("JOB_EXECUTION_MODE", "inline").strip().lower() == "inline":
        from tts_engine import prewarm_narrator
        prewarm_narrator()
        from asset_library import warm as warm_media_gate
        warm_media_gate()
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "5000")),
        debug=debug,
        threaded=True,
        use_reloader=debug,
    )
