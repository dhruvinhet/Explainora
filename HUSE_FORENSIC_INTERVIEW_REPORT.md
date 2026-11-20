# Huse capstone: forensic technical interview report

Analysis of the checkout at `F:\simi_mvp_realtime_v6_full (2)\simi_mvp_realtime_v6_full\simi_mvp_realtime_v6_full_new`, HEAD `259f50e`, 30 September 2026. The code calls the product **Explainora**, **PencilVid**, and **Simi Studio** in different places. The user calls it **Huse**. Whether these names all refer to the same capstone is **UNKNOWN FROM CURRENT REPOSITORY**. Confirm the name to use in the interview.

## Evidence rules and verification

- **Verified code fact** means the checked-in implementation or configuration directly shows it. A function existing is not proof that every deployment executes it.
- **LIKELY INFERENCE — VERIFY BEFORE CLAIMING THIS IN AN INTERVIEW** marks a reason or ownership conclusion supported by comments/tests but not by a dated change record.
- **UNKNOWN FROM CURRENT REPOSITORY** means no reliable evidence was found here.
- Git has one visible commit, `259f50e first commit`, on `main` and `origin/main`; there is no sequence of prior commits or other visible branches from which to reconstruct evolution. `README.md`, `TEST_RESULTS.md`, code comments, and legacy functions are secondary historical evidence. Some README sections conflict with current code.
- The repository test suite passed: `279 passed in 5.02s` using `.venv\Scripts\python.exe -m pytest -q --basetemp .pytest-tmp\forensic-20260930`. An initial run reported 265 passes and 14 setup errors because the Windows system pytest temp directory was inaccessible; the errors were environmental, not failed assertions. `npm run build` in `frontend` passed, with a warning for a 550 KB JavaScript bundle. No live LLM/TTS/full video run or deployed service was verified in this analysis.
- The untracked `EXPLAINORA_PROJECT_MASTER_GUIDE.md` and `.codex-ppt-review/` were present before this report. They were not treated as authoritative source. The local `.env` was not printed or included in this report.

## 1. What the current project does

In plain English: the application turns a question or topic into a short teaching video. A learner chooses an audience level, visual style, and duration, and can attach a source document. It writes a narrated explanation, plans each visual scene, makes local speech audio, renders SVG based scenes, encodes MP4 segments, and provides a final MP4 and video library. The likely users are learners, teachers, and people preparing explanations. The stated teaching aim is supported by the composer and director prompts; actual user adoption is **UNKNOWN FROM CURRENT REPOSITORY**. See `frontend/src/routes/Home/components/Composer.tsx:32`, `frontend/src/lib/api.ts:178`, `app.py:1798`, `director.py:2765`, and `segment_pipeline.py:1192`.

**Input.** The UI offers a prompt of up to 500 characters, Beginner/Intermediate/Developer audience, Clean diagrams/Whiteboard/Blueprint style, 2/4/6 minute tiers, and one optional document. The API accepts a prompt up to `MAX_PROMPT_CHARS` (default 4,000), duration 20 seconds to `MAX_VIDEO_DURATION_SECONDS` (default 1,800, further limited by plan), audience, style, sketch, mode, captions, quality mode, and document types `.txt`, `.md`, `.markdown`, `.pdf`, `.docx`, `.pptx` up to 10 MB by default. The UI and API bounds differ; state which interface you mean. `Composer.tsx:32-214`, `app.py:1798-1945`.

**Output.** The primary artifact is `outputs/<job_id>/final.mp4`, plus `manifest.json` and `evaluation.json`. Each scene has a visual plan, SVG, PNG, narration WAV, MP4 segment, and animation timeline in `work/<job_id>/segments/scene_NNN/`. Progress and playable scenes appear in the production UI. In configured production, a completed video and manifest are uploaded to a private Supabase Storage bucket and indexed in Postgres. `app.py:1968-2175`, `segment_pipeline.py:1069-1117`, `supabase_store.py:432-522`.

**Major parts.** React/Vite frontend; Flask REST and Socket.IO backend; Supabase Auth, Postgres, and Storage; durable job worker; LLM director and scene planner; deterministic duration, continuity, quality, style, and fallback modules; Piper/eSpeak narration; SVG/PNG rasterization; FFmpeg video assembly; evaluation and logging. There is no evidence of a custom trained model. The application invokes external LLM APIs and uses a local pretrained Piper voice model. `frontend/package.json`, `requirements.txt`, `llm_provider.py:9-59`, `Dockerfile:37-87`.

## 2. Current architecture and one real request

The **shipped frontend** explicitly sends `mode: 'streaming'` in `startGeneration` (`frontend/src/lib/api.ts:178-200`). The **production Compose** sets `JOB_EXECUTION_MODE=queue` and `USE_STREAMING=1` (`compose.production.yaml:17-32`). The Dockerfile alone sets `USE_STREAMING=0`; Compose overrides it. A different deployment may configure another path. The frontend polls `/api/jobs/<id>` every second and uses a two-video buffered scene player. The older `/stream/<id>` HTML/Socket.IO player and batch route still exist but are not the main React player path (`frontend/src/lib/api.ts:203-250`, `frontend/src/routes/Production/BufferedScenePlayer.tsx:1-145`, `app.py:2473-2540`).

```mermaid
flowchart LR
  A[React composer] --> B[POST /api/videos]
  B --> C[Supabase quota + queued job]
  C --> D[worker.py claims job]
  D --> E[director.py lesson plan]
  E --> F[narration compiler + preflight]
  F --> G[per-scene parallel work]
  G --> H[Piper TTS]
  G --> I[LLM visual plan]
  I --> J[repair, continuity, quality, SVG]
  H --> K[FFmpeg scene MP4]
  J --> K
  K --> L[incremental stream + final MP4]
  L --> M[Supabase Storage + DB]
  M --> N[status poll + buffered player]
```

One request, in code order:

1. `Composer.generate` assembles topic, audience, style, duration, and optional source file, then `startGeneration` submits JSON or multipart form data. (`Composer.tsx:165-214`, `frontend/src/lib/api.ts:178-200`.)
2. `app.create_video` authenticates, checks LLM readiness, rate limit, quota, bounds, and file suffix/size. It extracts source text, stores the document if Supabase is active, reserves the job atomically through `create_video_job_with_quota`, and responds `202` with a job ID. (`app.py:1798-1964`, `supabase_store.py:298-349`.)
3. Production `worker.run_once` claims the durable job, hydrates the source document from Storage, starts heartbeat/cancellation watcher threads, then calls `_run_streaming_video_job`. Local development can instead start a daemon thread in the web process. (`worker.py:110-195`, `app.py:1940-1964`.)
4. `run_streaming_pipeline` builds a runtime config, makes the director plan, splits source words into scene excerpts, assigns an element budget, and runs scene tasks. (`segment_pipeline.py:1192-1438`.)
5. `create_video_plan` asks an external LLM for a scoped teaching strategy, semantic narration/visual beats, and scenes. It validates and normalizes the plan, compiles a duration first script, performs bounded repairs and factuality checks, and rejects plans that fail preflight. Longer work may use hierarchical batches. (`director.py:2765-3535`, `narration_compiler.py:106-198`.)
6. Each scene schedules local speech and visual planning concurrently. The visual planner may output rich `elements` or, for structured scenes, a `storyboard` that is compiled locally. The default planning mode is `hybrid`, not semantic only. (`segment_pipeline.py:357-520`, `visual_engine.py:338-340`, `visual_engine.py:1928-2500`.)
7. The scene builder measures actual speech length, pads only a bounded boundary pause, reconciles visual continuity, repairs objective layout defects, applies style, checks semantic quality, and renders SVG/PNG. Optional animation patches SVG frames and encodes a segment; static or multi-beat fallback paths remain. (`segment_pipeline.py:449-1117`, `animated_scene.py:774-968`, `fast_render.py:211-302`.)
8. The assembler buffers out-of-order finished segments by scene ID, rebuilds a browser-playable `stream.mp4` with atomic replacement, and records offsets. The final file and evaluation are copied to `outputs/`. The worker uploads durable assets and marks the video complete. (`incremental_video_assembler.py:34-190`, `app.py:2035-2160`, `supabase_store.py:432-522`.)
9. The frontend polls status, receives scene video URLs, starts playback once the first scene is available, and preloads the next scene. (`app.py:2233-2365`, `frontend/src/lib/api.ts:203-250`, `BufferedScenePlayer.tsx:1-145`.)

### Important components: inputs, outputs, callers, calls, and failures

| Component and code | Input → output; why it exists | Caller → key callees | Failure points |
|---|---|---|---|
| React composer, `frontend/src/routes/Home/components/Composer.tsx:73-214` | Topic/options/file → generation request; user entry point | User → `startGeneration` | Empty prompt, upload error, auth failure |
| API client, `frontend/src/lib/api.ts:66-250` | Auth token + request → job/status; central HTTP adapter | Composer/production routes → Fetch | Expired token, network, error response |
| Job API, `app.py:1798-1964` | Validated request → 202/job ID; admission boundary | API client → Supabase store, inline thread | Missing LLM key, quota, file parsing, DB outage |
| Document extraction, `app.py:1430-1504` | Document → bounded text; grounds lesson | Job API/worker → `pdftotext`, optional Python parsers | Scanned PDF, missing parser, malformed document; currently returns empty text on error |
| Durable worker, `worker.py:110-219` | Queued DB row → running job; separates web and render | Main loop → Supabase claim, pipeline | Lost heartbeat, worker crash, missing stored document |
| Supabase store, `supabase_store.py:34-665` | Auth/jobs/assets → durable rows/objects | API/worker → Supabase RPC/PostgREST/Storage | Remote errors, incomplete upload, missing migrations |
| Director, `director.py:2765-3535` | Prompt/duration/audience/source → scene lesson plan | Pipeline → external LLM, duration/quality modules | Provider outage, malformed JSON, failed word/fact contract |
| LLM provider and key pool, `llm_provider.py:68-300`, `api_key_pool.py:210-459` | Role/env/messages → response; provider selection and quotas | Director/planner → OpenAI compatible APIs | Key/rate exhaustion, model mismatch, timeout |
| Duration compiler/calibrator, `narration_compiler.py:106-198`, `duration_calibrator.py:134-272` | Beats/target/voice samples → selected narration and targets | Director → local estimators | Speech speed drift, insufficient samples, failed preflight |
| Scene planner, `visual_engine.py:1928-2500` | Visual action/constraints/excerpt → structured scene | Segment builder → external LLM, repair, fallback | Invalid JSON, unsupported elements, missing semantic anchors |
| Storyboard/diagram, `storyboard_engine.py:57-450`, `diagram_engine.py:264-455` | Structured objects/relations → deterministic elements | Visual planner/scene builder → layout functions | Collision, missing node, unsuitable structured shortcut |
| Continuity/repair/style, `continuity_engine.py:354-650`, `freeform_repair.py:1336-1750`, `graphics_style.py:136-360` | Current/prior scene elements → coherent repaired plan | Scene builder → local geometry/quality checks | False object match, altered composition, unresolved overlap |
| Quality checks, `visual_quality.py:351-425`, `explanation_quality.py:505-690`, `quality_report.py:394-650` | Plan/assets → gates/evaluation | Planner/scene builder/final wrapper → checks/probes | Heuristic false positives, missing media |
| SVG renderer/icon resolver, `visual_engine.py:2978-3700` | Normalized elements/icon queries → SVG/PNG input | Scene builder → Iconify/cache/SVG rendering | Network icon miss, malformed SVG, font/Unicode issue |
| Speech, `tts_engine.py:340-626` | Narration → WAV; local voice | Scene/TTS pool → Piper/eSpeak/subprocess | Missing binary/model, memory, empty speech |
| Animation/camera, `animated_scene.py:774-968`, `camera_engine.py:49-170` | SVG/animations/WAV → frame sequence/MP4 | Scene builder → rasterizer/FFmpeg | Frame budget, rasterizer failure, timing mismatch |
| Static encoding, `fast_render.py:211-330`, `video_engine.py:209-428` | PNG/SVG/WAV → segment/final MP4 | Scene builder/batch → FFmpeg/rasterizers | FFmpeg missing, malformed filter, nonuniform FPS |
| Stream assembler, `incremental_video_assembler.py:34-230` | Finished scene segments → growing MP4/offsets | Scene workers → ffprobe/FFmpeg | Rebuild cost, disk I/O, corrupt segment, timeout |
| Logs/evaluation, `run_log.py:240-550`, `observability.py`, `quality_report.py` | Calls/stages/assets → JSONL, cost summary, evaluation | Most pipeline stages → file/ffprobe | Log disk growth, partial usage data, estimated costs |
| Deployment, `Dockerfile`, `compose.production.yaml`, `deploy/oracle/compose.yaml` | Source/env/volumes → web+worker container | Operator → Docker/Gunicorn/Caddy | Missing env/migration/voice, host capacity |

There are no verified autonomous agents with tool selection and independent goals. “Director” and “planner” are two prompted LLM roles inside a fixed pipeline. This is safer language for an interview than claiming a general agent system.

## 3. Methodology evolution: what can actually be defended

**Old approaches visible as remnants or documents.** The legacy `/generate` single-SVG endpoint remains disabled in production (`app.py:2556-2590`). `README.md:215-236` describes static SVG scenes held over narration, but contradicts current animation and streaming code; it is old MVP prose. `TEST_RESULTS.md:3-24` reports an earlier duration revision loop, where an initial 20 second video was 18.87 seconds and no revision loop was needed in that example. `app.py:1230-1411` still contains a batch job path and `director.py:3811+` still defines `revise_plan_for_duration`; their existence does not mean the React production request uses those loops. `incremental_video_assembler.py:1-25` describes an older browser approach playing isolated SVG/audio chunks and its limitations. Current frontend code instead uses buffered per-scene MP4s, while the backend also assembles an incremental stream MP4. This is a case where even the assembler module docstring should not be read as a description of the React player's current behavior.

**Current approach verified.** The director first builds paired narration and visual beats under a word/duration contract. A local compiler derives both spoken text and visual prompts from selected beats, with one main TTS pass per scene. Actual WAV length controls the segment. It avoids stretching the script with long silence and records calibration feedback (`director.py:2765-3535`, `narration_compiler.py:106-198`, `segment_pipeline.py:449-505`). Rich free-form element plans are the default visual path; semantic storyboards are accepted when returned for structured material, and `VISUAL_PLANNING_MODE=semantic` is an explicit alternate. Conservative local repairs, continuity, quality gates, and semantic fallback protect the scene (`visual_engine.py:338-340, 2235-2494`, `segment_pipeline.py:535-735`). Scene work overlaps remote planning, local speech, and encoding; completed scene files can play while later scenes build (`segment_pipeline.py:1192-1500`, `BufferedScenePlayer.tsx:1-145`).

**Why it likely changed.** The code and test prose support three engineering pressures: repeated full duration revisions cost time/API calls, static or loosely paired visuals can drift away from speech, and sequential scene work delays first playback. This is **LIKELY INFERENCE — VERIFY BEFORE CLAIMING THIS IN AN INTERVIEW** as the team's actual decision history; there is no change-by-change Git history or interview with the authors. The tradeoffs are more moving parts, heuristic quality gates that can be wrong, parallel resource pressure, extra frame rasterization for animation, and incremental MP4 rebuild I/O.

| Design concern | Earlier evidence | Current implementation | Cost introduced |
|---|---|---|---|
| Duration | `TEST_RESULTS.md:3-24` describes old whole-script revision passes | Paired beats, voice-calibrated word budget, preflight before TTS, actual WAV length (`narration_compiler.py:106-198`, `segment_pipeline.py:449-505`) | More validation rules and possible targeted LLM repair calls |
| Visual meaning | Old README MVP note at `README.md:215-236` describes held static scenes | Hybrid free-form elements, storyboard option, continuity and semantic quality checks (`visual_engine.py:338-340, 2235-2494`, `segment_pipeline.py:535-735`) | Heuristic gate and local repair complexity |
| Motion | Old static SVG/PNG path remains as fallback | Optional object-level SVG frame animation, then FFmpeg encode (`animated_scene.py:774-968`) | CPU, rasterized frames and temporary PNG I/O |
| Playback | `incremental_video_assembler.py:1-25` documents isolated browser chunks | Backend produces segments/growing stream; current React player preloads per-scene MP4s (`BufferedScenePlayer.tsx:1-145`) | More playback state and signed URL handling |
| Job execution | Web-process thread path remains for development (`app.py:1940-1964`) | Production queue and worker (`worker.py:141-219`, `compose.production.yaml`) | Durable claim, heartbeat, cancellation and recovery complexity |

**Speakable answer to “Why did you change the methodology?”** “The goal stayed the same: turn a topic into a useful explanation video. The early design had a simpler static scene flow and could revise the whole narration after making audio. That made timing expensive and left the connection between a spoken point and its visual less explicit. In the current code we plan narration and visual actions as paired beats before TTS, check the word budget first, and size each scene from the actual audio. The visual side now accepts richer element compositions, applies local checks and fallbacks, and renders scenes in parallel so the first scene can be watched sooner. I can show those choices in the current code. I cannot prove the exact dates or personal reasons from this repository because its visible Git history is one commit.”

## 4. Git and deployment evidence

`git log --oneline --decorate -25` returns only `259f50e (HEAD -> main, origin/main) first commit`. `git branch -a` shows only local and remote `main`. Therefore the dates of architecture/model changes, failed experiments, and individual author contribution are **UNKNOWN FROM CURRENT REPOSITORY**. `WORK_STATE.md`, `UPGRADE_NOTES.md`, `README.md`, and `TEST_RESULTS.md` can supply leads, but are not proof of the currently executed path. In particular, do not say “we switched from Gemini” without independent evidence: Gemini is not configured in the current provider selector. `llm_provider.py:9-59` supports NVIDIA, Groq, OpenRouter, and Cerebras via OpenAI compatible endpoints; role/model can be overridden by environment. The exact live provider, model, keys, and bills are **UNKNOWN FROM CURRENT REPOSITORY**.

The production container uses Python 3.12, Node 22 to build the React app, Gunicorn, a separate worker, FFmpeg, Cairo/librsvg, and a pinned Piper voice download (`Dockerfile`). Compose uses shared `work` and `outputs` volumes plus Supabase credentials (`compose.production.yaml`). `deploy/oracle/` adds a deployment script, Caddyfile, and compose configuration; running production status is **UNKNOWN FROM CURRENT REPOSITORY**. The sample `.env.example` is illustrative and is not proof of live configuration.

## 5. Performance and bottlenecks

| Work | Code estimate and dominant cost | Improvement to discuss |
|---|---|---|
| Director | At least one remote call; long plans may use outline plus scene batches, and preflight/pedagogy/fact repairs add bounded calls (`director.py:2428, 2970-3535`). Network/token latency dominates. | Measure per-stage p50/p95 from JSONL; reduce invalid plans with smaller schemas and targeted repair. |
| Scene visual planning | Roughly one remote call per scene, with bounded retries and optional review (`visual_engine.py:1928-2500`). N scenes give O(N) network requests; concurrency is provider limited. | Cache identical plans, tune worker count against actual provider RPM/TPM. |
| Piper TTS | One local synthesis per scene, pool default 2 (`segment_pipeline.py:1375-1430`). Each Piper process/model uses memory. | Warm persistent synthesizer if safe; profile peak RSS and voice startup. |
| Animated SVG | Frame schedule scales roughly with duration × FPS; each unique frame is rasterized, then a video encode and audio mux (`animated_scene.py:774-968`). CPU, PNG disk traffic, and memory dominate. | Keep frame caps, reuse identical frames, lower FPS only after visual testing, profile frames per scene. |
| Static SVG/FFmpeg | One PNG raster and H.264 scene encode (`segment_pipeline.py:705-1085`, `fast_render.py:211-302`). | Avoid duplicate rasterization, tune encoder preset/CRF on target hardware. |
| Incremental stream | `_rebuild` recopies all completed scene bytes on each append; for equally sized scenes total copied data is O(N²) in scene count, despite FFmpeg `-c copy` (`incremental_video_assembler.py:133-190`). | Serve independent segments in React as current player does; reserve full concat for final, or use fragmented MP4/HLS if continuous live timeline is required. |
| Supabase and files | Per-scene progress writes plus final upload; final MP4, image uploads, JSON logs (`supabase_store.py:350-522`). | Batch writes and clean temporary artifacts with retention rules. |
| Frontend | Polling every second (`frontend/src/lib/api.ts:203-250`); build reports 550.32 KB JS before gzip. | Back off polling for long jobs, split routes into chunks. |

No reliable wall time or cost for a current production request is established. The old `TEST_RESULTS.md` sample is a dated example, not a current benchmark.

## 6. Failure and debugging playbook

| Scenario | What happens in current code | First debug step; fix |
|---|---|---|
| LLM key/provider unavailable | Admission returns 503 on failed readiness; in-flight calls can fail the job. | Check role/provider configuration names and redacted call logs; restore key/service or use supported provider. |
| Rate limit/timeout | Pool retries/failover within limits; planner may retry or local fallback; director may fail. | Inspect `run_log` status/latency and pool status as admin; tune concurrency/key quota. |
| Invalid director JSON/short script | JSON extraction/validation or bounded repair; duration preflight fails before TTS if unresolved. | Read `evaluation.json` and director diagnostics; refine schema/prompt or targeted repair. |
| Invalid visual JSON/poor scene | Planner retry and local repair/candidate selection; semantic fallback when unusable. | Compare raw and normalized visual plans plus `_quality_gate`; adjust the specific failing rule. |
| Missing Piper/model | `resolve_backend` raises; production explicit Piper fails closed. | Verify `PIPER_BIN`, model path, voice checksum, worker logs. |
| Missing/invalid document | Extraction may return empty text and generation can proceed without grounding. | Inspect extractor error and extracted length; install parser and reject zero-text source when grounding is required. |
| FFmpeg/rasterizer failure | Animation falls back to static; scene may use emergency renderer; both failures fail job. | Run the logged command on one scene asset, inspect stderr, codec/FPS/media paths. |
| Audio/video mismatch | Segment checks audio length; short audio track triggers static re-render once. | Compare `ffprobe` duration of WAV/segment and beat timeline. |
| Large input/resource exhaustion | API limits bytes/prompt/duration; document decompression and many parallel frames can still be costly. | Check RSS, scene count, frame count, disk, timeout; cap parsed pages/uncompressed size and bound workers. |
| Concurrent jobs/cancel | DB admission and worker claim control jobs; cancellation is cooperative. | Inspect `video_jobs` status/lock/heartbeat and worker log; make long subprocess cancellation interruptible if needed. |
| DB/Storage failure | Admission can return 503; final upload failure prevents completion. | Check Supabase readiness, bucket, RLS/RPC migrations, then retry idempotently. |

## 7. Security review: concrete facts and limits

- The API validates job IDs, authenticates ownership, signs local media URLs with HMAC, limits request bytes and prompt length, checks generation rate/quota, and restricts `/generate` in production (`app.py:164-391, 1798-1964, 2440-2590`). These are meaningful controls, not a claim of a completed security audit.
- Uploaded documents are chosen by suffix and size, then passed to `pdftotext` or optional parsers (`app.py:1430-1504, 1850-1900`). A malicious or compressed document could consume parser CPU/memory. A strict content type and post-extraction size/page budget would reduce risk. The code catches extraction errors and returns empty text, so it may silently turn a document-grounded request into an ungrounded one.
- `requirements.txt`/`requirements.lock` do not visibly list `pypdf`, `python-docx`, or `python-pptx`; PDF fallback, DOCX, and PPTX extraction import these optionally. The Dockerfile installs the lock file. Validate an actual image before promising those formats work in production.
- Source text is inserted into LLM context (`director.py:2970+`, `segment_pipeline.py:1250-1290`). A hostile document can attempt prompt injection. The prompts say to anchor facts to the source; they do not create a proof of instruction isolation. Treat source text as data and test adversarial documents.
- FFmpeg and document conversion use argument arrays, which avoids a shell command injection path at those call sites (`fast_render.py:211-302`, `app.py:1430-1504`). Filter expressions and SVG content still require bounded input and review. No arbitrary Python code execution by generated content was verified.
- The frontend uses `dangerouslySetInnerHTML` for `ghostHtml` (`Composer.tsx:260+`); inspect the hook's escaping before claiming it is XSS safe. Browser displays of SVG or signed assets merit content type/CSP review.
- A local development mode without Supabase credentials allows requests without user identity (`supabase_store.py:34-46, 149-170`); production startup requires Supabase and a long media signing key (`app.py:164-207`). Never expose development defaults publicly.
- Secret-bearing `.env` is untracked; `git ls-files .env` returned nothing. This does not prove no secrets exist elsewhere. `scripts/scan_tracked_secrets.py` exists, but scan results were not asserted.

## 8. Resume defense

No resume was supplied. Exact personal claims and ownership are **UNKNOWN FROM CURRENT REPOSITORY**. Use this table only to compare with an actual resume before interviewing.

| Potential claim | Evidence | Current/old | Safe wording | Interviewer attack |
|---|---|---|---|---|
| “Built AI video generator” | `app.py`, `director.py`, `segment_pipeline.py` | Current | “The repository implements topic-to-video generation; my personal part was ___.” | Which parts did *you* write? |
| “Used Gemini” | No Gemini provider in `llm_provider.py` | Unverified/possibly old | “I cannot claim Gemini for this checkout.” | Show the Gemini call. |
| “Built agents” | Fixed director/planner roles | Current | “It has LLM planning stages, not autonomous agents.” | What tools/goals do agents choose? |
| “Used Supabase DB” | `supabase_store.py`, migrations | Current when configured | “Production path is designed for Supabase Auth, Postgres and Storage.” | Was it deployed and did migrations run? |
| “Real-time streaming” | `segment_pipeline.py`, `BufferedScenePlayer.tsx` | Current | “Scenes become playable before final render; frontend buffers segment MP4s.” | Is it a continuous live MP4 or per-scene playback? |
| “Accurate exact duration” | Preflight, calibrated budget, actual WAV sizing | Current, not guarantee | “It targets duration and checks drift; exact length is not guaranteed.” | Show error distribution. |
| “Animated visuals” | `animated_scene.py`, scene path | Current, conditional | “It can animate scene elements when enabled and rasterizer available.” | What fallback runs? |
| “Paid subscription system” | Checkout returns 503 | Incomplete | “Plan/quota schema exists; secure checkout is not configured.” | Show payment webhook. |
| “Production ready and scalable” | Docker/worker/tests, but no load evidence | Conditional | “It has a production deployment design and passing tests; load capacity is unmeasured.” | Peak concurrency, p95, recovery? |
| “I trained an ML model” | External LLMs + pretrained Piper | Unsupported | Do not claim model training. | Dataset, loss, checkpoints? |

## 9. Speakable interview stories

**60 seconds — Tell me about your capstone.** “My capstone is a system that turns a topic into a short explanation video. A user chooses the audience, style, and duration, and can add a source document. The backend plans the lesson as paired spoken and visual beats, checks whether the script fits the time, makes speech with a local voice model, and builds each visual scene as SVG. It renders scenes into MP4 clips and makes them playable while later scenes are still being generated. The main technical challenge is keeping the explanation, visuals, and audio in sync when the AI and speech tools can return unpredictable outputs. We handle that with contracts, measured audio duration, local quality checks, and fallbacks. The repository also includes a React interface, a Flask API, and a Supabase backed worker path.”

**Two minutes — Objective, architecture, technical contribution.** “The objective is to make an explanation video from a question, rather than just put a paragraph on slides. The user gives a topic, target length, audience, visual style, and optionally a document. The React app sends that to Flask. In production the API validates and queues a job in Supabase, and a separate worker handles the expensive work. A director LLM scopes the lesson and writes scene beats. Each beat pairs narration with what should appear on screen. We check the word budget before speech generation, then per-scene workers make audio and visual plans in parallel. The visual plan is a structured description that local code repairs, checks, converts to SVG, and rasterizes. We use Piper for local speech and FFmpeg for MP4 scenes. The UI can play completed scenes before the whole video is finished. I would explain my own contribution here using only the files and decisions I can personally defend: [insert personally verified contribution]. I would also mention the limits: provider and media failures need fallbacks, duration is a target rather than a promise, and live performance still needs measurement.”

**Five minutes — deeper version.** “The important design choice is to plan teaching units before rendering media. A request can be free form, and an uploaded document can supply facts. We limit and extract that text; the director sees a short anchor and each scene planner sees a smaller excerpt. The director produces the lesson scope, audience profile, scene narration beats, visual actions, and semantic contracts. A local duration compiler selects beats and builds spoken narration and visual prompts from the same units, so cutting a beat does not leave an unrelated visual. It compares the script with a voice-specific word budget and can trigger bounded repairs. Once it passes, scene work begins. A TTS pool generates WAV audio. In parallel, the visual planner returns JSON describing scene elements, or a structured storyboard for certain diagrams. Local modules normalize coordinates, repair overlaps or weak layout, reconcile recurring objects between scenes, check required visual evidence, and render SVG. Animation is a compact plan over elements and can be aligned to words when timestamps are available; otherwise local timing rules apply. The renderer rasterizes frames and uses FFmpeg to combine them with narration. The actual WAV duration determines segment length, and a check catches truncated audio. Scene jobs run concurrently, but the stream assembler buffers results so scene order is correct. The frontend also uses a two-video player that preloads the next finished scene. In production, Supabase is the source of truth for job status and stores the finished assets. The areas I would watch closely are remote LLM latency, Piper memory, animation frame cost, repeated stream rebuilding, and what happens when a source document cannot be parsed. The checkout has tests and a Docker setup, but I would show real deployment metrics before claiming scale.”

**Why this approach?** “Paired beats keep spoken and visual ideas together; measured audio controls the video length; local repair and fallback reduce dependence on perfect model JSON.”

**Hardest technical problem?** “I would choose narration/visual/duration synchronization as the defensible system problem. Personally hardest work is **UNKNOWN FROM CURRENT REPOSITORY** until I identify what I implemented.”

**What failed?** “Older notes report costly full duration revision loops and isolated browser chunks; current code has fixes. I would not claim I personally observed those failures without my own records.”

**What changed?** “The current code uses duration-first paired beats, richer hybrid visuals, local validation and recovery, and scene-level concurrent rendering.”

**What improve now?** “Add measured p95 latency and quality benchmarks; make document extraction fail clearly; reduce repeated MP4 copying; test load and cancellation during long FFmpeg calls; split the frontend bundle.”

## 10. Final memorization and claim boundaries

**30 facts to memorize:** (1) Product naming is inconsistent; (2) topic-to-video goal; (3) React/Vite UI; (4) Flask API; (5) `POST /api/videos`; (6) `202` job response; (7) production queue mode; (8) separate worker; (9) Supabase Auth; (10) Postgres job rows; (11) private Storage; (12) director LLM; (13) planner LLM; (14) OpenAI compatible providers; (15) no verified Gemini path; (16) duration-first beats; (17) visual actions paired to narration; (18) preflight before TTS; (19) voice-specific calibration; (20) Piper production voice; (21) eSpeak local fallback option; (22) hybrid free-form visual default; (23) semantic storyboard optional; (24) deterministic diagram option; (25) continuity repair; (26) SVG scene rendering; (27) optional object animation; (28) FFmpeg MP4 encoding; (29) per-scene buffered frontend player; (30) 279 Python tests pass locally.

**Do not claim without verification:** your exact code ownership; dates of the methodology switch; a former Gemini architecture; current live LLM provider/model; model training; autonomous agents; exact output duration; factual accuracy guarantee; full support for every uploaded document in the Docker image; payment processing; production traffic/scale; deployed Oracle instance status; proven security; current latency/cost from dated MVP notes; that the React frontend plays the backend's growing `stream.mp4`; that one root Git commit documents a chronology.

The companion [code and system interview workbook](HUSE_CODE_GRILLING.md) and [DSA workbook](HUSE_DSA_WORKBOOK.md) provide the 40 code targets, technical grilling, interview simulation, and project-connected DSA problems.
