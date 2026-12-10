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


def test_saturated_groq_pool_overflows_instead_of_waiting(monkeypatch):
    import llm_provider
    from llm_provider import LLMConfig

    class FullPool:
        provider = "groq"

        def entries(self):
            return [object()]

        def checkout(self, estimated, exclude_keys=None):
            return None

        def seconds_until_capacity(self, estimated):
            return 45.0

    import api_key_pool
    monkeypatch.setattr(api_key_pool, "provider_pool", lambda provider, model=None: FullPool())
    sent = {}

    class Completions:
        def create(self, **kwargs):
            sent.update(kwargs)
            return type("R", (), {"choices": [], "usage": None, "id": "x"})()

    overflow_client = type("C", (), {"chat": type("Chat", (), {"completions": Completions()})()})()
    overflow = LLMConfig(provider="openrouter", model="openai/gpt-oss-120b", api_key="k",
                         base_url="https://openrouter.ai/api/v1", default_headers={})
    monkeypatch.setattr(llm_provider, "capacity_overflow_target", lambda config: (overflow, overflow_client))
    slept = []
    monkeypatch.setattr("time.sleep", lambda seconds: slept.append(seconds))
    groq = LLMConfig(provider="groq", model="openai/gpt-oss-120b", api_key="g",
                     base_url="https://api.groq.com/openai/v1", default_headers={})
    llm_provider.pooled_create(None, groq, {
        "model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 100, "extra_body": {"reasoning_effort": "low", "include_reasoning": False},
        "_requested_max_tokens": 8000,
    })
    assert slept == []
    # Groq's TPM-fitted cap must not follow the call to an uncapped provider.
    assert sent["max_tokens"] == 8000 and "_requested_max_tokens" not in sent
    assert sent["extra_body"]["reasoning"] == {"effort": "low", "exclude": True}
    assert sent["extra_body"]["provider"] == {"sort": "throughput"}
    assert "include_reasoning" not in sent["extra_body"]


def test_failed_overflow_falls_back_to_waiting_for_groq(monkeypatch):
    import llm_provider
    from llm_provider import LLMConfig
    import api_key_pool

    class Entry:
        key = "g1"
        client = None

    state = {"checkouts": 0}

    class Pool:
        provider = "groq"

        def entries(self):
            return [Entry()]

        def checkout(self, estimated, exclude_keys=None):
            state["checkouts"] += 1
            return None if state["checkouts"] == 1 else Entry()

        def seconds_until_capacity(self, estimated):
            return 10.0

        def reconcile(self, *a):
            pass

    monkeypatch.setattr(api_key_pool, "provider_pool", lambda provider, model=None: Pool())

    class PaymentRequired(Exception):
        status_code = 402

    def overflow_create(**kwargs):
        raise PaymentRequired("Payment required")

    overflow_client = type("C", (), {"chat": type("Chat", (), {"completions": type("X", (), {"create": staticmethod(overflow_create)})()})()})()
    overflow = LLMConfig(provider="openrouter", model="m", api_key="k", base_url="u", default_headers={})
    monkeypatch.setattr(llm_provider, "capacity_overflow_target", lambda config: (overflow, overflow_client))
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    served = {}

    def groq_create(**kwargs):
        served["ok"] = True
        return type("R", (), {"choices": [], "usage": None, "id": "y"})()

    Entry.client = type("C", (), {"chat": type("Chat", (), {"completions": type("X", (), {"create": staticmethod(groq_create)})()})()})()
    groq = LLMConfig(provider="groq", model="m", api_key="g", base_url="u", default_headers={})
    llm_provider.pooled_create(None, groq, {"model": "m", "messages": [], "max_tokens": 10})
    assert served == {"ok": True}


def test_cerebras_director_overflows_to_the_same_model_route(monkeypatch):
    import llm_provider

    monkeypatch.setenv("CAPACITY_OVERFLOW_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_DIRECTOR_MODEL", "openai/gpt-oss-120b")
    monkeypatch.delenv("CAPACITY_OVERFLOW_MODEL", raising=False)
    monkeypatch.setattr(llm_provider, "_OVERFLOW_DISABLED_UNTIL", {})
    monkeypatch.setattr(llm_provider, "_OVERFLOW_CLIENTS", {"openrouter": object()})
    cerebras = llm_provider.LLMConfig(provider="cerebras", model="gpt-oss-120b", api_key="k",
                                      base_url="https://api.cerebras.ai/v1", default_headers={})
    overflow, _client = llm_provider.capacity_overflow_target(cerebras)
    assert overflow.provider == "openrouter"
    assert overflow.model == "openai/gpt-oss-120b"


def _client_returning(finish_reason, sent):
    class Completions:
        def create(self, **kwargs):
            sent.append(kwargs)
            choice = type("Ch", (), {"finish_reason": finish_reason, "message": None})()
            return type("R", (), {"choices": [choice], "usage": None, "id": "x"})()

    return type("C", (), {"chat": type("Chat", (), {"completions": Completions()})()})()


def _cerebras_then_groq(monkeypatch, groq_finish, primary_checkouts_until_free=1):
    import llm_provider
    from llm_provider import LLMConfig
    import api_key_pool

    class Entry:
        key = "c1"

    state = {"checkouts": 0, "groq_waits": []}
    primary_sent = []
    Entry.client = _client_returning("stop", primary_sent)

    class CerebrasPool:
        provider = "cerebras"

        def entries(self):
            return [Entry()]

        def checkout(self, estimated, exclude_keys=None):
            state["checkouts"] += 1
            return None if state["checkouts"] <= primary_checkouts_until_free else Entry()

        def seconds_until_capacity(self, estimated):
            return 54.0

        def reconcile(self, *a):
            pass

    class GroqEntry:
        key = "g1"

    groq_sent = []
    GroqEntry.client = _client_returning(groq_finish, groq_sent)

    class GroqPool:
        provider = "groq"

        def entries(self):
            return [GroqEntry()]

        def checkout(self, estimated, exclude_keys=None):
            state["groq_estimated"] = estimated
            return GroqEntry() if estimated <= 8000 else None

        def seconds_until_capacity(self, estimated):
            state["groq_waits"].append(estimated)
            return 30.0

        def reconcile(self, *a):
            pass

    pools = {"cerebras": CerebrasPool(), "groq": GroqPool()}
    monkeypatch.setattr(api_key_pool, "provider_pool", lambda provider, model=None: pools[provider])
    groq = LLMConfig(provider="groq", model="openai/gpt-oss-120b", api_key="g",
                     base_url="https://api.groq.com/openai/v1", default_headers={})
    monkeypatch.setattr(llm_provider, "capacity_overflow_target", lambda config: (groq, GroqEntry.client))
    monkeypatch.delenv("GROQ_TPM_LIMIT", raising=False)
    slept = []
    monkeypatch.setattr("time.sleep", lambda seconds: slept.append(seconds))
    cerebras = LLMConfig(provider="cerebras", model="gpt-oss-120b", api_key="k",
                         base_url="https://api.cerebras.ai/v1", default_headers={})
    llm_provider.pooled_create(None, cerebras, {
        "model": "gpt-oss-120b",
        "messages": [{"role": "user", "content": "x" * 14000}],
        "max_tokens": 8000,
    })
    return state, primary_sent, groq_sent, slept


def test_cerebras_overflow_to_groq_fits_the_groq_minute_budget(monkeypatch):
    state, primary_sent, groq_sent, slept = _cerebras_then_groq(monkeypatch, "stop")
    # Served at once by Groq with an allowance that fits one key's 8K TPM,
    # instead of waiting ~70 s for an 8K completion budget no key can grant.
    assert len(groq_sent) == 1 and not primary_sent and slept == []
    assert 512 <= groq_sent[0]["max_tokens"] < 8000
    assert state["groq_estimated"] <= 8000


def test_truncated_overflow_answer_waits_for_the_primary_full_budget(monkeypatch):
    state, primary_sent, groq_sent, slept = _cerebras_then_groq(monkeypatch, "length")
    assert len(groq_sent) == 1
    assert len(primary_sent) == 1 and primary_sent[0]["max_tokens"] == 8000
    assert sum(slept) > 0
