# Huse/Explainora code and system interview workbook

Use with `HUSE_FORENSIC_INTERVIEW_REPORT.md`. References are repository-relative and line numbers come from the 30 September 2026 checkout. “My contribution” remains **UNKNOWN FROM CURRENT REPOSITORY** until the student fills it in.

## 40 code targets: what to understand and what the interviewer may ask

For every row, explain the input, output, caller, callee, and failure path aloud. Complexity is for local logic only; external network, TTS, rasterization, and FFmpeg dominate wall time where noted. `n` usually means scenes, `e` elements, `b` beats, `f` rendered frames, and `s` segment bytes.

| # | File:function | You must understand; likely code question and answer |
|---:|---|---|
| 1 | `frontend/src/routes/Home/components/Composer.tsx:165 generate` | Builds a `GenerationInput` and navigates with returned ID. Q: What if prompt missing? A: UI error/focus; API validates again. |
| 2 | `frontend/src/lib/api.ts:66 apiRequest` | Adds bearer token, parses JSON/text, throws `ApiError`. Q: Why centralize it? A: Consistent auth/errors; expired token remains a 401 path. |
| 3 | `frontend/src/lib/api.ts:178 startGeneration` | Uses JSON or `FormData`, explicitly sets streaming mode. Q: Why avoid JSON content type for FormData? A: Browser must supply multipart boundary. |
| 4 | `frontend/src/lib/api.ts:203 subscribeJob` | Polls status every second until terminal. Q: Bottleneck? A: O(active jobs × seconds) HTTP polls. |
| 5 | `frontend/src/routes/Production/BufferedScenePlayer.tsx:23 BufferedScenePlayer` | Sorts scenes, caches URLs, preloads next in second `<video>`. Q: Out-of-order completion? A: contiguous `readyCount` delays holes. |
| 6 | `frontend/src/lib/supabase.ts` | Initializes browser Supabase and session token. Q: Where is the service secret? A: Server only; browser uses publishable key. |
| 7 | `app.py:1799 create_video` | Auth, readiness, rate/quota, parse, persist, queue. Q: Missing prompt? A: 400; missing provider? 503. |
| 8 | `app.py:1430 _extract_document_text` | Text/PDF/DOCX/PPTX extraction. Q: Parser failure? A: Logs and returns empty string; grounding can be lost. |
| 9 | `app.py:2234 job_status` | Merges DB authoritative status and signs media. Q: Why DB over memory in queue mode? A: Web/worker are separate processes. |
| 10 | `app.py:1968 _run_streaming_video_job` | Wrapper for pipeline, outputs, manifest, upload. Q: What marks success? A: Final media/evaluation and `complete_video`, then completed status. |
| 11 | `app.py:1230 _run_video_job` | Batch path. Q: Is it main React path? A: No; client requests streaming; batch still supported. |
| 12 | `app.py:324 _authorized_job` | Checks bearer identity and ownership. Q: Why 404 on unauthorized job? A: Avoid disclosing existence. |
| 13 | `app.py:333 _signed_media_url` | HMAC path+expiry. Q: Replay window? A: Valid until expiry, default 900 seconds. |
| 14 | `worker.py:141 run_once` | Claim, heartbeat, source hydration, route job. Q: Crash? A: Stale recovery exists; verify lock timeout and artifacts. |
| 15 | `supabase_store.py:298 create_job` | RPC atomically reserves quota/job. Q: Why database RPC? A: Concurrent requests must not overrun quota. |
| 16 | `supabase_store.py:432 complete_video` | Uploads final assets, writes video rows. Q: Upload failure? A: Required video/manifest failure raises and job is not completed. |
| 17 | `supabase_store.py:582 claim_job` | Claims one durable queued row. Q: Race? A: Must be handled atomically in SQL RPC, inspect migration. |
| 18 | `director.py:2765 create_video_plan` | Scope, beats, validation, duration/fact repairs. Q: Failure on short narration? A: Preflight rejects before TTS. |
| 19 | `director.py:1247 _call_json` | Provider call, extract/validate JSON. Q: Timeout? A: Retry/failover behavior is bounded; inspect run log. |
| 20 | `director.py:2428 _hierarchical_director_plan` | Long form outline plus scene batches. Q: Why? A: Bounded completion and token windows. |
| 21 | `narration_compiler.py:106 compile_duration_first_plan` | Selects paired beats and assigns targets. Q: Complexity? A: O(total beats + scene sorting of optional beats), plus estimator work. |
| 22 | `duration_calibrator.py:195 estimate_words` | Maps duration to words using voice profile/samples. Q: Cold start? A: Voice-specific fallback until sufficient samples. |
| 23 | `llm_provider.py:95 get_llm_config` | Role provider/model/env selection. Q: Is Groq fixed? A: No; env/key based. |
| 24 | `llm_provider.py:265 pooled_create` | Rate/key aware provider call. Q: Why key pool? A: Limit/failover management; not infinite free throughput. |
| 25 | `api_key_pool.py:210 APIKeyPool` | Tracks reservations/cooldowns. Q: Concurrency bug risk? A: Atomic reserve/release and provider limits. |
| 26 | `segment_pipeline.py:1192 run_streaming_pipeline` | Creates plan, TTS pool, scene workers, ordered result. Q: Time model? A: Planning plus slowest parallel scene wave and final upload/concat. |
| 27 | `segment_pipeline.py:357 _build_segment` | TTS, visual, repairs, SVG, animation/static, encode. Q: What if planner fails? A: Semantic fallback, then emergency scene if whole build fails. |
| 28 | `segment_pipeline.py:239 _build_emergency_segment` | Local safety renderer. Q: Purpose? A: Keep a scene after remote/normal path fails; both failing fails job. |
| 29 | `visual_engine.py:1928 create_visual_plan` | Hybrid LLM visual JSON and retries. Q: Is semantic storyboard required? A: Only in explicit semantic mode. |
| 30 | `visual_engine.py:2849 normalize_visual_plan` | Sanitizes geometry/elements. Q: Why after model output? A: Model output is untrusted and may exceed canvas/type limits. |
| 31 | `visual_engine.py:3500 render_visual_plan` | Converts plan to SVG, resolves icons. Q: Failure? A: Scene builder has semantic fallback; icon may use monogram. |
| 32 | `storyboard_engine.py:413 build_storyboard_scene` | Structured storyboard → elements. Q: Tradeoff? A: Reliable layout but less free-form control. |
| 33 | `diagram_engine.py:264 build_diagram_scene` | Nodes/edges → deterministic diagram. Q: Algorithm? A: layer assignment/order/geometry; suitability gate matters. |
| 34 | `continuity_engine.py:354 reconcile_visual_plan` | Carries semantic objects/geometry across scenes. Q: Failure? A: False match creates artifacts; quality gate can roll back continuity. |
| 35 | `freeform_repair.py:1409 repair_freeform_plan` | Conservative layout/contrast/collision repair. Q: Why conservative? A: Blindly replacing all art can lose meaning. |
| 36 | `visual_quality.py:388 CandidateRegistry` | Scores/chooses visual candidates. Q: Data structure? A: list of candidates, bounded small count; O(k × evaluation). |
| 37 | `animated_scene.py:774 render_animated_segment` | SVG frame patches, rasterize, FFmpeg encode/mux. Q: Complexity? A: O(f × SVG render cost), plus video encode. |
| 38 | `tts_engine.py:426 synthesize` | Normalizes and runs local voice backend. Q: Missing binary/model? A: explicit Piper errors; auto can use eSpeak. |
| 39 | `fast_render.py:211 render_scene_video_fast` | Still PNG + WAV → H.264/AAC. Q: Why measure WAV first? A: Scene video must cover speech. |
| 40 | `incremental_video_assembler.py:66 add_scene` | Pending map orders parallel output; rebuilds atomic stream. Q: Complexity? A: O(n) map/list bookkeeping; repeated full copies yield O(n² × average segment bytes) total. |

### Top 30 direct code questions, with answers

1. **What starts a job?** `POST /api/videos` from `startGeneration`; 202 returns ID.
2. **Why is the UI limit 500 while API default is 4,000 characters?** UI is narrower; API allows other clients. Confirm whether that mismatch is intended.
3. **What happens when `document` is absent?** Empty source text; generation continues from prompt.
4. **What if extraction returns no text?** It logs failure and continues; source grounding is absent.
5. **Where is auth enforced?** API boundary and ownership checks; Supabase Auth when configured.
6. **Why atomic quota RPC?** Two requests can otherwise both pass a read-before-write limit check.
7. **How does queue mode dispatch?** Worker claims the row; web returns immediately.
8. **Why not trust `_jobs` in production?** It is per-process memory; Supabase is shared.
9. **What is a director plan?** Scoped lesson strategy, scenes, narration beats, visual actions, semantic contracts.
10. **What are paired beats?** One teaching unit contains both speech and matching visual action.
11. **Why preflight duration?** Prevent rendering a script too short/long for requested length.
12. **Does the system promise exact seconds?** No; actual speech and capped padding control length.
13. **When is hierarchical planning used?** Long scene/duration threshold in `director.py:1774-1794`.
14. **What models are used?** Configurable by role/provider; no fixed live model can be proved.
15. **What is hybrid visual mode?** Rich element plan by default, optional storyboard compilation for suitable structured scenes.
16. **Why a fallback visual plan?** A failed LLM should not necessarily erase the whole scene.
17. **Why continuity?** Persist the same semantic object between scenes when appropriate.
18. **Why can continuity be rolled back?** Carrying an object can hurt visual quality.
19. **Where is SVG made?** `visual_engine.render_visual_plan`.
20. **Where are icons sourced?** Iconify with cache/validation; monogram fallback.
21. **How is audio made?** Local Piper in production; eSpeak option in local auto mode.
22. **How are word timestamps used?** Optional background alignment for animation anchors.
23. **What if word timestamps fail?** Animation uses narration-relative timing.
24. **What if animation fails?** Static scene rendering is attempted.
25. **How is audio truncation detected?** Probe segment audio vs WAV; re-render if segment is too short.
26. **How are out-of-order scenes handled?** Pending dictionary keyed by scene ID, contiguous flush.
27. **Why atomic `stream.mp4` replacement?** Prevent a browser reading a half-written file.
28. **What is the current frontend player?** Two `<video>` elements switching through per-scene MP4s.
29. **What if final Storage upload fails?** It raises, so the job is not marked complete.
30. **Which paths are old?** `/generate` is disabled in production; batch and older HTML stream player still exist.

## Top 50 technical questions, grouped by interview stage

These are the fifty high-value questions to practice. The short answer is the core; expand with the report's file evidence.

### Stage 1 — project overview

1. **What problem does it solve?** Turns a topic into a short, audience-aware teaching video.
2. **Who uses it?** Intended learners and explainers; actual adoption is unknown.
3. **What does a request contain?** Prompt, duration, audience, style, optional document; API has more optional switches.
4. **What is produced?** Scene assets, playable segments, final MP4, manifest, evaluation.

### Stage 2 — architecture

5. **Why React and Flask?** Browser UI and Python media/LLM orchestration; author rationale is unknown.
6. **Why a separate worker?** Long generation work should not hold a web request.
7. **Why Supabase?** Shared durable Auth/jobs/assets in production.
8. **What is the source of truth for job status?** DB in queue mode; in-memory state only for local/temporary use.
9. **Does the app use agents?** Fixed director/planner roles; no verified autonomous agent loop.

### Stage 3 — code

10. **What does `create_video` validate?** Auth, LLM readiness, rate/quota, prompt, duration, document.
11. **How does worker select a job?** `claim_job` RPC, then hydrate/run.
12. **What does `create_video_plan` return?** Validated lesson scenes and contracts.
13. **Why compile beats locally?** Keep selected spoken and visual units synchronized.
14. **How is a visual plan made?** LLM JSON with hybrid element/storyboard paths, local repair/fallback.
15. **What does continuity reconciliation do?** Reuses prior semantic identities and geometry where safe.
16. **What does animation render?** Sampled SVG frames encoded with WAV into scene MP4.
17. **What does assembler buffer?** Completed scenes that arrive after a missing earlier scene.

### Stage 4 — algorithms and AI/ML

18. **How is scene count chosen?** Duration-derived target with min/max and capacity checks in director.
19. **How are optional beats selected?** Required beats first, optional beats by priority under target.
20. **What if LLM emits malformed JSON?** Parse/repair/retry/fallback, depending on stage.
21. **Is the model trained here?** No evidence of training; APIs and pretrained voice are used.
22. **What limits factual numbers?** Source-authorized quantity contract and bounded repair; not a universal fact guarantee.
23. **What is prompt injection risk?** Uploaded source can contain instructions that try to override planning.
24. **How is visual quality judged?** Heuristic semantic/geometry gates and candidate scoring.

### Stage 5 — APIs and concurrency

25. **Why return 202?** Generation continues asynchronously.
26. **How does frontend get progress?** One-second polling of job status; Socket.IO exists for legacy stream UI.
27. **Why overlapping TTS/visual planning?** Independent work hides latency.
28. **What if scene 3 finishes before 2?** It waits in a pending map; ordered playback needs a contiguous prefix.
29. **What caps concurrency?** Worker counts, provider key pool, TTS pool, quota admission.
30. **Is cancellation immediate?** No; it is cooperative and may wait for in-flight work.

### Stage 6 — debugging and performance

31. **Where do you start on failed job?** Job row/status, worker log, per-run JSONL, evaluation JSON.
32. **How to diagnose an empty video?** Confirm director plan, scene files, FFprobe output, final concat.
33. **How to diagnose silent audio?** Inspect raw/padded WAV, segment audio mapping, FFmpeg stderr.
34. **Why can timing drift?** Voice rate estimate and encoder/FPS differences; actual WAV is measured.
35. **What dominates latency?** Remote LLM calls, Piper startup, SVG frames, FFmpeg, Storage upload.
36. **What is assembler cost?** Rebuilds all completed segments after each append; quadratic copied bytes.
37. **How would you benchmark?** Controlled prompt/duration, stage timings, p50/p95, memory, bytes, output quality.
38. **What optimization is already present?** Parallel scene workers and TTS pool, frame reuse, fast concat-copy.

### Stage 7 — security and deployment

39. **How are keys protected?** Server env, never browser service secret; confirm tracked-secret scan.
40. **How are media URLs protected?** HMAC expiry locally and signed private Storage URLs after upload.
41. **Is file upload fully safe?** Bounded bytes and suffix allowlist, but parser resource and grounding failure risks remain.
42. **Is command injection present?** Reviewed subprocess calls use argument arrays; other input/FFmpeg filter risks still need testing.
43. **What does Docker ship?** Built React app, Python runtime, FFmpeg, Piper voice, web/worker roles.
44. **What migrations matter?** Quota RPC, RLS, queue/heartbeat, storage policies.
45. **Is billing real?** No; checkout returns 503 pending secure provider integration.

### Stage 8 — adversarial system design

46. **What if Supabase is down during admission?** Fail closed with service error; do not take a local-only production job.
47. **What if worker dies after claim?** Stale-job recovery exists; inspect idempotency and partial artifacts before retry.
48. **How would you scale to 1,000 jobs?** Durable queue, bounded per-host CPU/memory, object storage, idempotency, metrics, autoscaling; current capacity unknown.
49. **How would you guarantee source faithfulness?** Add source citations/evidence matching and reject empty extraction; current heuristic checks do not prove truth.
50. **What personal contribution did you make?** **UNKNOWN FROM CURRENT REPOSITORY**; answer only from your own verified work.

## Top 20 dangerous follow-ups and safe responses

1. **“Show your Gemini client.”** There is no current Gemini client; do not claim one.
2. **“Which model is live right now?”** Environment dependent; no live configuration proof.
3. **“Where are your trained weights?”** No custom training visible.
4. **“Which agent chooses tools?”** Fixed orchestration roles, not autonomous agents.
5. **“Did you build all this alone?”** Ownership cannot be derived; name only your own work.
6. **“When did the change happen?”** One visible Git commit; no reliable chronology.
7. **“Why exactly did you switch?”** Give code-supported engineering pressures and label motivation as inference.
8. **“Does every video hit exact duration?”** No; target/preflight and audio-length invariant, not exact guarantee.
9. **“Is every claim fact-checked?”** No; quantitative/source checks are bounded, not full verification.
10. **“Does the production React app play `stream.mp4`?”** It buffers scene MP4s; backend also builds `stream.mp4`.
11. **“Does upload support DOCX in Docker?”** Parser import is optional and absent from visible lock list; verify built image.
12. **“Can a PDF be scanned?”** Text extraction may be empty; OCR is not shown.
13. **“What is your p95 latency?”** Unknown; instrument a representative run.
14. **“How many concurrent users?”** Unknown from tests; queue/admission structure is not a load benchmark.
15. **“How do payments work?”** Secure checkout is not configured.
16. **“Can a cancel stop FFmpeg instantly?”** Cancellation is cooperative; in-flight subprocess may continue.
17. **“Does fallback always preserve quality?”** No; it preserves renderability, may simplify visual meaning.
18. **“What happens if source text is malicious?”** Prompt injection remains a risk; source is not a trusted instruction.
19. **“Why is the repo called Huse?”** Product names differ; confirm naming history personally.
20. **“Are old README notes accurate?”** Some conflict with code; cite the executing path instead.

## Twelve-stage mock interview, easy to hard

**1 Overview.** Q: Explain the product in one sentence. A: It generates an audience-aware narrated teaching video from a topic and optional document. Q: Name uncertainty? A: Repo uses Explainora/PencilVid/Simi; Huse relationship needs confirmation.

**2 Architecture.** Q: Walk the request. A: React → Flask validation → Supabase queued job → worker → director → scene TTS/visual/render → MP4/Storage → status/player. Q: Why queue? A: Render work is long and must survive beyond HTTP request.

**3 Code.** Q: Why does `compile_duration_first_plan` build both narration and visual prompt? A: It removes/keeps paired beats together. Q: Why `visual_future`? A: Remote visual planning overlaps local TTS.

**4 Algorithms.** Q: Why pending dictionary in assembler? A: Parallel scenes finish out of order, but video must have scene IDs 1,2,3. Q: Complexity of repeated rebuild? A: O(n²) aggregate data copies for equal clips.

**5 AI/ML.** Q: Is the LLM an agent? A: Prompted fixed role, no autonomous tool policy. Q: Can it hallucinate? A: Yes; source and quantity checks reduce a subset of risks.

**6 APIs.** Q: Why 202 and polling? A: Work is asynchronous; client polls durable status. Q: How protect another user's job? A: authenticate plus `owns_job`, 404 if not owned.

**7 Debugging.** Q: A finished MP4 cuts off speech. A: Compare WAV/segment with ffprobe, examine audio-length invariant, frame rate/concat. Q: A document-grounded video invents facts. A: Check extracted text length and prompt payload; empty parse can silently proceed.

**8 Performance.** Q: Animation takes 4× longer. A: Count unique SVG frames and rasterization time; lower FPS or simplify camera/animations after quality review. Q: Why does live stream get slower as scenes finish? A: Full prefix is rebuilt each append.

**9 Security.** Q: Can a user run shell code through topic text? A: Reviewed media/document subprocess calls use arrays; still test SVG/filter and resource limits. Q: What about source prompt injection? A: It is untrusted content; current prompts alone are not a security boundary.

**10 System design.** Q: Two web instances and one worker: where is state? A: Supabase job rows and shared volumes/Storage; process memory is not authoritative. Q: How recover worker crash? A: heartbeat plus stale claim recovery, with idempotency review.

**11 DSA.** Q: Make finished scenes playable in order. A: `pending[id]`, `next_expected`, flush while key exists; O(n) average map work and O(n) memory. Q: Longest contiguous prefix? A: Same invariant.

**12 Adversarial.** Q: Show evidence you personally built the director. A: Cannot infer personal ownership from repo; cite own commits/design notes if available. Q: Why trust quality gate? A: It is a heuristic, so benchmark false accepts/rejects against labeled examples. Q: What would make you reject a release? A: Unmeasured live failures, silent source extraction, broken audio invariant, auth/media leak, or missing migration.
