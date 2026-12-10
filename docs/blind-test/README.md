# Blind test: Explainora video vs. a written chatbot answer

Goal: find out, without bias, whether an Explainora video explains a question
better than a good written answer (for example ChatGPT's). No results are
included here; fill the scoring form with real ratings only.

## What you need

- The 10 questions in `questions.md`.
- For each question: one Explainora video (made with the default settings,
  60–120 s) and one written answer from a chatbot, generated on the same day
  with the question pasted exactly as written.
- 5–10 raters who did not make the videos. Ideally they match each question's
  audience (e.g. a school student for the school-level questions).
- A copy of `scoring-form.csv` (spreadsheet) or `scoring-form.md` (paper) per rater.

## Blinding

1. For every question, the organiser flips a coin to decide whether the
   video or the text is shown as "A". Record this in a separate key file
   that raters never see (`key.csv`: `question,a_is`).
2. Remove all branding: download the MP4 (no Explainora page) and paste the
   chatbot text into a plain document (no chatbot interface).
3. Raters see A and B for one question at a time, in a random question order.
   They may watch/read each as long as they want, but answer the questions
   below before moving to the next question.

## Ratings (per question, per rater)

- Clarity of A and B (1–5): "I understood the explanation."
- Correctness of A and B (1–5): "I found nothing wrong" (raters may look things up).
- Recall check: after a 2-minute pause, the rater answers the question's
  check item in `questions.md` from memory (score 0/1, marked by the organiser).
- Preference: A, B or no preference.
- Optional: what was unclear in each.

## Analysis

1. Un-blind with the key file.
2. For each question, report mean clarity, mean correctness, recall rate and
   preference share for video vs. text, plus the number of raters.
3. Overall: share of questions where the video is preferred, and a sign test
   over questions (video better vs. text better, ties dropped). With 10
   questions, at least 9 of 10 in one direction is needed for p < 0.05
   (two-sided); with fewer, report the result as a direction, not a finding.
4. Read every "what was unclear" note; group them and file product issues.
5. Publish the numbers exactly as collected, including the questions where
   the video lost.
