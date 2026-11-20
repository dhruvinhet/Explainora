"""Planning must not pay for LLM calls that cannot change the result."""
import director
from explanation_quality import assess_visual_anchor_coverage
from llm_provider import estimate_message_tokens


def _plan(narration, action):
    return {"scenes": [{"id": 1, "narration_beats": [
        {"beat_id": "b1", "narration": narration, "visual_action": action},
    ]}]}


def test_ordinary_causal_words_do_not_trigger_a_review_call(monkeypatch):
    calls = []
    monkeypatch.setattr(director, "_call_json", lambda *a, **k: calls.append(k) or {})
    plan = _plan(
        "Air molecules scatter blue light more, which causes the sky to look blue.",
        "Show air molecules scatter blue light toward the sky.",
    )
    _, review = director._review_pedagogical_integrity(plan, "", None)
    assert review["status"] == "pass"
    assert calls == []


def test_structural_defect_gets_one_review_attempt_then_local_repair(monkeypatch):
    calls = []

    def failing_review(*args, **kwargs):
        calls.append(kwargs)
        raise ValueError("still defective")

    monkeypatch.setattr(director, "_call_json", failing_review)
    plan = _plan(
        "Light enters the air and",  # dangling ending
        "Show light entering the air.",
    )
    repaired, review = director._review_pedagogical_integrity(plan, "", None)
    assert len(calls) == 1 and calls[0]["max_attempts"] == 1
    assert review["status"] == "repaired_local"
    assert not repaired["scenes"][0]["narration_beats"][0]["narration"].rstrip(".").endswith("and")


def test_director_prompt_carries_the_mechanism_guardrail():
    prompt = director.DIRECTOR_SYSTEM_PROMPT
    assert "analogy must preserve the causal mechanism" in prompt
    assert "Rayleigh" in prompt


def test_presentation_words_are_not_required_as_visible_evidence():
    visual = {"elements": [
        {"id": "b_cell", "type": "icon", "query": "cell", "x": 100, "y": 100},
        {"id": "b_cell_label", "type": "text", "text": "B-cell", "x": 100, "y": 160},
    ]}
    scene = {"semantic_contract": {"required_entities": ["B\u2011cell icon"]}}
    assert assess_visual_anchor_coverage(visual, scene)["missing_required_entities"] == []


def test_token_estimate_is_close_to_real_usage():
    # A logged visual_plan request: 2884 real prompt tokens.
    messages = [{"role": "system", "content": "x" * 12600}, {"role": "user", "content": "y" * 400}]
    estimate = estimate_message_tokens(messages)
    assert 2884 <= estimate <= 2884 * 1.35


def test_run_logs_never_contain_key_characters():
    from api_key_pool import key_fingerprint

    key = "gsk_SECRETSECRETSECRET"
    fingerprint = key_fingerprint(key)
    assert fingerprint.startswith("k_") and "SECR" not in fingerprint and "gsk_" not in fingerprint
    assert fingerprint == key_fingerprint(key)
