import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

class ClassList {
  constructor(node) { this.node = node; }
  values() { return String(this.node.className || "").split(/\s+/).filter(Boolean); }
  contains(value) { return this.values().includes(value); }
  add(...values) { this.node.className = [...new Set([...this.values(), ...values])].join(" "); }
  remove(...values) { this.node.className = this.values().filter((value) => !values.includes(value)).join(" "); }
  toggle(value, force) {
    const enabled = force === undefined ? !this.contains(value) : Boolean(force);
    if (enabled) this.add(value); else this.remove(value);
    return enabled;
  }
}

class Node {
  constructor(tagName = "", text = "") {
    this.tagName = tagName.toUpperCase();
    this.nodeType = tagName ? 1 : 3;
    this.textValue = text;
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = {};
    this.listeners = {};
    this.className = "";
    this.classList = new ClassList(this);
    this.style = {};
    this.dataset = {};
    this.value = "";
    this.disabled = false;
    this.isConnected = true;
    this._innerHTML = "";
  }
  append(...children) {
    for (const child of children.flat()) {
      if (child == null) continue;
      const node = child.nodeType ? child : new Node("", String(child));
      node.parentNode = this;
      this.childNodes.push(node);
    }
  }
  replaceChildren(...children) { this.childNodes = []; this.append(...children); }
  setAttribute(key, value) {
    this.attributes[key] = String(value);
    if (key === "class") this.className = String(value);
    if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = String(value);
    if (key === "disabled") this.disabled = true;
    if (key === "id") this.id = String(value);
  }
  getAttribute(key) { return this.attributes[key] ?? null; }
  hasAttribute(key) { return Object.hasOwn(this.attributes, key); }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name, extra = {}) {
    const event = { target: this, preventDefault() {}, ...extra };
    for (const callback of this.listeners[name] || []) callback(event);
  }
  focus() { this.ownerDocument.activeElement = this; }
  scrollIntoView() {}
  get textContent() { return this.nodeType === 3 ? this.textValue : this.childNodes.map((child) => child.textContent).join(""); }
  set textContent(value) { this.childNodes = []; if (value) this.append(new Node("", String(value))); }
  get innerHTML() { return this._innerHTML || this.textContent; }
  set innerHTML(value) { this._innerHTML = String(value); this.childNodes = []; }
  matches(selector) {
    return selector.split(",").some((part) => {
      const compound = part.trim();
      const tag = compound.match(/^[a-zA-Z][\w-]*/);
      if (tag && this.tagName !== tag[0].toUpperCase()) return false;
      const classes = [...compound.matchAll(/\.([\w-]+)/g)].map((match) => match[1]);
      if (!classes.every((name) => this.classList.contains(name))) return false;
      const attributes = [...compound.matchAll(/\[([\w-]+)(?:=["']?([^\]"']+)["']?)?\]/g)];
      return attributes.every((match) => this.hasAttribute(match[1]) && (match[2] === undefined || this.getAttribute(match[1]) === match[2]));
    });
  }
  querySelectorAll(selector) {
    const results = [];
    const visit = (node) => {
      for (const child of node.childNodes) {
        if (child.matches(selector)) results.push(child);
        visit(child);
      }
    };
    visit(this);
    return results;
  }
  querySelector(selector) {
    if (selector.startsWith("#")) return this.querySelectorAll(`[id="${selector.slice(1)}"]`)[0] || null;
    const ancestor = selector.match(/^(\S+)\s+(\S+)$/);
    if (ancestor) {
      for (const node of this.querySelectorAll(ancestor[1])) {
        const match = node.querySelector(ancestor[2]);
        if (match) return match;
      }
      return null;
    }
    return this.querySelectorAll(selector)[0] || null;
  }
}

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const libSource = fs.readFileSync(path.join(root, "backlot/ui/lib.js"), "utf8").replace(/export\s+/g, "");
const flush = () => new Promise((resolve) => setImmediate(resolve));

function makeDocument(ids) {
  const elements = Object.fromEntries(ids.map((id) => [id, new Node("div")]));
  for (const [id, node] of Object.entries(elements)) { node.id = id; node.setAttribute("id", id); }
  const token = new Node("meta");
  token.setAttribute("content", "test-token");
  const document = {
    documentElement: new Node("html"),
    body: new Node("body"),
    activeElement: null,
    visibilityState: "visible",
    title: "",
    getElementById(id) {
      if (elements[id]) return elements[id];
      const roots = [this.documentElement, this.body, ...Object.values(elements)];
      for (const root of roots) {
        if (root.id === id) return root;
        const match = root.querySelectorAll("[id]").find((node) => node.id === id);
        if (match) return match;
      }
      return null;
    },
    querySelector(selector) {
      if (selector === 'meta[name="backlot-token"]') return token;
      return this.querySelectorAll(selector)[0] || null;
    },
    querySelectorAll(selector) {
      const roots = [this.documentElement, this.body, ...Object.values(elements)];
      return [...new Set(roots.flatMap((node) => node.matches(selector) ? [node, ...node.querySelectorAll(selector)] : node.querySelectorAll(selector)))];
    },
    createElement(tag) { const node = new Node(tag); node.ownerDocument = this; return node; },
    createTextNode(text) { return new Node("", text); },
    createDocumentFragment() { return new Node("fragment"); },
    addEventListener() {},
  };
  return { document, elements };
}

async function studioHarness() {
  const ids = ["view", "tabs", "crumbs", "projectTabs", "studioTitle", "projectIdLabel", "studioHeaderChips", "studioHeaderStatus", "savedBadge", "savedText", "modal"];
  const { document, elements } = makeDocument(ids);
  const exportMedia = [{
    path: "exports/film local/video/output final.mp4",
    name: "output final.mp4",
    size: 1234,
    mtime: 1,
  }];
  const current = {
    stages: [{
      name: "compose", label: "Finished video", status: "completed", gate: true, gated: true,
      approved: true, approval_status: "approved", awaiting_human: false, awaiting_review: false,
      produces: ["render_report", "final_review"], documents: [],
      artifacts: [], approval_receipt: { receipt_id: "c".repeat(64), stage: "compose" },
    }, {
      name: "publish", label: "Export / Metadata", status: "completed", gate: false, gated: false,
      approved: true, approval_status: "not_required", awaiting_human: false, awaiting_review: false,
      produces: ["publish_log"], documents: [],
      artifacts: [{
        name: "publish_log", label: "Publish log", available: true,
        markdown: "## local — exported\n\n**Export:** `exports/film local`",
        sha256: "a".repeat(64), export_media: exportMedia,
        compose_approval_receipt_id: "c".repeat(64), compose_export_verified: true,
      }],
    }],
    progress: { pipeline_type: "openmontage-studio", pipeline_label: "OpenMontage Studio", active_stage: null, next_action: "Every stage is complete.", setup_documents: [] },
    documents: [], channel_profile: {}, competitors: [], gate_log: [], pending_review: null,
    narration: { found: false, lines: [] },
  };
  const context = {
    console, document,
    location: { pathname: "/studio/film", search: "", hash: "#export", assign() {} },
    history: { pushState() {}, replaceState() {} },
    localStorage: { getItem() { return null; }, setItem() {} },
    sessionStorage: { getItem() { return null; }, setItem() {} },
    window: { addEventListener() {}, confirm() { return true; } },
    setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
    URLSearchParams, Date, structuredClone,
    Audio: class { constructor() { this.paused = true; } pause() {} async play() {} },
    URL: { createObjectURL() { return "blob:test"; }, revokeObjectURL() {} },
    fetch: async (url) => ({
      ok: true, status: 200, statusText: "OK",
      json: async () => String(url).includes("/api/project/")
        ? { title: "Film", pipeline: { pipeline_type: "openmontage-studio" }, stages: current.stages, last_activity: 0 }
        : structuredClone(current),
    }),
  };
  context.globalThis = context;
  vm.createContext(context);
  const source = fs.readFileSync(path.join(root, "backlot/ui/studio.js"), "utf8")
    .replace(/import\s*\{[\s\S]*?\}\s*from\s*"\/ui\/lib\.js";/, "");
  vm.runInContext(`${libSource}\n${source}\n;globalThis.__exportTest = { render, switchTab, applyAggregate, getState: () => ({ snapshot, boardState }) };`, context, { filename: "studio.js" });
  await flush();
  await context.__exportTest.switchTab("export", { push: false });
  context.__exportTest.render();

  const open = elements.view.querySelector("a[data-export-action='open']");
  const download = elements.view.querySelector("a[data-export-action='download']");
  assert(open, "discovered export video has no direct open action");
  assert(download, "discovered export video has no direct download action");
  const expectedURL = "/media/film/exports/film%20local/video/output%20final.mp4";
  assert.equal(open.getAttribute("href"), expectedURL);
  assert.equal(download.getAttribute("href"), expectedURL);
  assert.equal(open.getAttribute("target"), "_blank");
  assert.match(open.getAttribute("rel"), /noopener/);
  assert.equal(download.getAttribute("download"), "output final.mp4");
  assert.equal(open.textContent, "Open video");
  assert.equal(download.textContent, "Download video");
  assert.equal(elements.view.querySelectorAll("details.studio-artifact-details").length, 0, "Progress restored technical artifact projections");
  const publishStep = elements.view.querySelectorAll("li.studio-step")
    .find((node) => node.textContent.includes("Local export"));
  const exportSection = publishStep.querySelector(".studio-export-media");
  assert(exportSection && exportSection.querySelector("a[data-export-action='open']"), "export action is not directly rendered in the publish step");
  assert.doesNotMatch(elements.view.textContent, /package approved|package-wide|verified package/i, "export actions claim package approval beyond the receipt");
  const exportButton = [...elements.view.querySelectorAll("button")].find((node) => node.textContent === "Export again");
  assert(exportButton && !exportButton.disabled, "current Compose receipt did not enable local export");
  assert(![...elements.view.querySelectorAll("li.studio-step")].find((node) => node.textContent.includes("Local export")).textContent.includes("Approval required"), "ungated Publish is labelled as an approval gate");

  const staleCompose = structuredClone(current);
  staleCompose.stages[0].approval_status = "stale";
  context.__exportTest.applyAggregate(staleCompose);
  context.__exportTest.render();
  const staleExportButton = [...elements.view.querySelectorAll("button")].find((node) => node.textContent === "Export again");
  assert(!staleExportButton, "stale Compose receipt leaves an enabled export action");
  assert.match(elements.view.textContent, /Review and approve the finished video in Compose before exporting locally/, "stale Compose receipt lacks re-review guidance");
  context.__exportTest.applyAggregate(current);
  context.__exportTest.render();

  const withoutMedia = structuredClone(current);
  withoutMedia.stages[1].artifacts[0].export_media = [];
  context.__exportTest.applyAggregate(withoutMedia);
  context.__exportTest.render();
  assert(Boolean(elements.view.querySelector("a[data-export-action]")) === false, "missing export media still renders a link");
  assert.match(elements.view.textContent, /exports\/film local/, "no-link fallback lost the recorded export path");
  const absentMedia = structuredClone(current);
  delete absentMedia.stages[1].artifacts[0].export_media;
  context.__exportTest.applyAggregate(absentMedia);
  context.__exportTest.render();
  assert(Boolean(elements.view.querySelector("a[data-export-action]")) === false, "legacy payload without export media renders a link");

  const studioCSS = fs.readFileSync(path.join(root, "backlot/ui/studio.css"), "utf8");
  for (const selector of [".studio-view", ".studio-stack", ".studio-step", ".studio-decision", ".studio-log-row", ".studio-receipt-grid", ".studio-docgrid", ".studio-docpanes", ".studio-dochead", ".studio-doc-preview"]) {
    const rule = studioCSS.match(new RegExp(`\\${selector}\\s*\\{([^}]+)\\}`));
    assert(rule, `missing responsive rule for ${selector}`);
    assert.match(rule[1], /min-width:\s*0/, `${selector} cannot shrink inside its container`);
  }
  for (const selector of [".studio-log-row > *", ".studio-receipt-grid dd", ".studio-export-path", ".studio-dochead h3", ".studio-doc-preview pre"]) {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const rule = studioCSS.match(new RegExp(`${escaped}\\s*\\{([^}]+)\\}`));
    assert(rule, `missing long-content wrapping rule for ${selector}`);
    assert.match(rule[1], /overflow-wrap:\s*anywhere/, `${selector} does not wrap long feedback, paths, or digests`);
  }
  assert.match(studioCSS, /\.studio-decision \.studio-row \.studio-btn\s*\{[^}]*min-height:\s*44px/s, "small-screen approval buttons lose their touch target");
  assert.match(studioCSS, /\.studio-export-actions[^{]*\{[^}]*min-width:\s*0/s, "export actions cannot shrink");
  assert.match(studioCSS, /\.studio-docgrid\s*\{[^}]*grid-template-columns:\s*260px minmax\(0, 1fr\)/s, "document editor retains a wide min-content grid track");
  assert.match(studioCSS, /\.studio-docpanes\s*\{[^}]*grid-template-columns:\s*repeat\(2, minmax\(0, 1fr\)\)/s, "document panes retain wide min-content grid tracks");
  return { ok: true };
}

async function boardHarness() {
  const { document, elements } = makeDocument(["app", "modal", "player"]);
  const replayState = {
    project_id: "film", title: "Film", pipeline: { pipeline_type: "openmontage-studio", stages: [] },
    stages: [{ name: "script", status: "completed", gated: true, produces: [], history_entries: [{ timestamp: "2026-12-18T00:00:00Z", status: "completed" }] }],
    artifacts: {}, media: { renders: [], snapshots: [], music: [] }, storyboard: null,
    events: [{ ts: "2026-12-18T00:01:00Z" }],
  };
  const context = {
    console, document,
    location: { pathname: "/p/film", search: "?static=1" },
    localStorage: { getItem() { return null; }, setItem() {} },
    URLSearchParams, Date, structuredClone,
    fetch: async () => ({ ok: true, json: async () => structuredClone(replayState) }),
    EventSource: class {},
    setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {},
  };
  context.globalThis = context;
  vm.createContext(context);
  const source = fs.readFileSync(path.join(root, "backlot/ui/board.js"), "utf8")
    .replace(/import\s*\{[\s\S]*?\}\s*from\s*"\/ui\/lib\.js";/, "");
  vm.runInContext(`${libSource}\n${source}\n;globalThis.__replayTest = { renderReplayBar, setState: (value) => { state = value; }, getState: () => state, getReplay: () => replay };`, context, { filename: "board.js" });
  const api = context.__replayTest;
  await flush();
  api.setState(replayState);

  let bar = api.renderReplayBar(api.getState());
  const start = bar.querySelector("button.rp-btn");
  assert(start, "replay entry is absent from the button accessibility tree");
  assert.equal(start.getAttribute("type"), "button");
  assert.equal(start.getAttribute("aria-label"), "Replay run");
  start.focus();
  assert.equal(document.activeElement, start, "replay entry cannot receive keyboard focus");
  elements.app.append(bar);
  start.dispatch("click");
  await flush();
  assert(api.getReplay(), "replay entry no longer starts replay");
  assert(elements.app.querySelector("button.rp-btn"), "started replay is absent from the rendered button accessibility tree");

  bar = api.renderReplayBar(replayState);
  const buttons = bar.querySelectorAll("button.rp-btn");
  assert.equal(buttons.length, 2, "active replay controls are not both semantic buttons");
  assert.deepEqual(buttons.map((button) => button.getAttribute("aria-label")), ["Pause replay", "Exit replay and return to live"]);
  const range = bar.querySelector("input[type=range]");
  assert(range.getAttribute("aria-label"), "replay scrubber has no accessible name");
  buttons[0].dispatch("click");
  await flush();
  assert.equal(api.getReplay().playing, false, "pause button changed behavior");
  assert.equal(api.renderReplayBar(replayState).querySelector("button.rp-btn").getAttribute("aria-label"), "Resume replay");
  bar.querySelectorAll("button.rp-btn")[1].dispatch("click");
  await flush();
  assert.equal(api.getReplay(), null, "exit button no longer returns to live");

  const boardCSS = fs.readFileSync(path.join(root, "backlot/ui/board.css"), "utf8");
  const buttonRule = boardCSS.match(/(?<!:root\[data-theme="light"\] )\.replay-bar \.rp-btn\s*\{([^}]+)\}/);
  assert(buttonRule && /min-height:\s*44px/.test(buttonRule[1]), "replay buttons lack a readable touch target");
  assert.match(boardCSS, /\.replay-bar \.rp-btn:focus-visible\s*\{[^}]*outline:/s, "replay buttons lack keyboard focus styling");
  return { ok: true };
}

const results = [];
for (const [name, run] of [["studio export and overflow", studioHarness], ["board replay", boardHarness]]) {
  try {
    await run();
    results.push({ name, ok: true });
  } catch (error) {
    results.push({ name, ok: false, error: error.message });
  }
}
console.log(JSON.stringify(results));
if (results.some((result) => !result.ok)) process.exitCode = 1;
