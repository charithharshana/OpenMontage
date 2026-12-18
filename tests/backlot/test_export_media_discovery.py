import json
from urllib.parse import quote

from fastapi.testclient import TestClient

from backlot import server as server_mod
from backlot import state as state_mod
from backlot import studio
from tools.publishers.export_bundle import ExportBundle


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def _project(tmp_path, entries, project=None):
    project = project or tmp_path / "film"
    _write_json(project / "project.json", {
        "project_id": "film",
        "pipeline_type": "openmontage-studio",
        "title": "Film",
    })
    _write_json(project / "checkpoint_publish.json", {
        "version": "1.0",
        "project_id": "film",
        "pipeline_type": "openmontage-studio",
        "stage": "publish",
        "status": "completed",
        "human_approved": True,
        "artifacts": {},
    })
    _write_json(project / "artifacts" / "publish_log.json", {
        "version": "1.0",
        "entries": entries,
    })
    return project


def _publish_artifact(project):
    progress = studio.get_progress(project)
    publish = next(stage for stage in progress["stages"] if stage["name"] == "publish")
    return next(artifact for artifact in publish["artifacts"] if artifact["name"] == "publish_log")


def test_publish_progress_discovers_video_inside_recorded_export_package(tmp_path):
    project = tmp_path / "film"
    export = project / "exports" / "film-local"
    video = export / "video" / "output.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"video")
    (export / "metadata").mkdir()
    (export / "metadata" / "description.txt").write_text("description", encoding="utf-8")
    project = _project(tmp_path, [{
        "platform": "local",
        "status": "exported",
        "export_path": str(export),
    }])

    artifact = _publish_artifact(project)

    assert len(artifact["export_media"]) == 1
    media = artifact["export_media"][0]
    assert media["path"] == "exports/film-local/video/output.mp4"
    assert media["name"] == "output.mp4"
    assert media["size"] == 5
    assert isinstance(media["mtime"], float)


def test_publish_progress_discovers_the_actual_local_export_bundle_layout(tmp_path):
    source = tmp_path / "film" / "renders" / "final.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video")
    project = tmp_path / "film"
    result = ExportBundle().execute({
        "video_path": str(source),
        "title": "Film",
        "export_dir": str(project / "exports" / "film-local"),
        "timestamp": "2026-12-18T00:00:00+00:00",
    })
    assert result.success is True, result.error
    project = _project(tmp_path, result.data["publish_log"]["entries"])

    artifact = _publish_artifact(project)

    assert [item["path"] for item in artifact["export_media"]] == [
        "exports/film-local/video/output.mp4"
    ]


def test_publish_progress_accepts_a_recorded_project_local_video_file(tmp_path):
    project = tmp_path / "film"
    video = project / "exports" / "film-local" / "video" / "output.webm"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"video")
    project = _project(tmp_path, [{
        "platform": "local",
        "status": "exported",
        "export_path": "exports/film-local/video/output.webm",
    }])

    artifact = _publish_artifact(project)

    assert [item["path"] for item in artifact["export_media"]] == [
        "exports/film-local/video/output.webm"
    ]


def test_discovered_export_video_uses_the_existing_same_origin_media_route(tmp_path, monkeypatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", projects)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", projects)
    monkeypatch.setattr(server_mod, "_summary_cache", {})
    monkeypatch.setattr(server_mod, "_PROJECTS_ROOT_STR", str(projects.resolve()))
    monkeypatch.setattr(server_mod, "THUMB_CACHE_DIR", tmp_path / "thumbs")

    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    source = projects / "film" / "renders" / "final.mp4"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"video")
    result = ExportBundle().execute({
        "video_path": str(source),
        "title": "Film",
        "export_dir": str(projects / "film" / "exports" / "film local"),
        "timestamp": "2026-12-18T00:00:00+00:00",
    })
    assert result.success is True, result.error
    _project(tmp_path, result.data["publish_log"]["entries"], projects / "film")

    artifact = _publish_artifact(projects / "film")
    media_path = artifact["export_media"][0]["path"]
    url = "/media/film/" + "/".join(quote(segment) for segment in media_path.split("/"))
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as client:
        response = client.get(url)
        ranged = client.get(url, headers={"Range": "bytes=1-3"})

    assert response.status_code == 200
    assert response.content == b"video"
    assert ranged.status_code == 206
    assert ranged.content == b"ide"


def test_publish_progress_preserves_no_link_fallback_for_missing_or_external_exports(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "output.mp4").write_bytes(b"outside")
    pending_video = tmp_path / "film" / "exports" / "pending" / "output.mp4"
    pending_video.parent.mkdir(parents=True)
    pending_video.write_bytes(b"pending")
    project = _project(tmp_path, [
        {"platform": "local", "status": "exported", "export_path": "exports/missing"},
        {"platform": "local", "status": "exported", "export_path": str(outside)},
        {"platform": "local", "status": "exported", "export_path": "../outside"},
        {"platform": "local", "status": "pending", "export_path": "exports/pending"},
    ])

    artifact = _publish_artifact(project)

    assert artifact["available"] is True
    assert artifact["export_media"] == []
    assert "**Export:** `exports/missing`" in artifact["markdown"]
