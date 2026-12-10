"""Duration accuracy: one measured re-voicing step, not script rewrites."""
from pathlib import Path

import pytest

import director
import duration_calibrator
import tts_engine


@pytest.fixture
def fake_voice(monkeypatch):
    """A neural voice: 9 s of speech (elasticity ~0.7) plus 1 s of designed pauses."""
    calls = []

    def synthesize(text, path, voice=None, job_id=None, rate_scale=1.0, pause_scale=1.0):
        calls.append((rate_scale, pause_scale))
        Path(path).write_text(str(9.0 * (1 + 0.7 * (rate_scale - 1)) + 1.0 * rate_scale * pause_scale))
        return Path(path)

    monkeypatch.setattr(tts_engine, "synthesize", synthesize)
    monkeypatch.setattr(tts_engine, "audio_duration_seconds", lambda p: float(Path(p).read_text()))
    monkeypatch.setattr(tts_engine, "designed_pause_seconds", lambda text: 1.0)
    # the calibrated estimate of the normal-rate take
    monkeypatch.setattr(duration_calibrator, "estimate_text_seconds", lambda text, profile=None: 10.0)
    return calls


def test_take_inside_budget_is_kept_with_one_pass(fake_voice, tmp_path):
    fit = tts_engine.synthesize_to_duration("x", tmp_path / "a.wav", 10.1)
    assert fit["passes"] == 1 and fake_voice == [(1.0, 1.0)]


def test_long_text_is_voiced_faster_in_one_predicted_take(fake_voice, tmp_path):
    out = tmp_path / "a.wav"
    fit = tts_engine.synthesize_to_duration("x", out, 9.4)
    assert fit["passes"] == 1 and fake_voice[0][0] < 1.0
    assert fit["base_seconds"] == pytest.approx(10.0, rel=0.03)   # normal-rate length, for calibration
    assert abs(fit["duration_seconds"] - 9.4) <= 0.3
    assert float(out.read_text()) == pytest.approx(fit["duration_seconds"])
    assert not (tmp_path / "a.fit.wav").exists()


def test_small_miss_is_closed_by_pauses_without_a_new_voice(fake_voice, monkeypatch, tmp_path):
    monkeypatch.setattr(duration_calibrator, "estimate_text_seconds", lambda text, profile=None: 11.0)
    fit = tts_engine.synthesize_to_duration("x", tmp_path / "a.wav", 10.2)   # estimate 10 % high: lands short
    assert abs(fit["duration_seconds"] - 10.2) <= 0.31
    assert fit["passes"] == 1 and fit["pause_scale"] > 1.0


def test_wrong_estimate_is_corrected_by_a_measured_revoice(fake_voice, monkeypatch, tmp_path):
    # The revoice needs a second pass; pin it so the result does not depend
    # on the TTS_FIT_MAX_PASSES of the machine running the tests.
    monkeypatch.setattr(tts_engine, "TTS_FIT_MAX_PASSES", 2)
    monkeypatch.setattr(duration_calibrator, "estimate_text_seconds", lambda text, profile=None: 14.0)
    fit = tts_engine.synthesize_to_duration("x", tmp_path / "a.wav", 11.0)
    assert fit["passes"] == 2
    assert abs(fit["duration_seconds"] - 11.0) <= 0.33


def test_one_pass_setting_never_revoices(fake_voice, monkeypatch, tmp_path):
    # Oracle runs with TTS_FIT_MAX_PASSES=1: a wrong estimate is narrowed with
    # pauses only and the single voiced take is kept.
    monkeypatch.setattr(tts_engine, "TTS_FIT_MAX_PASSES", 1)
    monkeypatch.setattr(duration_calibrator, "estimate_text_seconds", lambda text, profile=None: 14.0)
    fit = tts_engine.synthesize_to_duration("x", tmp_path / "a.wav", 11.0)
    assert fit["passes"] == 1
    assert len({rate for rate, _pause in fake_voice}) == 1
    assert float((tmp_path / "a.wav").read_text()) == pytest.approx(fit["duration_seconds"])


def test_rate_stays_in_a_natural_range(fake_voice, tmp_path):
    fit = tts_engine.synthesize_to_duration("x", tmp_path / "a.wav", 5.0)
    assert all(tts_engine.TTS_FIT_MIN_RATE <= r <= tts_engine.TTS_FIT_MAX_RATE for r, _ in fake_voice)
    assert tts_engine.TTS_FIT_MIN_RATE >= 0.9          # never faster than ~1.1x pace
    assert fit["duration_seconds"] > 5.0  # does not destroy speech to hit a bad budget


def test_short_take_covered_by_boundary_pause_is_accepted(fake_voice, tmp_path):
    fit = tts_engine.synthesize_to_duration("x", tmp_path / "a.wav", 10.5, accept_under_seconds=0.6)
    assert fit["passes"] == 1


def test_scene_speech_target_uses_pause_headroom():
    goal = tts_engine.scene_speech_target(
        {"target_scene_seconds": 10.0, "target_spoken_seconds": 9.6}, 0.9
    )
    assert goal["target_seconds"] == 9.6
    assert goal["accept_under_seconds"] == pytest.approx(0.5)


def _plan(words_per_scene):
    return {"title": "t", "scenes": [
        {"id": i + 1, "narration_beats": [
            {"beat_id": f"b{i}", "narration": " ".join(["word"] * n), "visual_action": f"show {i}"}
        ]}
        for i, n in enumerate(words_per_scene)
    ]}


def test_scene_a_few_words_off_its_share_is_not_fatal():
    # Previously: "Scene 2 narration has 41 words; its hard required range is 33-39".
    budgets = [{**c, "required_narration_beats": 1}
               for c in director._duration_scene_word_contracts(108, 3)]
    director._validate_director_scene_contract(_plan([36, 41, 31]), budgets)


def test_collapsed_scene_is_still_rejected():
    budgets = [{**c, "required_narration_beats": 1}
               for c in director._duration_scene_word_contracts(108, 3)]
    with pytest.raises(ValueError):
        director._validate_director_scene_contract(_plan([36, 12, 36]), budgets)


def test_short_total_script_still_repairs_scenes_inside_the_pacing_range(monkeypatch):
    # Regression for the relaxed gate: 131/161 words (81%) with every scene
    # within +/-30% must still send the short scenes to repair.
    contracts = director._duration_scene_word_contracts(161, 3)
    plan = _plan([44, 44, 43])
    plan["duration_preflight"] = {"status": "fail", "reason": "narration_too_short"}
    seen = []

    def fake_call(*args, **kwargs):
        seen.append(kwargs.get("stage"))
        raise RuntimeError("stop after selection")

    monkeypatch.setattr(director, "_call_json", fake_call)
    try:
        director._repair_duration_in_batches(plan, 60, contracts, 4000, None, 1)
    except Exception:  # noqa: BLE001 - only the selection matters here
        pass
    assert seen, "short scenes were not selected for repair"

    plan["duration_preflight"] = {"status": "pass"}
    seen.clear()
    # Total passes and every scene is within its pacing range (one beat each,
    # 30-word shares): a 34-word scene no longer costs an LLM repair call.
    unchanged = director._repair_duration_in_batches(
        _plan([34, 27, 30]) | {"duration_preflight": {"status": "pass"}},
        30, director._duration_scene_word_contracts(90, 3), 4000, None, 1,
    )
    assert seen == [] and unchanged["scenes"]
