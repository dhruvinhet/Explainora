"""Public site guidance. Account changes stay in the existing site flows."""

import os
import re

from flask import Blueprint, current_app, jsonify, request
from openai import OpenAI, OpenAIError

from supabase_store import supabase_store


chat_api = Blueprint("chat_api", __name__)
MAX_MESSAGE_LENGTH = 500
VIDEO_DRAFT_SUBJECT = re.compile(
    r"^(?:please\s+)?(?:"
    r"(?:(?:help me|i (?:need|want|would like) to|can you)\s+)?"
    r"(?:make|create|draft|write|generate|plan)\s+(?:me\s+)?(?:an?\s+)?"
    r"(?:(?:short|\d+[- ]minute)\s+)?(?:video|explainer)\s+(?:about|on|explaining)\s+"
    r"|(?:help me|i (?:need|want|would like) to)\s+(?:explain|teach)\s+"
    r")(.+)$",
    re.IGNORECASE | re.DOTALL,
)

# Keep replies and navigation under the site's control, including when a model
# is configured to interpret questions the keyword patterns do not recognize.
TOPICS = {
    "video_draft": (
        r"\b(?:help me (?:make|create|plan|draft|generate) (?:a |my |an )?(?:video|explainer)|(?:draft|write) (?:a |my )?video prompt|video draft)\b|^(?:please )?(?:make|create|draft) (?:a |an )?(?:video|explainer)[.!?]?$",
        "What would you like your video to explain?",
        (),
    ),
    "reset_password": (
        r"\b(?:forgot|forgotten|reset|recover)\b.*\b(?:password|account|access)\b|\bpassword reset\b",
        "Use the email you signed up with to get a password reset link.",
        ("reset_password",),
    ),
    "confirmation": (
        r"\b(?:confirm|verify|verification|confirmation)\b.*\bemail\b|\bemail\b.*\b(?:confirm|verify|verification|confirmation|arrived)\b",
        "Open the link in your confirmation email, then sign in. If you can’t find it, check your spam folder.",
        ("sign_in", "support"),
    ),
    "refund": (
        r"\b(?:refund|refunds|charged twice|duplicate charge|double charge)\b",
        "The refund policy explains what qualifies. If you contact Support, have your payment reference handy.",
        ("refund", "support"),
    ),
    "cancel_plan": (
        r"\b(?:downgrad\w*|cancel\w*|stop renewing|lower tier)\b.*\b(?:plan|subscription|renewal|billing|membership)\b|\b(?:downgrade|unsubscribe|cancel my subscription)\b",
        "If you need to cancel or move to a lower plan, Support can help.",
        ("plans", "support"),
    ),
    "change_plan": (
        r"\b(?:upgrad\w*|switch (?:to |my )?(?:plans?|pro)|(?:chang\w*|updat\w*) (?:(?:my|the|your|current) )*plan|subscribe|checkout)\b",
        "You can compare the upgrades below. Paid checkout isn’t available yet.",
        ("plans", "support"),
    ),
    "current_plan": (
        r"^(?!.*\b(?:compare|difference between)\b).*\b(?:(?:my (?:current )?|current )(?:plan|tier|subscription)|(?:what|which) (?:plan|tier|subscription) (?:do i|am i|i have)|videos?\s+(?:(?:do i have|i have)\s+)?(?:left|remaining)|(?:my|remaining) (?:quota|allowance)|(?:when|next)\b.*\breset|quota reset)\b",
        "Once you sign in, I can show your plan, how many videos you have left, and when your allowance resets.",
        ("account",),
    ),
    "billing": (
        r"\b(?:billing|payment|receipt|invoice|charged)\b",
        "Paid checkout isn’t available yet. If you’re seeing a charge, Support can help you check it.",
        ("support",),
    ),
    "sign_up": (
        r"\b(?:sign[ -]?up|register|registration|(?:create|make|open|start|set up|setting up) (?:an? |my |your |new )*account|new account|get started)\b",
        "Sign up with your name, email, and a password. If you get a confirmation email, open the link to finish.",
        ("sign_up", "sign_in"),
    ),
    "sign_in": (
        r"\b(?:sign[ -]?in|log[ -]?in|log[ -]?on|locked out|can.t access my account)\b",
        "Sign in with the email you used to register. If you’re locked out, you can reset your password.",
        ("sign_in", "reset_password"),
    ),
    "plans": (
        r"\b(?:plans|tiers?|pricing|prices?|quota|limits?|allowance|pro ultra|pro|free|cost|how many videos|how long can .* videos?)\b|\b(?:a|my|your|the|which|what) plan\b|\bcompare\b.*\bplan\b",
        "Here’s how the plans compare for video count and length.",
        ("plans",),
    ),
    "library": (
        r"\b(?:library|my videos|saved videos|previous videos|find (?:my |a )?video|download|watch again|finished videos)\b",
        "Once a video is ready, you’ll find it under My videos.",
        ("library",),
    ),
    "video_problem": (
        r"\b(?:stuck|failed|broken|taking too long|still rendering|not generating)\b",
        "You can check how it’s going in Studio. If the render failed, try a shorter video.",
        ("studio", "support"),
    ),
    "uploads": (
        r"\b(?:upload|attach\w*|source file|document|pdf|markdown|\.txt)\b",
        "You can add a PDF, text, or Markdown file right next to your prompt in Studio.",
        ("studio",),
    ),
    "create_video": (
        r"\b(?:creat\w*|mak\w*|generat\w*|start|build|plan\w*|render\w*)\b.*\b(?:video|explain\w*|animation|lesson|prompt)\b|\b(?:studio|first video|video (?:prompt|plan|outline)|storyboard)\b",
        "In Studio, add your topic, who it’s for, and how long it should be. Then select Generate.",
        ("studio",),
    ),
    "account": (
        r"\b(?:account|profile|avatar|password)\b",
        "You’ll find your profile, plan, and password settings under My account.",
        ("account",),
    ),
    "overview": (
        r"\b(?:what is (?:explainora|this|it)|how does (?:explainora|it|this) work|what (?:does|can) (?:explainora|this (?:site|website))|what can (?:i do|you do)|about (?:the site|explainora))\b",
        "Give Explainora a topic or a document, and it’ll turn it into a video with narration.",
        ("studio", "library"),
    ),
    "support": (
        r"\b(?:support|contact|human|someone|report (?:a |an )?(?:bug|problem))\b",
        "If you’re stuck with your account, a video, or billing, Support can help.",
        ("support",),
    ),
}

FOLLOW_UP = re.compile(r"(?:and\s+)?(?:how|how (?:many|much|long)|where|which one|what next|tell me more)[?.!]?", re.IGNORECASE)


def _model_topic(message, previous_topic, key):
    try:
        authorization = request.headers.get("Authorization", "")
        user_id = None
        if authorization:
            user_id, _ = supabase_store.authenticate(authorization)
        bucket = f"support-chat:{user_id or request.remote_addr or 'anonymous'}"
        if not supabase_store.consume_rate_limit(bucket, 12 if user_id else 30, 60).get("allowed"):
            return None
    except Exception as exc:
        current_app.logger.warning("Support chat rate limit unavailable (%s)", type(exc).__name__)
        return None

    try:
        with OpenAI(api_key=key, base_url="https://api.groq.com/openai/v1", timeout=8, max_retries=0) as client:
            completion = client.chat.completions.create(
                model=os.environ.get("CHAT_GROQ_MODEL", "openai/gpt-oss-20b"),
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Classify the visitor's Explainora support question. Return only the best topic ID "
                            "from this list, or unknown if none fits. Use the previous topic only for follow-ups.\n"
                            + "\n".join(f"{topic}: {answer}" for topic, (_, answer, _) in TOPICS.items())
                            + f"\nPrevious topic: {previous_topic or 'none'}."
                        ),
                    },
                    {"role": "user", "content": message},
                ],
                max_completion_tokens=256,
            )
        topic = (completion.choices[0].message.content or "").strip().lower()
        return topic if topic in TOPICS else None
    except (OpenAIError, IndexError) as exc:
        current_app.logger.warning("Support chat provider unavailable (%s)", type(exc).__name__)
        return None


@chat_api.post("/api/chat")
def reply():
    request.max_content_length = 8_192
    data = request.get_json(silent=True)
    message = data.get("message") if isinstance(data, dict) else None
    if not isinstance(message, str) or not 1 <= len(message.strip()) <= MAX_MESSAGE_LENGTH:
        return jsonify(error=f"Enter a question of up to {MAX_MESSAGE_LENGTH} characters."), 400

    message = message.strip()
    previous_topic = data.get("previousTopic")
    if not isinstance(previous_topic, str) or previous_topic not in TOPICS:
        previous_topic = None

    draft_request = VIDEO_DRAFT_SUBJECT.fullmatch(message)
    draft_subject = draft_request[1] if draft_request else None
    topic = "video_draft" if draft_request else next(
        (name for name, (pattern, _, _) in TOPICS.items() if re.search(pattern, message, re.IGNORECASE)), None,
    )
    if topic is None and previous_topic and FOLLOW_UP.fullmatch(message):
        topic = previous_topic
    if topic is None and previous_topic == "video_draft":
        topic, draft_subject = "video_draft", message
    key = os.environ.get("CHAT_GROQ_API_KEY", "").strip()
    if topic is None and key:
        topic = _model_topic(message, previous_topic, key)
    if topic is None:
        return jsonify(
            topic=None,
            reply="Could you say a bit more? I can help with signing up, making videos, or choosing a plan.",
            actions=["support"],
        )
    _, answer, actions = TOPICS[topic]
    if draft_subject:
        return jsonify(topic=topic, reply="Here’s a draft. You can tweak it before opening Studio.", actions=actions, draftSubject=draft_subject)
    return jsonify(topic=topic, reply=answer, actions=actions)
