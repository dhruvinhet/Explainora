"""Director provider failover: a billing/auth rejection must not fail the video."""
import json
from types import SimpleNamespace

import director
import llm_provider
from llm_provider import LLMConfig


class _PaymentRequired(Exception):
    status_code = 402


def _config(provider):
    return LLMConfig(provider=provider, model=f"{provider}-model", api_key="test-key",
                     base_url="http://example.invalid", default_headers={})


def _response(payload):
    message = SimpleNamespace(content=json.dumps(payload))
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])


def test_account_error_falls_over_to_next_provider_without_using_an_attempt(monkeypatch):
    chain = [_config("cerebras"), _config("openrouter")]
    monkeypatch.setattr(llm_provider, "provider_chain", lambda role: list(chain))
    monkeypatch.setattr(director, "_director_provider_disabled_until", {})
    monkeypatch.setattr(director, "_director_clients", {})
    calls = []

    def fake_pooled_create(client, config, kwargs, max_key_failovers=-1):
        calls.append(config.provider)
        if config.provider == "cerebras":
            raise _PaymentRequired("Error code: 402 - Payment required")
        return _response({"ok": True})

    monkeypatch.setattr(llm_provider, "pooled_create", fake_pooled_create)
    result = director._call_json("system", {"x": 1}, max_tokens=1000, stage="test", max_attempts=1)
    assert result == {"ok": True}
    assert calls == ["cerebras", "openrouter"]

    # The rejected provider is now on cooldown: the next call goes straight to
    # the healthy provider instead of paying another failed round trip.
    calls.clear()
    director._call_json("system", {"x": 1}, max_tokens=1000, stage="test", max_attempts=1)
    assert calls == ["openrouter"]


def test_provider_account_error_classification():
    assert llm_provider.is_provider_account_error(_PaymentRequired("x"))
    assert llm_provider.is_provider_account_error(RuntimeError("Error code: 402 - Payment required"))
    assert not llm_provider.is_provider_account_error(TimeoutError("read timed out"))


def test_provider_list_parsing(monkeypatch):
    monkeypatch.setenv("DIRECTOR_PROVIDER", "openrouter, cerebras")
    monkeypatch.setenv("DIRECTOR_FALLBACK_PROVIDERS", "none")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k1")
    monkeypatch.setenv("CEREBRAS_API_KEY", "k2")
    chain = llm_provider.provider_chain("director")
    assert [c.provider for c in chain] == ["openrouter", "cerebras"]
    assert llm_provider.get_llm_config("director").provider == "openrouter"


def test_openrouter_requests_fastest_route(monkeypatch):
    monkeypatch.delenv("OPENROUTER_PROVIDER_SORT", raising=False)
    assert llm_provider.provider_routing_extra_body(_config("openrouter")) == {
        "provider": {"sort": "throughput"}
    }
    assert llm_provider.provider_routing_extra_body(_config("groq")) == {}
    monkeypatch.setenv("OPENROUTER_PROVIDER_SORT", "none")
    assert llm_provider.provider_routing_extra_body(_config("openrouter")) == {}


def test_single_director_provider_gets_implicit_keyed_fallback(monkeypatch):
    import llm_provider

    monkeypatch.setenv("DIRECTOR_PROVIDER", "cerebras")
    monkeypatch.delenv("DIRECTOR_FALLBACK_PROVIDERS", raising=False)
    monkeypatch.setenv("CEREBRAS_API_KEY", "c-test")
    monkeypatch.setenv("OPENROUTER_API_KEY", "o-test")
    monkeypatch.setenv("GROQ_API_KEY", "g-test")
    names = [config.provider for config in llm_provider.provider_chain("director")]
    assert names == ["cerebras", "openrouter", "groq"]

    monkeypatch.setenv("DIRECTOR_FALLBACK_PROVIDERS", "none")
    assert [c.provider for c in llm_provider.provider_chain("director")] == ["cerebras"]
