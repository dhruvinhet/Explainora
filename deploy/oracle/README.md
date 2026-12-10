# Oracle Cloud production setup

This is the single-production-environment deployment selected for PencilVid:

```text
Cloudflare -> Caddy on Oracle Ampere A1 -> web container
                                          worker container
                                                |
                                  existing Supabase Auth/Postgres/Storage
```

The Oracle disk is scratch space and a short-lived render cache. Supabase
private Storage remains authoritative for uploaded sources and generated
videos. The Supabase `video_jobs` table is the durable queue; a VM restart
does not discard queued work.

## 1. Create the VM

Create an Ubuntu ARM64 instance in the OCI home region using
`VM.Standard.A1.Flex`, 2 OCPUs, 12 GB RAM, and a 100–150 GB boot volume. Reserve
its public IP. In the OCI subnet security list allow:

- TCP 22 from your own administration IP only;
- TCP 80 and 443 from the internet initially;
- no public access to port 5000.

Copy `bootstrap-ubuntu.sh` to the VM and run it once:

```bash
sudo bash bootstrap-ubuntu.sh
```

Sign out and back in, then verify `docker version` and `docker compose version`.
The bootstrap creates `/opt/pencilvid`, enables UFW, and adds a 4 GB swap file
to reduce out-of-memory failures during FFmpeg peaks.

## 2. Configure the runtime

Copy `production.env.example` to
`/opt/pencilvid/env/production.env`, populate it on the server, and run:

```bash
chmod 600 /opt/pencilvid/env/production.env
```

Do not paste `SUPABASE_SECRET_KEY`, provider API keys, database passwords, or
the media signing key into GitHub variables or commit them. Before the first
automated deployment, authenticate the VM to GHCR using a GitHub token with
only `read:packages` permission:

```bash
echo "$GHCR_READ_TOKEN" | docker login ghcr.io -u YOUR_GITHUB_USER --password-stdin
unset GHCR_READ_TOKEN
```

## 2a. Real-media scenes (v5) and v4 narrator settings

* **Worker RAM:** the media gate loads CLIP ViT-B/32 (ONNX) once per worker
  process, adding about 600–900 MB RSS (measured 875 MB with Kokoro loaded).
  The worker's `mem_limit: 8g` covers it; the web container loads nothing in
  queue mode. Running `JOB_EXECUTION_MODE=inline` loads it in every gunicorn
  worker, so keep inline mode for local development.
* **Model:** the image pre-downloads it to `/app/models/fastembed`
  (`FASTEMBED_CACHE_PATH`). If the model is missing, the gate turns itself off
  and every scene uses the scene-program path (no failure).
* **Egress:** the worker needs outbound HTTPS to `commons.wikimedia.org`,
  `upload.wikimedia.org`, `graphql.lottiefiles.com` and `assets*.lottiefiles.com`.
  Each scene's search has a 5 s budget (`MEDIA_TOTAL_BUDGET`) and a 3 s
  per-request timeout (`MEDIA_SEARCH_TIMEOUT`), and it runs alongside TTS. When
  egress is blocked, scenes fall back to programs.
* **Cache:** fetched files and search results are kept under
  `/app/work/media_cache` (`MEDIA_CACHE_DIR`). The cache is safe to delete.
* **Switches:** `MEDIA_ASSETS=0` turns the feature off.
  `MEDIA_ALLOW_SHARE_ALIKE=0` drops CC BY-SA files (see LEGAL_REVIEW.md).
  `MEDIA_GATE_MIN_P` and `MEDIA_GATE_MIN_P_LOTTIE` set the gate thresholds.
* **Attribution:** every video draws a credit line under each picture. The
  credits are also written to `work/<job>/credits.json` and served by
  `GET /api/jobs/<job_id>/credits` (owner only).
* **v4 narrator settings (unchanged in v5):** `TTS_BACKEND=kokoro`,
  `KOKORO_THREADS=2`, `VISUAL_PLANNING_MODE=semantic`. Remove any old
  `TTS_FIT_MIN_RATE` / `TTS_FIT_MAX_RATE` overrides and any `PIPER_*` variables.
  OpenRouter returned 402 (no credit) in testing: either add credit or set
  `CAPACITY_OVERFLOW_PROVIDER=none`.

* **AI-drawn illustrations (v6):** if no real picture passes the gate, the
  scene's object is drawn as a flat vector SVG by `qwen-3.8-27b` on Cerebras.
  It uses the existing `CEREBRAS_API_KEY`. On the current key this model's
  limits are 300 requests/min and 150K tokens/min, separate from the
  director's `gpt-oss-120b` (5/min). The worker needs outbound HTTPS to
  `api.cerebras.ai`. No new Python packages or RAM are needed: SVG rendering
  uses cairosvg, which is already installed.
  - Drawings are cached under `/app/work/media_cache/drawings` by normalized
    object name.
  - `ILLUSTRATIONS=0` turns the feature off; the other `ILLUSTRATION_*`
    variables are listed in production.env.example.
  - Measured cost: about $0.005 per drawing that passes on the first try and
    about $0.02 with the one retry. A 120 s video cost $0.057, versus $0.015
    without drawings.

## 3. Configure Cloudflare

Create an `A` record for the application hostname pointing at the reserved OCI
IP. Keep it DNS-only until Caddy has obtained its first certificate, verify
HTTPS, then enable the orange-cloud proxy and set SSL/TLS mode to **Full
(strict)**.

Do not create a "Cache Everything" rule for `/api/*`, authenticated HTML, or
signed URLs. Static JS/CSS can use normal Cloudflare caching. Generated videos
currently come from Supabase Storage, not the Oracle origin, so a Cloudflare
rule on the application hostname cannot cache those off-site objects.

## 4. Configure the GitHub `production` environment

Secrets:

| Name | Value |
|---|---|
| `SUPABASE_ACCESS_TOKEN` | Supabase personal access token used by the CLI |
| `SUPABASE_DB_PASSWORD` | Password for the existing project database |
| `OCI_SSH_PRIVATE_KEY` | Dedicated deployment private key |
| `OCI_KNOWN_HOSTS` | Verified `known_hosts` line for the reserved VM IP |

Variables:

| Name | Value |
|---|---|
| `SUPABASE_PROJECT_REF` | Existing project reference |
| `VITE_SUPABASE_URL` | Existing public Supabase URL |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | Existing browser-safe publishable key |
| `OCI_HOST` | Reserved OCI public IP or administration hostname |
| `OCI_USER` | Usually `ubuntu` |
| `APP_DOMAIN` | Public application hostname, without `https://` |

The public sample video is bundled with the frontend, so no demo variables
are needed. `VITE_SUPABASE_URL` must be the same project as the server's
`SUPABASE_URL`, otherwise `/readyz` fails.

Protect the environment with a required reviewer. The release workflow builds
both AMD64 and ARM64 images, dry-runs the migrations before touching the site,
turns on maintenance for an existing deployment, applies forward migrations to
the one Supabase project, and deploys the exact commit-SHA image. Maintenance
is disabled after `/readyz` succeeds; if the migration push or the deploy
fails, the previous release is restored and maintenance is switched off.

## 5. Operate maintenance mode

On the VM:

```bash
cd /opt/pencilvid
./maintenance.sh on
./maintenance.sh off
```

While enabled, `/healthz` remains HTTP 200, `/readyz` becomes HTTP 503, API
traffic receives a JSON 503 response, and browser traffic sees the maintenance
page. If a release fails readiness, `deploy.sh` restores the previous image
and deployment metadata and switches maintenance off, so users get the last
working release while the failure is investigated (on the very first release
there is nothing to restore; maintenance is still switched off).

## 6. First release checklist

1. Baseline the three migrations already applied through the SQL Editor.
2. Confirm the production-operations migration is the only pending migration.
3. Add the GitHub environment secrets and variables above.
4. Run CI and require every job to pass.
5. Run the manual `Release` workflow from `main`.
6. Confirm `/readyz` reports `"tts":{"detail":"kokoro","ok":true}`.
7. Verify sign-in, quota reservation, one render with the expected Kokoro
   (af_heart) voice, playback, account, and logout.
8. Configure an external uptime check for `/readyz` and a weekly off-server
   database plus Storage export before accepting real user data.
