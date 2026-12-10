"""Diagram template library: validation, layout and word-cued rendering."""

import json
import subprocess

import pytest

import diagram_templates as dt
import scene_renderer
from tts_engine import FFMPEG_BIN, FFPROBE_BIN

SAMPLES = {
    "process": {"steps": [{"label": "Microphone listens", "detail": "Hears the hum"},
                          {"label": "Chip flips the wave"}, {"label": "Waves cancel"}]},
    "comparison": {"left": {"title": "Simple interest", "points": [{"label": "Interest on principal only"}]},
                   "right": {"title": "Compound interest", "points": [{"label": "Interest on interest"}]},
                   "verdict": "Compounding wins over time"},
    "parts": {"object": "Animal cell", "parts": [{"label": "Nucleus"}, {"label": "Mitochondria"}, {"label": "Membrane"}]},
    "cycle": {"center": "Water cycle", "stages": [{"label": "Evaporation"}, {"label": "Condensation"}, {"label": "Rain"}]},
    "chart": {"kind": "line", "unit": "$", "x": ["0", "10", "20"],
              "series": [{"label": "Compound", "values": [1000, 1629, 2653]}]},
    "timeline": {"events": [{"when": "1796", "label": "First vaccine"}, {"when": "1980", "label": "Smallpox gone"}]},
    "keyterm": {"term": "Inflation", "definition": "A general rise in prices over time."},
    "stat": {"stats": [{"value": "8%", "label": "yearly inflation"}, {"value": "2%", "label": "target"}]},
}


@pytest.mark.parametrize("template", sorted(SAMPLES))
def test_every_template_validates_and_draws_all_its_labels(template):
    data = dt.validate_visual(template, SAMPLES[template])
    diagram = dt.build_diagram(template, data, "A title", dt.THEMES["clean"], captions=True)
    assert diagram.elements
    svg = diagram.frame({e.id: 1.0 for e in diagram.elements}, diagram.elements[0].id)
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    for label in dt.spoken_labels(template, data):
        first_word = label.split()[0]
        assert first_word.replace("&", "&amp;") in svg


@pytest.mark.parametrize("bad, message", [
    (("process", {"steps": [{"label": "Only one"}]}), "steps"),
    (("chart", {"kind": "bar", "bars": [{"label": "A", "value": "lots"}, {"label": "B", "value": 2}]}), "number"),
    (("chart", {"kind": "line", "x": ["a", "b"], "series": [{"label": "s", "values": [1]}]}), "exactly 2"),
    (("keyterm", {"term": "t", "definition": "d", "symbols": [{"symbol": "x", "label": "y"}]}), "formula"),
    (("hologram", {}), "unknown template"),
])
def test_invalid_visuals_are_rejected_with_a_reason(bad, message):
    with pytest.raises(dt.VisualError, match=message):
        dt.validate_visual(*bad)


def test_text_is_measured_with_the_drawing_font():
    assert dt.text_width("WWWW", 20) > dt.text_width("iiii", 20)
    assert dt.text_width("Label", 20, 700) >= dt.text_width("Label", 20, 400)
    lines = dt.wrap("one two three four five six seven eight nine ten", 20, 120)
    assert len(lines) > 1 and all(dt.text_width(line, 20) <= 120 for line in lines)


def _words(text, start=0.3, step=0.35):
    out = []
    for i, word in enumerate(text.split()):
        out.append({"word": word, "start": round(start + i * step, 3), "end": round(start + i * step + 0.3, 3)})
    return out


def test_elements_appear_when_their_cue_is_said_and_missing_cues_are_reported():
    data = dt.validate_visual("process", SAMPLES["process"])
    diagram = dt.build_diagram("process", data, "t", dt.THEMES["clean"])
    words = _words("First the microphone listens. Then the chip flips the wave. Nothing else.")
    schedule = scene_renderer.schedule_elements(diagram, words, 8.0)
    assert schedule["starts"]["step_0"] == pytest.approx(words[2]["start"])
    assert schedule["starts"]["step_1"] == pytest.approx(words[6]["start"])
    assert schedule["missed"] == ["step_2"]
    # The unsaid step still appears, after the ones before it.
    assert schedule["starts"]["step_2"] > schedule["starts"]["step_1"]
    # Arrows draw into the step they point at.
    assert schedule["starts"]["arrow_1"] < schedule["starts"]["step_1"]


def test_caption_lines_break_at_sentences_and_stay_short():
    words = _words("One two three. " + " ".join(f"w{i}" for i in range(20)))
    lines = scene_renderer.caption_lines(words)
    assert lines[0] == (0, 3)
    assert all(end - start <= scene_renderer.CAPTION_MAX_WORDS for start, end in lines)
    assert lines[-1][1] == len(words)


def test_render_scene_makes_a_synced_concat_compatible_segment(tmp_path):
    wav = tmp_path / "narration.wav"
    subprocess.run([FFMPEG_BIN, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=220:duration=3",
                    "-ar", "24000", "-ac", "1", str(wav)], check=True)
    data = dt.validate_visual("cycle", SAMPLES["cycle"])
    words = _words("In the water cycle evaporation lifts water, condensation makes clouds, then rain falls.", step=0.22)
    info = scene_renderer.render_scene(template="cycle", data=data, title="Water cycle", theme=dt.THEMES["blueprint"],
                                       words=words, audio_wav=wav, scene_dir=tmp_path / "scene_001", captions=True)
    segment = tmp_path / "scene_001" / "segment.mp4"
    assert (tmp_path / "scene_001" / "scene.png").is_file()
    probe = json.loads(subprocess.run(
        [FFPROBE_BIN, "-v", "error", "-show_entries", "stream=codec_name,r_frame_rate,sample_rate,channels",
         "-of", "json", str(segment)], capture_output=True, text=True, check=True).stdout)
    video, audio = probe["streams"][0], probe["streams"][1]
    assert video["codec_name"] == "h264" and video["r_frame_rate"] == "24/1"
    assert audio["codec_name"] == "aac" and audio["sample_rate"] == "48000" and audio["channels"] == 1
    assert info["duration_seconds"] == pytest.approx(3 + scene_renderer.SCENE_TAIL_SECONDS, abs=0.15)
    assert info["cues_said"] == info["cues_total"] == 3 and info["cues_missed"] == []
    assert 3 < info["frames_drawn"] < 24 * 4


def test_headings_use_their_cue_when_said_and_otherwise_follow_their_content():
    data = dt.validate_visual("comparison", SAMPLES["comparison"])
    diagram = dt.build_diagram("comparison", data, "t", dt.THEMES["clean"])
    assert dt.spoken_labels("comparison", data) == ["Interest on principal only", "Interest on interest"]
    words = _words("Simple interest pays interest on principal only, while the other kind pays interest on interest.")
    schedule = scene_renderer.schedule_elements(diagram, words, 9.0)
    assert schedule["starts"]["left_title"] == pytest.approx(words[0]["start"])      # said: its own cue
    assert schedule["starts"]["right_title"] == pytest.approx(schedule["starts"]["right_point_0"] - 0.4)
    assert schedule["missed"] == []


def test_keyterm_with_formula_and_symbols_draws_every_symbol():
    data = dt.validate_visual("keyterm", {
        "term": "Compound interest", "definition": "Interest on interest.", "formula": "A = P(1 + r)^t",
        "symbols": [{"symbol": "P", "label": "principal"}, {"symbol": "r", "label": "rate"}],
    })
    diagram = dt.build_diagram("keyterm", data, "A title", dt.THEMES["clean"])
    assert [e.id for e in diagram.elements] == ["term", "formula", "symbol_0", "symbol_1"]
    assert dt.spoken_labels("keyterm", data) == ["Compound interest", "principal", "rate"]
    svg = diagram.frame({e.id: 1.0 for e in diagram.elements}, "formula")
    assert "principal" in svg and "rate" in svg


def test_a_diagram_that_cannot_be_laid_out_is_a_visual_error(monkeypatch):
    def broken(data, diagram, box):
        raise ZeroDivisionError("layout")

    monkeypatch.setitem(dt._BUILDERS, "process", broken)
    with pytest.raises(dt.VisualError, match="cannot be drawn"):
        dt.validate_visual("process", SAMPLES["process"])


def test_icons_come_from_the_label_head_noun_or_not_at_all():
    from diagram_icons import ICONS, icon_for

    assert icon_for("memory B cells") == "cell"
    assert icon_for("TLS encryption") == "lock"
    assert icon_for("Fermat") is None  # no concept named: no icon rather than a wrong one
    assert icon_for("Fermat", "rises every year") == "calendar"
    assert set(ICONS) >= {"money", "lock", "virus", "cycle"}


def test_cards_carry_their_colour_and_icon():
    import diagram_templates as dt

    data = dt.validate_visual("process", {"steps": [{"label": "wages rise", "detail": "labour costs"},
                                                    {"label": "prices rise"}]})
    diagram = dt.build_diagram("process", data, "Cost push", dt.THEMES["clean"])
    svg = diagram.frame({e.id: 1.0 for e in diagram.elements}, None)
    assert 'url(#dots)' in svg and dt.THEMES["clean"]["palette"][0] in svg
    assert 'stroke-linecap="round" stroke-linejoin="round"><path d="M3 17l6-6' in svg  # the "rise" icon


def test_hung_scene_encode_is_killed_and_retried_once(tmp_path, monkeypatch):
    import subprocess

    import scene_renderer as sr

    output = tmp_path / "segment.mp4"
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(kwargs["timeout"])
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        output.write_bytes(b"mp4")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(sr.subprocess, "run", fake_run)
    assert sr._encode(["ffmpeg"], output, sr.encode_timeout(10)) == 2
    assert calls == [sr.encode_timeout(10)] * 2
    assert sr.encode_timeout(10) < sr.encode_timeout(30) < 300

    calls.clear()
    monkeypatch.setattr(sr.subprocess, "run", lambda cmd, **kw: (calls.append(1), subprocess.CompletedProcess(cmd, 1, "", "boom"))[1])
    with pytest.raises(sr.SceneRenderError, match="after 2 attempts"):
        sr._encode(["ffmpeg"], tmp_path / "other.mp4", 5)
    assert len(calls) == 2
