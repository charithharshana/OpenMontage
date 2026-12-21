from __future__ import annotations

import json
from pathlib import Path

import pytest


pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[2]


def _snapshot() -> dict:
    script = {"doc_id": "script", "title": "Source Script", "kind": "script", "canonical_stage": "script", "latest_version": 1, "available": True}
    proposal = {"doc_id": "proposal", "title": "Proposal", "kind": "proposal", "canonical_stage": "proposal", "latest_version": 2, "available": True}
    return {
        "project_id": "documents-layout-fixture",
        "pipeline_type": "openmontage-studio",
        "stages": [
            {"name": "research", "label": "Research", "status": "completed", "documents": [], "artifacts": []},
            {"name": "proposal", "label": "Proposal", "status": "completed", "documents": [proposal], "artifacts": []},
            {"name": "script", "label": "Script", "status": "awaiting_human", "gate": True, "awaiting_human": True, "awaiting_review": True, "documents": [script], "artifacts": []},
            {"name": "narration_lines", "label": "Narration", "status": "pending", "optional": True, "documents": [], "artifacts": []},
        ],
        "progress": {
            "pipeline_type": "openmontage-studio",
            "pipeline_label": "OpenMontage Studio",
            "active_stage": "script",
            "awaiting_human_stage": "script",
        },
        "documents": [proposal, script],
        "channel_profile": {},
        "competitors": [],
        "gate_log": [],
        "pending_review": None,
        "narration": {"found": False, "lines": []},
    }


def _document(doc_id: str) -> dict:
    title = "Source Script" if doc_id == "script" else "Proposal"
    return {
        "doc_id": doc_id,
        "title": title,
        "kind": doc_id,
        "canonical_stage": doc_id,
        "version": 1 if doc_id == "script" else 2,
        "source": f"# {title}\n\n" + ("A readable source line with enough content to exercise the editor and preview panes. " * 20),
        "preview_html": f"<h1>{title}</h1><p>" + ("Readable document content. " * 40) + "</p>",
        "sha256": "a" * 64,
        "projection_status": "synchronized",
        "versions": [{"version": 1, "created_at": "2026-12-21T00:00:00Z"}],
    }


def _measure(page) -> dict:
    return page.evaluate("""() => {
      const rect = (selector) => {
        const element = document.querySelector(selector);
        if (!element) return null;
        const box = element.getBoundingClientRect();
        const style = getComputedStyle(element);
        return {
          x: box.x, y: box.y, width: box.width, height: box.height,
          right: box.right, bottom: box.bottom,
          clientWidth: element.clientWidth, scrollWidth: element.scrollWidth,
          clientHeight: element.clientHeight, scrollHeight: element.scrollHeight,
          overflowY: style.overflowY,
        };
      };
      return {
        viewport: { width: innerWidth, height: innerHeight },
        wrapMaxWidth: getComputedStyle(document.querySelector('#studio')).maxWidth,
        document: {
          clientWidth: document.documentElement.clientWidth,
          scrollWidth: document.documentElement.scrollWidth,
        },
        wrap: rect('#studio'),
        grid: rect('.studio-docgrid'),
        side: rect('.studio-docside'),
        editor: rect('.studio-doc-editor'),
        panes: rect('.studio-docpanes'),
        source: rect('.studio-doc-source'),
        preview: rect('.studio-doc-preview'),
        activeDocument: document.querySelector('.studio-doc-editor')?.dataset.documentId || null,
        sourceValue: document.querySelector('.studio-doc-source')?.value || '',
      };
    }""")


def test_documents_initial_open_and_computed_layout(tmp_path):
    snapshot = _snapshot()
    html = (REPO_ROOT / "backlot" / "ui" / "studio.html").read_text(encoding="utf-8")
    html = html.replace('<div class="modal-bg" id="modal"></div>', '<meta name="backlot-token" content="documents-layout-fixture"><div class="modal-bg" id="modal"></div>')
    measurements = []
    browser_errors = []
    mutations = []
    external_requests = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("pageerror", lambda error: browser_errors.append(str(error)))

        def route_fixture(route):
            request = route.request
            url = request.url
            if request.method != "GET":
                mutations.append({"method": request.method, "url": url})
                route.fulfill(status=403, body="Mutations are forbidden in the Documents layout fixture")
                return
            if url.startswith("https://fonts.googleapis.com") or url.startswith("https://fonts.gstatic.com"):
                route.fulfill(status=200, content_type="text/css", body="")
                return
            if url != "about:blank" and not url.startswith("http://documents.layout") and not url.startswith("https://fonts.googleapis.com") and not url.startswith("https://fonts.gstatic.com"):
                external_requests.append(url)
                route.abort()
                return
            path = url.split("?", 1)[0].removeprefix("http://documents.layout")
            if path in {"/studio/documents-layout-fixture", "/studio/documents-layout-fixture/"}:
                route.fulfill(status=200, content_type="text/html", body=html)
                return
            if path.startswith("/ui/"):
                asset = REPO_ROOT / "backlot" / path.removeprefix("/")
                if asset.is_file() and asset.suffix in {".js", ".css", ".woff2"}:
                    content_type = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}[asset.suffix]
                    route.fulfill(status=200, content_type=content_type, body=asset.read_bytes())
                    return
            if path == "/api/studio/documents-layout-fixture":
                route.fulfill(status=200, content_type="application/json", body=json.dumps(snapshot))
                return
            if path == "/api/project/documents-layout-fixture/state":
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "title": "Documents layout fixture",
                    "pipeline": {"pipeline_type": "openmontage-studio"},
                    "stages": snapshot["stages"],
                    "storyboard": None,
                    "style_playbook": None,
                    "cost": None,
                    "live": False,
                    "last_activity": 0,
                }))
                return
            if path in {"/api/studio/documents-layout-fixture/documents/script", "/api/studio/documents-layout-fixture/documents/proposal"}:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(_document(path.rsplit("/", 1)[-1])))
                return
            route.fulfill(status=404, content_type="application/json", body=json.dumps({"detail": "Unmocked fixture route", "path": path}))

        page.route("**/*", route_fixture)
        try:
            for width, height in ((1600, 1000), (1280, 800), (390, 844), (320, 720)):
                page.set_viewport_size({"width": width, "height": height})
                page.goto("about:blank")
                page.goto("http://documents.layout/studio/documents-layout-fixture#documents", wait_until="networkidle")
                page.locator(".studio-doc-editor[data-document-id='script']").wait_for(state="visible")
                measurement = _measure(page)
                measurements.append({"viewport": [width, height], **measurement})
                label = f"{width}x{height}"
                assert measurement["activeDocument"] == "script", (label, "current stage did not open initially", measurement)
                assert "A readable source line" in measurement["sourceValue"], (label, "initial editor is blank", measurement)
                assert measurement["document"]["scrollWidth"] <= width, (label, "horizontal overflow", measurement["document"])
                expected_width = min(width, 1440)
                assert abs(measurement["wrap"]["width"] - expected_width) <= 1, (label, "Documents does not use the standard responsive wrap width", measurement["wrap"])
                if width > 900:
                    assert measurement["wrapMaxWidth"] == "1440px", (label, "Documents overrides the standard desktop wrap cap", measurement["wrapMaxWidth"])
                    assert measurement["source"]["x"] < measurement["preview"]["x"], (label, "desktop source/preview panes are not left-right", measurement)
                else:
                    assert measurement["wrapMaxWidth"] == "none", (label, "Documents overrides the standard mobile viewport behavior", measurement["wrapMaxWidth"])
                    assert measurement["side"]["bottom"] <= measurement["editor"]["y"] + 1, (label, "mobile document list and editor are not stacked", measurement)
                    assert measurement["source"]["bottom"] <= measurement["preview"]["y"] + 1, (label, "mobile source and preview are not stacked", measurement)
                page.screenshot(path=str(tmp_path / f"documents-{width}x{height}.png"), full_page=False)
        finally:
            browser.close()

    assert not browser_errors, browser_errors
    assert not mutations, mutations
    assert not external_requests, external_requests
    report = tmp_path / "documents-layout-measurements.json"
    report.write_text(json.dumps(measurements, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "report": str(report), "viewports": len(measurements)}))


def _simple_narration_snapshot() -> dict:
    script = {"doc_id": "script", "title": "Source Script", "kind": "script", "canonical_stage": "script", "latest_version": 1, "available": True, "read_only": True, "projection_status": "canonical"}
    narration = {
        "found": True,
        "editable": True,
        "title": "Simple narration layout fixture",
        "source_language": "en",
        "target_language": "si",
        "artifact_digest": "c" * 64,
        "line_count": 12,
        "lines": [{
            "line_id": f"s01-l{index:03d}",
            "scene_id": "s01",
            "source_text": f"English narration line {index} with enough text to exercise the workbench layout.",
            "translated_text": f"සිංහල පෙළ {index}",
            "source_language": "en",
            "target_language": "si",
            "takes": [],
            "selected_take_id": None,
        } for index in range(1, 13)],
        "voice_selection": {"provider": "ai33", "voice_id": "clone_fixture", "voice_name": "Fixture Narrator", "stale": False},
        "revision_document": {"doc_id": "script", "latest_version": 1},
    }
    return {
        "project_id": "documents-layout-fixture",
        "pipeline_type": "openmontage-simple",
        "stages": [
            {"name": "research", "label": "Research", "status": "completed", "gate": False, "documents": [], "artifacts": []},
            {"name": "script", "label": "Script", "status": "completed", "gate": False, "documents": [script], "artifacts": []},
            {"name": "narration_lines", "label": "Narration", "status": "in_progress", "gate": False, "documents": [], "artifacts": []},
            {"name": "scene_plan", "label": "Scene Plan", "status": "pending", "gate": False, "documents": [], "artifacts": []},
        ],
        "progress": {"pipeline_type": "openmontage-simple", "pipeline_label": "Simple", "active_stage": "narration_lines"},
        "documents": [script],
        "channel_profile": {},
        "competitors": [],
        "gate_log": [],
        "pending_review": None,
        "narration": narration,
    }


def test_simple_narration_full_workbench_controls_in_browser(tmp_path):
    snapshot = _simple_narration_snapshot()
    html = (REPO_ROOT / "backlot" / "ui" / "studio.html").read_text(encoding="utf-8")
    html = html.replace('<div class="modal-bg" id="modal"></div>', '<meta name="backlot-token" content="documents-layout-fixture"><div class="modal-bg" id="modal"></div>')
    browser_errors = []
    mutations = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.on("pageerror", lambda error: browser_errors.append(str(error)))

        def route_fixture(route):
            request = route.request
            url = request.url
            if request.method != "GET":
                mutations.append({"method": request.method, "url": url})
                route.fulfill(status=403, body="Mutations are forbidden in the narration workbench fixture")
                return
            path = url.split("?", 1)[0].removeprefix("http://documents.layout")
            if path in {"/studio/documents-layout-fixture", "/studio/documents-layout-fixture/"}:
                route.fulfill(status=200, content_type="text/html", body=html)
                return
            if path.startswith("/ui/"):
                asset = REPO_ROOT / "backlot" / path.removeprefix("/")
                if asset.is_file() and asset.suffix in {".js", ".css", ".woff2"}:
                    content_type = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}[asset.suffix]
                    route.fulfill(status=200, content_type=content_type, body=asset.read_bytes())
                    return
            if path == "/api/studio/documents-layout-fixture":
                route.fulfill(status=200, content_type="application/json", body=json.dumps(snapshot))
                return
            if path == "/api/project/documents-layout-fixture/state":
                route.fulfill(status=200, content_type="application/json", body=json.dumps({
                    "title": "Simple layout fixture",
                    "pipeline": {"pipeline_type": "openmontage-simple"},
                    "stages": snapshot["stages"],
                    "storyboard": None,
                    "style_playbook": None,
                    "cost": None,
                    "live": False,
                    "last_activity": 0,
                }))
                return
            if path == "/api/studio/documents-layout-fixture/documents/script":
                document = _document("script")
                document.update({"read_only": True, "projection_status": "canonical"})
                route.fulfill(status=200, content_type="application/json", body=json.dumps(document))
                return
            if path == "/api/studio/documents-layout-fixture/narration":
                route.fulfill(status=200, content_type="application/json", body=json.dumps(snapshot["narration"]))
                return
            if path.endswith("/narration/voices"):
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"voices": [{"id": "clone_fixture", "name": "Fixture Narrator"}], "default_voice_id": "clone_fixture"}))
                return
            if path.endswith("/narration/translation-models"):
                route.fulfill(status=200, content_type="application/json", body=json.dumps({"provider": "a6", "available": True, "models": [{"id": "fixture-model", "name": "Fixture model"}], "default_model": "fixture-model", "default_language": "si"}))
                return
            route.fulfill(status=404, content_type="application/json", body=json.dumps({"detail": "Unmocked fixture route", "path": path}))

        page.route("**/*", route_fixture)
        try:
            page.goto("http://documents.layout/studio/documents-layout-fixture#narration", wait_until="networkidle")
            assert page.locator("[data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]").count() == 0
            assert page.locator(".studio-tablewrap").count() >= 1
            assert page.get_by_text("si · read-only here", exact=True).count() == 1
            page.get_by_role("button", name="Open production narration workbench", exact=True).first.click()
            dialog = page.locator(".modal-page.narration-studio-dialog")
            dialog.wait_for(state="visible")
            assert dialog.locator(".narration-studio-heading h2").inner_text() == "Local narration"
            assert dialog.locator(".simple-local-narration-dialog").count() == 0
            assert dialog.locator("[data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]").count() == 0
            assert dialog.locator("[data-simple-recording-panel]").count() == 0
            assert dialog.get_by_text("Record or choose audio", exact=True).count() == 0
            assert dialog.get_by_label("Recording narration line").count() == 0
            assert dialog.get_by_role("button", name="Record browser audio", exact=True).count() == 0
            assert dialog.get_by_label("Choose narration audio").count() == 0
            assert dialog.locator(".narration-compare, .narration-editor, [data-narration-script], [data-narration-panel]").count() >= 1
            assert dialog.get_by_text("English / Sinhala lines", exact=True).count() == 1
            assert dialog.locator("[data-line-field='source'][contenteditable='true']").count() == 0
            assert dialog.locator("[data-line-field='source'][aria-readonly='true']").count() >= 1
            assert dialog.locator("[data-line-field='target'][contenteditable='true']").count() >= 1
            assert dialog.get_by_label("Production narration audio language").count() == 1
            assert dialog.locator("[data-narration-play]").count() >= 1
            box = dialog.bounding_box()
            assert box["width"] > 760, ("full narration workbench unexpectedly collapsed", box)
            page.screenshot(path=str(tmp_path / "simple-narration-full-workbench.png"), full_page=False)

            page.set_viewport_size({"width": 390, "height": 844})
            mobile = dialog.bounding_box()
            assert mobile["width"] <= 390, ("mobile full narration workbench is too wide", mobile)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "mobile full narration workbench caused horizontal overflow"
        finally:
            browser.close()

    assert not browser_errors, browser_errors
    assert not mutations, mutations
    print(json.dumps({"ok": True, "targetNarrationWorkbench": True, "compactLocalNarrationRemoved": True, "localCapturePanelRemoved": True, "confirmationPanelRemoved": True, "readOnlySourceAndEditableTranslation": True, "mutations": len(mutations)}))
