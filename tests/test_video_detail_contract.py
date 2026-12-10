"""#13 measured chapters, #14 visual warnings, #23 request details."""
import json
from pathlib import Path

import app as app_module
import quality_report

JOB_ID = "abcdef123456"


def _streaming_manifest(durations):
    return {
        "request": {"prompt": "Ground effect", "target_duration_seconds": 30, "audience": "developer", "style": "ocean"},
        "plan": {"title": "Ground effect", "scenes": [
            {"id": index + 1, "teaching_beat": f"Beat {index + 1}", "narration": f"Narration {index + 1}."}
            for index in range(len(durations))
        ]},
        "segments": [{"scene_id": index + 1, "duration_seconds": value} for index, value in enumerate(durations)],
        "final_duration_seconds": sum(durations),
        "captions_burned_in": False,
        "quality": {"evaluated": True, "visual_warnings": [
            {"code": "fallback_visual", "message": "m", "scene_ids": [2]},
        ]},
    }


def test_chapters_start_at_measured_boundaries_not_an_even_split():
    # Equal split of 28.08 s over 3 scenes would put chapter two at 9.36 s.
    timeline = app_module._manifest_scene_timeline(_streaming_manifest([8.88, 9.6, 9.6]))
    assert timeline == {0: (0.0, 8.88), 1: (8.88, 9.6), 2: (18.48, 9.6)}


def test_batch_manifest_uses_each_scene_audio_duration():
    manifest = {"scenes": [
        {"id": 2, "audio_duration_seconds": 5.5},
        {"id": 1, "audio_duration_seconds": 4.25},
    ]}
    assert app_module._manifest_scene_timeline(manifest) == {0: (0.0, 4.25), 1: (4.25, 5.5)}


def test_missing_or_invalid_timings_are_never_guessed():
    assert app_module._manifest_scene_timeline({}) == {}
    assert app_module._manifest_scene_timeline({"segments": [{"scene_id": 1, "duration_seconds": "nan"}]}) == {}
    assert app_module._manifest_scene_timeline({"segments": [{"scene_id": 1}]}) == {}


def test_local_detail_returns_timing_request_captions_and_warnings(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module.supabase_store, "enabled", False)
    monkeypatch.setattr(app_module, "OUTPUT_DIR", tmp_path)
    job_dir = tmp_path / JOB_ID
    job_dir.mkdir()
    (job_dir / "final.mp4").write_bytes(b"x")
    (job_dir / "manifest.json").write_text(json.dumps(_streaming_manifest([8.88, 9.6])))
    body = app_module.app.test_client().get(f"/api/videos/{JOB_ID}").get_json()
    assert [(scene["startSec"], scene["durationSec"]) for scene in body["scenes"]] == [(0.0, 8.88), (8.88, 9.6)]
    assert body["captionsBurnedIn"] is False
    assert body["visualWarnings"][0]["code"] == "fallback_visual"
    assert body["request"] == {
        "prompt": "Ground effect", "audience": "developer", "style": "ocean",
        "durationSec": 30, "sourceDocument": None,
    }


def test_hosted_detail_includes_the_source_document(monkeypatch):
    store = app_module.supabase_store
    monkeypatch.setattr(store, "enabled", True)
    monkeypatch.setattr(store, "authenticate", lambda _h: ("user-a", None))
    monkeypatch.setattr(store, "owns_job", lambda _u, _j: True)
    monkeypatch.setattr(store, "video_record", lambda _u, _j: {
        "id": JOB_ID, "title": "Ground effect", "audience": "developer", "style": "ocean",
        "duration_seconds": 18.48, "video_storage_path": "v.mp4", "manifest": _streaming_manifest([8.88, 9.6]),
    })
    monkeypatch.setattr(store, "scene_records", lambda _u, _j: [
        {"scene_index": 0, "title": "One"}, {"scene_index": 1, "title": "Two"},
    ])
    monkeypatch.setattr(store, "job_record", lambda _u, _j: {
        "prompt": "Explain ground effect", "audience": "developer", "style": "ocean",
        "requested_duration_seconds": 240, "source_document_id": "doc-1",
    })
    monkeypatch.setattr(store, "source_document", lambda _u, doc: {"id": doc, "original_filename": "wing.pdf"})
    monkeypatch.setattr(store, "signed_storage_url", lambda bucket, path, *a, **k: f"https://s/{path}" if path else None)
    body = app_module.app.test_client().get(f"/api/videos/{JOB_ID}", headers={"Authorization": "Bearer t"}).get_json()
    assert body["request"]["durationSec"] == 240
    assert body["request"]["sourceDocument"] == {"id": "doc-1", "name": "wing.pdf"}
    assert body["scenes"][1]["startSec"] == 8.88


# ---- #14 evaluator and publication ------------------------------------------

def test_scene_kit_compilers_are_deterministic_and_fallbacks_are_not():
    for name in ("deterministic_v2", "scene_kit_v3", "scene_kit_v4", "scene_kit_program_v1"):
        assert quality_report.is_deterministic_storyboard_compiler(name)
    assert not quality_report.is_deterministic_storyboard_compiler(None)
    assert not quality_report.is_deterministic_storyboard_compiler("llm_freeform")


def _scene(scene_id, source, compiler=None, **extra):
    report = {
        "scene_id": scene_id,
        "visual_source": source,
        "semantic_storyboard": {"compiled": compiler is not None, "compiler": compiler, "coordinate_fields_from_llm": 0},
        "foreground_composition": {"area_ratio": 0.5, "vertical_span_ratio": 0.8},
        "rendered_legibility": {"pass": True},
        "explanation": {"evidence_coverage_pass": True},
    }
    report.update(extra)
    return report


def test_evaluation_flags_only_genuine_fallbacks(monkeypatch, tmp_path):
    reports = {
        "1": _scene(1, "semantic_storyboard", "scene_kit_program_v1"),
        "2": _scene(2, "semantic_storyboard", "scene_kit_v4"),
        "3": _scene(3, "semantic_fallback", "scene_kit_program_v1"),
        "4": _scene(4, "legacy_elements"),
    }
    monkeypatch.setattr(quality_report, "_plan_paths", lambda _d: [Path(key) for key in reports])
    monkeypatch.setattr(quality_report, "_scene_report", lambda path: reports[path.name])
    path = quality_report.write_canvas_evaluation(
        job_id=JOB_ID, mode="streaming", job_dir=tmp_path, output_dir=tmp_path, final_video=None,
    )
    quality = quality_report.visual_quality_from_evaluation(path)
    assert quality["evaluated"] is True
    assert quality["visual_warnings"] == [{
        "code": "fallback_visual",
        "message": "Some scenes use a simplified fallback picture instead of a full diagram.",
        "scene_ids": [3, 4],
    }]

    reports.pop("3")
    reports.pop("4")
    path = quality_report.write_canvas_evaluation(
        job_id=JOB_ID, mode="streaming", job_dir=tmp_path, output_dir=tmp_path, final_video=None,
    )
    quality = quality_report.visual_quality_from_evaluation(path)
    assert quality["status"] == "pass" and quality["visual_warnings"] == []


def test_unreadable_evaluation_is_reported_as_not_evaluated(tmp_path):
    assert quality_report.visual_quality_from_evaluation(tmp_path / "missing.json") == {
        "evaluated": False, "visual_warnings": [],
    }


def test_published_metadata_carries_warnings_and_caption_state(monkeypatch, tmp_path):
    evaluation = tmp_path / "evaluation.json"
    evaluation.write_text(json.dumps({"summary": {"problem_3_status": "x", "visual_warnings": [
        {"code": "small_text", "message": "m", "scene_ids": [1]},
    ]}}))
    monkeypatch.setenv("CAPTIONS_ENABLED", "1")
    metadata = app_module._published_video_metadata({"captions": None}, evaluation)
    assert metadata["captions_burned_in"] is True
    assert metadata["quality"]["visual_warnings"][0]["code"] == "small_text"
    assert app_module._published_video_metadata({"captions": False}, evaluation)["captions_burned_in"] is False


def test_completed_job_state_carries_the_visual_warnings(monkeypatch):
    monkeypatch.setattr(app_module.supabase_store, "enabled", False)
    monkeypatch.setattr(app_module.supabase_store, "complete_video", lambda *a, **k: {})
    written = []
    monkeypatch.setattr(app_module, "_set_job", lambda job_id, **changes: written.append(changes))
    manifest = {"quality": {"visual_warnings": [{"code": "fallback_visual", "message": "m", "scene_ids": [2]}]}}
    app_module._publish_completed_video(JOB_ID, {"user_id": None}, manifest)
    assert written[0]["status"] == "completed"
    assert written[0]["visual_warnings"][0]["code"] == "fallback_visual"
