"""Permanent project delete tests for Backlot.

Every fixture root is a tmp_path directory; nothing here touches the real
``projects/`` tree. The endpoint under test is
``DELETE /api/studio/{project_id}`` and it must stay behind the local guard,
require exact-id + acknowledgement confirmation, and remove exactly one direct
child of the projects root.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backlot import local_guard
from backlot import server as server_mod
from backlot import state as state_mod
from backlot import studio_api


def _token_headers(**extra) -> dict:
    return {"X-Backlot-Token": local_guard.SESSION_TOKEN, **extra}


@pytest.fixture
def exports_root(tmp_path, monkeypatch):
    root = tmp_path / "exports"
    monkeypatch.setattr(studio_api, "EXPORTS_DIR", root)
    return root


@pytest.fixture
def projects_root(tmp_path, monkeypatch, exports_root):
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setattr(state_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "PROJECTS_DIR", root)
    monkeypatch.setattr(server_mod, "_summary_cache", {})
    monkeypatch.setattr(
        server_mod,
        "_PROJECTS_ROOT_STR",
        os.path.normcase(str(root.resolve())),
    )
    monkeypatch.setattr(server_mod, "THUMB_CACHE_DIR", tmp_path / "thumbs")
    assert tmp_path in root.parents
    return root


@pytest.fixture
def client(projects_root, monkeypatch):
    async def no_watch():
        return None

    monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
    with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as c:
        yield c


def _make_project(root: Path, project_id: str) -> Path:
    project = root / project_id
    (project / "renders").mkdir(parents=True)
    (project / "assets" / "images").mkdir(parents=True)
    (project / "artifacts").mkdir(parents=True)
    (project / "history").mkdir()
    (project / "narration_takes" / "line-1").mkdir(parents=True)
    (project / "renders" / "final.mp4").write_bytes(b"render-bytes")
    (project / "assets" / "images" / "scene.png").write_bytes(b"png-bytes")
    (project / "artifacts" / "script.json").write_text("{}", encoding="utf-8")
    (project / "narration_takes" / "line-1" / "take-1.webm").write_bytes(b"take")
    (project / "project.json").write_text(
        json.dumps({"project_id": project_id, "title": project_id}),
        encoding="utf-8",
    )
    return project


def _make_export(exports_root: Path, project_id: str) -> Path:
    export = exports_root / project_id
    (export / "video").mkdir(parents=True)
    (export / "metadata").mkdir(parents=True)
    (export / "video" / "output.mp4").write_bytes(b"export-video")
    (export / "metadata" / "metadata.json").write_text("{}", encoding="utf-8")
    return export


def _delete_body(
    confirm_id: str,
    acknowledge: bool = True,
    delete_exports: object = None,
) -> dict:
    body = {
        "confirm_project_id": confirm_id,
        "acknowledge_permanent_delete": acknowledge,
    }
    if delete_exports is not None:
        body["delete_exports"] = delete_exports
    return body


def _link_directory(link: Path, target: Path) -> bool:
    """Create a directory link: symlink first, else a Windows junction.

    Junctions are reparse points exactly like symlinks and need no elevated
    privilege on Windows, so the reparse guard stays testable on a normal host.
    Returns False when neither is available (the caller skips).
    """
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
        )
        if result.returncode == 0 and link.exists():
            return True
    return False


def _unlink_directory_link(link: Path) -> None:
    if link.is_symlink():
        link.unlink()
    elif link.exists():
        # rmdir removes the junction itself, never the target's contents.
        os.rmdir(link)


class TestProjectDelete:
    def test_deletes_only_the_confirmed_project(self, client, projects_root):
        doomed = _make_project(projects_root, "film")
        sibling = _make_project(projects_root, "sibling")
        outside = projects_root.parent / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")

        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film"),
            headers=_token_headers(),
        )

        assert response.status_code == 200
        assert response.json() == {"deleted": "film", "deleted_exports": False}
        assert not doomed.exists()
        assert sibling.is_dir()
        assert (sibling / "renders" / "final.mp4").is_file()
        assert projects_root.is_dir()
        assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"

    def test_delete_exports_true_removes_project_and_export_folder(
        self, client, projects_root, exports_root
    ):
        doomed = _make_project(projects_root, "film")
        export = _make_export(exports_root, "film")
        sibling_export = _make_export(exports_root, "sibling")

        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film", delete_exports=True),
            headers=_token_headers(),
        )

        assert response.status_code == 200
        assert response.json() == {"deleted": "film", "deleted_exports": True}
        assert not doomed.exists()
        assert not export.exists()
        assert (sibling_export / "video" / "output.mp4").is_file()

    @pytest.mark.parametrize("delete_exports", [None, False])
    def test_delete_without_export_option_leaves_export_folder(
        self, client, projects_root, exports_root, delete_exports
    ):
        doomed = _make_project(projects_root, "film")
        export = _make_export(exports_root, "film")

        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film", delete_exports=delete_exports),
            headers=_token_headers(),
        )

        assert response.status_code == 200
        assert response.json() == {"deleted": "film", "deleted_exports": False}
        assert not doomed.exists()
        assert (export / "video" / "output.mp4").is_file()

    @pytest.mark.parametrize("create_exports_root", [False, True])
    def test_delete_exports_missing_folder_is_ok(
        self, client, projects_root, exports_root, create_exports_root
    ):
        doomed = _make_project(projects_root, "film")
        if create_exports_root:
            exports_root.mkdir()

        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film", delete_exports=True),
            headers=_token_headers(),
        )

        assert response.status_code == 200
        assert response.json() == {"deleted": "film", "deleted_exports": False}
        assert not doomed.exists()

    def test_delete_exports_non_boolean_is_422(self, client, projects_root):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film", delete_exports="yes"),
            headers=_token_headers(),
        )
        assert response.status_code == 422
        assert project.is_dir()

    def test_symlinked_export_folder_is_refused(self, client, projects_root, exports_root):
        project = _make_project(projects_root, "film")
        exports_root.mkdir()
        outside = projects_root.parent / "outside-export"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")
        link = exports_root / "film"
        if not _link_directory(link, outside):
            pytest.skip("symlinks/junctions unavailable on this host")
        try:
            response = client.request(
                "DELETE",
                "/api/studio/film",
                json=_delete_body("film", delete_exports=True),
                headers=_token_headers(),
            )
            assert response.status_code == 409
            assert project.is_dir()
            assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
            assert link.exists()
        finally:
            _unlink_directory_link(link)

    def test_nested_link_inside_export_folder_is_refused(
        self, client, projects_root, exports_root
    ):
        project = _make_project(projects_root, "film")
        export = _make_export(exports_root, "film")
        outside = projects_root.parent / "outside-export-target"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")
        nested_link = export / "linked-out"
        if not _link_directory(nested_link, outside):
            pytest.skip("symlinks/junctions unavailable on this host")
        try:
            response = client.request(
                "DELETE",
                "/api/studio/film",
                json=_delete_body("film", delete_exports=True),
                headers=_token_headers(),
            )
            assert response.status_code == 409
            assert project.is_dir()
            assert (export / "video" / "output.mp4").is_file()
            assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
        finally:
            _unlink_directory_link(nested_link)

    def test_second_delete_is_404(self, client, projects_root):
        _make_project(projects_root, "film")
        first = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film"),
            headers=_token_headers(),
        )
        assert first.status_code == 200

        second = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film"),
            headers=_token_headers(),
        )
        assert second.status_code == 404

    def test_unknown_project_is_404(self, client, projects_root):
        response = client.request(
            "DELETE",
            "/api/studio/nope",
            json=_delete_body("nope"),
            headers=_token_headers(),
        )
        assert response.status_code == 404
        assert projects_root.is_dir()

    @pytest.mark.parametrize(
        "confirm_id",
        ["other-project", "Film", "film ", "", "film/../sibling"],
    )
    def test_exact_id_confirmation_required(self, client, projects_root, confirm_id):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body(confirm_id),
            headers=_token_headers(),
        )
        assert response.status_code == 422
        assert project.is_dir()
        assert (project / "renders" / "final.mp4").is_file()

    @pytest.mark.parametrize("body", [{}, {"confirm_project_id": "film"}])
    def test_acknowledgement_required(self, client, projects_root, body):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=body,
            headers=_token_headers(),
        )
        assert response.status_code == 422
        assert project.is_dir()

    def test_acknowledgement_must_be_true(self, client, projects_root):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film", acknowledge=False),
            headers=_token_headers(),
        )
        assert response.status_code == 422
        assert project.is_dir()

    def test_non_object_body_is_422(self, client, projects_root):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=["film", True],
            headers=_token_headers(),
        )
        assert response.status_code == 422
        assert project.is_dir()

    @pytest.mark.parametrize(
        "project_id",
        ["..", ".", "a/b", "a\\b", "C:", "C:\\temp", ".backlot", "_private", "exports"],
    )
    def test_traversal_and_reserved_ids_are_422(self, client, projects_root, project_id):
        outside = projects_root.parent / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")

        response = client.request(
            "DELETE",
            f"/api/studio/{project_id}",
            json=_delete_body(project_id),
            headers=_token_headers(),
        )
        assert response.status_code in (404, 422)
        assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
        assert projects_root.is_dir()

    def test_reserved_child_inside_root_is_never_deleted(self, client, projects_root):
        protected = projects_root / "exports"
        protected.mkdir()
        (protected / "final.mp4").write_bytes(b"export")
        before = sorted(p.name for p in projects_root.iterdir())

        response = client.request(
            "DELETE",
            "/api/studio/exports",
            json=_delete_body("exports"),
            headers=_token_headers(),
        )

        assert response.status_code == 422
        assert (protected / "final.mp4").read_bytes() == b"export"
        assert sorted(p.name for p in projects_root.iterdir()) == before

    def test_module_layout_directories_are_protected(self, client, monkeypatch, tmp_path):
        # A misconfigured projects root must not make module source deletable.
        from backlot import studio_api

        fake_root = tmp_path / "misconfigured-root"
        fake_root.mkdir()
        monkeypatch.setattr(state_mod, "PROJECTS_DIR", fake_root)
        monkeypatch.setattr(server_mod, "PROJECTS_DIR", fake_root)
        monkeypatch.setattr(server_mod, "_summary_cache", {})
        for name in ("lib", "backlot"):
            protected = fake_root / name
            protected.mkdir()
            (protected / "keep.txt").write_text("keep", encoding="utf-8")
        monkeypatch.setattr(studio_api, "_MODULE_ROOT", fake_root)

        for name in ("lib", "backlot"):
            response = client.request(
                "DELETE",
                f"/api/studio/{name}",
                json=_delete_body(name),
                headers=_token_headers(),
            )
            assert response.status_code == 409
            assert (fake_root / name / "keep.txt").read_text(encoding="utf-8") == "keep"

    def test_nested_link_inside_project_is_refused(self, client, projects_root):
        # Refusing rather than unlinking keeps the blast radius obvious: the
        # project stays intact and the link target is never touched.
        outside = projects_root.parent / "outside-target"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")
        doomed = _make_project(projects_root, "film")
        nested_link = doomed / "linked-out"
        if not _link_directory(nested_link, outside):
            pytest.skip("symlinks/junctions unavailable on this host")
        try:
            response = client.request(
                "DELETE",
                "/api/studio/film",
                json=_delete_body("film"),
                headers=_token_headers(),
            )
            assert response.status_code == 409
            assert (doomed / "project.json").is_file()
            assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
        finally:
            _unlink_directory_link(nested_link)

    def test_symlinked_project_is_rejected(self, client, projects_root):
        outside = projects_root.parent / "outside-project"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")
        link = projects_root / "linked"
        if not _link_directory(link, outside):
            pytest.skip("symlinks/junctions unavailable on this host")
        try:
            response = client.request(
                "DELETE",
                "/api/studio/linked",
                json=_delete_body("linked"),
                headers=_token_headers(),
            )
            assert response.status_code == 409
            assert (outside / "keep.txt").read_text(encoding="utf-8") == "keep"
            assert link.exists()
        finally:
            _unlink_directory_link(link)

    def test_symlinked_projects_root_is_rejected(self, tmp_path, monkeypatch):
        real_root = tmp_path / "real-projects"
        real_root.mkdir()
        project = _make_project(real_root, "film")
        root_link = tmp_path / "projects-link"
        if not _link_directory(root_link, real_root):
            pytest.skip("symlinks/junctions unavailable on this host")

        monkeypatch.setattr(state_mod, "PROJECTS_DIR", root_link)
        monkeypatch.setattr(server_mod, "PROJECTS_DIR", root_link)
        monkeypatch.setattr(server_mod, "_summary_cache", {})

        async def no_watch():
            return None

        monkeypatch.setattr(server_mod, "_watch_projects", no_watch)
        with TestClient(server_mod.create_app(), base_url="http://127.0.0.1:4750") as c:
            response = c.request(
                "DELETE",
                "/api/studio/film",
                json=_delete_body("film"),
                headers=_token_headers(),
            )

        assert response.status_code == 409
        assert project.is_dir()


class TestProjectDeleteAuth:
    def test_missing_token_is_403_and_nothing_is_deleted(self, client, projects_root):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film"),
        )
        assert response.status_code == 403
        assert project.is_dir()

    def test_wrong_token_is_403_and_nothing_is_deleted(self, client, projects_root):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film"),
            headers={"X-Backlot-Token": "not-the-session-token"},
        )
        assert response.status_code == 403
        assert project.is_dir()

    def test_foreign_origin_is_403_even_with_token(self, client, projects_root):
        project = _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film"),
            headers=_token_headers(Origin="http://evil.example"),
        )
        assert response.status_code == 403
        assert project.is_dir()

    def test_loopback_origin_is_accepted(self, client, projects_root):
        _make_project(projects_root, "film")
        response = client.request(
            "DELETE",
            "/api/studio/film",
            json=_delete_body("film"),
            headers=_token_headers(Origin="http://127.0.0.1:4750"),
        )
        assert response.status_code == 200
        assert not (projects_root / "film").exists()
