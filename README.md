# Explainora

Ask a question, get a narrated explainer video. Explainora plans the
explanation with an LLM director, voices it with a local TTS model, draws and
animates every scene, and encodes the result to MP4. See `UPGRADE_NOTES.md`
for the release history.

## Architecture

```text
React app (frontend/) --> Flask API (app.py) --> Supabase Postgres: video_jobs queue,
        |                        |                profiles/quota, videos, scenes
        |                        |
  Supabase Auth           worker.py (1..n) --claims jobs--> render pipeline
  (browser sign-in)              |
                                 v
                    Supabase private Storage (video-assets, source-documents)
```

- **Frontend** (`frontend/`, React + Vite): Studio composer, live production
  view, My Videos (server-side search, filter, sort and paging), the video page
  (measured chapters, captions, speed), account and plans. The build writes
  `dist/build-config.json`, which production readiness uses to refuse a bundle
  built without browser sign-in.
- **Web API** (`app.py`, Flask + gunicorn): authenticates the Supabase session,
  validates requests (JSON errors `{error, code, field?}` on every `/api` route),
  reserves quota transactionally and returns a queued job. In production
  (`JOB_EXECUTION_MODE=queue`) it never renders.
- **Durable queue**: jobs live in the Supabase `video_jobs` table. Workers
  (`worker.py`) claim them with `FOR UPDATE SKIP LOCKED`, hold a lease with
  heartbeats, and every status write and the final publication is conditional
  on still owning that lease. Jobs whose owner stops heartbeating are requeued
  (or failed once `max_attempts` is used). A failed or canceled job can be
  re-run from its stored request with `POST /api/jobs/<id>/retry`.
- **Storage**: final videos, posters, manifests and evaluations are uploaded to
  private Supabase Storage and served through short-lived signed URLs; the
  local `work/` and `outputs/` directories are scratch space.
- **Quality check**: every finished render is evaluated (`quality_report.py`).
  Visual warnings (fallback visuals, clipped or overlapping labels, small text,
  weak composition, missing visual evidence) are stored in the manifest and
  shown on the video page and when a render finishes; they do not block
  publication.
- **Accounts**: Supabase Auth. Password-recovery emails are sent by the server
  (through Supabase Auth) only after its per-email rate limit allows it.
  Account deletion is resumable: if a step fails, the maintenance sweep in the
  worker finishes it.
- **Local mode**: without `SUPABASE_URL`/`SUPABASE_SECRET_KEY` the app runs
  entirely on one machine (`JOB_EXECUTION_MODE=inline`, in-process job store,
  local outputs, demo sign-in in the browser). This is for development only;
  production refuses to start without Supabase and queue mode.

## Pipeline

1. The director LLM locks the scope (`must_cover` / `out_of_scope`) for the
   requested duration, then writes scene-by-scene narration and visual beats.
2. Local TTS (Kokoro-82M) voices each scene; the real audio duration is
   measured and the narration is refit (`TTS_FIT_MAX_PASSES`) without drifting
   off topic or cutting the ending.
3. The visual planner turns each scene into a scene program; scenes are drawn
   as SVG (optionally with real media or AI-drawn illustrations) and animated
   in time with the narration.
4. FFmpeg encodes each scene; in streaming mode finished segments are playable
   while later scenes render, and they are concatenated into `final.mp4`.
5. The manifest records each scene's measured duration, which the video page
   uses for chapters and captions.

## Main files

- `app.py`: Flask API, request validation, job orchestration and publication.
- `worker.py`: durable queue worker (claim, lease, heartbeat, recovery,
  maintenance sweep).
- `supabase_store.py`: Supabase Postgres/Storage/Auth access.
- `director.py`, `llm_provider.py`, `api_key_pool.py`: script planning and LLM
  provider routing.
- `tts_engine.py`, `duration_calibrator.py`: narration and duration fitting.
- `visual_engine.py`, `scene_program.py`, `animated_scene.py`, `video_engine.py`:
  visuals, animation and encoding.
- `quality_report.py`: visual quality evaluation.
- `runtime_health.py`: `/healthz` and `/readyz` checks.
- `frontend/`: the React app; `frontend/e2e/`: Playwright browser tests.
- `supabase/migrations/`: the database schema (forward-only migrations).
- `deploy/oracle/`: the production deployment. See `DEPLOYMENT.md`.

## Requirements

Python 3.10+ is recommended.

System executables:

```bash
ffmpeg -version
ffprobe -version
```

For local narration, use either:

### Option A: Kokoro (recommended, the production voice)

`pip install -r requirements.txt` installs `kokoro-onnx`; download the model once
(checksum-verified) and set:

```bash
bash scripts/download_kokoro.sh models/kokoro
TTS_BACKEND=kokoro
KOKORO_DIR=/absolute/path/to/models/kokoro
```

### Option B: eSpeak (works immediately on many Linux systems)

```bash
TTS_BACKEND=espeak
TTS_VOICE=en-us
TTS_SPEED_WPM=145
```

eSpeak is useful for engineering/testing; Kokoro sounds far more natural for the actual product.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Choose `LLM_PROVIDER=nvidia`, `groq`, `openrouter`, or `cerebras` in `.env`, then add the matching API key.

### LLM providers

NVIDIA (keeps the existing setup):

```bash
LLM_PROVIDER=nvidia
NVIDIA_API_KEY=your_key
NVIDIA_DIRECTOR_MODEL=deepseek-ai/deepseek-v4-flash-0731
NVIDIA_PLANNER_MODEL=deepseek-ai/deepseek-v4-flash-0731
```

Groq (recommended split for the limits shown):

```bash
LLM_PROVIDER=groq
GROQ_API_KEY=your_key
GROQ_DIRECTOR_MODEL=openai/gpt-oss-120b
GROQ_PLANNER_MODEL=openai/gpt-oss-120b
GROQ_TPM_SAFETY_TOKENS=300
```

Groq completion budgets are automatically reduced so the estimated prompt plus requested output stays below the model's free-tier TPM limit. Set `GROQ_TPM_LIMIT` only if your account has a different or upgraded limit.

The scheduler also enforces the published free-plan request/day limits for the
configured GPT-OSS and Qwen models (30 RPM, 1,000 RPD, 8,000 TPM and 200,000
TPD per organization). Override `GROQ_RPM_LIMIT`, `GROQ_RPD_LIMIT`,
`GROQ_TPM_LIMIT`, or `GROQ_TPD_LIMIT` when the Groq Limits page for an
organization shows a different tier. Multiple keys increase throughput only
when they belong to independent organizations/projects with independent
quotas; keys in the same organization share its ceiling.

OpenRouter:

```bash
LLM_PROVIDER=openrouter
OPENROUTER_API_KEY=your_key
OPENROUTER_DIRECTOR_MODEL=openai/gpt-oss-120b
OPENROUTER_PLANNER_MODEL=qwen/qwen3.6-27b
OPENROUTER_HTTP_REFERER=http://localhost:5000
OPENROUTER_APP_TITLE=Explainora
```

Cerebras (OpenAI-compatible API):

```bash
LLM_PROVIDER=cerebras
CEREBRAS_API_KEY=your_key
CEREBRAS_BASE_URL=https://api.cerebras.ai/v1
CEREBRAS_DIRECTOR_MODEL=gpt-oss-120b
CEREBRAS_PLANNER_MODEL=gpt-oss-120b
CEREBRAS_FAST_PLANNER_MODEL=gpt-oss-120b
CEREBRAS_TIMEOUT_SECONDS=30
CEREBRAS_RPM_LIMIT=5
CEREBRAS_RPH_LIMIT=150
CEREBRAS_RPD_LIMIT=2400
```

Add extra Cerebras keys as a comma-separated pool. Request admission uses
rolling minute/hour/day counters per key, rotates before a configured limit is
exceeded, and immediately quarantines and replaces a key that returns HTTP 429:

```bash
CEREBRAS_API_KEYS=csk_extra_key_1,csk_extra_key_2,csk_extra_key_3
CEREBRAS_KEY_WAIT_MAX_SECONDS=70
```

Provider-specific model variables take precedence over the legacy `DIRECTOR_MODEL` and `PLANNER_MODEL` variables. You may also mix services with `DIRECTOR_PROVIDER` and `PLANNER_PROVIDER`.

For example, keep the director on Groq and use Cerebras only for visual planning:

```bash
LLM_PROVIDER=groq
PLANNER_PROVIDER=cerebras
```

Fast quality mode first checks `<PROVIDER>_FAST_PLANNER_MODEL` (for example,
`CEREBRAS_FAST_PLANNER_MODEL`), then the legacy `FAST_PLANNER_MODEL`, and finally
the provider's normal planner model. Restart the server after changing `.env`.

Run the API (inline mode, port 5000) and the frontend dev server, which
proxies `/api` to it:

```bash
python app.py
cd frontend && npm ci && npm run dev
```

Open `http://127.0.0.1:5173`. To use real accounts locally, set `SUPABASE_URL`
and `SUPABASE_SECRET_KEY` for the server and `VITE_SUPABASE_URL` /
`VITE_SUPABASE_PUBLISHABLE_KEY` for the frontend (see `supabase/README.md`).
To try queue mode, set `JOB_EXECUTION_MODE=queue` and run `python worker.py`
in a second terminal.

## API

All `/api` errors are JSON: `{"error": "...", "code": "...", "field": "..."}`.
Authenticated routes need `Authorization: Bearer <Supabase access token>` when
Supabase is configured.

| Route | Purpose |
|---|---|
| `POST /api/videos` | Start a video (JSON or multipart with `document`). Returns `202 {job_id, status_url}`. |
| `GET /api/jobs/<id>` | Job status, scenes and progress; `output_url` once completed, plus `visual_warnings`. |
| `POST /api/jobs/<id>/retry` | Re-run a failed or canceled job from its stored request. |
| `DELETE /api/jobs/<id>` | Cancel a job. |
| `GET /api/videos` | My Videos page: `limit`, `offset`, `sort` (newest, oldest, title, duration), `audience`, `q`. Returns `{videos, total, next_offset}`. |
| `GET /api/videos/<id>` | Video detail: signed URLs, scenes with `startSec`/`durationSec`, `captionsBurnedIn`, `visualWarnings`, original `request`. |
| `GET /api/public/stats` | Real totals for the public site (cached 10 minutes). |
| `POST /api/account/password-reset-request` | Rate-limited recovery email (always `202`). |
| `GET /healthz`, `GET /readyz` | Liveness and dependency readiness. |

Example:

```bash
curl -X POST http://127.0.0.1:5000/api/videos \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Explain binary search to a beginner with an example", "duration_seconds": 120, "audience": "beginner"}'
curl http://127.0.0.1:5000/api/jobs/<job_id>
```

## Tests

```bash
python -m pytest -q                      # backend
python scripts/check_migrations.py
python scripts/scan_tracked_secrets.py
pip-audit -r requirements.lock --no-deps --disable-pip
cd frontend
npm run lint && npm run build && npm audit --audit-level=high
npx playwright install chrome            # once
npm run test:e2e                         # browser workflows against the build
```

CI runs all of these, plus migration tests on a local Supabase stack and a
container smoke test.

## Notes

- `DIRECTOR_MODEL` can be stronger than `PLANNER_MODEL`; script completeness
  and scope control affect the whole video.
- Video output is 16:9 (1280×720).
- Iconify icons are fetched over the network and cached locally.

## Duration behavior

Example: `Explain binary search`.

- At 2 minutes: complete essentials, one clear worked example, complexity intuition, recap.
- At 5 minutes: same scope, but deeper intuition, more detailed example, mistakes/edge cases, stronger recap.
- It should not stop halfway at 2 minutes or begin teaching binary trees at 5 minutes.

The enforcement lives in `director.py` and `_fit_narration_duration()` in `app.py`.

Long-form requests also enforce a maximum static-scene hold (20 seconds by
default). If a director returns too few scenes, its existing paired narration
and visual beats are repartitioned locally before rendering. A five-minute
request therefore has at least fifteen watchable scenes without topic-specific
templates or another visual-planning call. Configure `MAX_STATIC_SCENE_SECONDS`
(or the older `MAX_SCENE_HOLD_SECONDS`) to change that policy.

Narration within `DURATION_TOLERANCE_SECONDS` of the requested duration is accepted without another script revision or final tempo correction. The default is 20 seconds, so a 2-minute request accepts a final duration from 1:40 through 2:20.
