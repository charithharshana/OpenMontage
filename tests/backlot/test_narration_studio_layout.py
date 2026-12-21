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


POPUP_CLASSES = {
    "controls": "narration-studio-controls",
    "review": "narration-review",
    "settings": "narration-utility",
}
PLAYBACK_ATTRIBUTES = (
    "play",
    "previous",
    "next",
    "restart",
    "save",
    "seek",
    "time",
)


def _measure(page) -> dict:
    return page.evaluate("""() => {
      const rect = (element) => {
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
      const selectorRect = (selector) => rect(document.querySelector(selector));
      const panelBar = document.querySelector('.narration-panel-bar');
      const triggers = [...document.querySelectorAll('.narration-panel-bar [data-narration-panel]')].map((element) => ({
        key: element.dataset.narrationPanel,
        tagName: element.tagName,
        controls: element.getAttribute('aria-controls'),
        hasPopup: element.getAttribute('aria-haspopup'),
        ...rect(element),
      }));
      const popups = [...document.querySelectorAll('dialog.narration-popup')].map((element) => ({
        id: element.id,
        className: element.className,
        open: element.open,
        modal: element.matches(':modal'),
        closeCount: element.querySelectorAll('.narration-popup-close').length,
        bodyCount: element.querySelectorAll(':scope > .narration-popup-body').length,
        toolbarCount: element.querySelectorAll('.narration-popup-body .narration-modal-toolbar').length,
        recordBodyCount: element.querySelectorAll('.narration-popup-body .narration-record-body').length,
        ...rect(element),
        body: rect(element.querySelector(':scope > .narration-popup-body')),
      }));
      const playback = document.querySelector('.narration-playback');
      const playbackControls = playback ? [...playback.querySelectorAll('[data-narration-play], [data-narration-previous], [data-narration-next], [data-narration-restart], [data-narration-save], [data-narration-seek], [data-narration-time]')].filter((element) => {
        const style = getComputedStyle(element);
        const box = element.getBoundingClientRect();
        return style.display !== 'none' && !element.classList.contains('narration-sr-only') && box.width > 0 && box.height > 0;
      }).map((element) => {
        const box = element.getBoundingClientRect();
        const key = ['play', 'previous', 'next', 'restart', 'save', 'seek', 'time'].find((name) => element.dataset[`narration${name[0].toUpperCase()}${name.slice(1)}`] !== undefined);
        return { key: key || element.className, x: box.x, y: box.y, right: box.right, bottom: box.bottom, width: box.width, height: box.height };
      }) : [];
      const firstRow = document.querySelector('.narration-script-list .narration-line-card');
      const sourceCell = firstRow?.querySelector('.narration-source-cell');
      const targetCell = firstRow?.querySelector('.narration-target-cell');
      const content = document.querySelector('.narration-dialog-content');
      const workspace = document.querySelector('.narration-workspace');
      const table = document.querySelector('.narration-script-list');
      return {
        viewport: { width: innerWidth, height: innerHeight },
        document: {
          clientWidth: document.documentElement.clientWidth,
          scrollWidth: document.documentElement.scrollWidth,
          clientHeight: document.documentElement.clientHeight,
          scrollHeight: document.documentElement.scrollHeight,
        },
        dialog: selectorRect('.narration-studio-dialog'),
        content: selectorRect('.narration-dialog-content'),
        workspace: rect(workspace),
        compare: selectorRect('.narration-compare'),
        editor: selectorRect('.narration-editor'),
        table: rect(table),
        panelBar: rect(panelBar),
        triggers,
        popups,
        compareHead: selectorRect('.narration-compare-head'),
        playback: rect(playback),
        playbackControls,
        bilingual: {
          heading: document.querySelector('#narration-compare-title')?.textContent || '',
          source: rect(sourceCell),
          target: rect(targetCell),
          sourceText: sourceCell?.textContent || '',
          targetText: targetCell?.textContent || '',
        },
        editorRatioOfContent: table && content ? table.getBoundingClientRect().height / content.getBoundingClientRect().height : 0,
        legacy: {
          footer: Boolean(document.querySelector('.narration-disclosure-footer')),
          comparePrimary: Boolean(document.querySelector('.narration-compare-primary')),
          compareMain: Boolean(document.querySelector('.narration-compare-main')),
        },
        colorScheme: getComputedStyle(document.querySelector('.modal-bg')).colorScheme,
      };
    }""")


def _assert_layout(measurement: dict, width: int, height: int) -> None:
    label = f"{width}x{height}"
    desktop = width >= 1100
    assert measurement["document"]["scrollWidth"] <= width, (label, "horizontal page overflow", measurement["document"])
    assert measurement["colorScheme"] == "dark", (label, "Narration Studio lost its dark theme")
    assert measurement["dialog"]["width"] >= width - 18, (label, "dialog does not fill viewport width", measurement["dialog"])
    assert measurement["dialog"]["height"] >= height - 26, (label, "dialog does not fill viewport height", measurement["dialog"])
    assert measurement["panelBar"]["bottom"] <= measurement["editor"]["y"] + 1, (label, "panel triggers are not above the editor", measurement)
    assert measurement["playback"]["y"] >= measurement["editor"]["bottom"] - 1, (label, "playback is not below the editor", measurement)
    assert measurement["table"]["height"] > 80, (label, "editor table is too thin", measurement["table"])
    assert measurement["table"]["overflowY"] == "auto", (label, "table is not independently scrollable", measurement["table"])
    assert measurement["table"]["scrollHeight"] > measurement["table"]["clientHeight"], (label, "fixture does not exercise table scrolling", measurement["table"])
    if desktop:
        assert measurement["editorRatioOfContent"] >= 0.50, (label, "editor below required content-height ratio", measurement)
        assert measurement["compare"]["width"] >= measurement["workspace"]["width"] - 2, (label, "editor does not use workspace width", measurement)
    assert not any(measurement["legacy"].values()), (label, "legacy footer/compare layout remains", measurement["legacy"])
    triggers = measurement["triggers"]
    assert [trigger["key"] for trigger in triggers] == ["controls", "review", "settings"], (label, "panel triggers changed", triggers)
    assert all(trigger["tagName"] == "BUTTON" and trigger["hasPopup"] == "dialog" for trigger in triggers), (label, "panel triggers are not dialog buttons", triggers)
    assert max(trigger["y"] for trigger in triggers) - min(trigger["y"] for trigger in triggers) < 2, (label, "panel triggers are not one row", triggers)
    popups = {popup["id"]: popup for popup in measurement["popups"]}
    assert set(popups) == {f"narration-popup-{key}" for key in POPUP_CLASSES}, (label, "native popup set changed", popups)
    for key, class_name in POPUP_CLASSES.items():
        popup = popups[f"narration-popup-{key}"]
        assert class_name in popup["className"].split(), (label, "popup class changed", key, popup)
        assert not popup["open"] and not popup["modal"], (label, "popup did not start closed", key, popup)
        assert popup["closeCount"] == 1 and popup["bodyCount"] == 1, (label, "popup close/body structure changed", key, popup)
    settings = popups["narration-popup-settings"]
    assert settings["toolbarCount"] == 1 and settings["recordBodyCount"] == 1, (label, "settings popup lost its toolbar or AI narration body", settings)
    bilingual = measurement["bilingual"]
    assert bilingual["heading"] == "English / Sinhala lines", (label, "bilingual heading changed", bilingual)
    assert "English narration line 1" in bilingual["sourceText"] and "සිංහල පෙළ 1" in bilingual["targetText"], (label, "English/Sinhala fixture text missing", bilingual)
    if desktop:
        source = bilingual["source"]
        target = bilingual["target"]
        assert abs(source["y"] - target["y"]) < 2 and source["right"] <= target["x"] + 1, (label, "English/Sinhala editors are not left-right", bilingual)
        assert source["width"] > 0 and target["width"] > 0, (label, "bilingual editor column collapsed", bilingual)
    else:
        source = bilingual["source"]
        target = bilingual["target"]
        assert source["bottom"] <= target["y"] + 1, (label, "mobile English/Sinhala editors are not stacked", bilingual)
    playback_controls = measurement["playbackControls"]
    keys = {control["key"] for control in playback_controls}
    assert set(PLAYBACK_ATTRIBUTES) <= keys, (label, "playback data attributes changed", playback_controls)
    for index, first in enumerate(playback_controls):
        for second in playback_controls[index + 1:]:
            overlap_x = min(first["right"], second["right"]) - max(first["x"], second["x"])
            overlap_y = min(first["bottom"], second["bottom"]) - max(first["y"], second["y"])
            assert overlap_x <= 1 or overlap_y <= 1, (label, "playback controls overlap", first, second)
    seek = next(control for control in playback_controls if control["key"] == "seek")
    if desktop:
        assert seek["width"] > measurement["playback"]["width"] * 0.50, (label, "desktop seek is not the long playback track", seek, measurement["playback"])
    assert measurement["compareHead"]["height"] > 0 and measurement["playback"]["height"] > 0, (label, "compare heading or playback disappeared", measurement)


def _assert_popup_without_reflow(page, key: str, before: dict, width: int, height: int) -> dict:
    label = f"{width}x{height} {key}"
    selector = f"#narration-popup-{key}"
    popup = page.locator(selector)
    popup.wait_for(state="visible")
    assert popup.evaluate("element => element.open && !element.matches(':modal')"), (label, "dropdown must not be a lightbox")
    trigger = page.locator(f"[data-narration-panel='{key}']")
    assert trigger.get_attribute("aria-expanded") == "true"
    anchor = trigger.bounding_box()
    box = popup.bounding_box()
    assert 0 <= box["y"] - anchor["y"] - anchor["height"] <= 10, (label, "dropdown detached from trigger", anchor, box)
    assert box["x"] <= anchor["x"] + anchor["width"] / 2 <= box["x"] + box["width"], (label, "dropdown not under trigger")
    assert box["y"] + box["height"] <= height, (label, "dropdown exceeds viewport")
    assert popup.locator(".narration-popup-close").count() == 1, (label, "popup close button missing")
    assert popup.locator(":scope > .narration-popup-body").count() == 1, (label, "popup body missing")
    during = _measure(page)
    assert during["document"]["scrollWidth"] <= width, (label, "popup caused horizontal overflow", during["document"])
    opened = next(popup for popup in during["popups"] if popup["id"] == selector.removeprefix("#"))
    assert opened["x"] >= -1 and opened["right"] <= width + 1, (label, "popup overflows the viewport", opened)
    assert opened["body"]["scrollWidth"] <= opened["body"]["clientWidth"] + 1, (label, "popup body overflows horizontally", opened["body"])
    for region in ("table", "editor", "panelBar", "playback"):
        for edge in ("x", "y", "width", "height"):
            assert abs(during[region][edge] - before[region][edge]) < 1, (label, "popup reflowed the editor", region, edge, before[region], during[region])
    popup.locator(".narration-popup-close").click()
    popup.wait_for(state="hidden")
    assert trigger.get_attribute("aria-expanded") == "false"
    assert not popup.evaluate("element => element.open"), (label, "close button left the native dialog open")
    after = _measure(page)
    for region in ("table", "editor", "panelBar", "playback"):
        for edge in ("x", "y", "width", "height"):
            assert abs(after[region][edge] - before[region][edge]) < 1, (label, "closing popup reflowed the editor", region, edge, before[region], after[region])
    return during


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
                assert page.locator(".narration-studio-heading h2").inner_text() == "Local narration"
                assert page.locator("[data-simple-recording-panel], [data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]").count() == 0
                assert page.get_by_text("Record or choose audio", exact=True).count() == 0
                assert page.locator("[data-line-field='source'][contenteditable='true']").count() == 0
                assert page.locator("[data-line-field='source'][aria-readonly='true']").count() > 0
                page.locator(".narration-panel-bar").wait_for(state="visible")
                baseline = _measure(page)
                stem = f"narration-{width}x{height}"
                page.screenshot(path=str(artifact_dir / f"{stem}-editor.png"), full_page=False)
                try:
                    _assert_layout(baseline, width, height)
                except AssertionError as error:
                    failures.append(str(error))
                measurements.append({"state": "editor", **baseline})
                table = page.locator(".narration-script-list")
                scroll_proof = table.evaluate("element => { const before = element.scrollTop; element.scrollTop = before + 120; return { before, after: element.scrollTop, max: element.scrollHeight - element.clientHeight }; }")
                assert scroll_proof["after"] > scroll_proof["before"] and scroll_proof["max"] > 0, (width, height, "table did not scroll independently", scroll_proof)
                scroll_results.append({"viewport": [width, height], "state": "editor", "kind": "table", **scroll_proof})
                table.evaluate("element => { element.scrollTop = 0; }")

                for key in POPUP_CLASSES:
                    trigger = page.locator(f".narration-panel-bar [data-narration-panel='{key}']")
                    assert trigger.get_attribute("aria-controls") == f"narration-popup-{key}", (width, height, key, "trigger does not reference its popup")
                    trigger.click()
                    popup = page.locator(f"#narration-popup-{key}")
                    popup.wait_for(state="visible")
                    page.screenshot(path=str(artifact_dir / f"{stem}-{key}.png"), full_page=False)
                    try:
                        opened = _assert_popup_without_reflow(page, key, baseline, width, height)
                        measurements.append({"state": key, **opened})
                    except AssertionError as error:
                        failures.append(str(error))
                        page.locator(f"#narration-popup-{key}").evaluate("element => { if (element.open) element.close(); }")

                controls_trigger = page.locator(".narration-panel-bar [data-narration-panel='controls']")
                settings_trigger = page.locator("[data-narration-panel='settings']")
                settings_trigger.click()
                controls_trigger.click()
                assert settings_trigger.get_attribute("aria-expanded") == "false"
                assert controls_trigger.get_attribute("aria-expanded") == "true"
                controls_trigger.click()
                assert page.locator(".narration-popup[open]").count() == 0
                settings_trigger.click()
                page.locator("#narration-compare-title").click()
                assert page.locator(".narration-popup[open]").count() == 0
                controls_trigger.click()
                controls = page.locator("#narration-popup-controls")
                controls.wait_for(state="visible")
                controls.locator("[data-narration-translate]").click()
                confirmation = controls.locator("[data-narration-translation-consent]")
                confirmation.wait_for(state="visible")
                confirmation_text = confirmation.inner_text()
                assert "Confirm paid A6 translation" in confirmation_text, (width, height, "controls confirmation missing", confirmation_text)
                assert "24 English production narration lines" in confirmation_text, (width, height, "controls confirmation is not exact", confirmation_text)
                assert "fixture-model" in confirmation_text, (width, height, "controls confirmation omitted the model", confirmation_text)
                assert "a" * 64 in confirmation_text, (width, height, "controls confirmation omitted the revision", confirmation_text)
                during_confirmation = _measure(page)
                for region in ("table", "editor", "panelBar", "playback"):
                    for edge in ("x", "y", "width", "height"):
                        assert abs(during_confirmation[region][edge] - baseline[region][edge]) < 1, (width, height, "confirmation reflowed the editor", region, edge)
                page.screenshot(path=str(artifact_dir / f"{stem}-controls-confirmation.png"), full_page=False)
                controls.locator("[data-narration-cancel-translation]").click()
                confirmation.wait_for(state="hidden")
                assert controls.evaluate("element => element.open"), (width, height, "cancelling confirmation unexpectedly closed controls")
                page.keyboard.press("Escape")
                controls.wait_for(state="hidden")
                after_escape = _measure(page)
                for region in ("table", "editor", "panelBar", "playback"):
                    for edge in ("x", "y", "width", "height"):
                        assert abs(after_escape[region][edge] - baseline[region][edge]) < 1, (width, height, "keyboard dismissal reflowed the editor", region, edge)

                controls_trigger.click()
                controls.wait_for(state="visible")
                controls.locator("[data-narration-translate]").click()
                confirmation.wait_for(state="visible")
                page.keyboard.press("Escape")
                confirmation.wait_for(state="hidden")
                assert controls.evaluate("element => element.open"), (width, height, "first Escape did not preserve controls after cancelling consent")
                page.keyboard.press("Escape")
                controls.wait_for(state="hidden")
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
