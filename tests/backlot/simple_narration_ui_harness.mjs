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
    this.hidden = false;
    this.open = false;
    this.isConnected = true;
    this._innerHTML = "";
    this.readyState = 1;
    this.duration = 2;
  }
  load() { this.readyState = 1; this.dispatchEvent(new Event("loadedmetadata")); }
  dispatchEvent(event) { event.target = this; return this.dispatch(event.type, event); }
  append(...children) {
    for (const child of children.flat()) {
      if (child == null) continue;
      const node = child.nodeType ? child : new Node("", String(child));
      if (node.parentNode) node.parentNode.childNodes = node.parentNode.childNodes.filter((sibling) => sibling !== node);
      node.parentNode = this;
      this.childNodes.push(node);
    }
  }
  replaceChildren(...children) {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    this.append(...children);
  }
  show() {
    if (this.open) throw new Error("dialog already open");
    this.open = true;
    this.setAttribute("open", "");
    document.activeElement = this;
  }
  close() {
    this.open = false;
    this.removeAttribute("open");
    this.dispatch("close");
  }
  get children() { return this.childNodes.filter((child) => child.nodeType === 1); }
  setAttribute(key, value) {
    this.attributes[key] = String(value);
    if (key === "class") this.className = String(value);
    if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = String(value);
    if (key === "disabled") this.disabled = true;
    if (key === "readonly") this.readOnly = true;
    if (key === "disabled") this.disabled = true;
    if (key === "src") this.src = String(value);
    if (key === "type") this.type = String(value);
    if (key === "accept") this.accept = String(value);
    if (key === "controls") this.controls = true;
    if (key === "selected") this.selected = true;
    if (key === "id") this.id = String(value);
    if (key === "open") this.open = true;
  }
  getAttribute(key) { return this.attributes[key] ?? null; }
  hasAttribute(key) { return Object.hasOwn(this.attributes, key); }
  removeAttribute(key) {
    delete this.attributes[key];
    if (key === "disabled") this.disabled = false;
    if (key === "readonly") this.readOnly = false;
    if (key === "open") this.open = false;
  }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name, extra = {}) {
    const event = { target: this, preventDefault() {}, ...extra };
    const pending = [];
    for (const callback of this.listeners[name] || []) pending.push(callback(event));
    const direct = this.attributes[`on${name}`];
    if (typeof direct === "function") pending.push(direct(event));
    return Promise.all(pending);
  }
  focus() { document.activeElement = this; }
  closest(selector) {
    let node = this;
    while (node) {
      if (node.matches(selector)) return node;
      node = node.parentNode;
    }
    return null;
  }
  contains(other) { return other === this || this.childNodes.some((child) => child.contains(other)); }
  get textContent() { return this.nodeType === 3 ? this.textValue : this.childNodes.map((child) => child.textContent).join(""); }
  set textContent(value) { this.childNodes = []; if (value) this.append(new Node("", String(value))); }
  get innerHTML() { return this._innerHTML || this.textContent; }
  set innerHTML(value) { this._innerHTML = String(value); this.childNodes = []; }
  matches(selector) {
    return selector.split(",").some((part) => {
      const compound = part.trim();
      const tag = compound.match(/^[a-zA-Z][\w-]*/);
      if (tag && this.tagName !== tag[0].toUpperCase()) return false;
      const id = compound.match(/#([\w-]+)/);
      if (id && this.getAttribute("id") !== id[1]) return false;
      const classes = [...compound.matchAll(/\.([\w-]+)/g)].map((match) => match[1]);
      if (!classes.every((name) => this.classList.contains(name))) return false;
      const attributes = [...compound.matchAll(/\[([\w-]+)(?:([~|^$*]?=)["']?([^\]"']+)["']?)?\]/g)];
      return attributes.every((match) => {
        if (!this.hasAttribute(match[1])) return false;
        if (match[2] === undefined && match[3] === undefined) return true;
        const actual = this.getAttribute(match[1]);
        const expected = match[3];
        if (match[2] === "=") return actual === expected;
        if (match[2] === "~=") return actual.split(/\s+/).includes(expected);
        if (match[2] === "|=") return actual === expected || actual.startsWith(`${expected}-`);
        if (match[2] === "^=") return actual.startsWith(expected);
        if (match[2] === "$=") return actual.endsWith(expected);
        if (match[2] === "*=") return actual.includes(expected);
        return actual === expected;
      });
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
    if (selector.includes(":scope") || /::?[\w-]+\(/.test(selector) || selector.includes(":not(")) throw new Error(`Unsupported mock selector: ${selector}`);
    const descendant = !selector.includes(",") && selector.match(/^((?:\[[^\]]+\]|[^\s\[])+)\s+(.+)$/);
    if (descendant) {
      for (const node of this.querySelectorAll(descendant[1])) {
        const match = node.querySelector(descendant[2]);
        if (match) return match;
      }
      return null;
    }
    return this.querySelectorAll(selector)[0] || null;
  }
}

const ids = ["studio", "view", "tabs", "crumbs", "projectTabs", "studioTitle", "projectIdLabel", "studioHeaderChips", "studioHeaderStatus", "savedBadge", "savedText", "modal"];
const elements = Object.fromEntries(ids.map((id) => [id, new Node("div")]));
for (const [id, node] of Object.entries(elements)) { node.id = id; node.setAttribute("id", id); }
elements.studio.className = "wrap studio-wrap";
const token = new Node("meta");
token.setAttribute("content", "test-token");
const document = {
  Event,
  documentElement: new Node("html"),
  body: new Node("body"),
  activeElement: null,
  visibilityState: "visible",
  title: "",
  getElementById(id) {
    if (elements[id]) return elements[id];
    for (const root of [this.documentElement, this.body, ...Object.values(elements)]) {
      const match = root.querySelector(`#${id}`);
      if (match) return match;
    }
    return null;
  },
  querySelector(selector) {
    if (selector === 'meta[name="backlot-token"]') return token;
    for (const root of [this.documentElement, this.body, ...Object.values(elements)]) {
      if (root.matches(selector)) return root;
      const match = root.querySelector(selector);
      if (match) return match;
    }
    return null;
  },
  querySelectorAll(selector) {
    const roots = [this.documentElement, this.body, ...Object.values(elements)];
    return [...new Set(roots.flatMap((root) => root.matches(selector) ? [root, ...root.querySelectorAll(selector)] : root.querySelectorAll(selector)))];
  },
  createElement(tag) { return new Node(tag); },
  createElementNS(_namespace, tag) { return new Node(tag); },
  createTextNode(text) { return new Node("", text); },
  createDocumentFragment() { return new Node("fragment"); },
  addEventListener() {},
};

const digest = "c".repeat(64);
const narration = {
  found: true, editable: true, title: "Simple narration", source_language: "en", target_language: "si",
  artifact_digest: digest, default_target_language: "si", line_count: 1,
  revision_document: { doc_id: "script", latest_version: 1 },
  lines: [{ line_id: "s01-l001", scene_id: "s01", source_text: "Source line.", translated_text: "සිංහල පෙළ", source_language: "en", target_language: "si", takes: [], selected_take_id: null }],
};
const scriptDocument = {
  doc_id: "script", title: "Source Script", kind: "script", canonical_stage: "script", version: 1,
  source: "# Source Script\n\nSource line.", preview_html: "<h1>Source Script</h1>", sha256: "a".repeat(64),
  projection_status: "canonical", read_only: true, versions: [],
  canonical_artifact: { name: "script", sha256: "b".repeat(64), artifact: { version: "1.0", title: "Script", sections: [{ id: "s01", text: "Source line." }] } },
};
const researchDocument = {
  doc_id: "research_brief", title: "Research Brief", kind: "research_brief", canonical_stage: "research", latest_version: 1,
};
const snapshot = {
  project_id: "film", pipeline_type: "openmontage-simple",
  stages: [
    { name: "research", label: "Research", status: "completed", gate: false, documents: [researchDocument], artifacts: [] },
    { name: "script", label: "Script", status: "completed", gate: false, documents: [{ doc_id: "script", title: "Source Script", kind: "script", latest_version: 1 }], artifacts: [] },
    { name: "narration_lines", label: "Narration", status: "in_progress", gate: false, documents: [], artifacts: [] },
    { name: "scene_plan", label: "Scene Plan", status: "pending", gate: false, documents: [], artifacts: [] },
  ],
  progress: { pipeline_type: "openmontage-simple", pipeline_label: "Simple", active_stage: "narration_lines", next_action: "Continue narration", setup_documents: [] },
  documents: [{ doc_id: "script", title: "Source Script", kind: "script", latest_version: 1 }],
  channel_profile: {}, competitors: [], gate_log: [], pending_review: null, narration,
};
const board = { title: "Film", pipeline: { pipeline_type: "openmontage-simple" }, stages: snapshot.stages, storyboard: null, style_playbook: null, cost: null, live: false, last_activity: 0 };
const requests = [];
const microphoneTracks = [{ stopped: false, stop() { this.stopped = true; } }];
class MockMediaRecorder {
  static instances = [];
  static isTypeSupported(mime) { return mime.startsWith("audio/webm"); }
  constructor(stream, options) {
    this.stream = stream;
    this.mimeType = options.mimeType;
    this.state = "inactive";
    MockMediaRecorder.instances.push(this);
  }
  start() { this.state = "recording"; }
  stop() {
    if (this.state === "inactive") return;
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob([new Uint8Array([26, 69, 223, 163])], { type: "audio/webm" }) });
    this.onstop?.();
  }
}
let completeGate = null;
let completeError = null;
let resolveCompletions = true;
const context = {
  console, document, Event,
  location: { pathname: "/studio/film", search: "", hash: "", assign() {} },
  history: {
    pushState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
    replaceState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
  },
  localStorage: { getItem() { return null; }, setItem() {} }, sessionStorage: { getItem() { return null; }, setItem() {} },
  window: { addEventListener() {}, confirm() { return context.confirmResponse !== false; }, alert() {} },
  confirmResponse: true,
  setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
  URLSearchParams, Date, Blob, Uint8Array,
  navigator: { clipboard: { writeText: async () => {} }, mediaDevices: { getUserMedia: async () => ({ getTracks: () => microphoneTracks }) } },
  MediaRecorder: MockMediaRecorder,
  crypto: { subtle: { digest: async (_algorithm, bytes) => new Uint8Array([1, 2, 3, 4]).buffer } },
  Audio: class { constructor() { this.paused = true; this.currentTime = 0; this.duration = 2; } async play() { this.paused = false; } pause() { this.paused = true; } },
  URL: { createObjectURL() { return "blob:mock-take"; }, revokeObjectURL() {} },
  fetch: async (url, options = {}) => {
    requests.push({ url: String(url), options });
    let payload = snapshot;
    if (String(url).includes("/api/project/")) payload = board;
    if (String(url).match(/^\/api\/studio\/[^/]+$/) && (!options.method || options.method === "GET")) payload = context.__simpleTest?.getState().snapshot || snapshot;
    if (String(url).match(/^\/api\/studio\/[^/]+\/narration$/) && (!options.method || options.method === "GET")) payload = context.__simpleTest?.getState().narration || narration;
    if (String(url).includes("/documents/") && (!options.method || options.method === "GET")) payload = String(url).includes("research_brief") ? { ...researchDocument, version: 1, source: "# Research", preview_html: "<h1>Research</h1>", sha256: "d".repeat(64), versions: [] } : scriptDocument;
    if (String(url).endsWith("/narration/voices")) payload = { voices: [{ id: "clone_123", name: "Narrator" }], default_voice_id: "clone_123" };
    if (String(url).includes("/narration/translation-models")) payload = { provider: "a6", available: true, models: [{ id: "test-model", name: "A6 Test Model" }], default_model: "test-model", default_language: "si" };
    if (String(url).includes("/takes/") && String(url).endsWith("/select") && options.method === "POST") {
      payload = { line_id: "s01-l001", takes: [{ take_id: "take-local-1", media_path: "narration_takes/local.webm", mime: "audio/webm" }], selected_take_id: "take-local-1" };
      return { ok: true, status: 200, statusText: "OK", json: async () => structuredClone(payload), blob: async () => ({}) };
    }
    if (String(url).includes("/takes") && options.method === "POST" && options.body instanceof Blob) {
      payload = { take: { take_id: "take-local-1", media_path: "narration_takes/local.webm", mime: "audio/webm" }, line: { line_id: "s01-l001", takes: [{ take_id: "take-old", media_path: "narration_takes/old.webm", mime: "audio/webm" }, { take_id: "take-local-1", media_path: "narration_takes/local.webm", mime: "audio/webm" }], selected_take_id: "take-old" } };
      return { ok: true, status: 200, statusText: "OK", json: async () => structuredClone(payload), blob: async () => ({}) };
    }
    if (String(url).endsWith("/narration/complete") && options.method === "POST") {
      if (completeGate) await completeGate;
      if (completeError) return { ok: false, status: 409, statusText: "Conflict", json: async () => ({ detail: completeError }) };
      const body = JSON.parse(options.body);
      const current = context.__simpleTest.getState();
      if (resolveCompletions) {
        const stage = current.snapshot.stages.find((item) => item.name === "narration_lines");
        stage.status = "completed";
        stage.completed = true;
        stage.optional_branch = body.action === "done" ? "selected" : "not_selected";
        stage.checkpoint = { metadata: { optional_branch: stage.optional_branch, narration_checkpoint_via: body.action === "done" ? "backlot-studio" : "backlot-studio", stale: false } };
        current.snapshot.progress.active_stage = "scene_plan";
      }
      payload = { decision: body.action === "done" ? "completed" : "skipped", next_stage: "scene_plan" };
    }
    return { ok: true, status: 200, statusText: "OK", json: async () => structuredClone(payload), blob: async () => ({}) };
  },
};
context.globalThis = context;
vm.createContext(context);
const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const libSource = fs.readFileSync(path.join(root, "backlot/ui/lib.js"), "utf8").replace(/export\s+/g, "");
const studioSource = fs.readFileSync(path.join(root, "backlot/ui/studio.js"), "utf8").replace(/import \{[^}]+\} from "\/ui\/lib\.js";/, "");
vm.runInContext(`${libSource}\n${studioSource}\n;globalThis.__simpleTest = { render, switchTab, openStudioDoc, openNarrationStudio, closeNarrationStudio, completeSimpleNarration, chooseSimpleRecording, startSimpleRecording, stopSimpleRecording, submitSimpleRecording, releaseSimpleRecording, getState: () => ({ snapshot, boardState, activeDoc, activeDocId, tab, narration, narrationDraft, narrationDirty, narrationStudioOpen, narrationCompleting, narrationWorkflowStatus, narrationError, simpleRecording, simpleRecordingBusy, simpleRecordingError }), setDirty: (value) => { narrationDirty = value; }, setDocumentDirty: (value) => { docDirty = value; }, setNarrationPending: () => { const stage = snapshot.stages.find((item) => item.name === "narration_lines"); stage.status = "in_progress"; stage.completed = false; stage.optional_branch = null; stage.checkpoint = { metadata: {} }; snapshot.progress.active_stage = "narration_lines"; } };`, context, { filename: "studio.js" });
const flush = () => new Promise((resolve) => setImmediate(resolve));
for (let index = 0; index < 12; index += 1) await flush();
const api = context.__simpleTest;

assert.equal(api.getState().tab, "documents");
assert.equal(api.getState().activeDocId, "script", "document-less current Narration stage did not initially open Source Script");
assert(elements.view.querySelector('.studio-doc-editor[data-document-id="script"] .studio-doc-source'), "initial simple Documents load left a blank editor");
assert(["Setup", "Documents", "Narration", "Build", "Export"].every((label) => elements.tabs.textContent.includes(label)), "simple mode lost Studio navigation");
assert(elements.view.querySelectorAll(".studio-doc").some((node) => node.textContent.includes("Research Brief")), "stage-level canonical document missing from Documents");
assert(!elements.view.querySelector(".studio-doclist input"), "simple Documents exposed document creation");
await api.openStudioDoc("script");
await flush();
assert.equal(elements.view.querySelector(".studio-doc-source").getAttribute("readonly"), "readonly", "canonical Script is editable");
assert(!elements.view.querySelector(".studio-canonical-panel"), "simple Script exposed canonical apply");
assert(!elements.view.querySelector("[data-script-review-footer]"), "simple Script exposed advanced approval");
assert(!elements.view.querySelector(".script-reading-preview"), "simple Script exposed unsupported reading translation");
const launch = elements.view.querySelector("[data-open-script-narration]");
assert(launch && launch.textContent === "Open via Narration Studio", "simple Script launcher missing");
await launch.dispatch("click");
for (let index = 0; index < 12; index += 1) await flush();
assert.equal(api.getState().narrationStudioOpen, true, "Script launcher did not open workbench");
assert.equal(elements.modal.querySelector(".narration-studio-heading h2").textContent, "Local narration", "target workbench heading was not restored");
assert(elements.modal.textContent.includes("English / Sinhala lines"), "source/translation comparison missing");
assert(!elements.modal.querySelector("[data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]"), "narration confirmation panel remains");
assert(!elements.modal.querySelector("[data-simple-recording-panel]"), "local recording/import panel remains in simple Narration Studio");
assert(!elements.modal.textContent.includes("Record or choose audio"), "local capture heading remains in simple Narration Studio");
assert(!elements.modal.querySelector("select[aria-label='Recording narration line']"), "local Audio line selector remains");
assert(!elements.modal.querySelector("[data-simple-record-start]"), "Record browser audio control remains");
assert(!elements.modal.querySelector("input[type='file'][aria-label='Choose narration audio']"), "local file chooser remains");
assert(!elements.modal.querySelector("[data-narration-revision-document='script']"), "Narration Studio still exposes the canonical Script document button");
assert(!elements.modal.querySelectorAll("button").some((button) => button.textContent === "Open narration script in Documents"), "Narration Studio still exposes the Documents button label");
for (const selector of [".narration-compare", ".narration-editor", "[data-narration-script]", "[data-narration-play]", "[data-narration-panel]", '[aria-label="AI33 clone voice ID"]', '[aria-label="Production narration audio language"]']) {
  assert(elements.modal.querySelector(selector), `full workbench control missing: ${selector}`);
}
const sourceCell = elements.modal.querySelector("[data-line-field='source']");
assert(sourceCell && sourceCell.getAttribute("aria-readonly") === "true" && sourceCell.getAttribute("contenteditable") !== "true", "canonical Script source is editable in Narration Studio");
assert(elements.modal.querySelector("[data-line-field='target'][contenteditable='true']"), "production translation is not editable");
const studioCSS = fs.readFileSync(path.join(root, "backlot/ui/studio.css"), "utf8");
assert(!studioCSS.includes("simple-local-narration-dialog"), "compact local narration dialog CSS remains");
assert(!studioCSS.includes("simple-narration-continuation") && !studioCSS.includes("simple-narration-notices"), "removed narration panel CSS remains");
await elements.modal.querySelector(".narration-close").dispatch("click");
await flush();
assert.equal(api.getState().narrationStudioOpen, false, "Close did not close local narration");
assert.equal(api.getState().tab, "documents", "Close changed the outer Documents tab");
assert.equal(api.getState().activeDocId, "script", "Close changed the active Script document");
await elements.view.querySelector("[data-open-script-narration]").dispatch("click");
for (let index = 0; index < 8; index += 1) await flush();
assert.equal(MockMediaRecorder.instances.length, 0, "simple Narration Studio initialized local browser recording");
assert.equal(api.getState().simpleRecording, null, "simple Narration Studio created a local capture session");
await elements.modal.querySelector(".narration-close").dispatch("click");
await flush();
assert.equal(requests.filter((request) => request.options.body instanceof Blob).length, 0, "closing Narration Studio uploaded local audio");
await api.switchTab("narration");
assert(elements.view.querySelector(".studio-tablewrap"), "simple Narration tab lost the full comparison table");
assert(elements.view.textContent.includes("AI33 takes"), "simple Narration tab lost generated-audio columns");
assert(elements.view.textContent.includes("si · read-only here"), "target read-only translation heading was not restored");
assert(!elements.view.querySelector("[data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]"), "Narration tab retains a confirmation panel");
await elements.view.querySelectorAll("button").find((button) => button.textContent === "Open production narration workbench").dispatch("click");
for (let index = 0; index < 12; index += 1) await flush();
assert(!elements.modal.querySelector("[data-simple-recording-panel]"), "reopened simple Narration Studio restored the local capture panel");
assert(!elements.modal.querySelector("audio[aria-label='Preview audio before explicit submit']"), "reopened simple Narration Studio restored the local preview player");
const beforeClose = requests.length;
await elements.modal.querySelector(".narration-close").dispatch("click");
await flush();
assert.equal(api.getState().narrationStudioOpen, false);
assert.equal(requests.length, beforeClose, "ordinary Close advanced or called the backend");
assert.equal(api.getState().snapshot.stages.find((stage) => stage.name === "narration_lines").status, "in_progress", "Close changed workflow state");

await api.switchTab("narration");
await flush();
assert(!elements.view.querySelector("[data-simple-narration-workflow], [data-narration-complete]"), "Narration browsing exposes a completion panel");
let releaseComplete;
completeGate = new Promise((resolve) => { releaseComplete = resolve; });
const pendingDone = api.completeSimpleNarration("done");
await flush();
assert(api.getState().narrationCompleting, "backend completion did not enter its busy state");
await api.completeSimpleNarration("done");
releaseComplete();
await pendingDone;
for (let index = 0; index < 12; index += 1) await flush();
completeGate = null;
const completionRequests = requests.filter((request) => request.url.endsWith("/narration/complete"));
assert.equal(completionRequests.length, 1, "duplicate completion submitted more than once");
assert.deepEqual(JSON.parse(completionRequests[0].options.body), { action: "done", expected_digest: digest });
assert.equal(completionRequests[0].options.method, "POST");
assert(elements.view.querySelector("[data-narration-workflow-status]").textContent.includes("Next stage: Scene Plan"), "next stage status prose was not communicated");
assert(!elements.view.querySelector("[data-simple-narration-workflow], [data-narration-complete]"), "resolved narration exposes a completion panel");
await api.openNarrationStudio();
for (let index = 0; index < 8; index += 1) await flush();
assert(!elements.modal.querySelector("[data-simple-narration-workflow], [data-narration-complete]"), "resolved workbench exposes a completion panel");
assert(elements.modal.querySelector("[data-narration-workflow-status]").textContent.includes("Next stage: Scene Plan"), "workbench lost completion status prose");
await api.closeNarrationStudio();

resolveCompletions = false;
api.setNarrationPending();
await api.switchTab("documents");
await api.switchTab("narration");
await flush();
await elements.view.querySelectorAll("button").find((button) => button.textContent === "Open production narration workbench").dispatch("click");
for (let index = 0; index < 8; index += 1) await flush();
assert(!elements.modal.querySelector("[data-narration-complete='skip']"), "source-only Skip action remains");
const beforeSkipCall = requests.filter((request) => request.url.endsWith("/narration/complete")).length;
await api.completeSimpleNarration("skip");
assert.equal(requests.filter((request) => request.url.endsWith("/narration/complete")).length, beforeSkipCall, "Skip sent a backend bypass request");
assert(!requests.some((request) => request.url.endsWith("/narration/branch")), "Skip used the conflicting branch route");

api.setNarrationPending();
await api.switchTab("documents");
await api.switchTab("narration");
await flush();
api.setDirty(true);
api.render();
const requestCountBeforeDirty = requests.filter((request) => request.url.endsWith("/narration/complete")).length;
await api.completeSimpleNarration("done");
assert.equal(requests.filter((request) => request.url.endsWith("/narration/complete")).length, requestCountBeforeDirty, "dirty narration advanced without saving");
assert(api.getState().narrationError.includes("unsaved"), "dirty continuation guard was not visible");
api.setDirty(false);
completeError = "digest changed";
await api.completeSimpleNarration("done");
assert(api.getState().narrationError.includes("digest changed"), "backend rejection was not visible");
assert.equal(api.getState().narrationCompleting, false, "failed continuation stayed busy");

console.log(JSON.stringify({ ok: true, currentStageInitialDocument: true, canonicalDocuments: true, readOnlySimpleDocuments: true, targetNarrationWorkbench: true, compactLocalNarrationRemoved: true, localCapturePanelRemoved: true, confirmationPanelRemoved: true, readOnlySourceAndEditableTranslation: true, scriptDocumentButtonRemoved: true, scriptLauncher: true, fullNarrationTab: true, closeDoesNotAdvance: true, exactDonePayload: true, sourceOnlySkipRemoved: true, duplicateSubmitGuard: true, dirtyDraftGuard: true, nextStageStatusProse: true, backendErrorVisible: true }));
