import tts_engine
from tts_engine import prosody_plan, speech_prep


def test_written_forms_speak_like_a_person_reads_them():
    assert speech_prep("NASA started in 1958") == "NASA started in nineteen fifty-eight"
    assert speech_prep("by 2020 and 2005") == "by twenty twenty and two thousand five"
    assert speech_prep("the 1960s") == "the nineteen sixties"
    assert speech_prep("every 6-7 months") == "every 6 to 7 months"
    assert speech_prep("it grew 5x") == "it grew 5 times"
    assert speech_prep("40% of 1,200 users") == "40% of 1,200 users"   # not years


def test_questions_and_short_sentences_carry_their_own_delivery():
    plan = prosody_plan("So where does it stop? Faster and faster. "
                        "Each new model designs a slightly better successor than the last one did. That's it.")
    question, short, normal, last = plan
    assert question["speed"] < 1.0 and question["pause"] >= 0.45
    assert short["speed"] < question["speed"] and short["pause"] > normal["pause"]
    assert normal["speed"] == 1.0
    assert last["pause"] == 0.0


def test_kokoro_is_the_narrator_when_its_files_exist(monkeypatch, tmp_path):
    model, voices = tmp_path / "m.onnx", tmp_path / "v.bin"
    model.write_bytes(b"x"), voices.write_bytes(b"x")
    monkeypatch.setattr(tts_engine, "KOKORO_MODEL", str(model))
    monkeypatch.setattr(tts_engine, "KOKORO_VOICES", str(voices))
    for requested in ("auto", "kokoro", "piper"):
        monkeypatch.setattr(tts_engine, "TTS_BACKEND", requested)
        assert tts_engine.resolve_backend() == "kokoro"
    monkeypatch.setattr(tts_engine, "KOKORO_MODEL", str(tmp_path / "missing.onnx"))
    monkeypatch.setattr(tts_engine, "TTS_BACKEND", "kokoro")
    try:
        tts_engine.resolve_backend()
    except RuntimeError as error:
        assert "missing" in str(error)
    else:
        raise AssertionError("production must fail closed without the model")


def test_sentences_voice_in_parallel_but_keep_their_order(monkeypatch):
    import threading
    import time

    import numpy as np

    import tts_engine

    active, peak = [0], [0]
    guard = threading.Lock()

    class Tokenizer:
        def phonemize(self, text, lang):
            return text

    class FakeKokoro:
        tokenizer = Tokenizer()

        def create(self, phonemes, voice, is_phonemes, speed):
            with guard:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05 if phonemes.startswith("One") else 0.01)
            with guard:
                active[0] -= 1
            return np.full(2400, 0.5 + len(phonemes) / 1000, dtype=np.float32), 24000

    monkeypatch.setattr(tts_engine, "_kokoro", lambda: FakeKokoro())
    monkeypatch.setattr(tts_engine, "_sentence_executor", None)
    monkeypatch.setenv("KOKORO_SENTENCE_WORKERS", "2")
    tts_engine._take_cache.clear()
    text = "One long opening sentence here. Two. Three is a little longer. Four ends it."
    voiced, sr = tts_engine._kokoro_speech(text, 1.0)
    plan = tts_engine.prosody_plan(tts_engine.speech_prep(text))
    assert peak[0] == 2
    assert [round(float(audio.max()), 3) for audio, *_ in voiced] == [
        round(0.5 + len(item["text"]) / 1000, 3) for item in plan
    ]
    assert [pause for _, pause, *_ in voiced] == [item["pause"] for item in plan]
