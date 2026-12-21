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
        current.snapshot.stages.find((stage) => stage.name === "narration_lines").status = "completed";
        if (body.action === "skip") current.snapshot.stages.find((stage) => stage.name === "narration_lines").optional_branch = "not_selected";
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
vm.runInContext(`${libSource}\n${studioSource}\n;globalThis.__simpleTest = { render, switchTab, openStudioDoc, openNarrationStudio, closeNarrationStudio, completeSimpleNarration, chooseSimpleRecording, startSimpleRecording, stopSimpleRecording, submitSimpleRecording, releaseSimpleRecording, getState: () => ({ snapshot, boardState, activeDoc, activeDocId, tab, narration, narrationDraft, narrationDirty, narrationStudioOpen, narrationCompleting, narrationWorkflowStatus, narrationError, simpleRecording, simpleRecordingBusy, simpleRecordingError }), setDirty: (value) => { narrationDirty = value; }, setDocumentDirty: (value) => { docDirty = value; }, setNarrationPending: () => { snapshot.stages.find((stage) => stage.name === "narration_lines").status = "in_progress"; snapshot.stages.find((stage) => stage.name === "narration_lines").optional_branch = null; snapshot.progress.active_stage = "narration_lines"; } };`, context, { filename: "studio.js" });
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
assert(launch && launch.textContent === "Open Narration Studio", "simple Script launcher missing");
await launch.dispatch("click");
for (let index = 0; index < 12; index += 1) await flush();
assert.equal(api.getState().narrationStudioOpen, true, "Script launcher did not open workbench");
assert(elements.modal.textContent.includes("English / Sinhala lines"), "Sinhala source comparison missing");
assert(elements.modal.querySelector('[aria-label="AI33 clone voice ID"]'), "existing clone voice generation controls missing");
assert(elements.modal.querySelector("[data-narration-play]"), "playback controls missing");
assert(elements.modal.querySelector("[data-narration-complete='done']"), "Done action missing from workbench");
assert(elements.modal.querySelector("[data-narration-complete='skip']"), "Skip action missing from workbench");
const compactContinuation = elements.modal.querySelector("[data-simple-narration-workflow].simple-narration-continuation");
assert(compactContinuation, "simple continuation did not use its compact container");
assert(compactContinuation.querySelector(".simple-narration-continuation-copy"), "compact continuation copy wrapper missing");
assert.equal(compactContinuation.querySelectorAll("h3").length, 1, "compact continuation retained oversized heading structure");
assert(compactContinuation.querySelector(".studio-row [data-narration-complete='done']"), "compact continuation lost explicit Done behavior");
assert(compactContinuation.querySelector(".studio-row [data-narration-complete='skip']"), "compact continuation lost explicit Skip behavior");
const studioCSS = fs.readFileSync(path.join(root, "backlot/ui/studio.css"), "utf8");
const compactRule = studioCSS.match(/\.simple-narration-continuation\.studio-card\s*\{([^}]+)\}/);
assert(compactRule && /flex-direction:\s*row/.test(compactRule[1]) && /padding:\s*7px 10px/.test(compactRule[1]) && /gap:\s*6px 12px/.test(compactRule[1]), "simple continuation is not compact");
assert(/\.narration-notices\.simple-narration-notices\s*\{[^}]*max-height:\s*12dvh/.test(studioCSS), "simple Narration notices can still dominate the workbench");
assert(elements.modal.querySelector(".narration-notices.simple-narration-notices"), "simple Narration notices are not scoped");
assert(elements.modal.querySelector("[data-simple-recording-panel]"), "verified simple recording/import panel missing");
assert(elements.modal.querySelector("input[type='file']"), "choose-audio control missing");
assert(elements.modal.querySelector("[data-simple-record-start]"), "browser recording control missing");
const requestsBeforeRecording = requests.length;
await api.startSimpleRecording("s01-l001");
for (let index = 0; index < 8; index += 1) await flush();
assert.equal(api.getState().simpleRecording.recorder.state, "recording", "browser recorder did not start");
assert.equal(requests.filter((request) => request.options.body instanceof Blob).length, 0, "recording startup unexpectedly submitted audio");
api.stopSimpleRecording();
for (let index = 0; index < 8; index += 1) await flush();
assert(api.getState().simpleRecording.blob, "stopped recorder did not create a local preview");
assert.equal(requests.filter((request) => request.options.body instanceof Blob).length, 0, "stop automatically uploaded audio");
assert(elements.modal.querySelector("audio[aria-label='Preview audio before explicit submit']"), "local preview player missing");
assert(microphoneTracks[0].stopped, "microphone track remained active after preview");
await elements.modal.querySelector(".narration-close").dispatch("click");
await flush();
assert.equal(api.getState().simpleRecording, null, "Close retained an unsubmitted preview");
assert.equal(requests.filter((request) => request.options.body instanceof Blob).length, 0, "Close uploaded preview audio");
await api.openNarrationStudio();
for (let index = 0; index < 8; index += 1) await flush();
const invalidFile = new Blob(["not audio"], { type: "text/plain" });
await api.chooseSimpleRecording("s01-l001", invalidFile);
assert(api.getState().simpleRecordingError.includes("Choose WebM"), "unsupported import type was not rejected");
assert.equal(api.getState().simpleRecording, null, "unsupported import created a preview");
const audioFile = new Blob([new Uint8Array([26, 69, 223, 163])], { type: "audio/webm" });
audioFile.name = "line-one.webm";
await api.chooseSimpleRecording("s01-l001", audioFile);
for (let index = 0; index < 8; index += 1) await flush();
assert.equal(api.getState().simpleRecording.lineId, "s01-l001");
assert.equal(api.getState().simpleRecording.duration, 2, "preview metadata duration missing");
assert.equal(requests.filter((request) => request.options.body instanceof Blob).length, 0, "choose audio implicitly uploaded");
context.confirmResponse = false;
api.setDocumentDirty(true);
await api.switchTab("documents");
await flush();
assert(api.getState().simpleRecording?.blob, "cancelled navigation discarded the unsubmitted preview");
assert.equal(api.getState().tab, "documents", "cancelled navigation changed its origin tab");
context.confirmResponse = true;
api.setDocumentDirty(false);
await api.switchTab("build");
await flush();
assert.equal(api.getState().simpleRecording, null, "tab navigation retained an unsubmitted preview");
assert.equal(requests.filter((request) => request.options.body instanceof Blob).length, 0, "tab navigation uploaded preview audio");
await api.switchTab("narration");
await api.openNarrationStudio();
for (let index = 0; index < 8; index += 1) await flush();
await api.chooseSimpleRecording("s01-l001", audioFile);
for (let index = 0; index < 8; index += 1) await flush();
const submit = elements.modal.querySelector("[data-simple-recording-submit]");
assert(submit && !submit.disabled, "valid explicit Submit is unavailable");
await submit.dispatch("click");
for (let index = 0; index < 8; index += 1) await flush();
const upload = requests.find((request) => request.options.body instanceof Blob);
assert(upload, "explicit Submit did not upload audio");
assert.equal(upload.url, "/api/studio/film/narration/s01-l001/takes");
assert.equal(upload.options.method, "POST");
assert.equal(upload.options.headers["Content-Type"], "audio/webm");
assert.equal(upload.options.headers["X-Narration-Digest"], digest);
assert.equal(upload.options.headers["X-Take-Label"], "line-one.webm");
assert.equal(upload.options.headers["X-Take-Language"], "en");
assert.equal(upload.options.headers["X-Take-Duration-Seconds"], "2");
assert.equal(upload.options.headers["X-Take-Sha256"], "01020304");
assert(requests.some((request) => request.url.endsWith("/takes/take-local-1/select") && JSON.parse(request.options.body).expected_digest === digest), "explicit digest-bound take selection missing");
assert.equal(api.getState().simpleRecording, null, "accepted preview was not cleared");
const beforeClose = requests.length;
await elements.modal.querySelector(".narration-close").dispatch("click");
await flush();
assert.equal(api.getState().narrationStudioOpen, false);
assert.equal(requests.length, beforeClose, "ordinary Close advanced or called the backend");
assert.equal(api.getState().snapshot.stages.find((stage) => stage.name === "narration_lines").status, "in_progress", "Close changed workflow state");

await api.switchTab("narration");
await flush();
const done = elements.view.querySelector("[data-narration-complete='done']");
assert(done, "Narration tab Done action missing");
let releaseComplete;
completeGate = new Promise((resolve) => { releaseComplete = resolve; });
const pendingDone = done.dispatch("click");
await flush();
const duplicate = elements.view.querySelector("[data-narration-complete='done']");
assert(duplicate.disabled, "busy Done action was not disabled");
await api.completeSimpleNarration("done");
releaseComplete();
await pendingDone;
for (let index = 0; index < 12; index += 1) await flush();
completeGate = null;
const completionRequests = requests.filter((request) => request.url.endsWith("/narration/complete"));
assert.equal(completionRequests.length, 1, "duplicate Done submitted more than once");
assert.deepEqual(JSON.parse(completionRequests[0].options.body), { action: "done", expected_digest: digest });
assert.equal(completionRequests[0].options.method, "POST");
assert(elements.view.textContent.includes("Next stage: Scene Plan"), "next stage was not communicated");
assert(!elements.view.querySelector("[data-narration-complete='done']"), "resolved narration still offers Done");

resolveCompletions = false;
api.setNarrationPending();
await api.switchTab("documents");
await api.switchTab("narration");
await flush();
const skip = elements.view.querySelector("[data-narration-complete='skip']");
await skip.dispatch("click");
for (let index = 0; index < 12; index += 1) await flush();
const skipRequest = requests.filter((request) => request.url.endsWith("/narration/complete")).at(-1);
assert.deepEqual(JSON.parse(skipRequest.options.body), { action: "skip" }, "Skip payload included unsupported fields");
assert(!requests.some((request) => request.url.endsWith("/narration/branch")), "Skip used the conflicting branch route");
assert(api.getState().narrationWorkflowStatus.includes("Next stage: Scene Plan"), "Skip response message hid the next stage");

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

console.log(JSON.stringify({ ok: true, currentStageInitialDocument: true, canonicalDocuments: true, readOnlySimpleDocuments: true, compactContinuationControls: true, scriptLauncher: true, sinhalaComparison: true, cloneVoiceAndPlayback: true, browserRecordingPreview: true, chooseAudioPreview: true, unsupportedTypeRejected: true, noImplicitUpload: true, explicitDigestBoundUpload: true, explicitTakeSelection: true, closeDoesNotAdvance: true, exactDonePayload: true, exactSkipPayload: true, duplicateSubmitGuard: true, dirtyDraftGuard: true, nextStageMessage: true, backendErrorVisible: true }));
