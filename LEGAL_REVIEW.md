# Legal and support release gate

The public Privacy Policy, Terms of Service, Refund & Cancellation Policy, and
Support page are product-specific working drafts. They are not a substitute for
advice from a qualified lawyer and must not be represented as professionally
approved until counsel signs off.

## Required before paid or general-public release

- Have Indian technology/privacy and consumer counsel review all four pages.
- Insert the operator's exact legal name, entity type, registered address, and
  applicable registration/GST information wherever counsel requires it.
- Appoint and publish the legally required grievance/contact person, postal
  address, and response process. `support@explainora.dev` is the temporary
  single point of contact in the product.
- Create or forward `support@explainora.dev`, send a message from an unrelated
  provider, reply to it, and confirm SPF/DKIM/DMARC and spam delivery.
- Confirm whether users under 18 will remain prohibited. If minors will be
  served, implement verifiable parental consent and child-specific safeguards
  before changing the eligibility clause.
- Reconcile the final refund wording with the actual payment provider,
  subscription interval, taxes, invoices, proration, chargeback process, and
  cancellation UI before billing is enabled.
- Obtain and review data-processing terms for Supabase, Oracle Cloud,
  Cloudflare, every enabled LLM provider, transactional email, monitoring, and
  the payment provider. Confirm cross-border processing disclosures.
- Verify production retention jobs match the published periods, including the
  365-day account-security audit limit and backup expiry.
- Record counsel, version, approval date, and next review date below.

## Review record

| Item | Value |
| --- | --- |
| Status | Pending professional review |
| Counsel | Not assigned |
| Approved version/commit | Not approved |
| Approval date | Not approved |
| Next review | Before paid beta and after any material provider change |

## Primary regulatory references checked for this draft

- Digital Personal Data Protection Act, 2023 — Ministry of Electronics and
  Information Technology.
- Digital Personal Data Protection Rules, 2025 and staged commencement notice
  — Ministry of Electronics and Information Technology.
- Consumer Protection Act, 2019 and Consumer Protection (E-Commerce) Rules,
  2020 — Department of Consumer Affairs.
- National Consumer Helpline — Department of Consumer Affairs.

Counsel must confirm which provisions apply to the final operator, business
model, users, launch dates, and place of establishment.

## Third-party pictures in generated videos (v5) — counsel to confirm

The worker searches Wikimedia Commons and LottieFiles at run time and shows
the results in videos.

- **Wikimedia Commons:** only public-domain, CC0, CC BY and CC BY-SA files
  are accepted. GFDL-only, NC (non-commercial), ND (no-derivatives) and
  unknown-licence files are rejected. Each file's author, licence and URL are
  stored (`credits.json`), drawn as a credit line under the picture, and
  served at `GET /api/jobs/<id>/credits`.
  - **Open question (BY-SA):** whether a video that overlays callouts on a
    BY-SA diagram is an adaptation that must itself carry BY-SA.
    `MEDIA_ALLOW_SHARE_ALIKE=0` removes BY-SA files if counsel says yes.
- **LottieFiles:** free animations are used under the Lottie Simple
  License, which allows commercial use without attribution. The licence
  forbids compiling the animations into a competing library, so nothing is
  bundled: each animation is fetched per scene and cached only as a working
  file. Attribution is still recorded.
  - **Open question:** whether the per-job cache needs a retention limit.
- **Renderer licences:** rlottie-python is LGPL-2.1 (dynamically linked
  wheel, unmodified). svgelements is MIT. fastembed is Apache-2.0. The CLIP
  ViT-B/32 ONNX weights are MIT (OpenAI CLIP).

## AI-drawn illustrations (v6) — counsel to confirm

When no free-licensed picture fits a scene, the worker asks Qwen 3.8 27B
(open weights, served by Cerebras) to draw the scene's object as a vector
SVG.

- The output is generated per video. It is credited on screen as
  "Illustration drawn by AI for this video" and listed in `credits.json` with
  the model name.
- **Open questions:**
  - who owns or may license AI-generated output in each launch market
    (copyright may not subsist);
  - Cerebras' terms for commercial use of model output;
  - whether the AI-generated drawings must be labelled under India's IT Rules
    or the EU AI Act (Art. 50) transparency duties. The on-screen line is a
    start.
- The drawing prompt asks for generic textbook objects, not a style imitation
  or a trademark, and a reviewer call checks each drawing. A drawing could
  still resemble a protected design or logo by chance.
