from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from backlot import __main__ as cli
from backlot import studio
from lib.checkpoint import get_next_stage, init_project, write_checkpoint
from lib.pipeline_loader import load_pipeline
from tests.contracts.test_phase0_contracts import sample_artifact
from tests.backlot.test_simple_narration_backend import _confirm_narration, _materialize_confirmed_narration
from tools.publishers.export_bundle import ExportBundle


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _script() -> dict:
    return {
        "version": "1.0",
        "title": "Smoke",
        "total_duration_seconds": 1,
        "sections": [{"id": "s1", "text": "One second.", "start_seconds": 0, "end_seconds": 1}],
    }


def _complete_through_edit(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = project.parent
    pipeline = "openmontage-simple"
    write_checkpoint(root, project.name, "research", "completed", {"research_brief": sample_artifact("research_brief")}, pipeline_type=pipeline)
    proposal = sample_artifact("proposal_packet")
    proposal["approval"]["status"] = "pending"
    write_checkpoint(root, project.name, "proposal", "completed", {"proposal_packet": proposal}, pipeline_type=pipeline)
    script = _script()
    write_checkpoint(root, project.name, "script", "completed", {"script": script}, pipeline_type=pipeline)
    _write_json(project / "artifacts" / "script.json", script)
    assert get_next_stage(root, project.name, pipeline) == "narration_lines"
    confirmed = _confirm_narration(project, monkeypatch)
    assert confirmed["next_stage"] == "scene_plan"
    write_checkpoint(root, project.name, "scene_plan", "completed", {"scene_plan": sample_artifact("scene_plan")}, pipeline_type=pipeline)
    assets = _materialize_confirmed_narration(project)
    write_checkpoint(root, project.name, "assets", "completed", {"asset_manifest": assets}, pipeline_type=pipeline)
    edit = sample_artifact("edit_decisions")
    edit["render_runtime"] = "ffmpeg"
    write_checkpoint(root, project.name, "edit", "completed", {"edit_decisions": edit}, pipeline_type=pipeline)


def _simple_finished_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, str]:
    root = tmp_path / "projects"
    project = init_project("film", title="Film", pipeline_type="openmontage-simple", pipeline_dir=root)
    _complete_through_edit(project, monkeypatch)
    video = project / "renders" / "final.mp4"
    video.write_bytes(b"simple-finished-video")
    digest = hashlib.sha256(video.read_bytes()).hexdigest()
    render = {
        "version": "1.0",
        "outputs": [{
            "path": "renders/final.mp4", "format": "mp4", "resolution": "1920x1080",
            "duration_seconds": 1, "sha256": digest,
            "probe_evidence": {"valid_container": True, "duration_seconds": 1, "resolution": "1920x1080", "video_codec": "h264"},
        }],
    }
    final = {
        "version": "1.0", "output_path": "renders/final.mp4", "output_sha256": digest,
        "status": "pass",
        "checks": {
            "technical_probe": {"valid_container": True, "duration_seconds": 1, "resolution": "1920x1080", "codec": "h264"},
            "visual_spotcheck": {"frames_sampled": 4},
            "audio_spotcheck": {"mix_intelligible": True},
            "promise_preservation": {"delivery_promise_honored": True, "render_runtime_used": "ffmpeg"},
            "subtitle_check": {"subtitles_expected": False},
        },
    }
    _write_json(project / "artifacts" / "render_report.json", render)
    _write_json(project / "artifacts" / "final_review.json", final)
    write_checkpoint(
        root, project.name, "compose", "completed",
        {"render_report": render, "final_review": final}, pipeline_type="openmontage-simple",
    )
    monkeypatch.setattr("tools.video._shared.probe_output", lambda path: {
        "valid_container": True, "duration_seconds": 1,
        "video_width": 1920, "video_height": 1080, "video_codec": "h264", "audio_streams": 0,
    })
    return root, project, digest


def test_simple_launcher_creates_and_resumes_without_server_except_narration(tmp_path, monkeypatch, capsys):
    root = tmp_path / "projects"
    monkeypatch.setattr(cli, "PROJECTS_DIR", root)
    monkeypatch.setattr(cli, "_launch_details", lambda: pytest.fail("simple mode must not launch Backlot"))
    monkeypatch.setattr(cli.webbrowser, "open", lambda url: pytest.fail("simple mode must not open a browser"))

    assert cli.cmd_simple("film", "Film") == 0
    marker_path = root / "film" / "project.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["pipeline_type"] == "openmontage-simple"
    output = capsys.readouterr().out
    assert "created:" in output
    assert "next_stage: research" in output

    write_checkpoint(root, "film", "research", "completed", {"research_brief": sample_artifact("research_brief")}, pipeline_type="openmontage-simple")
    created_at = marker["created_at"]
    assert cli.cmd_simple("film", "Replacement title") == 0
    output = capsys.readouterr().out
    assert "resumed:" in output
    assert "next_stage: proposal" in output
    resumed = json.loads(marker_path.read_text(encoding="utf-8"))
    assert resumed["created_at"] == created_at
    assert resumed["title"] == "Film"


def test_simple_launcher_reopens_full_narration_studio_when_unconfirmed(tmp_path, monkeypatch, capsys):
    root = tmp_path / "projects"
    monkeypatch.setattr(cli, "PROJECTS_DIR", root)
    assert cli.cmd_simple("film", "Film") == 0
    for stage, artifact in (("research", "research_brief"), ("proposal", "proposal_packet"), ("script", "script")):
        write_checkpoint(root, "film", stage, "completed", {artifact: sample_artifact(artifact)}, pipeline_type="openmontage-simple")
    opened = []
    monkeypatch.setattr(cli, "_launch_details", lambda: ("127.0.0.1", 0, {}))
    monkeypatch.setattr(cli, "_launch_server", lambda *args: 4750)
    monkeypatch.setattr(cli, "_open_browser", lambda url: opened.append(url) or 0)

    assert cli.cmd_simple("film") == 0
    assert opened == ["http://127.0.0.1:4750/studio/film#narration"]
    assert "opening full Narration Studio" in capsys.readouterr().out


def test_simple_launcher_preserves_other_pipeline_and_rejects_invalid_ids(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = root / "film"
    project.mkdir(parents=True)
    marker = project / "project.json"
    original = {"project_id": "film", "pipeline_type": "openmontage-studio", "title": "Advanced"}
    marker.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(cli, "PROJECTS_DIR", root)

    assert cli.cmd_simple("film") == 1
    assert json.loads(marker.read_text(encoding="utf-8")) == original
    assert cli.cmd_simple("../outside") == 2
    assert not (tmp_path / "outside").exists()


def test_simple_launcher_rejects_malformed_existing_checkpoint(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    monkeypatch.setattr(cli, "PROJECTS_DIR", root)
    assert cli.cmd_simple("film", "Film") == 0
    checkpoint = root / "film" / "checkpoint_research.json"
    checkpoint.write_text("not json", encoding="utf-8")

    assert cli.cmd_simple("film") == 1
    assert checkpoint.read_text(encoding="utf-8") == "not json"


def test_simple_launcher_refuses_symlinked_project(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / "film").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    monkeypatch.setattr(cli, "PROJECTS_DIR", root)

    assert cli.cmd_simple("film") == 1
    assert not (outside / "project.json").exists()


def test_simple_manifest_uses_dedicated_ungated_directors():
    manifest = load_pipeline("openmontage-simple")
    module_root = Path(__file__).resolve().parents[2]
    for stage in manifest["stages"]:
        assert stage["human_approval_default"] is False
        assert stage["skill"].startswith("pipelines/openmontage-simple/")
        director = module_root / "skills" / f"{stage['skill']}.md"
        assert director.is_file()
        text = director.read_text(encoding="utf-8")
        assert "openmontage-studio" not in text
        assert "awaiting_human" not in text or stage["name"] in {"script", "compose"}


def test_simple_pipeline_requires_explicit_narration_confirmation_without_approval_gates(tmp_path, monkeypatch):
    project = init_project("film", title="Film", pipeline_type="openmontage-simple", pipeline_dir=tmp_path)
    _complete_through_edit(project, monkeypatch)

    assert get_next_stage(tmp_path, "film", "openmontage-simple") == "compose"
    narration = json.loads((project / "checkpoint_narration_lines.json").read_text(encoding="utf-8"))
    assert narration["status"] == "completed"
    assert narration["metadata"]["optional_branch"] == "selected"
    assert narration["metadata"]["narration_checkpoint_via"] == "backlot-studio"
    assert narration["artifacts"]["narration_lines"]["lines"]
    assert (project / "artifacts" / "narration_lines.json").exists()
    for stage in ("research", "proposal", "script", "narration_lines", "scene_plan", "assets", "edit"):
        checkpoint = json.loads((project / f"checkpoint_{stage}.json").read_text(encoding="utf-8"))
        assert checkpoint["status"] == "completed"
        assert checkpoint["human_approval_required"] is False
        assert checkpoint["human_approved"] is False


def test_simple_export_uses_final_review_and_verifies_exact_copy(tmp_path, monkeypatch):
    root, project, digest = _simple_finished_project(tmp_path, monkeypatch)
    monkeypatch.setattr("lib.paths.PROJECTS_DIR", root)

    result = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"),
        "title": "Film",
        "export_dir": str(project / "exports"),
        "timestamp": "2026-12-21T00:00:00+00:00",
    })

    assert result.success, result.error
    entry = result.data["publish_log"]["entries"][0]
    assert entry["status"] == "exported"
    assert entry["source_sha256"] == digest
    assert entry["export_sha256"] == digest
    assert entry["probe_evidence"]["valid_container"] is True
    assert result.data["publish_log"]["metadata"]["authorization"] == "simple_final_review"
    assert "compose_approval_receipt_id" not in result.data["publish_log"]["metadata"]
    write_checkpoint(
        root, project.name, "publish", "completed",
        {"publish_log": result.data["publish_log"]}, pipeline_type="openmontage-simple",
    )
    assert get_next_stage(root, project.name, "openmontage-simple") is None


def test_simple_export_rejects_changed_source_and_failed_probe(tmp_path, monkeypatch):
    root, project, _ = _simple_finished_project(tmp_path, monkeypatch)
    video = project / "renders" / "final.mp4"
    video.write_bytes(b"changed-after-review")
    output = project / "exports"
    result = ExportBundle().execute({"video_path": str(video), "title": "Film", "studio_project_dir": str(project), "export_dir": str(output)})
    assert not result.success
    assert "changed" in result.error
    assert not (output / "video" / "output.mp4").exists()

    root, project, _ = _simple_finished_project(tmp_path / "probe", monkeypatch)
    monkeypatch.setattr("lib.paths.PROJECTS_DIR", root)
    output = project / "exports"
    monkeypatch.setattr("tools.video._shared.probe_output", lambda path: {"valid_container": False})
    result = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"), "title": "Film",
        "studio_project_dir": str(project), "export_dir": str(output),
    })
    assert not result.success
    assert "media validation" in result.error
    assert not (output / "video" / "output.mp4").exists()


def test_simple_project_without_compose_cannot_fall_back_to_unverified_export(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = init_project("film", title="Film", pipeline_type="openmontage-simple", pipeline_dir=root)
    video = project / "renders" / "final.mp4"
    video.write_bytes(b"unreviewed")
    monkeypatch.setattr("lib.paths.PROJECTS_DIR", root)

    result = ExportBundle().execute({"video_path": str(video), "title": "Film", "export_dir": str(project / "exports")})

    assert not result.success
    assert "narration confirmation" in result.error or "Compose checkpoint" in result.error
    assert not (project / "exports" / "video" / "output.mp4").exists()


def test_simple_export_rejects_failed_final_review(tmp_path, monkeypatch):
    root, project, _ = _simple_finished_project(tmp_path, monkeypatch)
    checkpoint_path = project / "checkpoint_compose.json"
    checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    checkpoint["artifacts"]["final_review"]["status"] = "fail"
    checkpoint_path.write_text(json.dumps(checkpoint), encoding="utf-8")
    _write_json(project / "artifacts" / "final_review.json", checkpoint["artifacts"]["final_review"])

    with pytest.raises(studio.StudioError, match="final review must pass"):
        studio.verify_compose_export_authorization(project, str(project / "renders" / "final.mp4"))


def test_simple_auto_discovery_finds_project_root(tmp_path, monkeypatch):
    root, project, digest = _simple_finished_project(tmp_path, monkeypatch)
    monkeypatch.setattr("lib.paths.PROJECTS_DIR", root)

    result = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"), "title": "Film",
    })

    assert result.success, result.error
    assert result.data["export_path"] == str(project / "exports")
    assert result.data["publish_log"]["entries"][0]["source_sha256"] == digest


def test_simple_export_rejects_stale_or_inconsistent_review(tmp_path, monkeypatch):
    root, project, _ = _simple_finished_project(tmp_path, monkeypatch)
    checkpoint_path = project / "checkpoint_compose.json"
    original = json.loads(checkpoint_path.read_text(encoding="utf-8"))

    stale = json.loads(json.dumps(original))
    stale["metadata"] = {"stale": True}
    checkpoint_path.write_text(json.dumps(stale), encoding="utf-8")
    with pytest.raises(studio.StudioError, match="stale"):
        studio.verify_compose_export_authorization(project, str(project / "renders" / "final.mp4"))

    mismatched = json.loads(json.dumps(original))
    mismatched["artifacts"]["final_review"]["output_sha256"] = "0" * 64
    checkpoint_path.write_text(json.dumps(mismatched), encoding="utf-8")
    with pytest.raises(studio.StudioError, match="differs|changed|different"):
        studio.verify_compose_export_authorization(project, str(project / "renders" / "final.mp4"))


def test_simple_export_requires_standalone_review_artifacts(tmp_path, monkeypatch):
    root, project, _ = _simple_finished_project(tmp_path, monkeypatch)
    (project / "artifacts" / "final_review.json").unlink()

    with pytest.raises(studio.StudioError, match="missing or invalid"):
        studio.verify_compose_export_authorization(project, str(project / "renders" / "final.mp4"))


def test_simple_export_rejects_receipt_and_external_export_root(tmp_path, monkeypatch):
    root, project, _ = _simple_finished_project(tmp_path, monkeypatch)
    monkeypatch.setattr("lib.paths.PROJECTS_DIR", root)
    video = project / "renders" / "final.mp4"

    with pytest.raises(studio.StudioError, match="not a Compose approval receipt"):
        studio.verify_compose_export_authorization(project, str(video), "a" * 64)

    result = ExportBundle().execute({
        "video_path": str(video), "title": "Film", "studio_project_dir": str(project),
        "export_dir": str(tmp_path / "outside"),
    })
    assert not result.success
    assert "inside the project" in result.error
    assert not (tmp_path / "outside").exists()


def test_simple_discovery_rejects_unreadable_marker(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = root / "film"
    video = project / "renders" / "final.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"unverified")
    _write_json(project / "project.json", {"project_id": "film", "pipeline_type": "openmontage-simple", "title": "Film"})
    (project / "project.json").write_text("not json", encoding="utf-8")
    monkeypatch.setattr("lib.paths.PROJECTS_DIR", root)

    result = ExportBundle().execute({
        "video_path": str(video), "title": "Film", "export_dir": str(project / "exports"),
    })

    assert not result.success
    assert "marker" in result.error
    assert not (project / "exports").exists()


def test_failed_simple_export_preserves_preexisting_directory(tmp_path, monkeypatch):
    root, project, _ = _simple_finished_project(tmp_path, monkeypatch)
    monkeypatch.setattr("lib.paths.PROJECTS_DIR", root)
    output = project / "exports"
    output.mkdir()
    keep = output / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    monkeypatch.setattr("tools.video._shared.probe_output", lambda path: {"valid_container": False})

    result = ExportBundle().execute({
        "video_path": str(project / "renders" / "final.mp4"), "title": "Film",
        "studio_project_dir": str(project), "export_dir": str(output),
    })

    assert not result.success
    assert keep.read_text(encoding="utf-8") == "keep"
    assert not (output / "video" / "output.mp4").exists()
