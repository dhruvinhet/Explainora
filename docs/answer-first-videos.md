# Answer-first videos

`VIDEO_PIPELINE=answer` (default). `VIDEO_PIPELINE=legacy` restores the previous
director/visual-planner pipeline without a code change.

1. **Answer.** `answer_writer.py` drafts the best written answer for the audience
   (direct answer, steps, a worked example with real numbers, an analogy, key
   terms, takeaways), then a critic pass revises it. Every calculation the critic
   lists is re-computed deterministically; a wrong one is rejected. The answer is
   stored on the job (`video_jobs.script`) and in the video manifest.
2. **Storyboard.** `storyboard.py` turns the answer into scenes, one idea each, with
   a diagram from the template library (`diagram_templates.py`: process,
   comparison, parts, cycle, chart, timeline, keyterm/formula, stat). Labels are
   marked in the narration and must be said; up to two repair rounds fix
   problems, then deterministic repair (trim unsaid items, or a key-idea card).
   Every fallback or unsaid label is reported as a quality warning
   (`fallback_visual`, `visual_not_narrated`).
3. **Timing.** Word times come from Kokoro's own phoneme durations; if a narrator
   cannot report them, Whisper forced alignment, and as a last resort an even
   spread. Each diagram element appears when its label is said. The same word
   times and caption line breaks drive burnt-in captions and player captions.
4. **Progressive.** The answer shows in Studio within seconds, then the script;
   each finished scene appears as soon as it is rendered.
5. **Script review (optional).** With "Review the script first", the render waits
   up to `REVIEW_WAIT_SECONDS` (default 600 s = 10 min) for approval (with
   title/narration edits) and then continues on its own. Off by default.
6. **Scene redo quota.** "Explain this part simpler" re-renders one scene and swaps
   it into the video. Limit: **3 redos per video** (failed redos do not count),
   **one at a time per user**, and at most `SCENE_REDO_RATE_LIMIT` (6) requests
   per hour. A redo uses **no video credit**: it costs one LLM call and one scene
   render. Enforced in the database (`create_scene_redo`).
7. **Questions.** "Ask about this scene" opens Eko with the scene's narration and
   the written answer as context (`SCENE_ASK_RATE_LIMIT`, 30 per hour).
8. **Feedback.** Thumbs up/down plus an optional "what was unclear?" note per
   viewer and video (`video_feedback`). Admins (`ADMIN_USER_IDS`) see it at
   `/app/admin/feedback`.

Migration: `supabase/migrations/20261211000000_answer_first_videos.sql`
(additive; apply before deploying this code, because job status reads the new
`script`/`script_review` columns).
