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
  }
  append(...children) {
    for (const child of children.flat()) {
      if (child == null) continue;
      const node = child.nodeType ? child : new Node("", String(child));
      if (node.parentNode) node.parentNode.childNodes = node.parentNode.childNodes.filter((sibling) => sibling !== node);
      node.parentNode = this;
      this.childNodes.push(node);
    }
  }
  prepend(...children) {
    const existing = this.childNodes;
    this.childNodes = [];
    this.append(...children);
    this.append(...existing);
  }
  replaceChildren(...children) {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    this.append(...children);
  }
  show() {
    if (this.tagName !== "DIALOG") throw new Error("show is only available on dialog elements");
    if (this.open) throw new Error("show called on an already open dialog");
    this.open = true;
    this.setAttribute("open", "");
    document.activeElement = this;
  }
  close() {
    if (this.tagName !== "DIALOG") throw new Error("close is only available on dialog elements");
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
    if (key === "id") this.id = String(value);
    if (key === "open") this.open = true;
  }
  getAttribute(key) { return this.attributes[key] ?? null; }
  hasAttribute(key) { return Object.hasOwn(this.attributes, key); }
  removeAttribute(key) {
    delete this.attributes[key];
    if (key === "disabled") this.disabled = false;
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
  select() { this.selected = true; }
  closest(selector) {
    let node = this;
    while (node) {
      if (node.matches(selector)) return node;
      node = node.parentNode;
    }
    return null;
  }
  scrollIntoView() {}
  getBoundingClientRect() { return { left: 0, right: 100, top: 0, bottom: 100, width: 100, height: 100 }; }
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
  remove() {
    if (!this.parentNode) return;
    this.parentNode.childNodes = this.parentNode.childNodes.filter((child) => child !== this);
    this.parentNode = null;
  }
}

const ids = ["view", "tabs", "crumbs", "projectTabs", "studioTitle", "projectIdLabel", "studioHeaderChips", "studioHeaderStatus", "savedBadge", "savedText", "modal"];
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

let narration = {
  found: true, editable: true, title: "Production narration", source_language: "en", target_language: "si",
  artifact_digest: "c".repeat(64), line_count: 1,
  lines: [{ line_id: "s01-l001", scene_id: "s01", source_text: "A readable source line.", translated_text: "අවවාදාත්මක පෙළ", source_language: "en", target_language: "si", takes: [], selected_take_id: null }],
};
const preparedNarration = {
  found: true, editable: true, title: "Production narration", source_language: "en", target_language: "si",
  artifact_digest: "c".repeat(64), line_count: 1,
  lines: [{ line_id: "s01-l001", scene_id: "s01", source_text: "A readable source line.", translated_text: "අවවාදාත්මක පෙළ", source_language: "en", target_language: "si", takes: [], selected_take_id: null }],
};
const snapshot = {
  pipeline_type: "openmontage-studio",
  stages: [
    { name: "script", label: "Script", status: "awaiting_human", gate: true, awaiting_human: true, awaiting_review: true, review_fingerprint: "script-review-fixture", artifacts: [{ name: "script", available: true, sha256: "b".repeat(64) }], documents: [{ doc_id: "script", title: "Source Script", kind: "script", latest_version: 1 }] },
    { name: "narration_lines", label: "Narration lines", status: "completed", optional: true, artifacts: [], documents: [] },
    { name: "compose", label: "Compose", status: "pending", artifacts: [], documents: [] },
  ],
  progress: { pipeline_type: "openmontage-studio", pipeline_label: "OpenMontage Studio", active_stage: "script", next_action: "Review script", setup_documents: [] },
  documents: [{ doc_id: "script", title: "Source Script", kind: "script", latest_version: 1 }], channel_profile: {}, competitors: [], gate_log: [], pending_review: null, narration,
};
const board = { title: "Flood film", pipeline: { pipeline_type: "openmontage-studio" }, stages: snapshot.stages, storyboard: null, style_playbook: null, cost: null, live: false, last_activity: 0 };
const requests = [];
const windowListeners = {};
const context = {
  console, document,
  failNextNarrationPrepare: false,
  location: { pathname: "/studio/film", search: "", hash: "#narration", assign() {} },
  history: {
    pushState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
    replaceState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
  },
  localStorage: { getItem() { return null; }, setItem() {} }, sessionStorage: { getItem() { return null; }, setItem() {} },
  window: { addEventListener(name, callback) { (windowListeners[name] ||= []).push(callback); }, confirm() { return true; }, alert() {} },
  setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
  URLSearchParams, Date, navigator: { clipboard: { writeText: async () => {} } },
  Audio: class { constructor() { this.paused = true; this.currentTime = 0; this.duration = 2; } async play() { this.paused = false; } pause() { this.paused = true; } },
  URL: { createObjectURL() { return "blob:mock-take"; }, revokeObjectURL() {} },
  fetch: async (url, options = {}) => {
    requests.push({ url, options });
    let payload = snapshot;
    if (String(url).includes("/api/project/")) payload = board;
    if (String(url).endsWith("/narration/prepare") && options.method === "POST") {
      if (context.failNextNarrationPrepare) {
        context.failNextNarrationPrepare = false;
        return { ok: false, status: 409, statusText: "Conflict", json: async () => ({ detail: "Preparation fixture failure" }) };
      }
      narration = structuredClone(preparedNarration);
      snapshot.narration = narration;
      payload = narration;
    } else if (String(url).match(/^\/api\/studio\/[^/]+\/narration$/)) payload = narration;
    if (String(url).includes("/documents/script") && (!options.method || options.method === "GET")) payload = {
      doc_id: "script", title: "Script", kind: "script", version: 1, source: "# Script\n\nA readable source line.", preview_html: "<h1>Script</h1>", sha256: "a".repeat(64), projection_status: "synchronized", versions: [{ version: 1 }],
      canonical_artifact: { name: "script", sha256: "b".repeat(64), artifact: { version: "1.0", title: "Script", sections: [{ id: "s01", text: "A readable source line." }] } },
    };
    if (String(url).endsWith("/narration/voices")) payload = { voices: [{ id: "clone_123", name: "Narrator" }], default_voice_id: "clone_123" };
    if (String(url).includes("/narration/translation-models")) payload = { provider: "a6", available: true, models: [{ id: "test-model", name: "A6 Test Model" }], default_model: "test-model", default_language: "si", default_language_name: "Sinhala" };
    if (String(url).endsWith("/documents/preview")) payload = { preview_html: "<p>Live preview</p>" };
    return { ok: true, status: 200, statusText: "OK", json: async () => structuredClone(payload), blob: async () => ({}) };
  },
};
context.globalThis = context;
vm.createContext(context);
const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const libSource = fs.readFileSync(path.join(root, "backlot/ui/lib.js"), "utf8").replace(/export\s+/g, "");
const studioSource = fs.readFileSync(path.join(root, "backlot/ui/studio.js"), "utf8").replace(/import \{[^}]+\} from "\/ui\/lib\.js";/, "");
vm.runInContext(`${libSource}\n${studioSource}\n;globalThis.__regression = { render, switchTab, openStudioDoc, openNarrationStudio, closeNarrationStudio, boot, showNarrationPopup: typeof showNarrationPopup === "function" ? showNarrationPopup : null, dismissNarrationPopup: typeof dismissNarrationPopup === "function" ? dismissNarrationPopup : null, getState: () => ({ snapshot, tab, narration, narrationStudioOpen, narrationPreparing, activeNarrationPopup: typeof activeNarrationPopup === "undefined" ? null : activeNarrationPopup }), setNarrationMissing: () => { narration = { found: false, editable: false, title: "", source_language: "en", target_language: "", artifact_digest: "", line_count: 0, lines: [] }; snapshot.narration = narration; }, failNextPrepare: () => { globalThis.failNextNarrationPrepare = true; } };`, context, { filename: "studio.js" });
const flush = () => new Promise((resolve) => setImmediate(resolve));
for (let index = 0; index < 12; index += 1) await flush();
const api = context.__regression;

assert.notEqual(api.getState().tab, "documents", "Direct #narration boot fell back to Documents");
assert.equal(api.getState().tab, "narration", "Direct #narration boot did not select Narration");
assert(!/Loading Narration Studio/.test(elements.view.textContent), "Direct #narration boot is stuck on Loading Narration Studio");
assert.equal(api.getState().narrationStudioOpen, false, "Direct #narration boot bypassed the original explicit workbench launcher");
const launcher = elements.view.querySelectorAll("button").find((button) => button.textContent === "Open production narration workbench");
assert(launcher, "Direct #narration boot did not render the full workbench launcher");
await launcher.dispatch("click");
await flush();
assert.equal(api.getState().narrationStudioOpen, true, "Original workbench launcher did not open Narration Studio");
const workbench = elements.modal.querySelector(".modal-page.narration-studio-dialog");
assert(workbench, "Original modal Local narration workbench is missing");
assert.equal(workbench.querySelector(".narration-studio-heading h2").textContent, "Local narration", "Target workbench heading was not restored");
assert(!workbench.querySelector("[data-simple-recording-panel], [data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]"), "Target workbench gained a recording or confirmation panel");
assert(!workbench.textContent.includes("Record or choose audio"), "Unwanted local recording heading remains");
assert.equal(workbench.tagName, "DETAILS", "Narration workbench lost its original modal-page container");
assert(elements.modal.classList.contains("open") && elements.modal.classList.contains("narration-open"), "Narration workbench lost its modal host state");
for (const label of ["Studio controls", "Takes and transcripts", "Project settings & AI narration"]) assert(elements.modal.querySelectorAll("button").some((button) => button.getAttribute("aria-label") === label), `Original ${label} popup control is missing`);
assert(elements.modal.querySelector('[aria-label="Target language"]'), "Translation target-language control is missing");
assert(elements.modal.querySelector('[aria-label="A6 translation model"]'), "Translation model control is missing");
assert(elements.modal.querySelector("[data-narration-play]"), "Narration playback control is missing");
assert(elements.modal.querySelector("[data-narration-save]"), "Narration save control is missing");
await api.showNarrationPopup("controls");
assert(elements.modal.querySelector("#narration-popup-controls").open, "Controls popup did not open");
assert(elements.modal.querySelector("dialog.narration-popup[open]"), "Controls popup is not a visible dialog");
await api.dismissNarrationPopup(elements.modal.querySelector("#narration-popup-controls"));
await api.closeNarrationStudio();
assert.equal(api.getState().narrationStudioOpen, false, "Narration workbench did not close");

api.setNarrationMissing();
await api.openStudioDoc("script");
await flush();
const launch = elements.view.querySelector("[data-open-script-narration]");
assert(launch, "Written but unaccepted Script has no Narration Studio preparation launch");
assert.equal(launch.textContent, "Prepare and open Narration Studio before accepting Script");
const approvalRequestsBefore = requests.filter((request) => /approval|review|gate/.test(String(request.url)) && request.options.method === "POST").length;
await launch.dispatch("click");
for (let index = 0; index < 12; index += 1) await flush();
assert(requests.some((request) => String(request.url).endsWith("/narration/prepare") && request.options.method === "POST"), "Script launch did not prepare missing Narration lines");
assert.equal(requests.filter((request) => /approval|review|gate/.test(String(request.url)) && request.options.method === "POST").length, approvalRequestsBefore, "Pre-acceptance Narration preparation attempted to approve the Script");
assert.equal(api.getState().narrationStudioOpen, true, "Script preparation did not open Narration Studio before acceptance");
assert(elements.modal.querySelector(".modal-page.narration-studio-dialog"), "Script preparation did not restore the modal workbench");
assert.equal(api.getState().tab, "documents", "Script-launched Narration unexpectedly changed the outer Script tab");
await api.switchTab("build");
assert.equal(api.getState().narrationStudioOpen, false, "Outer navigation left the Narration modal open");
assert(!elements.modal.classList.contains("open") && elements.modal.childNodes.length === 0, "Outer navigation left stale Narration modal DOM");

await api.openStudioDoc("script");
for (let index = 0; index < 12; index += 1) await flush();
api.setNarrationMissing();
api.render();
await flush();
api.failNextPrepare();
const failedLaunch = elements.view.querySelector("[data-open-script-narration]");
await failedLaunch.dispatch("click");
for (let index = 0; index < 12; index += 1) await flush();
assert.equal(api.getState().narrationPreparing, false, "Failed Narration preparation left the launch busy");
assert.equal(api.getState().narrationStudioOpen, false, "Failed Narration preparation opened an empty modal");
assert(elements.view.textContent.includes("Preparation fixture failure"), "Failed Narration preparation error is not visible");
const retry = elements.view.querySelector("[data-open-script-narration]");
assert(retry && !retry.disabled, "Failed Narration preparation did not re-enable retry");
console.log("PASS: direct #narration boot, original modal/popup controls, pre-acceptance Script preparation launch, failure handling, and modal navigation cleanup");
