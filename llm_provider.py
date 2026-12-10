import os
import math
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from openai import OpenAI


SUPPORTED_PROVIDERS = {"nvidia", "groq", "openrouter", "cerebras"}

_DEFAULT_BASE_URLS = {
    "nvidia": "https://integrate.api.nvidia.com/v1",
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "cerebras": "https://api.cerebras.ai/v1",
}

_DEFAULT_MODELS = {
    "nvidia": {
        "director": "meta/llama-3.1-8b-instruct",
        "planner": "meta/llama-3.1-8b-instruct",
    },
    "groq": {
        "director": "openai/gpt-oss-120b",
        "planner": "qwen/qwen3.6-27b",
    },
    "openrouter": {
        "director": "openai/gpt-oss-120b",
        "planner": "qwen/qwen3.6-27b",
    },
    "cerebras": {
        "director": "gpt-oss-120b",
        "planner": "gpt-oss-120b",
    },
}

_GROQ_FREE_TPM_LIMITS = {
    "allam-2-7b": 6000,
    "groq/compound": 70000,
    "groq/compound-mini": 70000,
    "llama-3.1-8b-instant": 6000,
    "llama-3.3-70b-versatile": 12000,
    "meta-llama/llama-prompt-guard-2-22m": 15000,
    "meta-llama/llama-prompt-guard-2-86m": 15000,
    "openai/gpt-oss-120b": 8000,
    "openai/gpt-oss-20b": 8000,
    "openai/gpt-oss-safeguard-20b": 8000,
    "qwen/qwen3.6-27b": 8000,
}

# Groq also enforces an output-only tokens-per-minute ceiling (OTPM). It is
# independent from TPM, so fitting input + output under 8K is insufficient for
# models such as Qwen 3.6 whose on-demand output allowance is 1K.
_GROQ_FREE_OTPM_LIMITS = {
    "qwen/qwen3.6-27b": 1000,
}


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    api_key: Optional[str]
    base_url: str
    default_headers: Dict[str, str]


def _configured_provider_names(role: str) -> list:
    """Ordered provider names for a role.

    ``DIRECTOR_PROVIDER`` / ``PLANNER_PROVIDER`` (or ``LLM_PROVIDER``) may be a
    single provider or a comma-separated priority list such as
    ``openrouter,cerebras``. The first entry is the primary provider; later
    entries are used only when an earlier provider rejects the account
    (billing, revoked key, removed model). A single value keeps the old
    behaviour exactly.
    """
    explicit = os.environ.get(f"{role.upper()}_PROVIDER", "").strip()
    if not explicit:
        explicit = os.environ.get("LLM_PROVIDER", "").strip()
    return [item.strip().lower() for item in explicit.split(",") if item.strip()]


def _provider_for(role: str) -> str:
    names = _configured_provider_names(role)
    if names:
        provider = names[0]
    else:
        # Production historically defaulted to NVIDIA even when only a Groq
        # or Cerebras key was configured. Select the first actually usable
        # provider instead of binding the process to a missing credential.
        provider = next(
            (
                candidate
                for candidate in ("groq", "cerebras", "openrouter", "nvidia")
                if os.environ.get(f"{candidate.upper()}_API_KEY", "").strip()
            ),
            "groq",
        )

    if provider not in SUPPORTED_PROVIDERS:
        choices = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ValueError(
            f"Unsupported {role} LLM provider {provider!r}. Choose one of: {choices}."
        )
    return provider


def get_llm_config(role: str, provider: Optional[str] = None) -> LLMConfig:
    role = role.strip().lower()
    if role not in {"director", "planner"}:
        raise ValueError("LLM role must be 'director' or 'planner'.")

    provider = (provider or _provider_for(role)).strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        choices = ", ".join(sorted(SUPPORTED_PROVIDERS))
        raise ValueError(
            f"Unsupported {role} LLM provider {provider!r}. Choose one of: {choices}."
        )
    prefix = provider.upper()

    api_key = os.environ.get(f"{prefix}_API_KEY")
    base_url = os.environ.get(
        f"{prefix}_BASE_URL",
        _DEFAULT_BASE_URLS[provider],
    ).rstrip("/")

    provider_model = os.environ.get(
        f"{prefix}_{role.upper()}_MODEL"
    )
    legacy_model = os.environ.get(
        "DIRECTOR_MODEL" if role == "director" else "PLANNER_MODEL"
    )
    if not legacy_model and role == "planner":
        legacy_model = os.environ.get("SCENE_MODEL")
    if not legacy_model:
        legacy_model = os.environ.get("NVIDIA_MODEL")

    model = (
        provider_model
        or legacy_model
        or _DEFAULT_MODELS[provider][role]
    )

    headers: Dict[str, str] = {}
    if provider == "openrouter":
        referer = os.environ.get("OPENROUTER_HTTP_REFERER")
        title = os.environ.get("OPENROUTER_APP_TITLE", "Explainora")
        if referer:
            headers["HTTP-Referer"] = referer
        if title:
            headers["X-OpenRouter-Title"] = title

    return LLMConfig(
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
        default_headers=headers,
    )


def client_timeout_seconds(provider: str) -> float:
    """Every provider client gets a bounded timeout (the client default is 10
    minutes), so one stalled response cannot hold a render; callers retry or
    fall back."""
    if provider == "cerebras":
        return max(5.0, float(os.environ.get("CEREBRAS_TIMEOUT_SECONDS", "30")))
    return max(5.0, float(os.environ.get("LLM_TIMEOUT_SECONDS", "60")))


def create_llm_client(config: LLMConfig) -> Optional[OpenAI]:
    if not config.api_key:
        return None

    kwargs = {
        "api_key": config.api_key,
        "base_url": config.base_url,
        "max_retries": 0,
    }
    kwargs["timeout"] = client_timeout_seconds(config.provider)
    if config.default_headers:
        kwargs["default_headers"] = config.default_headers
    return OpenAI(**kwargs)


def estimate_message_tokens(messages) -> int:
    """Conservative tokenizer-free estimate for request budgeting."""
    characters = 0
    for message in messages:
        content = message.get("content", "") if isinstance(message, dict) else ""
        if isinstance(content, str):
            characters += len(content)
        else:
            characters += len(str(content))
    # Measured on this app's JSON-heavy prompts: ~4.4 characters per token
    # (gpt-oss tokenizer). 3.6 keeps a ~20% safety margin; the previous 3.0
    # over-reserved ~65%, so a key that could serve two planner calls a
    # minute appeared full after one and scenes waited for capacity.
    chars_per_token = max(2.5, float(os.environ.get("TOKEN_ESTIMATE_CHARS_PER_TOKEN", "3.6")))
    return 64 + (16 * len(messages)) + math.ceil(characters / chars_per_token)


def fit_completion_token_budget(
    config: LLMConfig,
    messages,
    requested_tokens: int,
) -> int:
    """Keep a Groq request's input + completion allowance below its TPM cap."""
    requested_tokens = max(1, int(requested_tokens))
    if config.provider != "groq":
        return requested_tokens

    configured_limit = os.environ.get("GROQ_TPM_LIMIT")
    tpm_limit = (
        int(configured_limit)
        if configured_limit
        else _GROQ_FREE_TPM_LIMITS.get(config.model.lower(), 8000)
    )
    safety_tokens = max(
        0,
        int(os.environ.get("GROQ_TPM_SAFETY_TOKENS", "300")),
    )
    estimated_input = estimate_message_tokens(messages)
    available = tpm_limit - safety_tokens - estimated_input

    if available < 512:
        raise RuntimeError(
            "Prompt is too large for the configured Groq TPM limit: "
            f"estimated input={estimated_input}, limit={tpm_limit}, "
            f"safety reserve={safety_tokens}. Shorten the prompt or set "
            "GROQ_TPM_LIMIT to your upgraded tier's value."
        )

    configured_output_limit = os.environ.get("GROQ_OTPM_LIMIT")
    output_limit = (
        int(configured_output_limit)
        if configured_output_limit
        else _GROQ_FREE_OTPM_LIMITS.get(config.model.lower())
    )
    if output_limit is None:
        return min(requested_tokens, available)
    output_reserve = max(
        0,
        int(os.environ.get("GROQ_OTPM_SAFETY_TOKENS", "100")),
    )
    usable_output = output_limit - output_reserve
    if usable_output < 256:
        raise RuntimeError(
            "Configured Groq output-token limit is too small after its safety "
            "reserve. Increase GROQ_OTPM_LIMIT or reduce "
            "GROQ_OTPM_SAFETY_TOKENS."
        )
    return min(requested_tokens, available, usable_output)


# The answer reviewer is a different model from the writer, so the writer's
# blind spots are not repeated in the review. Cerebras Qwen 3.8 27B answers a
# review in 1-3 s with the existing Cerebras key; REVIEWER_PROVIDER and
# REVIEWER_MODEL override it, and REVIEWER_PROVIDER=none uses the writer.
_DEFAULT_REVIEWER_MODELS = {
    "cerebras": "qwen-3.8-27b",
    "groq": "qwen/qwen3.8-27b",
    "openrouter": "qwen/qwen3.8-27b",
    "nvidia": "qwen/qwen3.8-27b",
}


def reviewer_config() -> Optional[LLMConfig]:
    """The reviewer model's config, or None (no key / disabled): the caller
    then reviews with the writer's provider chain."""
    provider = os.environ.get("REVIEWER_PROVIDER", "cerebras").strip().lower()
    if provider in {"", "none", "off", "0"} or provider not in SUPPORTED_PROVIDERS:
        return None
    base = get_llm_config("director", provider)
    if not base.api_key:
        return None
    model = os.environ.get("REVIEWER_MODEL", "").strip() or _DEFAULT_REVIEWER_MODELS[provider]
    return LLMConfig(provider=provider, model=model, api_key=base.api_key, base_url=base.base_url,
                     default_headers=base.default_headers)


def provider_chain(role: str) -> list:
    """Configs for every configured provider of ``role`` that has a key.

    The primary provider is always first (even without a key, so the existing
    missing-key error stays explicit). Fallback providers without a key are
    skipped silently.
    """
    names = _configured_provider_names(role) or [_provider_for(role)]
    if role.lower() == "director":
        # The director is a single point of failure for every job (a Cerebras
        # 402 failed 100% of jobs in 0.6 s). Unless disabled, any other
        # director-capable provider that has a key is an implicit fallback.
        fallback = os.environ.get("DIRECTOR_FALLBACK_PROVIDERS", "openrouter,cerebras,groq").strip().lower()
        if fallback not in {"", "none", "off", "0"}:
            names = names + [item.strip() for item in fallback.split(",") if item.strip()]
    chain = []
    for index, name in enumerate(dict.fromkeys(names)):
        config = get_llm_config(role, name)
        if index == 0 or config.api_key:
            chain.append(config)
    return chain


# HTTP statuses that mean "this provider/account cannot serve the request at
# all" (billing, revoked key, forbidden, model removed). Retrying the same
# provider can never succeed, so the caller should move to the next provider.
_ACCOUNT_ERROR_STATUSES = {401, 402, 403, 404, 410}


def is_provider_account_error(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    if status is None:
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
    try:
        if int(status) in _ACCOUNT_ERROR_STATUSES:
            return True
    except (TypeError, ValueError):
        pass
    text = str(error).lower()
    return any(marker in text for marker in (
        "payment required", "insufficient credits", "insufficient_quota",
        "invalid api key", "invalid_api_key", "model_not_found",
    ))


def provider_routing_extra_body(config: LLMConfig) -> Dict[str, object]:
    """Provider-specific routing hints merged into ``extra_body``.

    OpenRouter serves gpt-oss-120b from several hosts whose speed differs by
    ~6x (measured: 165 tok/s on the default route vs 950 tok/s with
    ``sort=throughput``). The director is on the critical path to the first
    scene, so default to the fastest route. ``OPENROUTER_PROVIDER_SORT`` may be
    ``throughput``, ``latency``, ``price`` or empty to use OpenRouter defaults.
    """
    if config.provider != "openrouter":
        return {}
    sort = os.environ.get("OPENROUTER_PROVIDER_SORT", "throughput").strip().lower()
    if sort in {"throughput", "latency", "price"}:
        return {"provider": {"sort": sort}}
    return {}


_OVERFLOW_CLIENTS: Dict[str, object] = {}
_OVERFLOW_DISABLED_UNTIL: Dict[str, float] = {}


def capacity_overflow_target(config: LLMConfig):
    """Pay-as-you-go provider used when every pooled Groq key is at capacity.

    Groq's free tier debits prompt + max_tokens per key per minute, so two
    back-to-back jobs exhaust 8 keys and later scenes waited 30-50 s for
    capacity (measured). Sending only those calls to OpenRouter (same
    gpt-oss-120b model, fastest route) costs about $0.001 per call and keeps
    the scene on time. ``CAPACITY_OVERFLOW_PROVIDER=none`` disables it.
    """
    if config.provider not in {"groq", "cerebras"}:
        return None
    name = os.environ.get("CAPACITY_OVERFLOW_PROVIDER", "openrouter").strip().lower()
    if name in {"", "none", "off", "0"} or name == config.provider or name not in SUPPORTED_PROVIDERS:
        return None
    if _OVERFLOW_DISABLED_UNTIL.get(name, 0.0) > __import__("time").time():
        return None
    # Cerebras serves the director (5 requests/minute per key measured): a
    # second job inside a minute waited up to 70 s. Its overflow is the same
    # model on the overflow provider's configured director route.
    role = "director" if config.provider == "cerebras" else "planner"
    overflow = get_llm_config(role, name)
    if not overflow.api_key:
        return None
    model = os.environ.get("CAPACITY_OVERFLOW_MODEL", "").strip() or (
        overflow.model if config.provider == "cerebras" else config.model
    )
    overflow = LLMConfig(
        provider=overflow.provider, model=model, api_key=overflow.api_key,
        base_url=overflow.base_url, default_headers=overflow.default_headers,
    )
    client = _OVERFLOW_CLIENTS.get(name)
    if client is None:
        client = create_llm_client(overflow)
        _OVERFLOW_CLIENTS[name] = client
    return overflow, client


def _overflow_kwargs(kwargs: dict, overflow: LLMConfig) -> dict:
    moved = dict(kwargs)
    moved["model"] = overflow.model
    extra = dict(moved.get("extra_body") or {})
    effort = extra.pop("reasoning_effort", None)
    extra.pop("include_reasoning", None)
    if overflow.provider == "openrouter":
        if effort:
            extra["reasoning"] = {"effort": effort, "exclude": True}
        extra.update(provider_routing_extra_body(overflow))
    elif effort:
        extra["reasoning_effort"] = effort
    moved["extra_body"] = extra
    return moved


def missing_key_message(config: LLMConfig) -> str:
    return (
        f"{config.provider.upper()}_API_KEY environment variable is missing "
        f"for the {config.provider} {config.model} model."
    )


def llm_configuration_readiness() -> Dict[str, object]:
    """Report whether both generation roles have usable credentials."""
    try:
        configs = [get_llm_config("director"), get_llm_config("planner")]
    except (TypeError, ValueError) as exc:
        return {"ok": False, "detail": str(exc)}
    missing = [config.provider for config in configs if not config.api_key]
    if missing:
        providers = ", ".join(dict.fromkeys(missing))
        return {"ok": False, "detail": f"missing API key for {providers}"}
    roles = ", ".join(
        f"{role}:{config.provider}/{config.model}"
        for role, config in zip(("director", "planner"), configs)
    )
    return {"ok": True, "detail": roles}


def _is_transient_transport_error(error: Exception) -> bool:
    """Identify network failures that are safe to retry on another key."""
    error_name = error.__class__.__name__.lower()
    if any(marker in error_name for marker in (
        "apiconnection", "apitimeout", "connecterror", "timeouterror",
    )):
        return True
    return str(error).strip().lower() in {
        "connection error.", "connection error", "connection aborted.",
        "connection reset by peer", "read timed out",
    }


def _key_fingerprint(key: str) -> str:
    from api_key_pool import key_fingerprint

    return key_fingerprint(key)


# One cancellation point at the LLM boundary: app.py installs a hook that
# raises when the job was canceled. Every pooled call checks it before each
# attempt and while waiting for key capacity, so a canceled job stops making
# (paid) LLM calls even when a scene is mid-plan or queued behind Groq TPM.
_CANCEL_HOOK: Optional[Callable[[str], None]] = None


def set_cancel_hook(hook: Optional[Callable[[str], None]]) -> None:
    global _CANCEL_HOOK
    _CANCEL_HOOK = hook


def _check_canceled(job_id: Optional[str]) -> None:
    if job_id and _CANCEL_HOOK is not None:
        _CANCEL_HOOK(str(job_id))


def pooled_create(client, config: "LLMConfig", kwargs: dict, max_key_failovers: int = -1):
    """chat.completions.create with automatic multi-key failover on 429.

    Used by the non-streaming callers (director per-scene repair/review,
    visual engine SVG generation). When a Groq 429 arrives, the failing key
    is quarantined for the rest of the minute and the call is retried on the
    next least-loaded key from the pool. With fewer than `max_key_failovers`
    healthy keys left, the last honest attempt is raised.

    For non-Groq providers (or when GROQ_API_KEYS is empty) this behaves as a
    plain pass-through.
    """
    from openai import RateLimitError

    pool = None
    entry = None
    estimated = 0
    if config.provider in {"groq", "cerebras"}:
        try:
            from api_key_pool import provider_pool

            pool = provider_pool(config.provider, config.model)
        except Exception:  # noqa: BLE001 — pool is an optimization
            pool = None

    pool_entries = pool.entries() if pool is not None else []
    capacity_wait_enabled = bool(pool_entries and max_key_failovers < 0)
    max_capacity_wait = max(
        0.0,
        float(os.environ.get(
            f"{config.provider.upper()}_KEY_WAIT_MAX_SECONDS", "70"
        )),
    )
    wait_cap = kwargs.pop("_max_capacity_wait", None)
    if wait_cap is not None:
        max_capacity_wait = min(max_capacity_wait, float(wait_cap))
    wait_deadline = None
    if capacity_wait_enabled:
        wait_deadline = __import__("time").monotonic() + max_capacity_wait

    def checkout_distinct(excluded):
        if pool is None:
            return None
        if hasattr(pool, "checkout"):
            return pool.checkout(estimated, exclude_keys=excluded)
        # Compatibility for custom/test pools.
        return pool.best_key(
            estimated, exclude_keys=excluded, allow_quarantined_fallback=False
        )

    if pool is not None and pool_entries:
        messages = kwargs.get("messages", [])
        estimated = float(
            estimate_message_tokens(messages)
            + max(1, int(kwargs.get("max_tokens", 2048)))
        )
        entry = checkout_distinct(set())
        if entry is None:
            client = None
        else:
            client = entry.client

    attempts = 0
    last_error: Optional[Exception] = None
    import time as _time

    stage = str(kwargs.pop("_stage", "llm"))
    # The un-fitted completion budget: Groq calls are shrunk to fit its 8k
    # TPM, but an overflow provider has no such cap and must get the real one.
    requested_max_tokens = kwargs.pop("_requested_max_tokens", None)
    job_id = kwargs.pop("_job_id", None)
    request_payload = {
        "messages": kwargs.get("messages", []),
        "parameters": {
            key: value for key, value in kwargs.items()
            if key not in {"messages", "extra_headers", "default_headers"}
        },
    }
    started = _time.perf_counter()
    if pool_entries and not capacity_wait_enabled:
        attempt_limit = len(pool_entries) if max_key_failovers < 0 else min(
            len(pool_entries), max(1, max_key_failovers + 1)
        )
    elif capacity_wait_enabled:
        attempt_limit = 1_000_000  # real bound is the monotonic wait deadline
    else:
        attempt_limit = 1
    tried_keys = set()
    last_retry_after = 0.0
    capacity_wait_seconds = 0.0

    def release_failed_reservation(failed_entry) -> None:
        """A failed transport/429 consumed no completion token allowance."""
        if (
            failed_entry is not None and pool is not None
            and hasattr(pool, "reconcile") and estimated > 0
        ):
            try:
                pool.reconcile(failed_entry, estimated, 0)
            except Exception:  # noqa: BLE001 — accounting cannot mask provider error
                pass

    while attempts < attempt_limit:
        if pool_entries and entry is None:
            remaining = max(0.0, (wait_deadline or 0.0) - _time.monotonic())
            if not capacity_wait_enabled or remaining <= 0:
                raise last_error or RuntimeError(
                    "All configured API keys are at capacity and the bounded wait expired."
                )
            local_wait = pool.seconds_until_capacity(estimated) if hasattr(pool, "seconds_until_capacity") else 0.5
            overflow_after = max(0.0, float(os.environ.get("CAPACITY_OVERFLOW_AFTER_SECONDS", "3")))
            if local_wait is None or float(local_wait) > overflow_after:
                target = capacity_overflow_target(config)
                if target is not None:
                    overflow_config, overflow_client = target
                    print(
                        f"[pool] {config.provider} keys at capacity "
                        f"(next slot in {local_wait if local_wait is not None else 'n/a'} s); "
                        f"sending this call to {overflow_config.provider}"
                    )
                    moved = _overflow_kwargs(kwargs, overflow_config)
                    wanted_tokens = max(int(moved.get("max_tokens") or 0), int(requested_max_tokens or 0))
                    try:
                        # A TPM-capped overflow (Groq free tier) can only take
                        # a call whose prompt + completion allowance fits one
                        # key's minute budget. Asking for more makes its pool
                        # wait the whole bounded window for capacity that can
                        # never appear, and only then fall back here.
                        moved["max_tokens"] = fit_completion_token_budget(
                            overflow_config, moved.get("messages", []), wanted_tokens
                        ) if wanted_tokens else moved.get("max_tokens")
                    except RuntimeError:
                        moved = None
                    if moved is not None:
                        shrunk = bool(wanted_tokens) and int(moved["max_tokens"]) < wanted_tokens
                        moved["_stage"] = stage
                        moved["_job_id"] = job_id
                        # Waiting on the overflow longer than on the primary
                        # cannot help: bound it by the primary's next slot.
                        moved["_max_capacity_wait"] = max(0.0, float(local_wait or 0.0))
                    try:
                        if moved is None:
                            raise RuntimeError("call does not fit the overflow provider's per-minute budget")
                        response = pooled_create(overflow_client, overflow_config, moved)
                        choice = response.choices[0] if getattr(response, "choices", None) else None
                        if shrunk and getattr(choice, "finish_reason", None) == "length":
                            # The smaller allowance truncated the answer; the
                            # primary gives the full budget once a slot frees.
                            raise RuntimeError("overflow answer truncated by its smaller token allowance")
                        return response
                    except Exception as overflow_error:  # noqa: BLE001
                        # Overflow is an optimization: if it cannot serve
                        # (e.g. out of credits) keep waiting for Groq instead
                        # of failing a call that would succeed in seconds.
                        if is_provider_account_error(overflow_error):
                            _OVERFLOW_DISABLED_UNTIL[overflow_config.provider] = _time.time() + float(
                                os.environ.get("DIRECTOR_PROVIDER_COOLDOWN_SECONDS", "900")
                            )
                        print(f"[pool] overflow to {overflow_config.provider} failed; waiting for {config.provider} capacity")
            if local_wait is None:
                raise last_error or RuntimeError("All configured API keys are exhausted for the UTC day.")
            wait_for = min(remaining, max(0.25, float(local_wait), last_retry_after))
            print(
                f"[pool] all keys busy; waiting {wait_for:.2f}s for capacity "
                f"(bounded at {max_capacity_wait:.1f}s)"
            )
            slept = 0.0
            while slept < wait_for:
                _check_canceled(job_id)
                step = min(0.5, wait_for - slept)
                _time.sleep(step)
                slept += step
            capacity_wait_seconds += wait_for
            tried_keys.clear()
            last_retry_after = 0.0
            entry = checkout_distinct(tried_keys)
            if entry is not None:
                client = entry.client
            continue
        _check_canceled(job_id)
        attempts += 1
        if entry is not None:
            tried_keys.add(entry.key)
        try:
            # Reserve the projected token load before the network call. This
            # keeps concurrent scenes (and a retry after timeout) from choosing
            # the same apparently-idle key while it is already busy.
            if entry is not None and not hasattr(pool, "checkout"):
                pool.record(entry, estimated)
            response = client.chat.completions.create(**kwargs)
            if job_id:
                try:
                    from run_log import log_llm_call
                    from run_log import usage_details_from_object

                    response_usage = getattr(response, "usage", None)
                    usage_details = usage_details_from_object(response_usage)
                    usage_details["queue_time_ms"] = (
                        float(usage_details.get("queue_time_ms", 0.0) or 0.0)
                        + capacity_wait_seconds * 1000.0
                    )
                    choice = response.choices[0] if getattr(response, "choices", None) else None
                    message = getattr(choice, "message", None)
                    response_payload = {
                        "content": getattr(message, "content", None),
                        "reasoning_content": getattr(message, "reasoning_content", None),
                        "finish_reason": getattr(choice, "finish_reason", None),
                    }
                    log_llm_call(
                        job_id=job_id,
                        stage=stage,
                        provider=config.provider,
                        model=config.model,
                        key_prefix=_key_fingerprint(entry.key) if entry is not None else "",
                        prompt_tokens=int(usage_details.pop("prompt_tokens", 0)),
                        completion_tokens=int(usage_details.pop("completion_tokens", 0)),
                        latency_ms=(_time.perf_counter() - started) * 1000,
                        retries=max(0, attempts - 1),
                        finish_reason=getattr(choice, "finish_reason", None),
                        response_id=getattr(response, "id", None),
                        service_tier=getattr(response, "service_tier", None),
                        usage_source="provider_reported" if response_usage is not None else "unavailable_from_provider",
                        request_payload=request_payload,
                        response_payload=response_payload,
                        **usage_details,
                    )
                except Exception:  # noqa: BLE001 — logging never breaks the call
                    pass
            if entry is not None and pool is not None and hasattr(pool, "reconcile"):
                try:
                    usage = getattr(response, "usage", None)
                    pool.reconcile(entry, estimated, int(getattr(usage, "total_tokens", 0) or estimated))
                except Exception:  # noqa: BLE001 — accounting never breaks the call
                    pass
            return response
        except RateLimitError as exc:
            last_error = exc
            release_failed_reservation(entry)
            match = __import__("re").search(
                r"try again in\s+([0-9]+(?:\.[0-9]+)?)s", str(exc), __import__("re").I
            )
            if match:
                last_retry_after = max(last_retry_after, float(match.group(1)) + 0.25)
            if entry is not None and pool is not None:
                error_lower = str(exc).lower()
                sev = (
                    "day" if "per day" in error_lower or "daily" in error_lower
                    else "hour" if "per hour" in error_lower or "hourly" in error_lower
                    else "minute"
                )
                pool.quarantine(entry, severity=sev)
                print(
                    f"[pool] 429 on key {_key_fingerprint(entry.key)} (severity={sev}); "
                    f"retrying on next distinct key ({attempts}/{attempt_limit})"
                )
            if attempts >= attempt_limit or pool is None or pool.size < 2:
                if job_id:
                    try:
                        from run_log import log_llm_call

                        log_llm_call(
                            job_id=job_id,
                            stage=stage,
                            provider=config.provider,
                            model=config.model,
                            key_prefix=_key_fingerprint(entry.key) if entry is not None else "",
                            prompt_tokens=0,
                            completion_tokens=0,
                            latency_ms=(_time.perf_counter() - started) * 1000,
                            retries=max(0, attempts - 1),
                            status="429_quarantined",
                            error=str(exc)[:300],
                            queue_time_ms=capacity_wait_seconds * 1000.0,
                            usage_source="unavailable_failed_call",
                            request_payload=request_payload,
                            response_payload={"error": str(exc)},
                        )
                    except Exception:  # noqa: BLE001
                        pass
                raise
            try:
                entry2 = checkout_distinct(tried_keys)
                if entry2 is None:
                    if capacity_wait_enabled:
                        entry = None
                        client = None
                        continue
                    raise last_error
                client, entry = entry2.client, entry2
            except Exception:  # noqa: BLE001 — all keys exhausted
                raise last_error
        except Exception as exc:  # noqa: BLE001 — classify transport failures below
            release_failed_reservation(entry)
            if job_id:
                try:
                    from run_log import log_llm_call
                    log_llm_call(
                        job_id=job_id, stage=stage, provider=config.provider,
                        model=config.model,
                        key_prefix=_key_fingerprint(entry.key) if entry is not None else "",
                        prompt_tokens=0, completion_tokens=0,
                        latency_ms=(_time.perf_counter() - started) * 1000,
                        retries=max(0, attempts - 1), status="error",
                        error=str(exc)[:1000], usage_source="unavailable_failed_call",
                        request_payload=request_payload,
                        response_payload={"error": str(exc)},
                    )
                except Exception:
                    pass
            if (
                _is_transient_transport_error(exc)
                and pool is not None
                and entry is not None
                and attempts < attempt_limit
            ):
                try:
                    entry2 = checkout_distinct(tried_keys)
                    if entry2 is not None:
                        print(
                            f"[pool] transient transport error on key {_key_fingerprint(entry.key)}; "
                            f"retrying on next distinct key ({attempts}/{attempt_limit})"
                        )
                        client, entry = entry2.client, entry2
                        continue
                except Exception:  # noqa: BLE001 — preserve the original transport error
                    pass
            raise

    raise last_error or RuntimeError("pooled_create failed.")
