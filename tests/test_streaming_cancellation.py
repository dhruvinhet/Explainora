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
