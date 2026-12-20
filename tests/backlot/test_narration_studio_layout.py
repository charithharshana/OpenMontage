from __future__ import annotations

import json
import os
from pathlib import Path

import pytest


pytest.importorskip("playwright.sync_api")
from playwright.sync_api import sync_playwright  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parents[2]
VIEWPORTS = ((1920, 900), (1280, 720), (390, 844), (320, 720))
ARTIFACT_DIR = os.environ.get("NARRATION_LAYOUT_ARTIFACT_DIR")


def _lines(count: int) -> list[dict]:
    return [{
        "line_id": f"s01-l{index:03d}",
        "scene_id": "s01",
        "source_text": f"English narration line {index}: the bilingual editor remains the main workspace and scrolls independently.",
        "translated_text": f"සිංහල පෙළ {index}: ඉංග්‍රීසි සහ සිංහල සංස්කාරකය ප්‍රධාන වැඩබිම ලෙස ඉතිරි වේ.",
        "source_language": "en",
        "target_language": "si",
        "takes": [],
        "selected_take_id": None,
    } for index in range(1, count + 1)]


def _snapshot(line_count: int = 24) -> dict:
    lines = _lines(line_count)
    stages = [{
        "name": name,
        "label": name.replace("_", " ").title(),
        "status": "completed" if name in {"research", "proposal", "script"} else "pending",
        "artifacts": [],
        "documents": [],
    } for name in ("research", "proposal", "script", "narration_lines", "scene_plan", "assets", "edit", "compose", "publish")]
    return {
        "project_id": "layout-fixture",
        "pipeline_type": "openmontage-studio",
        "stages": stages,
        "progress": {"pipeline_type": "openmontage-studio", "pipeline_label": "OpenMontage Studio"},
        "documents": [],
        "channel_profile": {},
        "competitors": [],
        "gate_log": [],
        "pending_review": None,
        "narration": {
            "found": True,
            "editable": True,
            "title": "Bilingual layout regression fixture",
            "source_language": "en",
            "target_language": "si",
            "artifact_digest": "a" * 64,
            "line_count": len(lines),
            "lines": lines,
            "voice_selection": {
                "provider": "ai33",
                "voice_id": "clone_fixture",
                "voice_name": "Fixture Narrator",
                "stale": False,
            },
        },
    }


def _payload(url: str, snapshot: dict) -> dict | None:
    if url.endswith("/api/studio/layout-fixture"):
        return snapshot
    if url.endswith("/api/project/layout-fixture/state"):
        return {
            "title": "Layout fixture",
            "pipeline": {"pipeline_type": "openmontage-studio"},
            "stages": snapshot["stages"],
            "storyboard": None,
            "style_playbook": None,
            "cost": None,
            "live": False,
            "last_activity": 0,
        }
    if url.endswith("/narration/voices"):
        return {
            "voices": [{"id": "clone_fixture", "name": "Fixture Narrator"}],
            "default_voice_id": "clone_fixture",
        }
    if url.endswith("/narration/translation-models"):
        return {
            "provider": "a6",
            "available": True,
            "models": [{"id": "fixture-model", "name": "Local layout fixture model"}],
            "default_model": "fixture-model",
            "default_language": "si",
            "default_language_name": "Sinhala",
        }
    return None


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
          display: style.display, position: style.position,
          overflowX: style.overflowX, overflowY: style.overflowY,
          flexDirection: style.flexDirection, flexWrap: style.flexWrap,
          clientHeight: element.clientHeight, scrollHeight: element.scrollHeight,
          clientWidth: element.clientWidth, scrollWidth: element.scrollWidth,
        };
      };
      const dialog = document.querySelector('.narration-studio-dialog');
      const heading = document.querySelector('.narration-studio-heading');
      const content = document.querySelector('.narration-dialog-content');
      const footer = document.querySelector('.narration-disclosure-footer');
      const footerBox = footer.getBoundingClientRect();
      const disclosures = [...footer.children].map((element) => {
        const box = element.getBoundingClientRect();
        return { className: element.className, x: box.x, y: box.y, width: box.width, height: box.height, right: box.right };
      });
      const panel = document.querySelector('.narration-translation-panel');
      const headingRow = panel.querySelector('.narration-translation-heading').getBoundingClientRect();
      const fieldsRow = panel.querySelector('.narration-translation-fields').getBoundingClientRect();
      const actions = [...panel.querySelector('.narration-translation-actions').children];
      const actionsRow = panel.querySelector('.narration-translation-actions').getBoundingClientRect();
      const actionButtons = actions.filter((element) => element.tagName === 'BUTTON');
      const contentBox = content.getBoundingClientRect();
      const headingBox = heading.getBoundingClientRect();
      const dialogBox = dialog.getBoundingClientRect();
      const tableBox = document.querySelector('.narration-script-list').getBoundingClientRect();
      const chromeBox = document.querySelector('.narration-compare-chrome').getBoundingClientRect();
      const compareHeadBox = document.querySelector('.narration-compare-head').getBoundingClientRect();
      const playbackBox = document.querySelector('.narration-playback').getBoundingClientRect();
      const playbackControls = [...document.querySelector('.narration-playback').children].filter((element) => {
        const style = getComputedStyle(element);
        const box = element.getBoundingClientRect();
        return style.display !== 'none' && !element.classList.contains('narration-sr-only') && box.width > 0 && box.height > 0;
      }).map((element) => {
        const box = element.getBoundingClientRect();
        return { key: element.dataset.narrationPlay !== undefined ? 'play' : element.dataset.narrationPrevious !== undefined ? 'previous' : element.dataset.narrationNext !== undefined ? 'next' : element.dataset.narrationRestart !== undefined ? 'restart' : element.dataset.narrationSave !== undefined ? 'save' : element.dataset.narrationSeek !== undefined ? 'seek' : element.dataset.narrationTime !== undefined ? 'time' : element.className, x: box.x, y: box.y, right: box.right, bottom: box.bottom, width: box.width, height: box.height };
      });
      return {
        viewport: { width: innerWidth, height: innerHeight },
        document: {
          clientWidth: document.documentElement.clientWidth,
          scrollWidth: document.documentElement.scrollWidth,
          clientHeight: document.documentElement.clientHeight,
          scrollHeight: document.documentElement.scrollHeight,
        },
        dialog: rect('.narration-studio-dialog'),
        heading: rect('.narration-studio-heading'),
        content: rect('.narration-dialog-content'),
        workspace: rect('.narration-workspace'),
        compare: rect('.narration-compare'),
        editor: rect('.narration-editor'),
        table: rect('.narration-script-list'),
        controls: rect('.narration-studio-controls'),
        controlsBody: rect('.narration-controls-body'),
        chrome: rect('.narration-compare-chrome'),
        compareHead: rect('.narration-compare-head'),
        playback: rect('.narration-playback'),
        playbackControls,
        compareMain: rect('.narration-compare-main'),
        workspaceBrief: rect('.narration-workspace-brief'),
        footer: rect('.narration-disclosure-footer'),
        disclosures,
        contentHeightExcludingTitle: contentBox.height,
        modalContentHeightExcludingTitle: dialogBox.height - headingBox.height,
        editorRatioOfContent: tableBox.height / (contentBox.height - footerBox.height),
        editorRatioOfModal: tableBox.height / (dialogBox.height - headingBox.height - footerBox.height),
        translationRows: {
          heading: { y: headingRow.y, bottom: headingRow.bottom, width: headingRow.width },
          fields: { y: fieldsRow.y, bottom: fieldsRow.bottom, width: fieldsRow.width },
          actions: { y: actionsRow.y, bottom: actionsRow.bottom, width: actionsRow.width },
          actionButtonCount: actionButtons.length,
          actionButtonsWidth: actionButtons.reduce((total, element) => total + element.getBoundingClientRect().width, 0),
          actionButtonTops: actionButtons.map((element) => element.getBoundingClientRect().y),
        },
        controlsOpen: document.querySelector('.narration-studio-controls').open,
        colorScheme: getComputedStyle(document.querySelector('.modal-bg')).colorScheme,
      };
    }""")


def _assert_layout(measurement: dict, width: int, height: int, expanded: bool) -> None:
    label = f"{width}x{height} {'expanded' if expanded else 'collapsed'}"
    desktop = width >= 1100
    minimum = 0.70 if expanded else 0.80
    assert measurement["document"]["scrollWidth"] <= width, (label, "horizontal page overflow", measurement["document"])
    assert measurement["colorScheme"] == "dark", (label, "Narration Studio lost its dark theme")
    assert measurement["dialog"]["width"] >= width - 18, (label, "dialog does not fill viewport width", measurement["dialog"])
    assert measurement["dialog"]["height"] >= height - 26, (label, "dialog does not fill viewport height", measurement["dialog"])
    if desktop:
        assert measurement["editorRatioOfContent"] >= minimum, (label, "editor below required content-height ratio", measurement)
        assert measurement["compare"]["width"] >= measurement["workspace"]["width"] - 2, (label, "editor does not use workspace width", measurement)
    assert measurement["chrome"]["bottom"] <= measurement["table"]["y"] + 1, (label, "controls overlap or sit below the table", measurement)
    assert measurement["table"]["height"] > 80, (label, "editor table is too thin", measurement["table"])
    assert measurement["table"]["overflowY"] == "auto", (label, "table is not independently scrollable", measurement["table"])
    assert measurement["table"]["scrollHeight"] > measurement["table"]["clientHeight"], (label, "fixture does not exercise table scrolling", measurement["table"])
    playback_controls = measurement["playbackControls"]
    for index, first in enumerate(playback_controls):
        for second in playback_controls[index + 1:]:
            overlap_x = min(first["right"], second["right"]) - max(first["x"], second["x"])
            overlap_y = min(first["bottom"], second["bottom"]) - max(first["y"], second["y"])
            assert overlap_x <= 1 or overlap_y <= 1, (label, "playback controls overlap", first, second)
    assert measurement["controls"]["position"] == "relative", (label, "controls are overlaid", measurement["controls"])
    assert measurement["controlsBody"]["position"] == "static", (label, "controls body is overlaid", measurement["controlsBody"])
    if desktop:
        assert measurement["controls"]["width"] < measurement["workspace"]["width"], (label, "controls became a full-width viewport bar", measurement)
        if expanded:
            assert measurement["compareHead"]["bottom"] <= measurement["playback"]["y"] + 1, (label, "expanded title and playback are not stacked without collisions", measurement)
            assert measurement["playback"]["width"] >= measurement["compareMain"]["width"] - 4, (label, "expanded playback is squeezed beside the title", measurement)
        else:
            assert abs(measurement["compareHead"]["y"] - measurement["playback"]["y"]) < 2, (label, "collapsed title and playback do not share one compact row", measurement)
            assert measurement["compareHead"]["right"] <= measurement["playback"]["x"] + 1, (label, "collapsed title and playback overlap", measurement)
        assert abs(measurement["compareMain"]["y"] - measurement["controls"]["y"]) < 2, (label, "workspace and controls do not start together", measurement)
        assert abs(measurement["compareMain"]["height"] - measurement["controls"]["height"]) < 2, (label, "integrated header leaves an unequal empty column", measurement)
        assert measurement["compareMain"]["right"] <= measurement["controls"]["x"] + 1, (label, "workspace and controls overlap", measurement)
        assert measurement["compareMain"]["width"] >= measurement["workspace"]["width"] * 0.35, (label, "workspace column is squeezed", measurement)
        if expanded:
            assert measurement["controls"]["width"] >= measurement["workspace"]["width"] * 0.40, (label, "expanded controls column is squeezed", measurement)
        else:
            assert 300 <= measurement["controls"]["width"] <= 500, (label, "collapsed controls summary is not compact", measurement)
        assert measurement["compareHead"]["height"] <= 48 and measurement["playback"]["height"] <= 64, (label, "title/playback stretched into empty cards", measurement)
        assert measurement["controls"]["bottom"] <= measurement["table"]["y"] + 1, (label, "controls occupy a bottom/dead panel", measurement)
        if expanded:
            assert measurement["workspaceBrief"]["display"] == "grid" and measurement["workspaceBrief"]["height"] >= 28, (label, "expanded workspace status strip is missing", measurement)
            assert abs(measurement["workspaceBrief"]["bottom"] - measurement["controls"]["bottom"]) <= 2, (label, "workspace status strip leaves an empty bottom block", measurement)
        else:
            assert measurement["workspaceBrief"]["display"] == "none", (label, "collapsed controls retain unnecessary editor-height notes", measurement)
            assert measurement["controls"]["height"] <= 48, (label, "collapsed controls left an empty tall block", measurement)
            assert abs(measurement["controls"]["height"] - measurement["compareMain"]["height"]) < 2, (label, "collapsed header rows are unequal", measurement)
            assert measurement["compareMain"]["height"] <= 64, (label, "collapsed workspace left an empty tall block", measurement)
    footer = measurement["footer"]
    disclosures = measurement["disclosures"]
    assert len(disclosures) == 3, (label, "footer disclosure count changed", disclosures)
    assert footer["flexDirection"] == "row" and footer["flexWrap"] == "nowrap", (label, "footer wraps or stacks", footer)
    assert max(item["y"] for item in disclosures) - min(item["y"] for item in disclosures) < 2, (label, "footer items are not one row", disclosures)
    if width < 1100:
        assert measurement["compareHead"]["bottom"] <= measurement["playback"]["y"] + 1, (label, "narrow title/playback are squeezed side by side", measurement)
        assert measurement["playback"]["width"] >= measurement["compareMain"]["width"] - 4, (label, "narrow playback does not use full width", measurement)
    if width < 640:
        assert footer["overflowX"] == "auto", (label, "mobile footer cannot scroll horizontally", footer)
        assert footer["scrollWidth"] > footer["clientWidth"], (label, "mobile footer fixture does not exercise horizontal scrolling", footer)
    if expanded:
        rows = measurement["translationRows"]
        assert rows["heading"]["bottom"] <= rows["fields"]["y"] + 1, (label, "title/help and fields are not separate rows", rows)
        assert rows["fields"]["bottom"] <= rows["actions"]["y"] + 1, (label, "fields and actions are not separate rows", rows)
        assert rows["actionButtonCount"] == 2, (label, "Translate and Refresh are not a grouped action pair", rows)
        assert max(rows["actionButtonTops"]) - min(rows["actionButtonTops"]) < 2, (label, "Translate and Refresh are a singleton/stacked row", rows)
        if desktop:
            assert rows["actionButtonsWidth"] < width * 0.5, (label, "actions form an awkward full-width row", rows)
        else:
            assert rows["actions"]["width"] <= measurement["controlsBody"]["width"], (label, "mobile actions overflow their controls", rows)


def test_narration_studio_computed_layout_and_screenshots(tmp_path):
    artifact_dir = Path(ARTIFACT_DIR) if ARTIFACT_DIR else tmp_path / "narration-studio-layout"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    snapshot = _snapshot()
    html = (REPO_ROOT / "backlot" / "ui" / "studio.html").read_text(encoding="utf-8")
    html = html.replace('<div class="modal-bg" id="modal"></div>', '<meta name="backlot-token" content="layout-fixture"><div class="modal-bg" id="modal"></div>')
    measurements = []
    mutations = []
    browser_errors = []
    external_requests = []
    scroll_results = []
    failures = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("pageerror", lambda error: browser_errors.append(str(error)))

        def route_fixture(route):
            request = route.request
            url = request.url
            if request.method != "GET":
                mutations.append({"method": request.method, "url": url})
                route.fulfill(status=403, body="Mutations are forbidden in the layout fixture")
                return
            if url.startswith("https://fonts.googleapis.com") or url.startswith("https://fonts.gstatic.com"):
                route.fulfill(status=200, content_type="text/css", body="")
                return
            path = url.split("?", 1)[0].removeprefix("http://narration.layout")
            if url != "about:blank" and not url.startswith("http://narration.layout") and not url.startswith("https://fonts.googleapis.com") and not url.startswith("https://fonts.gstatic.com"):
                external_requests.append(url)
                route.abort()
                return
            if path == "/studio/layout-fixture" or path == "/studio/layout-fixture/":
                route.fulfill(status=200, content_type="text/html", body=html)
                return
            if path.startswith("/ui/"):
                asset = REPO_ROOT / "backlot" / path.removeprefix("/")
                if asset.is_file() and asset.suffix in {".js", ".css", ".woff2"}:
                    content_type = {".js": "text/javascript", ".css": "text/css", ".woff2": "font/woff2"}[asset.suffix]
                    route.fulfill(status=200, content_type=content_type, body=asset.read_bytes())
                    return
            payload = _payload(path, snapshot)
            if payload is not None:
                route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))
                return
            route.fulfill(status=404, content_type="application/json", body=json.dumps({"detail": "Unmocked fixture route", "path": path}))

        page.route("**/*", route_fixture)
        try:
            for width, height in VIEWPORTS:
                page.set_viewport_size({"width": width, "height": height})
                page.goto("about:blank")
                page.goto("http://narration.layout/studio/layout-fixture#narration", wait_until="networkidle")
                page.get_by_role("button", name="Open production narration workbench").click()
                page.locator(".narration-studio-dialog").wait_for(state="visible")
                page.locator(".narration-studio-controls").evaluate("element => { element.open = true; }")
                page.wait_for_timeout(100)
                expanded = _measure(page)
                stem = f"narration-{width}x{height}"
                page.screenshot(path=str(artifact_dir / f"{stem}-expanded.png"), full_page=False)
                try:
                    _assert_layout(expanded, width, height, True)
                except AssertionError as error:
                    failures.append(str(error))
                measurements.append({"state": "expanded", **expanded})
                table = page.locator(".narration-script-list")
                scroll_proof = table.evaluate("element => { const before = element.scrollTop; element.scrollTop = before + 120; return { before, after: element.scrollTop, max: element.scrollHeight - element.clientHeight }; }")
                assert scroll_proof["after"] > scroll_proof["before"] and scroll_proof["max"] > 0, (width, height, "table did not scroll independently", scroll_proof)
                scroll_results.append({"viewport": [width, height], "state": "expanded", "kind": "table", **scroll_proof})
                table.evaluate("element => { element.scrollTop = 0; }")

                page.locator(".narration-studio-controls > summary").click()
                page.wait_for_timeout(100)
                collapsed = _measure(page)
                page.screenshot(path=str(artifact_dir / f"{stem}-collapsed.png"), full_page=False)
                try:
                    _assert_layout(collapsed, width, height, False)
                    assert collapsed["table"]["height"] >= expanded["table"]["height"], (width, height, "collapsing controls shrank the editor", expanded, collapsed)
                    assert abs(collapsed["table"]["width"] - expanded["table"]["width"]) < 1, (width, height, "collapsing controls changed editor width", expanded, collapsed)
                    assert abs(collapsed["table"]["x"] - expanded["table"]["x"]) < 1, (width, height, "collapsing controls moved the editor horizontally", expanded, collapsed)
                    if width >= 1100:
                        assert collapsed["editorRatioOfContent"] >= 0.80, (width, height, "collapsed editor below 80%", collapsed)
                except AssertionError as error:
                    failures.append(str(error))
                measurements.append({"state": "collapsed", **collapsed})
                if width < 640:
                    footer = page.locator(".narration-disclosure-footer")
                    footer_scroll = footer.evaluate("element => { const before = element.scrollLeft; element.scrollLeft = element.scrollWidth; return { before, after: element.scrollLeft, max: element.scrollWidth - element.clientWidth }; }")
                    assert footer_scroll["after"] > footer_scroll["before"] and footer_scroll["max"] > 0, (width, height, "footer did not scroll horizontally", footer_scroll)
                    scroll_results.append({"viewport": [width, height], "state": "collapsed", "kind": "footer", **footer_scroll})
                    page.screenshot(path=str(artifact_dir / f"{stem}-footer-scrolled.png"), full_page=False)
        finally:
            browser.close()

    assert not browser_errors, browser_errors
    assert not mutations, mutations
    assert not external_requests, external_requests
    assert not failures, "\n\n".join(failures)
    report = artifact_dir / "measurements.json"
    report.write_text(json.dumps({
        "browser": f"Playwright Chromium {browser.version}",
        "source": "real backlot/ui/studio.html, studio.js, studio.css, board.css with mocked GET-only fixture routes",
        "viewports": [{"width": width, "height": height} for width, height in VIEWPORTS],
        "mutations": mutations,
        "externalRequests": external_requests,
        "browserErrors": browser_errors,
        "scrollResults": scroll_results,
        "measurements": measurements,
    }, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "report": str(report), "screenshots": str(artifact_dir), "states": len(measurements)}))
