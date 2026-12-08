from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import Flask

import chat_api


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("CHAT_GROQ_API_KEY", raising=False)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(chat_api.chat_api)
    return app.test_client()


@pytest.mark.parametrize(("message", "topic", "action"), [
    ("How do I make an account?", "sign_up", "sign_up"),
    ("I forgot my password", "reset_password", "reset_password"),
    ("How do I create a video?", "create_video", "studio"),
    ("Which plan should I choose?", "plans", "plans"),
    ("Compare my current plan with Pro", "plans", "plans"),
    ("What is my plan?", "current_plan", "account"),
    ("How many videos do I have left?", "current_plan", "account"),
    ("When does my allowance reset?", "current_plan", "account"),
    ("What's my current plan?", "current_plan", "account"),
    ("What plan am I on?", "current_plan", "account"),
    ("What is my plan after payment?", "current_plan", "account"),
    ("How do I update my plan?", "change_plan", "plans"),
    ("Can I upgrade my current plan?", "change_plan", "plans"),
    ("I paid, where is my payment?", "billing", "support"),
    ("Can I cancel my subscription?", "cancel_plan", "support"),
])
def test_public_chat_sends_visitors_to_existing_site_flows(client, message, topic, action):
    response = client.post("/api/chat", json={"message": message})
    assert response.status_code == 200
    assert response.json["topic"] == topic
    assert action in response.json["actions"]


def test_follow_up_uses_the_previous_topic(client):
    response = client.post("/api/chat", json={"message": "And how much?", "previousTopic": "plans"})
    assert response.json["topic"] == "plans"


def test_video_draft_can_start_with_or_without_a_topic(client):
    start = client.post("/api/chat", json={"message": "Help me make a video"})
    assert start.json["topic"] == "video_draft"
    assert "draftSubject" not in start.json
    planning = client.post("/api/chat", json={"message": "Help me plan a video"})
    assert planning.json["topic"] == "video_draft"

    direct = client.post("/api/chat", json={"message": "I need to explain photosynthesis to a 10-year-old"})
    assert direct.json["topic"] == "video_draft"
    assert direct.json["draftSubject"] == "photosynthesis to a 10-year-old"

    follow_up = client.post("/api/chat", json={"message": "Photosynthesis", "previousTopic": "video_draft"})
    assert follow_up.json["draftSubject"] == "Photosynthesis"


@pytest.mark.parametrize("message", [None, "  ", "x" * 501])
def test_chat_rejects_invalid_questions(client, message):
    assert client.post("/api/chat", json={"message": message}).status_code == 400


@pytest.mark.parametrize(("allowed", "model_output", "expected_topic"), [
    (True, "library", "library"),
    (True, "https://example.com", None),
    (False, "library", None),
])
def test_optional_model_can_only_select_approved_answers(client, monkeypatch, allowed, model_output, expected_topic):
    monkeypatch.setenv("CHAT_GROQ_API_KEY", "unit-test-only")
    rate_limit = MagicMock(return_value={"allowed": allowed})
    monkeypatch.setattr(chat_api.supabase_store, "consume_rate_limit", rate_limit)
    provider = MagicMock()
    complete = provider.return_value.__enter__.return_value.chat.completions.create
    complete.return_value = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=model_output))])
    monkeypatch.setattr(chat_api, "OpenAI", provider)

    response = client.post("/api/chat", json={"message": "Can I see those again?"})

    assert response.json["topic"] == expected_topic
    assert response.json["actions"] == ["library" if expected_topic else "support"]
    rate_limit.assert_called_once()
    assert complete.called == allowed
