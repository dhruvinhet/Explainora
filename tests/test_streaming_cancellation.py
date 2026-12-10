"""A canceled streaming job must stop before spending more LLM/TTS work."""
import pytest

import segment_pipeline


class Canceled(RuntimeError):
    pass


def _plan(n):
    return {"title": "t", "scenes": [
        {"id": i + 1, "narration": f"Scene {i + 1} narration.", "visual_prompt": "box",
         "target_scene_seconds": 3.0}
        for i in range(n)
    ]}


def test_cancel_after_planning_builds_no_scene(monkeypatch, tmp_path):
    monkeypatch.setattr(segment_pipeline, "WORK_DIR", tmp_path)
    built = []
    monkeypatch.setattr(segment_pipeline, "_build_segment", lambda *a, **k: built.append(a))
    monkeypatch.setattr(segment_pipeline, "synthesize_to_duration", lambda *a, **k: built.append("tts"))

    def cancel():
        raise Canceled()

    with pytest.raises(Canceled):
        segment_pipeline.run_streaming_pipeline(
            "abcdef000001", {"prompt": "p", "duration_seconds": 20}, plan=_plan(3),
            cancel_check=cancel,
        )
    assert built == []


def test_cancel_mid_render_stops_remaining_scenes(monkeypatch, tmp_path):
    monkeypatch.setattr(segment_pipeline, "WORK_DIR", tmp_path)
    monkeypatch.setattr(segment_pipeline, "SCENE_WORKERS", 1)
    state = {"canceled": False}
    built = []

    def fake_tts(text, path, target, **kwargs):
        path.write_bytes(b"RIFF")
        return {"duration_seconds": 1.0, "base_seconds": 1.0, "rate_scale": 1.0, "passes": 1}

    monkeypatch.setattr(segment_pipeline, "synthesize_to_duration", fake_tts)
    monkeypatch.setattr(segment_pipeline, "audio_duration_seconds", lambda path: 1.0)

    def fake_build(job_id, scene, *args, **kwargs):
        built.append(scene["id"])
        state["canceled"] = True  # user cancels while scene 1 renders
        return {"scene_id": scene["id"], "duration_seconds": 1.0}

    monkeypatch.setattr(segment_pipeline, "_build_segment", fake_build)

    def cancel():
        if state["canceled"]:
            raise Canceled()

    with pytest.raises(Canceled):
        segment_pipeline.run_streaming_pipeline(
            "abcdef000002", {"prompt": "p", "duration_seconds": 20}, plan=_plan(4),
            cancel_check=cancel,
        )
    assert built == [1]


def test_cancel_stops_a_call_waiting_for_groq_capacity(monkeypatch):
    """Measured: a canceled job still made a visual call ~40 s later after
    queueing behind Groq TPM. The LLM boundary must honor cancellation."""
    import pytest
    import api_key_pool
    import llm_provider
    from llm_provider import LLMConfig

    class FullPool:
        provider = "groq"

        def entries(self):
            return [object()]

        def checkout(self, estimated, exclude_keys=None):
            return None

        def seconds_until_capacity(self, estimated):
            return 40.0

    monkeypatch.setattr(api_key_pool, "provider_pool", lambda provider, model=None: FullPool())
    monkeypatch.setattr(llm_provider, "capacity_overflow_target", lambda config: None)
    slept = []
    monkeypatch.setattr("time.sleep", lambda seconds: slept.append(seconds))

    class Canceled(RuntimeError):
        pass

    def hook(job_id):
        if job_id == "job-x" and len(slept) >= 2:
            raise Canceled(job_id)

    monkeypatch.setattr(llm_provider, "_CANCEL_HOOK", hook)
    groq = LLMConfig(provider="groq", model="m", api_key="g", base_url="u", default_headers={})
    with pytest.raises(Canceled):
        llm_provider.pooled_create(None, groq, {
            "model": "m", "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 100, "_job_id": "job-x",
        })
    assert sum(slept) <= 1.0  # stopped within one 0.5 s slice, not after 40 s


def test_app_installs_the_llm_cancel_hook():
    import app
    import llm_provider

    assert llm_provider._CANCEL_HOOK is app._raise_if_job_canceled
