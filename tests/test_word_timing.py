"""Word-level narration timings: Kokoro durations -> spoken words -> written words."""

import onnx
from onnx import TensorProto, helper

import word_timing
from word_timing import (
    DURATION_TENSOR, TIMED_OUTPUT, align_display_words, derive_timed_model, find_phrase,
    iter_sentences, move_timings, read_timings, timings_path, word_spans_from_phonemes, write_timings,
)


def test_each_phoneme_group_times_its_word():
    phonemes = "ðə mˈun ɡlˈOz."
    starts = [i * 0.1 for i in range(len(phonemes))]
    ends = [s + 0.1 for s in starts]
    spans = word_spans_from_phonemes(["The", "Moon", "glows."], phonemes, starts, ends)
    assert [s["word"] for s in spans] == ["The", "Moon", "glows."]
    assert spans[0]["start"] == 0.0 and abs(spans[0]["end"] - 0.2) < 1e-9
    assert abs(spans[1]["start"] - 0.3) < 1e-9
    assert spans[2]["end"] <= ends[-1]
    assert all(a["end"] <= b["start"] + 1e-9 for a, b in zip(spans, spans[1:]))


def test_merged_phoneme_groups_are_realigned_from_each_words_phonemes():
    # The phonemizer joined "of the" into one group: 3 groups for 4 words.
    phonemes = "kˈɔːz ʌvðə sˈʌn"
    starts = [i * 0.1 for i in range(len(phonemes))]
    ends = [s + 0.1 for s in starts]
    spans = word_spans_from_phonemes(
        ["cause", "of", "the", "Sun"], phonemes, starts, ends, word_phonemes=["kˈɔːz", "ʌv", "ðə", "sˈʌn"],
    )
    assert [s["word"] for s in spans] == ["cause", "of", "the", "Sun"]
    starts_out = [s["start"] for s in spans]
    assert starts_out == sorted(starts_out)
    assert spans[1]["start"] < spans[2]["start"] < spans[3]["start"]


def test_written_words_take_the_time_of_how_they_were_spoken():
    spoken = [
        {"word": "In", "start": 0.0, "end": 0.2},
        {"word": "nineteen", "start": 0.2, "end": 0.6},
        {"word": "sixty-nine,", "start": 0.6, "end": 1.1},
        {"word": "people", "start": 1.3, "end": 1.7},
        {"word": "watched.", "start": 1.7, "end": 2.2},
    ]
    words = align_display_words("In 1969, people watched.", spoken)
    assert [w["word"] for w in words] == ["In", "1969,", "people", "watched."]
    assert words[1]["start"] == 0.2 and words[1]["end"] == 1.1
    assert words[3]["start"] == 1.7 and words[3]["end"] == 2.2


def test_sidecar_follows_the_audio_file(tmp_path):
    first, second = tmp_path / "a.wav", tmp_path / "b.wav"
    write_timings(first, [{"word": "hi", "start": 0.0, "end": 0.3}], "kokoro_durations")
    move_timings(first, second)
    assert not timings_path(first).exists()
    assert read_timings(second)["source"] == "kokoro_durations"
    timings_path(second).write_text("not json", encoding="utf-8")
    assert read_timings(second) is None


def test_label_cues_match_spoken_content_words_in_order():
    words = [{"word": w} for w in "First the microphone quietly listens to the hum. Then waves cancel out.".split()]
    assert find_phrase(words, "Microphone listens") == 2
    assert find_phrase(words, "Waves cancel") == 9
    assert find_phrase(words, "Listening") == 4          # stem match
    assert find_phrase(words, "Listens microphone") is None  # order matters
    assert find_phrase(words, "Speaker plays") is None
    assert find_phrase(words, "the hum", after_index=8) is None


def test_sentences_split_on_terminal_punctuation():
    words = [{"word": w} for w in "One two. Three? Four".split()]
    assert [[w["word"] for w in s] for s in iter_sentences(words)] == [["One", "two."], ["Three?"], ["Four"]]


def _tiny_model(path):
    node = helper.make_node("Identity", ["x"], [DURATION_TENSOR])
    audio = helper.make_node("Identity", ["x"], ["audio"])
    graph = helper.make_graph(
        [node, audio], "g",
        [helper.make_tensor_value_info("x", TensorProto.INT64, [1])],
        [helper.make_tensor_value_info("audio", TensorProto.INT64, [1])],
    )
    onnx.save(helper.make_model(graph), str(path))


def test_timed_model_adds_one_duration_output_and_is_cached(tmp_path, monkeypatch):
    source = tmp_path / "kokoro.onnx"
    _tiny_model(source)
    derived = derive_timed_model(source, tmp_path / "timed.onnx")
    outputs = [o.name for o in onnx.load(str(derived)).graph.output]
    assert outputs == ["audio", TIMED_OUTPUT]
    monkeypatch.delenv("KOKORO_TIMED_MODEL", raising=False)
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "work"))
    cached = word_timing.timed_kokoro_model(source)
    assert cached is not None and cached.is_file()
    assert word_timing.timed_kokoro_model(source) == cached


def test_timed_model_is_skipped_when_the_graph_has_no_duration_tensor(tmp_path, monkeypatch):
    source = tmp_path / "other.onnx"
    graph = helper.make_graph(
        [helper.make_node("Identity", ["x"], ["audio"])], "g",
        [helper.make_tensor_value_info("x", TensorProto.INT64, [1])],
        [helper.make_tensor_value_info("audio", TensorProto.INT64, [1])],
    )
    onnx.save(helper.make_model(graph), str(source))
    monkeypatch.delenv("KOKORO_TIMED_MODEL", raising=False)
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "work"))
    assert word_timing.timed_kokoro_model(source) is None
