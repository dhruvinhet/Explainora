# Explainora: diagnosed issues, ranked by impact on the final demo

## How this was diagnosed

**Where it ran.** The project ran locally on a Linux box in no-Supabase local mode: `SUPABASE_URL` and `SUPABASE_SECRET_KEY` were left blank, `JOB_EXECUTION_MODE=inline`, and `APP_ENV=development`. It used the `.env` shipped with the copy. No key value was printed or written anywhere.

**What the baseline covers.** Run `bench/baseline_suite.sh` (raw output is in `bench/baseline*.jsonl`). It runs 6 jobs:

| Label | Mode | Target length |
|---|---|---|
| sky | stream | 30 s |
| binary search | batch | 45 s |
| vaccines | stream | 30 s |
| photosynthesis | stream | 60 s |
| TCP document upload | stream | 40 s |
| sky | stream | 120 s |

There was also one cancel-at-12 s test. Frames were taken with ffmpeg at 80% of each scene and inspected (`bench/frames/`).

**Not exercised.** Supabase (the durable queue, RPCs, RLS and quota), `worker.py` against a real database, Cloudflare, and Oracle. There is no access to them, and Docker and the Supabase CLI are not available on the box.

Each issue has the same fields: **Symptom**, **Evidence**, **Root cause**, **Fix (one mechanism)**, **Why this fix and not another**, and **Risk**.

---

## 1. Every job fails in 0.6 s with the shipped `.env` (director provider has no billing)

**Symptom.** `POST /api/videos` returns 202, then the job fails almost at once.

**Evidence.** Run with `DIRECTOR_PROVIDER=cerebras`, all 4 Cerebras keys return HTTP 402 "Payment required" for `gpt-oss-120b` and `qwen-3.8-27b`. The probe is `bench/provider_probe.py`; it prints status codes only. Groq (8 keys) and OpenRouter work. NVIDIA returns 410.

**Root cause.**
- The director had exactly one provider.
- `_call_json` retried that same provider 3 times on a non-retryable account error, then failed the job.
- Groq is only a partial director. Its 8k TPM cap leaves about 2–3.5k completion tokens. After the token-estimate fix (issue 5) that is enough for a 30–60 s topic plan (sky30 on Groq: plan in 5.3 s, done in 26.9 s, error +0.21 s). It is **not** enough for a document upload: tcpdoc40 on Groq truncated with `finish_reason=length` 3 times.

**Fix.** Use an ordered provider chain for the director.
- `DIRECTOR_PROVIDER` accepts a list, for example `openrouter,cerebras`.
- `DIRECTOR_FALLBACK_PROVIDERS` (default `openrouter,cerebras,groq`) adds keyed fallbacks implicitly. Groq comes last: it can always plan a short topic.
- An account error (401, 402, 403, 404 or 410, or "payment required") moves the same attempt to the next provider.
- The failed provider is skipped for `DIRECTOR_PROVIDER_COOLDOWN_SECONDS` (900).
- Content errors such as truncation or invalid JSON still retry with feedback.
- OpenRouter requests `provider.sort=throughput`. A measured 1k-token completion ran at 951 tok/s routed to Cerebras hardware, against 165 tok/s on the default route. It costs about $0.0008 per 1k tokens, against $0.0003.

**Why this fix.** Editing `.env` alone would fix this box but not the next billing lapse in production. A generic "retry everything" would triple latency on real outages.

**Risk.** Low. Fallbacks need their own key, and `DIRECTOR_FALLBACK_PROVIDERS=none` restores strict single-provider behaviour.

## 2. The per-scene word gate fails valid plans (both document upload and the 120 s run failed)

**Symptom.** The jobs fail before TTS with "Scene 2 narration has 41 words; its hard required range is 33-39" (tcpdoc40) or "Scene 4 … 63 words; 49-57" (sky120).

**Evidence.** 2 of 6 baseline jobs failed this way. Each also spent several repair calls first.

**Root cause.**
- Every scene had to be within ±8–10% of an *even* share of the total words.
- The compiler already allocates each scene's slot from that scene's predicted speech, so a long scene simply gets a longer slot. The per-scene ±8% rule therefore guards nothing about duration.
- Repair outputs were also validated per beat (±1 word), which forced more retries.

**Fix.**
- The per-scene range becomes a pacing gate of ±30% of the scene's share (`SCENE_WORD_TOLERANCE`), used to select scenes for repair and for the final check.
- The total-word ratio stays the duration contract, but it was tightened from 0.88–1.15 to **0.93–1.10** (`narration_compiler` default; his `.env` overrides it and must be changed). Evidence: sky120 passed at 0.90 of its word target, every scene hit the 1.15 rate clamp, and the video came out at 112.4 s (−7.6 s). With 0.93–1.10 the same run ended at 118.2 s (−1.8 s). The TTS fit (issue 4) can absorb about ±10% of rate, so the word window must sit inside that.
- Exact per-beat word checks on repair output are removed.
- TTS duration fitting (issue 4) absorbs the residual.

**Why this fix.** Better prompting cannot make an LLM hit ±1 word reliably. Removing the gate entirely would allow a collapsed 10-word scene.

**Risk.** Low. Scene lengths can now differ more from each other, but each scene's visual time matches its own speech.

## 3. Job state is not owned: inline jobs can run twice, and completed jobs keep stale errors

**Symptom.** In production with Supabase and `JOB_EXECUTION_MODE=inline` (the default), a running `worker.py` could claim and re-render a job the web process was already rendering. A completed job could still show an earlier attempt's `error_message`.

**Evidence (code).**
- The inline path inserted the row as `queued` and rendered it in a web thread, without claiming it.
- `claim_video_job` (SKIP LOCKED) in the worker therefore saw it as free.
- `update_job` wrote `str(None)`, so the string "None", into `error_message`, and never cleared it on completion.
- The worker and the inline thread each had their own heartbeat and cancel-watch code: two mechanisms for one job lifecycle.

**Root cause.** There was no ownership step on the inline path, and the execution path was duplicated.

**Fix.**
- `claim_specific_job` does a conditional `queued` → `running` update that sets `locked_by`, `heartbeat_at` and `started_at`.
- If inline cannot claim the row, it answers 202 `queued` and leaves the row to the worker.
- Inline and worker both run the job through one `run_owned_job` (heartbeat, durable-cancel watch, failure recording, cleanup).
- Completion clears `error_message` and `error_code`.

**Why this fix.** A process-local lock would not stop a second server or worker, and making inline mode "queue only" would change his deployment.

**Risk.** Medium-low. This could not be run against real Supabase; it is unit-tested with a fake client. It needs no migration, because it uses existing columns.

## 4. Videos overshoot the requested length (60 s → 67.3 s)

**Symptom.** photo60 ended at 67.3 s, and sky30 and vaccine30 at about 31.6–31.9 s.

**Root cause.**
- The narration was synthesised once.
- If it came out longer than budget, the only tool was padding, which cannot shorten it.
- Piper's real duration also varies by about ±3% per take, because it is stochastic.

**Fix (one mechanism, all three TTS paths: stream, batch and emergency).** `tts_engine.synthesize_to_duration` measures the natural take. Only if the take misses the scene's spoken budget does it re-voice it with a bounded Piper `length_scale` change (0.85–1.15× the normal rate). It uses a secant step on the measured durations, with at most 3 takes of about 0.8 s each, run in the TTS pool ahead of rendering.
- Every word is kept and pitch is unchanged; this is not an `atempo` time-stretch.
- Calibration still learns from the normal-rate take.
- `MAX_SCENE_BOUNDARY_PAUSE_SECONDS` still fills a short take.

**Why this fix.**
- An LLM rewrite costs calls and seconds and is still imprecise.
- `atempo` stretching sounds artificial, which is why the codebase banned it.
- Truncating loses content.

**Risk.** Low. Speech rate can change by up to ±15% in a scene that was badly mis-budgeted.

## 5. Planning took 10–43 s before the first scene could start

**Evidence.** In sky30, the time to first scene was 51.9 s:
- The director made 6 calls on the slow default OpenRouter route.
- A "pedagogical review" ran because narration contained common words such as *causes*, *better* or *increases*. Its result still had a defect, so it retried twice more (about 21 s + 4 s + 2.5 s), and the local repair was used anyway.
- In vaccine30, visual calls waited about 65 s in total for Groq key capacity.

**Root causes.**
1. The OpenRouter routing was slow (see issue 1).
2. The review was triggered by keywords and retried up to 3 times.
3. `estimate_message_tokens` used chars/3, which is about 1.65× the real prompt tokens (measured from logged requests). Each Groq key therefore looked full after one call and scenes waited for capacity.
4. The visual quality gate required presentation words ("B-cell **icon**", "half **shading**") to appear as visible text. That forced planner retries.

**Fixes.**
- The accuracy and speakability rules move into `DIRECTOR_SYSTEM_PROMPT`, so the single main call obeys them. The keyword triggers are removed.
- The review runs only for structural or conceptual defects, with 1 attempt, then the deterministic repair.
- The estimate becomes chars/3.6 (`TOKEN_ESTIMATE_CHARS_PER_TOKEN`).
- Presentation words are ignored when matching required entities.

**Why this fix.** Disabling the review would drop the misconception check. Raising the pool limits would just produce 429s from Groq.

**Risk.** Low-medium. A small number of borderline scripts now skip a review call.

## 6. Shapes hide the content they should frame (e.g. the sky video's key scene is an empty blue oval)

**Evidence.** In sky30 scene 3, a large `sky_ellipse` (layer 2) covers 5 arrows (layer 1); only the ellipse, an eye icon and a corner label are visible. Before/after: `bench/frames/sky30_scene3_paint_order_before_after.png`.

**Root cause.**
- The renderer paints by `layer` only.
- The only occlusion repair handled icons.
- The occlusion QA check skipped lines and arrows on layer ≤1 by design.

**Fix.** One paint-order rule in `freeform_repair`: an opaque filled shape that covers most of a smaller element painted before it moves underneath it. Text is never an occluder. Animation indices are remapped.

**Why this fix.** A prompt-only fix is ignored part of the time. The renderer has no z-buffer.

**Risk.** Low. An intentional "mask" shape would now sit underneath; that is rare in LLM output.

## 7. Invisible connectors and emoji "tofu" boxes

**Evidence.**
- sky30 scene 1 has a `#FFFFFF` line on the light editorial theme.
- photo60 scene 3 renders "Light", "Water" and "O2 Release" each followed by an empty box, and a globe emoji is drawn as a box.

**Root cause.**
- The final contrast pass covered text and filled shapes, not lines or arrows.
- The render fonts have no emoji glyphs.

**Fix.**
- Lines and arrows join the final contrast pass in `graphics_style`.
- Pictographs are stripped in the single text sanitizer, and the planner prompt says to use icon elements instead.

**Risk.** Low.

## 8. Cancel does not stop a streaming job

**Evidence.** Job `2020229d6de5` was canceled at 12 s. Its status flipped, but the pipeline kept making every visual LLM call and encoded the full `final.mp4`.

**Root cause.** The batch runner checked cancellation between stages; `run_streaming_pipeline` never did.

**Fix.**
- A `cancel_check` runs after planning, before each scene's TTS and visual work, and before the emergency renderer.
- The LLM boundary is the one place every paid call passes through. `pooled_create` checks an app-installed cancel hook before every attempt and in 0.5 s slices while it waits for Groq capacity. Evidence for needing this: after the first fix, a cancel at 12.6 s still produced two visual calls at 53 s and 56 s that had been queued behind Groq TPM.
- A cancel that surfaces wrapped by the director's retries ("Director failed after N attempts") is recorded as canceled, not failed.

**Risk.** Low.

## 9. A forgot-password request returns HTTP 500 in inline mode

**Root cause.** The handler referenced an undefined variable `job` when Supabase is enabled and `JOB_EXECUTION_MODE` is not `queue` (the shipped default is `inline`).

**Fix.** Always audit and rate-limit when Supabase is enabled.

## 10. Run logs store 8 characters of every API key

**Root cause.** `key_prefix=entry.key[:8]` appeared in the run logs, the `/api/keys` diagnostics and the console. For Groq that is `gsk_` plus 4 secret characters.

**Fix.** Use a stable `k_<sha256[:10]>` fingerprint everywhere.

## 11. Not fixed, documented only

- **Disk growth.** Each job leaves about 5–10 MB in `work/`, 2–3 MB in `outputs/` and 0.3–0.7 MB in `logs/runs/`. Nothing removes them. Recommendation: a cron on Oracle, e.g. `find work outputs -mindepth 1 -maxdepth 1 -mtime +3 -exec rm -rf {} +`. This was not automated, because outputs may be the user's only copy when Supabase storage upload is off.
- **Test hermeticity.** 3 tests fail on Linux unless `FFMPEG_BIN`, `FFPROBE_BIN` and `PIPER_*` are overridden, because `.env` hard-codes Windows `.exe` paths. Production on Oracle must set Linux paths (see `FIX_REPORT.md`).
- **Label collisions.** The planner sometimes places a label across a shape (e.g. vaccine "Spike protein fragment" over the virus circle). The existing collision repair moves text only when boxes overlap other text. Not changed, to avoid a third layout mechanism before the review.
- **Acronym-heavy narration.** tcpdoc40 ran +3.3 s: Piper voices "SYN-ACK", "TCP" etc. slower than the words-per-second model predicts, and every scene hit the 0.85 rate clamp. A pronunciation-aware word count would fix it; not done.

## 12. Small, sparse compositions (most scenes use 30–50% of the frame)

**Evidence.** Contact sheets `bench/frames/7377bedd32f4_sheet.jpg`, `83e6b64d18c6_sheet.jpg`, `bb87e046f185_sheet.jpg`: content sits in the middle third with large empty margins and small labels.

**Root cause.** Two framing mechanisms, neither effective:
- `_compute_layout_transform` enlarged a plan only if it spanned under 45% of the frame, and capped at 1.18×.
- `_foreground_autoframe` (gated by `FOREGROUND_AUTOFRAME_ENABLED`) could never run: plans with a background element take the fixed-coordinate path, and it returned early for plans without one. It was dead code.

**Fix (one rule).** The dead pass is removed. The layout transform fits every composition to the safe area, capped by `FOREGROUND_MAX_SCALE_BOOST` (default 1.5, hard cap 1.6). The scale is uniform, so relative positions and the paint order are unchanged.

**Why this fix.** Asking the planner for bigger layouts is ignored part of the time; fixing it once at layout time covers every scene.

**Risk.** Low-medium. Text grows with the scale; it is bounded by the safe area so nothing leaves the frame.

## 13. OpenRouter credits ran out during testing; overflow and Groq interplay

**Evidence.** The OpenRouter key is on a $0-credit account (about $0.12 of usage). Mid-testing it began returning 402 "would exceed your available credits given your current in-flight requests". Cerebras has returned 402 throughout.

**Root cause / findings.**
- Back-to-back jobs exhaust Groq's 8k TPM per key. vaccine30 stalled about 46 s waiting for capacity.
- The fix is one overflow rule in the pool: if the next Groq slot is more than `CAPACITY_OVERFLOW_AFTER_SECONDS` (3) away, the call goes to `CAPACITY_OVERFLOW_PROVIDER` (openrouter).
- If the overflow provider has an account error, overflow is disabled for the cooldown and the call waits for Groq instead of failing.
- Bug found in the after-run: an overflowed director call inherited Groq's TPM-fitted `max_tokens` (2091) and truncated. It now gets its real budget.

**Action for the demo.** Add credit to OpenRouter (about $5 covers hundreds of 30–60 s videos at about $0.01–0.04 each) or Cerebras. Without one of them, short topics still work on Groq, but **document upload will fail**.

## 14. Translucent overlays turned opaque when animated (empty colored panels)

**Evidence.** In sky30 scene 3 (after the fixes above), two full-height "sky" panels at opacity 0.6 were rendered fully opaque (pixel `#9FC8FE` = the panel fill) and hid both suns and their light paths. Before/after: `bench/frames/sky30_scene3_opacity_before_after.png`.

**Root cause.** `animated_scene.element_attrs_progress` injects `opacity` for fade, pop and pulse, and `_patch_element_in_svg` strips the element's own `opacity` first. The animation ended at 1.0, so every translucent element appeared at full opacity once animated.

**Fix.** The injected opacity is multiplied by the element's own opacity. Icons are excluded, because their opacity lives on the wrapper group.

**Why this fix.** The paint-order rule (issue 6) deliberately skips translucent shapes, since they are meant to be seen through. The renderer was what broke that.

**Risk.** Low. Opaque elements are unchanged.
