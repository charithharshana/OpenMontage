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
    if (key.startsWith("data-")) {
      const name = key.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
      this.dataset[name] = String(value);
    }
    if (key === "disabled") this.disabled = true;
    if (key === "readonly") this.readOnly = true;
    if (key === "id") this.id = String(value);
  }
  getAttribute(key) { return this.attributes[key] ?? null; }
  hasAttribute(key) { return Object.hasOwn(this.attributes, key); }
  removeAttribute(key) { delete this.attributes[key]; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name, extra = {}) {
    const event = { target: this, preventDefault() {}, ...extra };
    for (const callback of this.listeners[name] || []) callback(event);
    const direct = this.attributes[`on${name}`];
    if (typeof direct === "function") direct(event);
  }
  focus() { document.activeElement = this; }
  contains(other) {
    if (other === this) return true;
    return this.childNodes.some((child) => child.contains(other));
  }
  get textContent() {
    return this.nodeType === 3 ? this.textValue : this.childNodes.map((child) => child.textContent).join("");
  }
  set textContent(value) { this.childNodes = []; if (value) this.append(new Node("", String(value))); }
  get innerHTML() { return this._innerHTML || this.textContent; }
  set innerHTML(value) { this._innerHTML = String(value); this.childNodes = []; }
  matches(selector) {
    if (selector.startsWith(".")) return this.classList.contains(selector.slice(1));
    if (selector.startsWith("[")) return this.hasAttribute(selector.slice(1, -1).split("=")[0]);
    return this.tagName === selector.toUpperCase() && this.tagName !== "";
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
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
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
  getElementById(id) { return elements[id] || null; },
  querySelector(selector) {
    if (selector === 'meta[name="backlot-token"]') return token;
    return null;
  },
  createElement(tag) { return new Node(tag); },
  createTextNode(text) { return new Node("", text); },
  createDocumentFragment() { return new Node("fragment"); },
  addEventListener() {},
};

const snapshot = {
  pipeline_type: "openmontage-studio",
  stages: [
    { name: "research", label: "Research", status: "completed", artifacts: [], documents: [] },
    { name: "proposal", label: "Proposal", status: "awaiting_human", gate: true, awaiting_human: true, awaiting_review: true,
      artifacts: [{ name: "proposal_packet", label: "Proposal packet", available: true, title: "Flood map", markdown: "# Proposal\n\nReadable proposal evidence" }], documents: [] },
    { name: "script", label: "Script", status: "awaiting_human", gate: true, awaiting_human: true, awaiting_review: true,
      artifacts: [{ name: "script", label: "Script", available: true, title: "Source script", markdown: "# Script\n\nA readable source line." }], documents: [] },
    { name: "narration_lines", label: "Narration lines", status: "pending", optional: true, artifacts: [], documents: [] },
    { name: "scene_plan", label: "Scene plan", status: "pending", artifacts: [], documents: [] },
    { name: "assets", label: "Assets", status: "pending", artifacts: [], documents: [] },
    { name: "edit", label: "Edit", status: "pending", artifacts: [], documents: [] },
    { name: "compose", label: "Compose", status: "pending", artifacts: [], documents: [] },
    { name: "publish", label: "Publish", status: "pending", artifacts: [], documents: [] },
  ],
  progress: { pipeline_type: "openmontage-studio", pipeline_label: "OpenMontage Studio", active_stage: "script", next_action: "Review script", setup_documents: [] },
  documents: [], channel_profile: {}, competitors: [], gate_log: [],
  pending_review: null,
  narration: { found: true, editable: true, title: "Production narration", source_language: "en", target_language: "", artifact_digest: "c".repeat(64), line_count: 1,
    lines: [{ line_id: "s01-l001", scene_id: "s01", source_text: "A readable source line.", translated_text: "", source_language: "en", target_language: "", takes: [], selected_take_id: null }] },
};
const board = {
  title: "Flood film", pipeline: { pipeline_type: "openmontage-studio" }, stages: snapshot.stages,
  storyboard: null, style_playbook: null, cost: null, live: false, last_activity: 0,
};
const requests = [];
const context = {
  console,
  document,
  location: { pathname: "/studio/film", search: "", hash: "", assign() {} },
  history: { pushState() {}, replaceState() {} },
  localStorage: { getItem() { return null; }, setItem() {} },
  sessionStorage: { getItem() { return null; }, setItem() {} },
  window: { addEventListener() {}, confirm() { return true; } },
  setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
  URLSearchParams,
  Date,
  fetch: async (url, options = {}) => {
    requests.push({ url, options });
    let payload = snapshot;
    if (String(url).includes("/api/project/")) payload = board;
    if (String(url).includes("/documents/script") && (!options.method || options.method === "GET") && !String(url).endsWith("/translate")) payload = {
      doc_id: "script", title: "Script", kind: "script", version: 1, source: "# Script\n\nA readable source line.",
      preview_html: "<h1>Script</h1>", sha256: "a".repeat(64), projection_status: "synchronized", versions: [{ version: 1, created_at: new Date().toISOString() }],
      canonical_artifact: { name: "script", sha256: "b".repeat(64), artifact: { version: "1.0", title: "Script", total_duration_seconds: 8, sections: [{ id: "s01", text: "A readable source line.", start_seconds: 0, end_seconds: 8 }] } },
    };
    if (String(url).endsWith("/documents/script/translate") && options.method === "POST") payload = {
      ephemeral: true, persistence: "page-session-only", expected_artifact_digest: "b".repeat(64),
      source_language: "en", target_language: "si", model: "test-model",
      sections: [{ section_id: "s01", translated_text: "Ephemeral reading aid." }],
    };
    if (String(url).endsWith("/narration/voices")) payload = { voices: [{ id: "clone_123", name: "Narrator" }], default_voice_id: "clone_123" };
    if (String(url).endsWith("/documents/preview")) payload = { preview_html: "<p>Live preview</p>" };
    return { ok: true, status: 200, statusText: "OK", json: async () => structuredClone(payload) };
  },
};
context.globalThis = context;
vm.createContext(context);
const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "../..");
const libSource = fs.readFileSync(path.join(root, "backlot/ui/lib.js"), "utf8").replace(/export\s+/g, "");
const studioSource = fs.readFileSync(path.join(root, "backlot/ui/studio.js"), "utf8")
  .replace('import { el, fmtAgo, fmtDuration, fmtMoney, getJSON, projectBreadcrumb, projectViewTabs } from "/ui/lib.js";', "");
vm.runInContext(`${libSource}\n${studioSource}\n;globalThis.__studioTest = { render, openStudioDoc, loadDoc, openNarrationStudio, translateSourceScript, applyAggregate, getState: () => ({ snapshot, boardState, activeDoc, docDraft, docDirty, tab, narration, narrationDraft, narrationDirty, narrationAudioLanguage, scriptTranslation, scriptTranslationBusy, scriptTranslationError }) };`, context, { filename: "studio.js" });
await new Promise((resolve) => setImmediate(resolve));

const api = context.__studioTest;
const assert = (condition, message) => { if (!condition) throw new Error(message); };
const text = elements.view.textContent;
for (const label of ["Brief", "Research", "Proposal", "Script", "Narration", "Scene Plan", "Assets", "Edit", "Compose", "Export"]) {
  assert(text.includes(label), `Missing visible workspace stage: ${label}`);
}
assert(text.includes("Readable proposal evidence"), "Proposal projection is not readable");
assert(text.includes("A readable source line."), "Script projection is not readable");
assert(!text.includes("STUDIO UNAVAILABLE"), "Studio did not boot");

await api.openStudioDoc("script");
const state = api.getState();
assert(state.activeDoc, "Document editor did not open");
assert(elements.view.querySelectorAll("textarea").length >= 1, "Document source editor missing");
const editor = elements.view.querySelectorAll("textarea")[0];
editor.value = "# Live draft";
editor.dispatch("input");
await new Promise((resolve) => setImmediate(resolve));
const previewNode = elements.view.querySelector(".studio-doc-preview");
assert(previewNode && previewNode.innerHTML.includes("Live preview"), "Live preview did not update");
assert(requests.some((request) => String(request.url).endsWith("/documents/preview")), "Preview endpoint was not called");
const saveButton = elements.view.querySelectorAll("button").find((button) => button.textContent === "Save projection");
assert(saveButton, "Save projection action missing");
await saveButton.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
await new Promise((resolve) => setImmediate(resolve));
const saveRequest = requests.find((request) => request.options.method === "PUT" && String(request.url).includes("/documents/script"));
assert(saveRequest, "Projection save did not call the public document route");
const saveBody = JSON.parse(saveRequest.options.body);
assert(saveBody.expected_version === 1 && saveBody.expected_sha256 === "a".repeat(64), "Projection save is not conflict-safe");
assert(!Object.hasOwn(saveBody, "artifact"), "Projection save must not silently apply canonical JSON");
const currentSaveButton = elements.view.querySelectorAll("button").find((button) => button.textContent === "Save projection");
assert(currentSaveButton && !currentSaveButton.disabled && currentSaveButton.attributes.disabled == null, "Save button remains disabled after save");

await api.openStudioDoc("script");
await new Promise((resolve) => setImmediate(resolve));
assert(api.getState().scriptTranslation === null, "Opening the Script editor created a translation without explicit action");
assert(!requests.some((request) => String(request.url).endsWith("/documents/script/translate")), "Opening the Script editor requested paid translation");
const workflowBeforeTranslation = JSON.stringify(api.getState().snapshot);
const narrationBeforeTranslation = JSON.stringify(api.getState().narration);
const narrationDraftBeforeTranslation = JSON.stringify(api.getState().narrationDraft);
const requestCountBeforeTranslation = requests.length;
await api.translateSourceScript("si");
await new Promise((resolve) => setImmediate(resolve));
const translatedState = api.getState();
assert(translatedState.scriptTranslation, "Ephemeral reading preview was not retained in page state");
assert(translatedState.scriptTranslation.texts.s01 === "Ephemeral reading aid.", "Reading preview text is not readable");
assert(elements.view.textContent.includes("Ephemeral reading aid."), "Reading preview is not visible while the page remains open");
assert(elements.view.textContent.includes("not saved"), "Reading preview is not labeled ephemeral/not saved");
assert(JSON.stringify(translatedState.snapshot) === workflowBeforeTranslation, "Reading preview mutated workflow state");
assert(JSON.stringify(translatedState.narration) === narrationBeforeTranslation, "Reading preview mutated canonical narration view state");
assert(JSON.stringify(translatedState.narrationDraft) === narrationDraftBeforeTranslation, "Reading preview mutated narration draft");
assert(translatedState.narrationDirty === false, "Reading preview marked production narration dirty");
assert(translatedState.narrationAudioLanguage === "source", "Reading preview selected a production audio language");
const translationRequests = requests.slice(requestCountBeforeTranslation);
assert(translationRequests.length === 1, "Reading preview caused additional workflow requests");
assert(String(translationRequests[0].url).endsWith("/documents/script/translate"), "Reading preview used the wrong public route");
assert(translationRequests[0].options.method === "POST", "Reading preview did not use its explicit action route");
assert(!requests.some((request) => String(request.url).includes("/narration/translate")), "Removed narration translation route is still referenced");
assert(!translationRequests.some((request) => ["PUT", "PATCH", "DELETE"].includes(request.options.method) || String(request.url).includes("/apply") || String(request.url).includes("/branch") || String(request.url).includes("/voice-batch")), "Reading preview attempted to mutate production state");
const translationButtons = elements.view.querySelectorAll("button").map((button) => button.textContent);
assert(!translationButtons.some((label) => /save.*translation|apply.*translation/i.test(label)), "Reading preview exposes a save/apply-to-canonical affordance");
const changedSnapshot = structuredClone(translatedState.snapshot);
changedSnapshot.stages.find((stage) => stage.name === "script").artifacts[0].sha256 = "d".repeat(64);
api.applyAggregate(changedSnapshot);
assert(api.getState().scriptTranslation === null, "Changed canonical Script retained a stale reading preview");
assert(api.getState().scriptTranslationError.includes("cleared"), "Changed canonical Script did not explain preview clearing");
assert(JSON.stringify(api.getState().narration) === narrationBeforeTranslation, "Stale preview clearing mutated narration");

await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const workbenchState = api.getState();
assert(workbenchState.narrationAudioLanguage === "source", "Production workbench did not default to source audio after reading preview");
const audioLanguage = elements.modal.querySelectorAll("select").find((node) => node.getAttribute("aria-label") === "Production narration audio language");
assert(audioLanguage && audioLanguage.value === "source", "Production audio-language selector is not explicitly source");
const productionLanguage = elements.modal.querySelectorAll("input").find((node) => node.getAttribute("aria-label") === "Production narration language");
assert(productionLanguage && productionLanguage.disabled, "Production language should be disabled until translated audio is independently selected");
const workbenchButtons = elements.modal.querySelectorAll("button").map((button) => button.textContent);
assert(!workbenchButtons.some((label) => /save.*translation/i.test(label)), "Source-audio workbench exposes production translation save");
assert(JSON.stringify(api.getState().narration) === narrationBeforeTranslation, "Opening production workbench after reading preview mutated narration");

console.log(JSON.stringify({ ok: true, requests: requests.length, stages: 10, documentEditor: true, conflictSafeSave: true, ephemeralReadingPreview: true, workflowStateUnchanged: true, productionAudioDefaultsToSource: true }));
