# Explainora — Complete Project, Architecture, Presentation, and Viva Guide

> **Purpose:** This is the canonical, code-grounded handoff document for the Explainora project. It is written so that a student, faculty evaluator, developer, or AI assistant can understand the complete system without first reading the entire repository.
>
> **Prepared from:** repository revision `259f50e` (2026-09-18), the four-person project-division brief, source code, database migrations, frontend contracts, deployment files, and automated tests.
>
> **Verification on 2026-09-20:** backend test suite: **279 passed**; production frontend build: **passed**. The Vite build reports one non-fatal warning that the main JavaScript chunk is larger than 500 kB after minification.

---

## 1. Executive Summary

Explainora is a full-stack system that converts a user question or source document into a narrated, animated educational video. The user selects an audience, visual style, and target duration. The system then:

1. interprets the teaching request and creates a duration-aware explanation plan;
2. converts each planned scene into validated SVG-based educational visuals;
3. synthesizes local narration, synchronizes animations, and renders MP4 scene segments;
4. assembles a progressively watchable final video while a durable product layer handles authentication, quotas, jobs, cancellation, storage, security, observability, and delivery.

The project is not a text-to-video diffusion model. It is a **structured vector-video pipeline**. Its main design trade-off is deliberate: it favors semantic control, predictable timing, inspectability, editability, low generation cost, and deterministic recovery over photorealistic imagery.

The four presentation titles are:

1. **Intelligent Content Planning and Video Direction**
2. **Closed-Loop Educational Visual Generation**
3. **Narration-Synchronized Video Composition**
4. **Durable Generation Orchestration and Product Delivery**

These are sequential technical contributions, but Module 4 also surrounds the entire flow operationally.

---

## 2. The Problem Being Solved

Creating a useful educational video from a short question is not one task. It is a chain of difficult problems:

- The requested topic must be scoped so the explanation is neither incomplete nor off-topic.
- The depth must match the learner and the requested duration.
- Narration and visuals must agree semantically.
- Generated diagrams must be readable, non-overlapping, and renderable.
- Repeated concepts should keep a recognizable identity across scenes.
- Visual events must appear when the corresponding idea is narrated.
- Real synthesized speech duration differs from a rough words-per-minute estimate.
- Parallel scene generation can finish out of order.
- The user needs progress, cancellation, secure storage, and reliable recovery.
- Model limits, API failures, local rendering failures, and stale workers must not silently corrupt the result.

Explainora solves these as explicit stages with machine-readable contracts between them instead of asking one model to generate an entire opaque video in one step.

---

## 3. System at a Glance

```mermaid
flowchart TD
    U[Authenticated user] --> R[Generation request]
    R --> O[Module 4: validate, rate-limit, reserve quota, create durable job]
    O --> P[Module 1: scope, teaching strategy, scene plan]
    P --> V[Module 2: visual plan, SVG generation, quality gate, repair]
    P --> T[Module 3: local TTS and measured audio timing]
    V --> S[Module 3: narration-aligned animation and scene encoding]
    T --> S
    S --> A[Incremental ordered MP4 assembly]
    A --> D[Module 4: persist metadata/assets, complete job, secure delivery]
    D --> L[Library, playback, poster, download, logs, evaluation]
    O -. cancellation, progress, heartbeat, failure recovery .-> P
    O -. cancellation, progress, heartbeat, failure recovery .-> V
    O -. cancellation, progress, heartbeat, failure recovery .-> S
```

### One-sentence explanation

Explainora uses language models for semantic planning, deterministic code for validation and synchronization, local tools for speech and rendering, and a durable web architecture for safe delivery.

### Input

- A prompt or educational question.
- Optional source document: PDF, Word, PowerPoint, Markdown, or text.
- Audience level or description.
- Visual style.
- Target duration.
- Runtime options such as captions, quality mode, and streaming/batch mode.

### Output

- Final narrated MP4.
- Progressively growing `stream.mp4` during streaming generation.
- Poster/scene images where available.
- Per-scene SVG, PNG, audio, video, animation, and timing artifacts.
- `manifest.json` describing the result.
- `evaluation.json` containing deterministic quality evidence.
- Duration diagnostics and scene offsets.
- Per-call model/TTS logs with token, latency, retry, provider, and cost data.
- Durable job, video, scene, asset, usage, worker, and audit records.

---

## 4. Technology Stack

| Layer | Technology | Role |
|---|---|---|
| Frontend | React 18, TypeScript, React Router, Vite | Landing page, auth flow, composer, production progress, library, video details, plans, account management |
| Web API | Flask 3 | Authentication boundary, request validation, job APIs, media authorization, account APIs, health endpoints |
| Realtime/progress | One-second HTTP polling; Flask-SocketIO support in the generation layer | Job and scene progress; streaming pipeline event emission |
| Database/Auth/Storage | Supabase Auth, Postgres, Row Level Security, private object storage | Users, plans, quotas, jobs, videos, scenes, assets, events, private files |
| LLM abstraction | OpenAI-compatible client | Director and visual-planner calls |
| Supported LLM providers | NVIDIA, Groq, OpenRouter, Cerebras | Role-specific model routing and failover |
| Speech | Piper ONNX preferred; eSpeak development fallback | Fully local narration synthesis |
| Media | FFmpeg, FFprobe | Audio inspection, scene encoding, concatenation, final MP4 |
| SVG rasterization | FFmpeg/librsvg, CairoSVG, browser fallback | SVG-to-PNG conversion |
| Visual assets | Iconify with local cache | Semantically chosen vector icons |
| Deployment | Multi-stage Docker, Docker Compose, Gunicorn, Caddy/Oracle scripts | Separate web and render-worker services |
| Testing | Pytest; TypeScript compiler and Vite production build | Backend, security, quality, synchronization, persistence, and UI build verification |

---

## 5. Repository Map

### Entry points and product shell

| File or directory | Responsibility |
|---|---|
| `app.py` | Flask app, API routes, request admission, local orchestration, job state, media routes |
| `worker.py` | Durable queue worker, job claim, heartbeat, cancellation watcher, stale-job recovery |
| `frontend/src/` | React application, authenticated studio, production UI, library, account, plans |
| `supabase/migrations/` | Database schema, RLS, quotas, queue functions, operations, account lifecycle, cancellation |
| `compose.production.yaml` | Production web/worker topology and shared volumes |
| `Dockerfile` | Reproducible frontend build and Python runtime image |

### Module 1 — content planning

| File | Responsibility |
|---|---|
| `director.py` | Scope lock, explanation strategy, hierarchical planning, narration/scene contracts, factual and pedagogical checks |
| `narration_compiler.py` | Duration-first beat selection and final per-scene duration allocation |
| `duration_calibrator.py` | Voice-profile-specific timing model and word-budget estimation |
| `explanation_quality.py` | Normalized teaching strategy and semantic/visual coverage contracts |
| `quantity_policy.py` | Rules for source-locked numeric claims and permitted constructed examples |

### Module 2 — visuals and quality control

| File | Responsibility |
|---|---|
| `visual_engine.py` | Visual LLM prompt, plan parsing, normalization, icon resolution, SVG rendering, pre-render gates |
| `storyboard_engine.py` | Deterministic semantic storyboard layouts |
| `diagram_engine.py` | Deterministic flow, cycle, comparison, tree, timeline, and map diagrams |
| `visual_quality.py` | Candidate canonicalization, scoring, registry, semantic fallback |
| `freeform_repair.py` | Collision, label, connector, layering, placeholder, and layout repair |
| `continuity_engine.py` | Cross-scene identity scoring and geometry-forward reconciliation |
| `graphics_style.py` | Generalized art direction and visual styling policy |
| `quality_report.py` | Deterministic output/evaluation report generation |

### Module 3 — narration and rendering

| File | Responsibility |
|---|---|
| `tts_engine.py` | Text normalization, Piper/eSpeak synthesis, duration measurement, silence padding, word timestamps |
| `animated_scene.py` | Animation DSL sanitation, narration alignment, frame schedule, SVG frame mutation, animated encoding |
| `camera_engine.py` | Deterministic pan/push/zoom camera transforms |
| `video_engine.py` | SVG rasterization, static/sequence scene encoding, concatenation, manifest writing |
| `segment_pipeline.py` | Parallel audio/visual scene pipeline, recovery, callbacks, final streaming result |
| `incremental_video_assembler.py` | Ordered, atomic, progressively watchable MP4 assembly |

### Module 4 — orchestration and delivery

| File | Responsibility |
|---|---|
| `supabase_store.py` | Persistence adapter for auth, quota, jobs, scenes, storage, workers, cancellation, completion |
| `job_runtime.py` | Per-job immutable runtime configuration |
| `llm_provider.py` | Provider/role configuration, clients, token budgets, pooled calls |
| `api_key_pool.py` | Key checkout, load accounting, quotas, quarantine, failover |
| `run_log.py` | Redacted model/TTS boundary logging, usage and cost summaries |
| `observability.py` | Structured JSON logging and request logging |
| `runtime_health.py` | Readiness checks for required services/tools/directories |
| `scripts/worker_healthcheck.py` | Worker heartbeat health check |

---

## 6. End-to-End Lifecycle

### Stage 0 — user and request

1. A visitor signs in through Supabase Auth.
2. The authenticated user opens the studio and enters a prompt.
3. The user selects an audience, visual style, and duration; the React client currently submits streaming mode.
4. An optional source document is sent as multipart form data.
5. `frontend/src/lib/api.ts` attaches the bearer access token and posts to `POST /api/videos`.

### Stage 1 — admission and durable job creation

`app.py:create_video()` performs the product boundary checks:

- Valid Supabase session.
- Provider configuration readiness.
- Per-user generation rate limit.
- Prompt presence and maximum length.
- Duration range.
- Upload size and supported document handling.
- Plan-specific duration and usage limits through the database.
- Source-document storage in production; it fails closed rather than relying on an inaccessible local-only copy.

A 12-character hexadecimal job ID is created. `SupabaseStore.create_job()` calls the atomic database function `create_video_job_with_quota`, which locks the user profile, resets an expired plan window if necessary, verifies limits, reserves allowance, and inserts the queued job in one transaction.

### Stage 2 — execution selection

There are two execution modes:

- **Development / inline:** Flask starts a background thread in the web process.
- **Production / queue:** Flask returns immediately after durable job creation. A separate `worker.py` process atomically claims the job from Postgres.

Production enforces `JOB_EXECUTION_MODE=queue`; it refuses to start in inline mode.

### Stage 3 — worker safety

The worker:

1. registers its status;
2. recovers stale jobs on startup;
3. polls for a job;
4. claims one through a `FOR UPDATE SKIP LOCKED` database function;
5. restores any source document from private storage;
6. starts a heartbeat thread;
7. starts a one-second cancellation watcher;
8. runs streaming or batch generation;
9. marks itself idle and deletes temporary downloaded source material.

`SKIP LOCKED` allows multiple workers to poll safely without claiming the same job.

### Stage 4 — intelligent direction

The director receives the prompt, audience, target duration, and a bounded source anchor. It creates:

- title and learning goal;
- scope summary;
- `must_cover` and `out_of_scope` constraints;
- explanation strategy;
- audience profile;
- ordered scenes;
- teaching beats and narration;
- visual intent and semantic requirements;
- planned duration and word budgets;
- continuity/visual-state information;
- quantity provenance and factuality contracts.

Long requests can use hierarchical planning so a large lesson is outlined and expanded in bounded batches instead of requiring one extremely large model response.

### Stage 5 — duration-first narration preparation

The duration system does not depend only on a fixed words-per-minute guess.

1. `duration_calibrator.py` identifies the active voice profile and estimates seconds from text features.
2. Historical raw-TTS samples are kept separate by voice configuration.
3. A least-squares/robust timing model provides the word budget when enough suitable samples exist.
4. `narration_compiler.py` selects and allocates teaching beats so scene targets sum to the requested duration.
5. Piper synthesizes each scene once.
6. FFprobe measures actual audio.
7. Boundary silence can fill small planned gaps; large semantic deficits are not hidden with excessive silence.
8. Only raw TTS measurements are fed back into calibration.

The final pipeline explicitly reports `tempo_adjustment_applied: false`; it avoids stretching only the audio because that would create narration/visual drift and audio-only tails.

### Stage 6 — closed-loop visual generation

For each scene, usually in parallel:

1. The visual planner receives the scene’s narration, visual prompt, semantic anchors, beat timeline, style, and continuity instruction.
2. It emits a structured plan: elements, semantic IDs, optional storyboard/diagram data, animations, and optional camera specification.
3. The parser extracts JSON defensively.
4. The plan is canonicalized and normalized.
5. Deterministic layout paths can compile structured diagrams/storyboards.
6. Iconify icons are selected under an allowed family policy and cached.
7. Pre-render gates check semantic coverage, geometry, text, quantities, and renderability.
8. Repair code fixes bounded layout defects.
9. Multiple candidates can be scored; the candidate registry retains the strongest acceptable candidate.
10. If model output remains unusable, the system uses semantic/deterministic fallbacks.
11. The continuity coordinator commits scenes in lesson order and copies geometry only for genuinely recurring subject representations.
12. Only an accepted/renderable plan advances. If the normal path still fails, the segment pipeline has a local emergency renderer.

This is “closed-loop” because generation is followed by validation, repair/fallback, re-evaluation, and acceptance rather than blind rendering of the first model response.

### Stage 7 — synchronization and scene rendering

For each accepted scene:

1. Narration word timestamps are loaded when available.
2. The typed animation list is sanitized.
3. Animation activation is pulled toward matching narration words/element order while retaining part of the planner’s emphasis timing.
4. Simultaneous animation clumps are distributed and long idle gaps compressed.
5. Missing animation instructions receive deterministic fade/pop/draw/wipe defaults.
6. The camera layer computes safe transforms.
7. SVG frames are rasterized.
8. Captions and optional background music are applied.
9. FFmpeg encodes one MP4 segment with the scene audio.

The animation DSL is compact: fields represent a target element, effect, activation time, and duration. It is co-emitted with the visual plan, so it does not require a separate model call.

### Stage 8 — progressive assembly

Scene workers may finish out of order. `IncrementalVideoAssembler` therefore:

- stores finished scenes in a pending map;
- flushes only the contiguous lesson-order prefix;
- normalizes mismatched frame rates when necessary;
- rebuilds a temporary MP4 using FFmpeg concat;
- writes `+faststart` so the MP4 metadata is at the front;
- atomically replaces `stream.mp4`, so readers see either the old complete file or the new complete file;
- atomically updates `scene_offsets.json` and a live manifest.

The browser uses one continuous HTML5 video rather than playing independent audio/video elements, avoiding overlapping audio and preserving normal pause, seek, volume, and fullscreen controls.

### Stage 9 — finalization and delivery

After all scenes finish:

1. The assembler finalizes the ordered MP4.
2. The result is copied to `outputs/<job_id>/final.mp4`.
3. Actual duration is measured.
4. `evaluation.json` is generated.
5. `manifest.json` records the request, plan, scenes, timing, runtime, provider usage, and output paths.
6. Final assets and metadata are persisted through Supabase.
7. The durable job becomes `completed`.
8. The frontend shows the video in the user’s library and detail page using authorized/signed media URLs.

---

## 7. The Four Work Packages

## 7.1 Person 1 — Intelligent Content Planning and Video Direction

### Mission

Turn an underspecified user request into a complete, teachable, duration-feasible, machine-readable video plan.

### Inputs

- User prompt.
- Audience description.
- Target duration.
- Optional source-text anchor.
- Voice timing/calibration data.
- Style and quality context where relevant.

### Core processing

1. **Scope lock:** define what must be explained and what is explicitly outside scope.
2. **Audience adaptation:** select vocabulary, prerequisite assumptions, pacing, and example complexity.
3. **Teaching strategy:** decide whether the lesson needs a definition, mechanism, comparison, worked example, causal chain, hierarchy, recap, or other structure.
4. **Scene decomposition:** split the lesson into ordered, watchable scenes.
5. **Narration planning:** write narration and scene/beat word budgets.
6. **Visual direction:** specify what the learner must see, not merely decorative imagery.
7. **Semantic contracts:** preserve named entities, relationships, required labels, and factual anchors between narration and visuals.
8. **Factuality control:** source-lock empirical quantities and track explicitly constructed examples.
9. **Pedagogical review:** detect dangling beats, category conflicts, or mismatches between spoken relationships and visual requirements.
10. **Duration preflight:** reject or repair plans that cannot plausibly fill the requested time.

### Key algorithms and design choices

#### Duration-aware planning

The target duration affects content quantity before rendering. The system derives a word budget from the active voice profile rather than forcing a fixed template for every duration. Scene targets must sum to the requested total.

#### Hierarchical long-form planning

Long videos can exceed safe output sizes for one model call. The director creates a global outline/contract and expands it in bounded batches while carrying the shared contract forward. This controls token use and preserves global coherence.

#### Role-specific model routing

The director can use a stronger/larger model than scene-level visual planning. `DIRECTOR_PROVIDER` and `PLANNER_PROVIDER` may differ. This spends expensive reasoning where one mistake would affect the whole video and uses smaller parallel calls for local scenes.

#### Quantity/factuality policy

Empirical numbers with units, currencies, percentages, dates, or scale words must be authorized by the user/source or clearly permitted by a constructed-example contract. Structural numbers such as indices or mathematical cardinalities are treated differently. Deterministic fallback rewriting exists if a model repair still leaves unauthorized claims.

### Primary output contract

A normalized dictionary similar to:

```json
{
  "title": "...",
  "learning_goal": "...",
  "scope_summary": "...",
  "must_cover": ["..."],
  "out_of_scope": ["..."],
  "explanation_strategy": {"...": "..."},
  "audience_profile": {"...": "..."},
  "scenes": [
    {
      "id": 1,
      "teaching_beat": "...",
      "narration": "...",
      "visual_prompt": "...",
      "planned_duration_seconds": 14,
      "semantic_contract": {"...": "..."},
      "visual_state": {"...": "..."}
    }
  ]
}
```

The exact plan contains additional normalized fields. Consumers should rely on semantic meaning, scene IDs/order, narration, visual intent, and duration contracts—not on this shortened example being the full schema.

### Failure cases and defenses

| Failure | Defense |
|---|---|
| Topic drift | `must_cover` / `out_of_scope` lock |
| Too little content for duration | Word and beat preflight; bounded repair |
| Too many static seconds in one scene | Repartitioning and maximum scene-hold logic |
| Long response exceeds model capacity | Hierarchical outline + bounded expansion batches |
| Model returns error-shaped JSON | Response boundary validation |
| Unsupported quantities | Source/constructed-example policy and factuality repair |
| Narration and visual intent disagree | Semantic and pedagogical contracts |
| Provider unavailable/rate-limited | Provider abstraction and key-pool failover |

### Research contribution

- Educational content decomposition under duration constraints.
- Voice-profile-aware, duration-first planning.
- Hierarchical long-form planning.
- Separation of high-reasoning direction from smaller scene calls.
- Deterministic factuality and pedagogical contracts around model output.

### Presenter’s 45-second summary

> My module converts the user’s question into a reliable teaching blueprint. It locks the scope, adapts depth to the audience and duration, writes the narration, divides it into scenes and beats, and specifies exactly what each visual must communicate. A voice-specific duration model converts seconds into a realistic word budget, while preflight checks prevent incomplete or factually unsafe plans from reaching rendering. The result is a structured plan that the visual and audio modules can execute independently.

### Likely viva questions

**Why not ask the LLM for the full video directly?**  
Because a monolithic response is difficult to validate, synchronize, repair, or partially retry. A structured plan creates explicit contracts and isolates failures.

**How is target duration handled?**  
Before synthesis, the system estimates content capacity from a voice-profile timing model and allocates words/beats/scenes. After raw local TTS, actual durations are measured and used as calibration evidence for future jobs.

**Why have separate director and planner models?**  
Direction is a global, high-impact reasoning task; visuals are local and parallelizable. Role separation improves cost, token use, fault isolation, and provider flexibility.

**How do you prevent hallucinated numbers?**  
The plan carries quantity provenance. Empirical quantities must be authorized by the prompt/source or an explicit constructed-example contract, and deterministic checks can reject or rewrite violations.

**What happens for a five-minute or longer explanation?**  
The director can create a shared global outline and expand bounded scene batches. It also repartitions overly long scene holds so the learner does not watch one static scene for too long.

---

## 7.2 Person 2 — Closed-Loop Educational Visual Generation

### Mission

Convert each scene’s semantic teaching contract into a readable, accurate, renderable, and visually continuous SVG scene.

### Inputs

- Scene narration.
- Visual prompt.
- Semantic anchors and required relationships.
- Beat timing.
- Style and canvas configuration.
- Previous-scene continuity state.
- Optional source excerpts and authorized quantities.

### Core processing

1. Choose a visual representation suitable for the relationship: free-form composition, flow, cycle, comparison, tree, timeline, map, or semantic storyboard.
2. Produce a machine-readable visual plan rather than untrusted raw SVG alone.
3. Sanitize element types, coordinates, colors, paths, text, icons, and metadata.
4. Normalize the composition to the 1280×720 canvas.
5. Resolve icons using an allowed Iconify family and local cache.
6. Check semantic anchor coverage.
7. Check geometry: bounds, clipping, overlaps, connector paths, ownership, font floor, and foreground occlusion.
8. Repair localized defects deterministically.
9. Score alternative candidates and preserve the strongest acceptable one.
10. Reconcile recurring subjects with prior scenes.
11. Render SVG only after acceptance; use semantic or emergency fallbacks if necessary.

### Visual representations

#### Rich free-form elements

The model specifies SVG-like elements—text, shapes, paths, lines, arrows, icons, grouping, and style metadata. The renderer owns sanitation and final serialization.

#### Semantic storyboard

The model can describe concepts, objects, states, groups, and relations while `storyboard_engine.py` owns layout. This reduces coordinate hallucination for structured explanations.

#### Deterministic diagrams

`diagram_engine.py` supports `flow`, `cycle`, `compare`, `tree`, `timeline`, and `map`. It assigns layers, orders nodes, computes positions, clips connectors to node boundaries, and creates SVG elements.

### The closed-loop mechanism

```mermaid
flowchart LR
    G[Generate candidate] --> C[Canonicalize and normalize]
    C --> Q[Semantic + geometry quality gates]
    Q -->|Pass| K[Continuity reconciliation]
    Q -->|Repairable| R[Deterministic repair]
    R --> Q
    Q -->|Unusable| F[Semantic/deterministic fallback]
    F --> Q2[Fallback quality check]
    K --> A[Accepted scene]
    Q2 --> A
    A --> SVG[Render SVG]
```

The system does not repeatedly regenerate the whole video. A defective scene or element is repaired locally, preserving completed work and lowering model cost.

### Cross-scene continuity

Parallel planning creates a continuity problem: the same object may appear in different positions or styles. `continuity_engine.py` addresses this without another model call.

1. Each element can carry a stable semantic identity.
2. `_identity_score` compares IDs, text, icon queries, and compatible representation types.
3. The continuity gate distinguishes real recurring subjects from generic panels, backgrounds, and connectors.
4. `_copy_geometry` transfers selected position, size, shape, and identity style through layout transforms.
5. Scenes are committed in teaching order even if their model calls finish out of order.
6. The engine does not inject an object that the target scene does not actually contain.

This preserves identity without forcing every support shape to remain fixed.

### Quality dimensions

- **Semantic correctness:** required concepts and relationships are visible.
- **Narration agreement:** the diagram supports what is said.
- **Text quality:** readable labels, minimum font sizes, no leaked instructions/placeholders.
- **Geometry:** no clipping, harmful overlap, detached labels, or blocked connectors.
- **Factuality:** visible quantities follow the same authorization contract.
- **Renderability:** valid bounded data that can become SVG/PNG.
- **Continuity:** recurring semantic objects remain recognizable.
- **Composition:** foreground uses the canvas effectively without background-driven shrinking.

### Primary output contract

For every accepted scene:

- normalized visual plan;
- semantic element metadata/IDs;
- SVG scene;
- animation array;
- optional camera specification;
- icon and candidate diagnostics;
- timing/beat mapping;
- PNG/related render artifacts after Module 3 rasterization.

### Failure cases and defenses

| Failure | Defense |
|---|---|
| Invalid/truncated JSON | Defensive extraction; optional bounded repair |
| Unsupported SVG aliases | Canonicalization before normalization |
| Off-canvas content | Bounds analysis and auto-framing |
| Text/shape collision | Ownership-aware collision repair |
| Connector crosses nodes/labels | Endpoint inference, snapping, obstacle-aware repair |
| Visual prompt appears as visible text | Meta-instruction removal |
| Missing semantic concept | Anchor coverage gate and fallback |
| Irrelevant icon | Semantic icon query rules; full-concept fallback |
| Same concept “teleports” | Deterministic continuity reconciliation |
| Complex scene cannot render | Deterministic semantic or emergency scene |

### Research contribution

- Generate–validate–repair–accept loop for educational diagrams.
- Deterministic semantic and geometric quality gates.
- Token-free cross-scene identity/geometry reconciliation.
- Hybrid model-driven and compiler-owned layouts.
- Localized recovery instead of full-video regeneration.

### Presenter’s 45-second summary

> My module converts each teaching scene into an accepted vector diagram. The language model proposes semantic objects and relationships, but deterministic code owns sanitation, layout checks, overlap and connector repair, semantic coverage, and final SVG rendering. A candidate registry prevents a weaker fallback from replacing a better scene, and a continuity coordinator preserves recurring objects across independently planned scenes. This closes the loop between generation and measurable visual quality.

### Likely viva questions

**Why SVG instead of generated raster images?**  
SVG is structured, resolution-independent, inexpensive to render, easy to inspect, and allows individual objects to be animated and validated.

**What does “closed-loop” mean here?**  
The model output is treated as a candidate, not the result. It is normalized, validated, repaired or replaced, rechecked, and only then accepted.

**How do you measure visual quality without a human?**  
Deterministic gates inspect semantic anchor coverage, canvas bounds, text sizes, collisions, connector geometry, quantity policy, and renderability. These do not replace human aesthetic judgment, but they catch operational failures reproducibly.

**How do parallel scenes stay consistent?**  
Plans are reconciled in scene order. Recurring semantic subjects are identity-matched and selected geometry is copied forward; generic backgrounds and support shapes are excluded.

**What if the LLM output is completely broken?**  
The system can compile deterministic diagrams/storyboards or create a semantic fallback. If normal rendering fails later, a local emergency renderer can still produce a valid segment.

---

## 7.3 Person 3 — Narration-Synchronized Video Composition

### Mission

Turn accepted visual scenes and narration into correctly timed, animated, progressively assembled, playable MP4 media.

### Inputs

- Final scene narration.
- Accepted SVG/visual plan.
- Animation DSL and optional camera spec.
- Per-scene target duration.
- Caption/music/runtime settings.

### Local text-to-speech

`tts_engine.py` normalizes text and resolves the backend:

- **Piper ONNX** is the production voice and runs locally.
- **eSpeak** is a development fallback when configured.
- Production Compose pins Piper and fails closed if the required production voice is unavailable; it does not silently change narrator identity.

Local TTS avoids a per-request cloud speech cost and makes audio generation more controllable. FFprobe measures the actual synthesized duration.

### Timing reconciliation

The pipeline distinguishes:

- planned duration;
- predicted narration duration;
- raw TTS duration;
- boundary-pause duration;
- final scene duration;
- final video duration and target error.

Small gaps can be handled by boundary silence. Raw speech is preserved. The final video is not “fixed” by stretching only audio, because that would destroy synchronization.

### Animation DSL

The visual planner co-emits compact animation instructions. Conceptually:

```json
{
  "t": 3,
  "e": "draw",
  "a": 4.2,
  "d": 0.8
}
```

- `t`: target element index.
- `e`: effect such as fade, pop, wipe, scale, draw/ink.
- `a`: activation time.
- `d`: effect duration.

The array is sanitized and bounded. If it is missing, rule-based animations are synthesized from element types.

### Narration alignment

`narrate_align_animations()` aligns visual events to the spoken sequence:

- use word timestamps/semantic anchors when available;
- otherwise use element order as an approximation of narration order;
- blend deterministic narration timing with the planner’s original emphasis;
- distribute simultaneous bursts;
- reduce long visual idle gaps;
- ensure owned labels do not appear before their parent visual object.

### Rendering

- Static scene path: rasterize an SVG and hold the image for the audio duration.
- Animated path: generate a bounded frame schedule, mutate SVG attributes per frame, rasterize, deduplicate where possible, and encode with FFmpeg.
- Camera motion: apply clamped pan/push/zoom transforms.
- Captions: use bounded phrases and wrapping.
- Music: optionally mix a low-volume background bed.
- Output: consistent H.264/AAC scene segments suitable for concatenation.

### Progressive assembly

The streaming assembler solves three problems:

1. **Out-of-order completion:** buffer and append only a contiguous scene prefix.
2. **Partially written files:** build a temporary file and atomically replace the served path.
3. **Browser seekability:** use MP4 `faststart` so metadata is at the front.

If segments have mixed frame rates, they are normalized before concat-copy to prevent timeline corruption.

### Primary output contract

- `work/<job_id>/segments/scene_NNN/segment.mp4` and intermediate scene assets.
- `work/<job_id>/stream.mp4` during generation.
- `work/<job_id>/scene_offsets.json`.
- `work/<job_id>/manifest.json` live playlist.
- `outputs/<job_id>/final.mp4`.
- Actual durations and integrity metadata for the final manifest.

### Failure cases and defenses

| Failure | Defense |
|---|---|
| Piper unavailable in production | Readiness/fail-closed production configuration |
| Predicted duration differs from speech | Measure actual output with FFprobe |
| Animation omitted | Deterministic effect fallback |
| Too many animation frames | FPS/frame caps and bounded schedules |
| SVG rasterizer fails | FFmpeg/librsvg, CairoSVG, and browser fallback chain |
| One scene renderer fails | Local emergency scene segment |
| Scenes finish out of order | Pending map + contiguous-prefix flush |
| Browser reads incomplete MP4 | Temp build + atomic replacement |
| Mixed-FPS concat corrupts timing | Normalize scene frame rates |
| Audio/visual drift | Scene-level synchronized encoding; no audio-only tempo stretch |

### Research contribution

- Timing based on measured narration rather than text length alone.
- Typed animation co-emitted with the scene plan.
- Deterministic narration re-timing with no extra LLM call.
- Local media generation rather than expensive generative-video APIs.
- Progressive, atomic, standards-compliant MP4 assembly.

### Presenter’s 45-second summary

> My module converts the accepted vector scenes into synchronized media. Piper generates narration locally, FFprobe measures real duration, and the system aligns object animations to spoken words or narration order. FFmpeg renders each scene with captions and optional camera motion. Completed scenes may arrive in parallel, so an incremental assembler buffers them, appends only the correct order, writes a fast-start MP4 to a temporary file, and atomically publishes it. The user can start watching before the full video is finished.

### Likely viva questions

**Why measure audio if the director already estimated duration?**  
TTS speed varies with punctuation, numbers, voice configuration, and text structure. Estimates guide planning; measured audio is the authoritative runtime value.

**Why not speed up or slow down the final narration?**  
Audio-only tempo changes create drift from visual events and can leave an audio-only tail. Explainora preserves raw speech and uses planning/calibration plus small boundary pauses.

**How can an MP4 grow while being watched?**  
Each update rebuilds a valid fast-start MP4 in a temporary file and atomically swaps it into place. The player never reads a half-written file.

**How is lesson order preserved if scenes render in parallel?**  
The assembler holds out-of-order scenes in a pending map and flushes only when the next required scene ID is available.

**Why local TTS?**  
It reduces cloud cost, protects text, enables direct measurement/control, and makes the rendering pipeline more reproducible.

---

## 7.4 Person 4 — Durable Generation Orchestration and Product Delivery

### Mission

Make the other three research modules behave as a dependable multi-user product: secure, quota-aware, cancellable, observable, recoverable, and deliverable.

### Responsibilities

- Authentication and ownership checks.
- Request validation and upload protection.
- Rate limiting and plan enforcement.
- Atomic quota reservation/refund.
- Durable job creation and queue claim.
- Worker heartbeat and stale-job recovery.
- Progress/state persistence.
- Cancellation across web, database, and active worker.
- Private source/media storage.
- Secure media playback/download.
- Video library and detail retrieval.
- Usage, cost, event, and account audit records.
- Health/readiness endpoints and deployment topology.

### Job state machine

```mermaid
stateDiagram-v2
    [*] --> queued: request accepted + quota reserved
    queued --> running: worker claims job
    running --> completed: assets and metadata persisted
    running --> failed: terminal generation error
    queued --> canceled: user cancellation
    running --> canceled: cancellation watcher stops active work
    running --> queued: stale lock recovery
    completed --> [*]
    failed --> [*]
    canceled --> [*]
```

The database status values are `queued`, `running`, `completed`, `failed`, and `canceled`. The frontend normalizes `completed` to `done` and `failed` to `error` for UI types.

### Atomic quota and concurrency control

The database is responsible for the authoritative decision. The job-creation function runs under a row lock and, in one transaction:

- resets the plan window if expired;
- reads the user’s plan limits;
- verifies used/reserved allowance;
- verifies maximum duration and concurrency;
- reserves the slot;
- inserts the job.

This prevents two simultaneous requests from both seeing the same remaining quota and overbooking it.

Current catalog values originate in migrations:

| Plan | Video limit per plan window | Maximum duration |
|---|---:|---:|
| Free | 5 | 120 s |
| Pro | 10 | 240 s |
| Pro Ultra | 20 | 360 s |

The app-wide hard duration guard is configurable and defaults to 1800 seconds, but the active plan is stricter. Exact concurrent limits are database-configured fields and should be read from the current catalog rather than hard-coded in presentation slides.

### Authentication and authorization

- Passwords remain only in Supabase Auth.
- The frontend sends a bearer session token.
- The backend validates it against Supabase Auth.
- API job/video routes check ownership.
- Postgres tables use Row Level Security.
- Source documents and generated media use private storage buckets.
- Media can be delivered through authenticated routes or short-lived signed URLs.
- Job IDs must match a strict 12-hex-character format before path handling.
- Admin-only diagnostics require an allowed admin user ID.

### Cancellation

1. User sends `DELETE /api/jobs/<job_id>`.
2. The backend authenticates the user and calls a service-role-only cancellation RPC.
3. The RPC locks the owned job, changes only queued/running jobs to canceled, clears the worker lock, and triggers quota release once.
4. The active worker checks authoritative cancellation state once per second.
5. The local cancellation flag causes pipeline checkpoints to raise `JobCanceled` safely.

This makes cancellation durable even if the HTTP request and render run in different processes.

### Worker recovery

- Worker status is stored in `render_workers` with last heartbeat time.
- A render worker heartbeats both its job lock and worker presence.
- At startup, the worker calls stale-job recovery.
- Queue claims use locked rows and skip already locked work.
- Local health files support container health checks.
- Web `/readyz` checks database, storage, render tools, writable paths, and worker freshness as appropriate.

### Observability and traceability

Each model/TTS call can record:

- job and stage;
- provider/model;
- redacted key prefix, never the secret key;
- input/output token counts;
- latency;
- retries/status/error category;
- complete redacted model boundary diagnostics;
- estimated USD/INR cost.

`generation_events`, `usage_events`, job metadata, worker records, account audit rows, JSON logs, manifests, and evaluations provide end-to-end traceability.

### Product APIs

| Method and path | Purpose |
|---|---|
| `POST /api/videos` | Validate request, reserve quota, create/dispatch job |
| `GET /api/videos` | User’s video library |
| `GET /api/videos/<job_id>` | Video detail and scenes |
| `GET /api/jobs/<job_id>` | Job progress/status |
| `DELETE /api/jobs/<job_id>` | Cancel owned queued/running job |
| `GET /api/logs/<job_id>` | Usage/cost summary |
| `GET /api/logs/<job_id>/calls` | Raw redacted call records |
| `GET /api/logs/<job_id>/download` | Portable diagnostic bundle |
| `GET /api/keys` | Admin key-pool status |
| `GET /media/jobs/<job_id>/scenes/<index>.png` | Authorized scene image |
| `GET /segments/<job_id>/<path>` | Authorized live scene/stream assets |
| `GET /outputs/<job_id>/<path>` | Authorized final outputs |
| `GET /stream/<job_id>` | Streaming player when enabled |
| `GET /healthz` | Process liveness |
| `GET /readyz` | Dependency readiness |
| `POST /api/account/password` | Reauthenticated password change |
| `DELETE /api/account` | Confirmed account deletion |
| `POST /api/billing/checkout` | Future verified payment-provider boundary; does not self-upgrade plans |

### Database model

| Table | Purpose |
|---|---|
| `plan_catalog` | Plan prices, limits, colors, features, duration/concurrency controls |
| `profiles` | User profile, active plan period, usage/reservations |
| `user_preferences` | Audience/style/duration/caption preferences |
| `subscriptions` | Subscription lifecycle |
| `payment_transactions` | Payment records; production checkout requires a verified provider |
| `source_documents` | Upload metadata and private storage pointer |
| `video_jobs` | Durable queue and job state |
| `videos` | Completed video metadata and manifest |
| `video_scenes` | Per-scene durable status and metadata |
| `video_assets` | Source/image/audio/segment/video/poster/manifest/evaluation assets |
| `generation_events` | Stage/progress audit trail |
| `usage_events` | Start/complete/fail/reset/adjustment accounting |
| `api_rate_limits` | Atomic server-side request buckets |
| `render_workers` | Worker presence and heartbeat |
| `account_security_audit` | Password/reset/deletion security events |

### Primary output contract

A completed, securely stored, traceable video record that the authenticated owner can list, view, play, and download, together with reproducible job/evaluation metadata.

### Failure cases and defenses

| Failure | Defense |
|---|---|
| Two requests consume one remaining slot | Atomic row-locked quota RPC |
| Web process restarts | Job lives in Postgres queue |
| Worker crashes | Heartbeat expiry and stale-job recovery |
| Duplicate worker claim | `FOR UPDATE SKIP LOCKED` |
| User accesses another user’s media | Auth, ownership check, RLS, signed URL |
| User cancels during rendering | Durable RPC + worker cancellation watcher |
| API key hits rate limit | Per-key accounting, quarantine, failover |
| Secret appears in diagnostics | Recursive log redaction |
| Production runs unsafe inline mode | Startup error; queue mode required |
| Billing UI tries to grant a plan | Server endpoint refuses until verified provider/webhook exists |

### Research contribution

- Durable asynchronous integration of independently developed generation modules.
- Atomic quotas and cancel-safe accounting.
- Per-stage traceability and cost measurement.
- Progressive result delivery within a secure multi-user product.
- Operational recovery for stale work and provider/key limits.

### Presenter’s 45-second summary

> My module turns the three generation stages into a dependable product. It authenticates the user, atomically reserves plan quota, stores a durable job, and lets a separate worker claim it safely. Heartbeats recover stale jobs, cancellation is persisted and observed by the active render, and every asset remains private to its owner. Progress, model usage, cost, failures, and final media are traceable through database records, manifests, and redacted logs. This is not just backend plumbing; it is the reliability layer that makes the research pipeline usable by multiple users.

### Likely viva questions

**Why use a separate worker in production?**  
Rendering is long-running and CPU/API intensive. A separate worker prevents HTTP timeouts, survives web restarts through a durable queue, and scales independently.

**How do you prevent quota race conditions?**  
Quota checking, reservation, and job insertion happen in one database transaction while the user profile is row-locked.

**How is media kept private?**  
Private Supabase buckets, RLS, backend ownership checks, and time-limited signatures. Raw storage paths are not treated as public authorization.

**What happens if a worker dies?**  
Its job heartbeat becomes stale. Recovery clears/requeues stale locks, and another worker can claim the job.

**Is billing production-ready?**  
No claim should be made that payment processing is complete. The browser cannot self-upgrade a plan; the server boundary intentionally refuses paid checkout until a verified provider and signed webhook are configured.

---

## 8. Contracts Between Team Members

The most important integration idea is that each owner hands structured artifacts to the next owner.

| Producer | Consumer | Contract | Why it matters |
|---|---|---|---|
| Product/API | Director | Validated prompt, audience, duration, source anchor, runtime config, job ID | Establishes trusted bounded input and traceability |
| Director | Visual generator | Ordered scenes, narration, visual prompt, semantic anchors, quantities, visual state, beat plan | Makes visuals teach the same lesson as narration |
| Director | Narration renderer | Final narration and target scene durations | Gives TTS authoritative text and timing intent |
| Visual generator | Renderer | Accepted normalized plan, SVG, animations, camera spec, metadata | Prevents invalid model output reaching FFmpeg |
| TTS | Animation/renderer | Raw WAV, actual duration, optional word timestamps | Enables real synchronization |
| Scene renderer | Assembler | Scene ID, segment MP4, measured duration | Enables ordered progressive assembly |
| Assembler | Product layer | Final/stream media, offsets, segment metadata | Enables playback, persistence, and progress |
| All stages | Observability | Job/stage events, usage, diagnostics, errors | Enables debugging, research measurement, and audit |

### Non-negotiable invariants

- Scene IDs are ordered and stable.
- Narration text used for TTS is the narration represented by the visual contract.
- Only accepted/renderable visual plans reach normal rendering.
- Actual media durations come from generated files, not only estimates.
- Completed scenes may run in parallel but are published in lesson order.
- Every private job/media operation is authorized by user ownership or a valid signature.
- Secrets must not enter manifests, logs, diagnostics, or source control.
- Cancellation and terminal state changes must be idempotent.

---

## 9. Frontend User Experience

### Routes

| Route | Screen |
|---|---|
| `/` | Public landing page |
| `/auth` | Sign in/sign up |
| `/auth/forgot` | Password recovery request |
| `/auth/recovery` | Password reset completion |
| `/checkout` | Checkout boundary |
| `/privacy`, `/terms`, `/refunds`, `/support` | Legal/support pages |
| `/app` | Authenticated composer/home |
| `/app/create` | Live production/progress |
| `/app/videos` | Personal library |
| `/app/videos/:id` | Completed video detail |
| `/app/plans` | Plans |
| `/app/account` | Account settings |

### Client behavior

- `apiRequest()` obtains the Supabase access token and adds `Authorization: Bearer ...`.
- `startGeneration()` sends JSON or multipart form data and requests `mode: streaming`.
- `subscribeJob()` polls every second until done, error, or canceled.
- Backend values are normalized into frontend types.
- `ProductionProvider` preserves the active job across studio routes.
- The header shows live generation progress and active scene information.
- The player consumes buffered scenes/stream URLs and later the finalized output.

### UI-to-backend naming difference

The database/backend uses `completed` and `failed`; frontend types use `done` and `error`. The API adapter performs this translation. This is a presentation-worthy example of an explicit boundary adapter.

---

## 10. LLM Provider and Key-Pool Design

### Role-based configuration

`llm_provider.py` resolves configuration per role:

- director;
- normal planner;
- fast planner.

Provider-specific model variables take precedence over legacy generic variables. Director and planner may use different providers.

### Token budgeting

Before a request, the system estimates prompt tokens and caps requested completion tokens to stay within provider/model limits and configured safety margins. This is especially important for free-tier token-per-minute/output limits.

### Key-pool behavior

`api_key_pool.py` supports:

- multiple keys per provider;
- least-loaded selection;
- atomic checkout so concurrent calls do not overbook capacity;
- rolling per-minute/hour/day admission counters where configured;
- reconciliation of reserved versus actual tokens;
- short quarantine for transient/rate-limit failures;
- longer/day quarantine for exhausted daily capacity;
- failover to another key/provider-compatible client;
- sanitized status for administrators.

Multiple keys only increase throughput when their provider organizations/projects have independent quotas; keys sharing one organization may share the same ceiling.

---

## 11. Security Model

### Trust boundaries

- **Browser:** untrusted input and public Supabase key only.
- **Flask web service:** validates tokens/requests and holds the backend secret key.
- **Worker:** trusted service process with database/storage/model access.
- **Supabase:** authoritative auth, data ownership, quota, and private storage.
- **External LLM/Icon providers:** receive only the bounded material required for their task.

### Controls

- Authentication for private APIs.
- Row Level Security on user-owned tables.
- Service-role-only queue/quota/cancellation functions.
- Private storage buckets.
- Signed media URLs with expiry.
- Strict job-ID/path validation.
- Upload and prompt size limits.
- Account-operation rate limits.
- Current-password reauthentication for password change and deletion.
- Exact confirmation for account deletion.
- Account deletion blocked during active render.
- Secret redaction in logs/download bundles.
- Non-root container user and `no-new-privileges`.
- Checksum-pinned Piper model downloads in the production image.
- Production startup requires queue mode and configured security values.

### Account deletion sequence

The database first marks/locks account deletion so new jobs cannot start. The backend then cleans user storage/data/auth state in a controlled sequence. Tests cover active-render blocking and cleanup behavior.

---

## 12. Persistence and Generated Artifacts

### Local development paths

```text
work/<job_id>/
  runtime_diagnostics.json
  duration_diagnostics.json
  stream.mp4
  scene_offsets.json
  manifest.json                 # live playlist
  segments/
    scene_001/
      ... SVG, plan, audio, timestamps, PNG, segment.mp4 ...

outputs/<job_id>/
  final.mp4
  stream.mp4                    # when copied from streaming run
  manifest.json                 # final manifest
  evaluation.json

work/uploads/                   # temporary/local source documents
work/logs/runs/<job_id>.jsonl   # configured production-style run logs
```

Exact intermediate filenames can differ by rendering path. The stable public contracts are the final MP4, manifest, evaluation, stream/segment URLs, and durable database records.

### Production persistence

Docker Compose mounts shared `render-work` and `render-outputs` volumes into web and worker. Completed/source assets are also represented in private Supabase storage and relational metadata so user ownership does not depend on a public local directory.

---

## 13. Runtime Modes

| Dimension | Development | Production |
|---|---|---|
| Job execution | Inline background thread by default | Durable queue + separate worker required |
| Web server | Flask development server | Gunicorn |
| TTS | `auto` can fall back to eSpeak | Piper identity pinned and expected |
| Persistence | Local fallback behavior may assist development | Supabase credentials and durable storage required |
| Streaming | Enabled by default in example config | Enabled in production Compose environment |
| Security | Local allowed origins/config | Explicit origins, media signing key, service credentials |
| Scaling | One process can demonstrate full flow | Web and workers scale independently |

Batch and streaming are generation strategies, separate from inline versus queue execution:

- **Batch:** plan → all audio → all visuals → all scene videos → one final concat.
- **Streaming:** overlap scene work, publish each contiguous completed scene, then finalize.

---

## 14. Configuration Groups

Never copy real keys into this document. Use `.env.example` as the safe reference.

### LLM

- `LLM_PROVIDER`
- `DIRECTOR_PROVIDER`, `PLANNER_PROVIDER`
- Provider API keys/base URLs/models.
- Reasoning mode and completion budgets.
- Provider rate/token limits.

### Planning and duration

- `DIRECTOR_WPM`
- `SCENE_SECONDS_TARGET`
- `MIN_SCENES`, `MAX_SCENES`
- `MAX_SCENE_HOLD_SECONDS`
- `DURATION_TOLERANCE_SECONDS`
- calibration enable/sample thresholds.

### Visuals and rendering

- `VISUAL_PLANNING_MODE`
- `SEMANTIC_STORYBOARD_ENABLED`
- canvas width/height/FPS/CRF.
- animation limits and FPS/frame cap.
- captions, music, style skin, font floor.
- Iconify family/cache.

### Product/operations

- Supabase URL and backend secret.
- frontend publishable Supabase values.
- `APP_ENV`, `JOB_EXECUTION_MODE`.
- allowed origins and media signing key.
- upload, prompt, duration, rate limits.
- worker poll/heartbeat/stale thresholds.
- work/output/log directories.

---

## 15. Deployment Architecture

### Container build

1. Node 22 stage installs frontend dependencies and runs the production build.
2. Python 3.12 slim stage installs FFmpeg, eSpeak, librsvg, Cairo/Pango, and locked Python dependencies.
3. Piper model and metadata are downloaded from immutable release URLs with SHA-256 verification.
4. Source and built frontend are copied into `/app`.
5. Writable work/output directories are created.
6. Runtime switches to non-root user `10001`.

### Compose services

- **web:** Gunicorn/Flask, public port, readiness health check.
- **worker:** `python worker.py`, worker heartbeat health check.
- Both share work/output volumes and runtime configuration.
- `no-new-privileges` is enabled.

### Health endpoints

- `/healthz`: liveness—can the process answer HTTP?
- `/readyz`: readiness—are required database, storage, tools, directories, model config, and operational dependencies usable?

Liveness should not perform heavy dependency checks; readiness should fail when serving new generation work would be unsafe.

---

## 16. Testing and Current Verification

### Executed for this guide

```text
Backend: 279 passed in 8.75s
Frontend: TypeScript + Vite production build passed
Frontend warning: main JS chunk is ~550 kB minified; code splitting is a future optimization
```

### Test coverage themes

- API-key failover and atomic key checkout.
- Cerebras/Groq/provider selection and readiness.
- Voice-isolated duration calibration and duration-first narration.
- Canvas dimensions and evaluation reports.
- Storyboard/diagram compilation.
- Visual semantic coverage and generalized fallback behavior.
- Layout, collision, connector, icon, font, and render hardening.
- Cross-scene continuity and parallel commit order.
- Animation/timestamp synchronization.
- Streaming assembler ordering, FPS normalization, and player regressions.
- Unicode rendering.
- Supabase auth, ownership, storage cleanup, jobs, quotas, cancellation.
- Stage-1 security boundaries and private assets.
- Production queue, workers, health, and operations.
- Account password/reset/deletion lifecycle.
- LLM cost accounting and diagnostic redaction.

### Useful validation commands

```powershell
.\.venv\Scripts\python.exe -m pytest -q
cd frontend
npm run lint
npm run build
```

For a live generation, verify the final MP4, manifest, evaluation, scene assets, duration diagnostics, and run-log summary—not only the HTTP `completed` state.

---

## 17. Main Novelty and Research Claims

Use careful wording. Claims should describe implemented techniques and repository evidence, not imply that Explainora invented the entire AI-explainer category.

### C1 — Voice-calibrated duration-first planning

The system estimates content capacity using voice-profile timing evidence, compiles narration to the requested timeline, measures raw TTS, and uses only raw samples for future calibration. This reduces repeated whole-script revision.

### C2 — Co-emitted animation DSL with deterministic narration alignment

Animation instructions are returned in the same visual-planning response and then re-timed locally against narration order/timestamps. No separate animation-planning model call is required.

### C3 — Token-free cross-scene vector continuity

Recurring semantic objects are identity-matched and selected geometry is copied across independently planned scenes without an additional model call.

### C4 — Progressive standards-based MP4 assembly

Out-of-order scene results are flushed as a contiguous prefix into atomically replaced fast-start MP4s that a normal browser video element can play during generation.

### C5 — Deterministic quality/factuality audit

The system produces inspectable checks for duration integrity, visual geometry, teaching contracts, and source-locked empirical quantities instead of depending entirely on another LLM judge.

### C6 — Provider-aware key pooling and traceable cost

Model calls use reservation, load tracking, quota admission, quarantine, failover, redacted call logs, and cost estimation across supported providers.

### Safe claim boundary

- Claim a structured, low-cost, controllable vector-video pipeline—not photorealistic text-to-video.
- Claim implemented deterministic checks—not perfect educational or factual correctness.
- Claim measured repository results only when presenting the corresponding logs/artifacts.
- Do not claim production billing is complete.
- Do not claim every provider/key necessarily has independent quota.
- Do not claim that a passing automated suite guarantees aesthetic perfection.

---

## 18. Limitations and Future Work

### Current limitations

- Visual quality is bounded by model planning and deterministic SVG vocabulary; it is not cinematic or photorealistic.
- Iconify may require network access for uncached icons.
- Automatic quality gates detect many technical defects but cannot fully replace human judgments of taste or pedagogy.
- Word-timestamp quality depends on the configured timestamp/transcription path; fallback alignment is approximate.
- The frontend bundle currently triggers a chunk-size warning.
- Payment-provider integration is intentionally incomplete.
- Long-term horizontal scaling needs operational tuning of shared media/storage and worker concurrency.
- External provider quotas and behavior can change.
- Document extraction quality depends on document type and available parsers.

### Strong future directions

- Human evaluation of learning gain and visual continuity.
- Multilingual narration and calibration per language/voice.
- User-editable scene plans before rendering.
- More deterministic domain-specific diagram compilers.
- Better forced alignment for word-level timing.
- Frontend route-level code splitting.
- Verified payment provider and signed webhook.
- Distributed task queue/metrics dashboard at larger scale.
- Formal JSON Schema/versioning for all module contracts.
- Accessibility: transcript export, caption customization, audio description, contrast audits.

---

## 19. Faculty Viva — Whole-Project Questions

### What is the core innovation?

Not one model call. The contribution is the integration of duration-first planning, validated vector scenes, narration-aligned animation, progressive MP4 assembly, and durable product orchestration through explicit contracts.

### Why is this an AI project if so much is deterministic?

AI handles open-ended semantic work: topic decomposition, narration, and visual intent. Deterministic code handles tasks where guarantees matter: validation, timing, geometry, rendering, ordering, quotas, security, and recovery. The hybrid design is the point.

### Where exactly are LLMs used?

Primarily in the director for the global lesson plan and in the visual planner for scene-level compositions. Deterministic fallbacks and repair paths reduce reliance on repeated calls.

### Where is machine learning used locally?

Piper uses an ONNX speech model for TTS. The duration calibrator also fits a simple interpretable timing relationship from prior raw TTS observations; its novelty claim is the closed-loop integration, not inventing linear regression.

### How do you know the visual matches the narration?

The director emits semantic/visual contracts and beat mappings. The visual quality layer checks required anchors against the plan, while animation timing is aligned with narration timestamps/order.

### Why not use Manim?

Generating unrestricted Python/Manim code introduces API hallucination, security, repair cost, and execution complexity. Explainora uses a bounded data/animation DSL and controlled SVG renderer. Manim could be another backend, but it is not required for this architecture.

### How is the system fault tolerant?

Provider key failover, bounded retries, deterministic visual fallbacks, local emergency scene rendering, durable jobs, worker heartbeats, stale-job recovery, atomic media swaps, idempotent cancellation, and persisted diagnostics.

### How is concurrency used?

Scene planning/rendering and TTS can overlap or run in bounded pools. Multiple durable workers can claim different jobs. Per-key admission prevents model quotas from being overbooked. Ordered coordinators restore scene/continuity order.

### What data is persisted?

Users/plans/preferences, jobs, scenes, completed videos, assets, source-document metadata, progress events, usage events, worker status, security audit records, manifests, evaluations, and redacted execution logs.

### What makes the queue durable?

The job exists in Postgres before execution. Claim/heartbeat/recovery are database operations; therefore a web-process restart does not erase the queued job.

### What makes the result reproducible?

Structured plans, runtime diagnostics, pinned dependencies/voice asset, manifests, per-call model boundaries, raw usage logs, deterministic transforms, tests, and stored intermediate artifacts. LLM responses themselves can still vary unless provider/model settings and outputs are replayed.

### What is the biggest architectural trade-off?

Explainora gives up photorealistic freedom in exchange for structured educational control, inspectability, low cost, reliable timing, and editability.

### How would you evaluate it academically?

- Duration error and number of TTS/revision passes.
- Time to first playable scene and total latency.
- Model tokens and monetary cost per completed/accepted video.
- Visual defect rate before/after the quality loop.
- Cross-scene identity stability with and without continuity reconciliation.
- Human ratings of clarity, correctness, synchronization, and learning gain.
- Ablations: calibration off, continuity off, deterministic repairs off, streaming off.

---

## 20. Presentation Plan for Four People

### Recommended flow

1. **Shared opening (1–2 minutes):** problem, input/output demo, four-stage architecture.
2. **Person 1 (3–4 minutes):** scope, audience, duration-first plan, structured output.
3. **Person 2 (3–4 minutes):** candidate scene, validation defects, repair, accepted SVG, continuity.
4. **Person 3 (3–4 minutes):** TTS measurement, animation timing, FFmpeg rendering, progressive MP4.
5. **Person 4 (3–4 minutes):** secure request, atomic quota, durable worker, cancellation, storage, delivery.
6. **Shared evidence (1–2 minutes):** tests, artifacts, research contributions, limitations.
7. **Demo:** generate or replay one job and show plan → scene assets → stream/final video → library/log/evaluation.

### Best handoff sentences

- Person 1 to Person 2: “The director has decided what the learner must understand; the next stage turns that semantic contract into a diagram the system can verify.”
- Person 2 to Person 3: “Once the scene passes semantic and geometric gates, the rendering stage can animate it against measured narration instead of guessing.”
- Person 3 to Person 4: “These media artifacts become a product only when jobs, ownership, progress, cancellation, storage, and recovery are managed durably.”

### Demo checklist

- Show authenticated composer.
- Show prompt, audience, style, duration, and optional document.
- Start a streaming request.
- Point out stages and scene progress.
- Show that the video becomes playable before final completion.
- Open completed library/detail view.
- Show `manifest.json` or evaluation/log summary, not any secret-bearing `.env`.
- If live provider access is unreliable, prepare a completed job and its artifacts as a fallback demo.

---

## 21. What Each Person Must Know Beyond Their Own Module

Every presenter should be able to answer:

- The one-sentence project definition.
- Why the system uses structured SVG rather than photorealistic video generation.
- The four stage inputs/outputs.
- Difference between planning estimate and measured TTS duration.
- Meaning of closed-loop visual generation.
- Why scenes can run in parallel but must be committed/assembled in order.
- Difference between inline/queue and batch/streaming.
- How authentication, quota, storage, and cancellation work at a high level.
- The main limitations and honest claim boundaries.
- Current verification: 279 backend tests passed and frontend production build passed.

---

## 22. Glossary

| Term | Meaning in Explainora |
|---|---|
| Director | Global LLM role that scopes and scripts the lesson |
| Planner | Scene-level LLM role that proposes visual structure |
| Scene | One ordered teaching unit with narration and visuals |
| Beat | Smaller pedagogical/narration unit within a scene |
| Scope lock | `must_cover` and `out_of_scope` contract |
| Semantic anchor | Concept/relationship that must be represented |
| Visual plan | Structured element/diagram/storyboard data before SVG |
| Candidate registry | Mechanism that retains/scorers alternative visual plans |
| Quality gate | Deterministic acceptance check |
| Continuity reconciliation | Carrying identity/geometry for recurring subjects |
| Animation DSL | Bounded data describing target/effect/start/duration |
| Raw TTS | Unstretched synthesized speech used for calibration evidence |
| Boundary silence | Small pause added at scene boundaries without altering speech |
| Fast-start MP4 | MP4 with metadata near the front for browser streaming |
| Contiguous prefix | Completed scenes from scene 1 through N with no gap |
| Atomic swap | Replacing a served file only after the new file is complete |
| RLS | Database Row Level Security |
| Durable job | Job state persisted outside the web process |
| Heartbeat | Periodic proof that a worker/job is still active |
| Stale recovery | Releasing/requeuing work whose heartbeat expired |
| Quota reservation | Holding plan capacity at job admission time |
| Fail closed | Reject work when a required safety/dependency condition is unavailable |

---

## 23. AI Handoff Instructions

When this file is shared with another AI, use the following prompt:

> Treat `EXPLAINORA_PROJECT_MASTER_GUIDE.md` as the primary architecture and presentation context for Explainora. Preserve the four work-package boundaries. Distinguish implemented behavior from future work, and distinguish development inline execution from production queue execution. Do not invent claims, benchmark numbers, schemas, endpoints, or billing support. If exact implementation details are required, inspect the cited source files and current migrations because this guide is tied to repository revision `259f50e`.

Recommended questions an AI can answer from this guide:

- Explain the complete project in beginner or technical language.
- Create slides or speaking notes for one of the four owners.
- Conduct a mock faculty viva.
- Compare the four module interfaces.
- Produce an architecture or sequence diagram.
- Identify a failure path and trace its recovery.
- Turn one module into a research-methodology section.
- Generate a demo checklist or evaluation plan.

---

## 24. Evidence Index

| Topic | Main evidence |
|---|---|
| Overall API/orchestration | `app.py` |
| Durable worker | `worker.py` |
| Content planning | `director.py`, `narration_compiler.py`, `explanation_quality.py` |
| Duration model | `duration_calibrator.py`, `tts_engine.py` |
| Visual generation | `visual_engine.py`, `storyboard_engine.py`, `diagram_engine.py` |
| Visual repair/quality | `visual_quality.py`, `freeform_repair.py`, `quality_report.py` |
| Cross-scene continuity | `continuity_engine.py` |
| Animation/sync | `animated_scene.py`, `camera_engine.py` |
| Rendering/assembly | `video_engine.py`, `segment_pipeline.py`, `incremental_video_assembler.py` |
| LLM routing/key failover | `llm_provider.py`, `api_key_pool.py` |
| Persistence/security | `supabase_store.py`, `supabase/migrations/` |
| Frontend contracts | `frontend/src/lib/api.ts`, `frontend/src/lib/types.ts`, `frontend/src/App.tsx` |
| Production topology | `Dockerfile`, `compose.production.yaml`, `deploy/oracle/` |
| Existing diagrams | `docs/diagrams/` |
| Research positioning | `NOVELTY_AND_RESEARCH_CONTRIBUTIONS.md` |
| Automated verification | `tests/`, `pytest.ini`, frontend build scripts |

---

## 25. Final Project Summary

Explainora is best understood as a **hybrid AI systems project**. Language models supply open-ended educational reasoning and visual semantics. Deterministic algorithms constrain those outputs, repair predictable failures, align media, and preserve scene order. Local TTS and FFmpeg turn structured plans into inexpensive, inspectable video. A durable product layer makes the pipeline safe for authenticated users through atomic quotas, private storage, cancellation, worker recovery, and end-to-end observability.

The four owners therefore defend four meaningful contributions:

1. **Person 1 decides what and how to teach.**
2. **Person 2 decides how that knowledge becomes a trustworthy visual.**
3. **Person 3 turns visuals and speech into synchronized, progressively playable media.**
4. **Person 4 makes the entire pipeline durable, secure, measurable, and usable as a product.**

That division is technically accurate, presentation-friendly, and supported by explicit artifacts at every integration boundary.
