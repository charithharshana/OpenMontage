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
  closest(selector) {
    let node = this;
    while (node) {
      if (node.matches(selector)) return node;
      node = node.parentNode;
    }
    return null;
  }
  scrollIntoView() {}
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
    return selector.split(",").some((part) => {
      const compound = part.trim();
      const tag = compound.match(/^[a-zA-Z][\w-]*/);
      if (tag && this.tagName !== tag[0].toUpperCase()) return false;
      const classes = [...compound.matchAll(/\.([\w-]+)/g)].map((match) => match[1]);
      if (!classes.every((name) => this.classList.contains(name))) return false;
      const attributes = [...compound.matchAll(/\[([\w-]+)(?:=["']?([^\]"']+)["']?)?\]/g)];
      return attributes.every((match) => {
        if (!this.hasAttribute(match[1])) return false;
        return match[2] === undefined || this.getAttribute(match[1]) === match[2];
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
    return this.querySelectorAll(selector)[0] || null;
  },
  querySelectorAll(selector) {
    const roots = [this.documentElement, this.body, ...Object.values(elements)];
    return [...new Set(roots.flatMap((root) => root.matches(selector) ? [root, ...root.querySelectorAll(selector)] : root.querySelectorAll(selector)))];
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
const audioInstances = [];
class MockAudio {
  constructor() {
    this.paused = true;
    this.currentTime = 0;
    this.duration = 2;
    audioInstances.push(this);
  }
  async play() {
    this.paused = false;
    if (this.onloadedmetadata) this.onloadedmetadata();
    if (this.onplay) this.onplay();
  }
  pause() {
    this.paused = true;
    if (this.onpause) this.onpause();
  }
}
let mockNarrationResponse = null;
let mockDecisionResponse = null;
const context = {
  console,
  document,
  location: { pathname: "/studio/film", search: "", hash: "", assign() {} },
  history: {
    pushState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
    replaceState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
  },
  localStorage: { getItem() { return null; }, setItem() {} },
  sessionStorage: { getItem() { return null; }, setItem() {} },
  window: { addEventListener() {}, confirm() { return context.confirmResponse !== false; } },
  confirmResponse: true,
  setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
  URLSearchParams,
  Date,
  Audio: MockAudio,
  URL: { createObjectURL() { return "blob:mock-take"; }, revokeObjectURL() {} },
  fetch: async (url, options = {}) => {
    requests.push({ url, options });
    let payload = snapshot;
    if (String(url).includes("/api/project/")) payload = board;
    if (String(url).match(/^\/api\/studio\/[^/]+$/) && (!options.method || options.method === "GET")) payload = context.__studioTest ? context.__studioTest.getState().snapshot : snapshot;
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
    if (mockNarrationResponse && String(url).includes("/narration")) {
      const response = typeof mockNarrationResponse === "function" ? mockNarrationResponse(url, options) : mockNarrationResponse;
      if (response) payload = response;
    }
    if (mockDecisionResponse && String(url).endsWith("/decision")) {
      const response = typeof mockDecisionResponse === "function" ? mockDecisionResponse(url, options) : mockDecisionResponse;
      if (response) payload = response;
    }
    if (/\/api\/studio\/[^/]+\/takes\/[^/]+\/[^/]+$/.test(String(url))) return { ok: true, status: 200, statusText: "OK", blob: async () => ({ mockAudio: true }) };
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
vm.runInContext(`${libSource}\n${studioSource}\n;globalThis.__studioTest = { render, switchTab, openStudioDoc, loadDoc, openNarrationStudio, translateSourceScript, applyAggregate, applyNarration, buildNarrationTrack, syncNarrationPlayback, refreshNarrationLine, reviewTakeTranscript, generateVoiceBatch, setNarrationAudioLanguage: (value) => { narrationAudioLanguage = value; }, setPlayerTime: (value) => { if (playerAudio) playerAudio.currentTime = value; }, getState: () => ({ snapshot, boardState, activeDoc, docDraft, docDirty, tab, narration, narrationDraft, narrationDirty, narrationAudioLanguage, narrationTrackLineIds, narrationTrackDurations, narrationTrackIndex, narrationTrackActive, activeNarrationLine, activeNarrationTakeId, activeNarrationField, voiceBatchSelection, scriptTranslation, scriptTranslationBusy, scriptTranslationError }) };`, context, { filename: "studio.js" });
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

const sourceTranscript = {
  available: true, language: "en", reviewed: false,
  segments: [{ text: "Hello world", start: 0, end: 2, words: [
    { word: "Hello", start: 0, end: 0.8 }, { word: "world", start: 0.9, end: 1.8 },
  ] }],
};
const narrationFixture = {
  found: true, editable: true, title: "Bilingual production narration", source_language: "en", target_language: "si",
  artifact_digest: "e".repeat(64), line_count: 2,
  lines: [
    { line_id: "s01-l001", scene_id: "s01", source_text: "Hello world", translated_text: "ආයුබෝවන් ලෝකය", source_language: "en", target_language: "si",
      selected_take_id: "source-take", takes: [{ take_id: "source-take", selected: true, media_path: "narration_takes/source.mp3", duration_seconds: 2, language: "en", provenance: { generation_language: "source" }, transcript: sourceTranscript }] },
    { line_id: "s01-l002", scene_id: "s01", source_text: "Second line", translated_text: "", source_language: "en", target_language: "si",
      selected_take_id: null, takes: [] },
  ],
};
api.applyNarration(narrationFixture);
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const rows = elements.modal.querySelectorAll(".narration-line-card");
assert(rows.length === 2, "Narration workspace did not render every fixed line");
assert(rows[0].querySelector('[data-line-field="source"]').getAttribute("aria-readonly") === "true", "Canonical source line is editable");
assert(rows[0].querySelector('[data-line-field="target"]').getAttribute("aria-readonly") === "true", "Target line is editable while source audio is selected");
assert(elements.modal.textContent.includes("en · read-only") && elements.modal.textContent.includes("si"), "Named source/target language headers are missing");
assert(elements.modal.querySelector('[data-narration-summary]').textContent.includes("2 lines · 1 takes · 1 playable · 1 transcribed · 2 need attention"), "Aggregate takes/transcripts/attention summary is inaccurate");
assert(rows[0].querySelector(".narration-line-status").textContent.includes("review transcript"), "Unreviewed ASR is not an attention item");
assert(rows[1].querySelector(".narration-line-status").textContent.includes("no source take"), "Missing source take is not visible");
assert(rows[0].textContent.includes("2.00 s"), "Take duration is not visible");
assert(["Play", "Previous", "Next", "Restart", "Stop"].every((label) => elements.modal.querySelectorAll("button").some((button) => button.textContent === label)), "Global transport controls are incomplete");

const playButton = elements.modal.querySelector("[data-narration-play]");
await playButton.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
let playerState = api.getState();
assert(playerState.activeNarrationTakeId === "source-take" && playerState.narrationTrackActive, "Global Play did not start the selected source take");
assert(audioInstances.length === 1 && audioInstances[0].paused === false, "Playable take did not use the audio element");
api.setPlayerTime(0.2);
api.syncNarrationPlayback("s01-l001", narrationFixture.lines[0].takes[0]);
const sourceWords = rows[0].querySelector('[data-line-field="source"]').querySelectorAll("[data-word-index]");
const targetWords = rows[0].querySelector('[data-line-field="target"]').querySelectorAll("[data-word-index]");
assert(sourceWords[0].classList.contains("is-word-active") && !sourceWords[1].classList.contains("is-word-active"), "ASR highlight is not bound to the exact current word");
assert(targetWords.every((word) => !word.classList.contains("is-word-active")), "Source ASR proportionally highlighted translated text");
const transcriptWords = rows[0].querySelector(".narration-follow").querySelectorAll("[data-word-index]");
assert(transcriptWords[0].classList.contains("is-word-active") && !transcriptWords[1].classList.contains("is-word-active"), "Transcript segment highlighted every word instead of the current word");
api.setPlayerTime(1.0);
api.syncNarrationPlayback("s01-l001", narrationFixture.lines[0].takes[0]);
assert(!sourceWords[0].classList.contains("is-word-active") && sourceWords[1].classList.contains("is-word-active"), "Word highlight did not advance with ASR time");
api.setPlayerTime(2.0);
api.syncNarrationPlayback("s01-l001", narrationFixture.lines[0].takes[0]);
assert(sourceWords.every((word) => !word.classList.contains("is-word-active")), "Word highlight persisted beyond the exact ASR endpoint");

const seek = elements.modal.querySelector("[data-narration-seek]");
seek.value = "750";
await seek.dispatch("input");
await new Promise((resolve) => setImmediate(resolve));
assert(audioInstances.length === 1 && audioInstances[0].currentTime === 1.5, "Full-track seek did not reuse the player at the correct take offset");
playerState = api.getState();
assert(playerState.narrationTrackLineIds.join(",") === "s01-l001", "Source track included a line without a source take");
assert(playerState.narrationTrackDurations[0] === 2, "Track duration is inaccurate");

api.setNarrationAudioLanguage("translation");
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const translationRows = elements.modal.querySelectorAll(".narration-line-card");
assert(translationRows[0].querySelector('[data-line-field="target"]').getAttribute("contenteditable") === "true", "Target line is not editable in translated-audio mode");
assert(api.getState().narrationTrackLineIds.length === 0, "Translated track incorrectly included source-only takes");
assert(translationRows[0].querySelector(".narration-line-status").textContent.includes("no selected translated take"), "Source take incorrectly satisfies translated take status");
const targetEditor = translationRows[1].querySelector('[data-line-field="target"]');
targetEditor.textContent = "දෙවන පේළිය";
targetEditor.dispatch("input");
assert(api.getState().narrationDirty, "Target text edit did not mark the production draft dirty");
assert(api.getState().narrationDraft.texts["s01-l002"] === "දෙවන පේළිය", "Target text edit did not preserve exact text");
const saveLines = elements.modal.querySelector("[data-narration-save]");
assert(saveLines && !saveLines.disabled, "Digest-bound translation save did not become available after editing");
targetEditor.textContent = "";
targetEditor.dispatch("input");
assert(translationRows[1].querySelector(".narration-rerecord").disabled, "Clearing required target text re-enabled paid Record");
targetEditor.textContent = "දෙවන පේළිය";
targetEditor.dispatch("input");
const requestCountBeforeConsent = requests.length;
const reRecord = translationRows[0].querySelector(".narration-rerecord");
assert(reRecord.disabled, "Re-record remained enabled with unsaved production translations");
api.setNarrationAudioLanguage("source");
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const sourceReRecord = elements.modal.querySelector(".narration-rerecord");
context.confirmResponse = false;
await sourceReRecord.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
context.confirmResponse = true;
assert(requests.length === requestCountBeforeConsent, "Declined paid consent unexpectedly called a provider or backend");
assert(api.getState().narrationDraft.texts["s01-l002"] === "දෙවන පේළිය", "Consent interaction discarded unsaved production text");

const reviewedTranscript = { ...sourceTranscript, reviewed: true, reviewed_by: "Studio reviewer" };
const takeResponseLine = api.getState().narration.lines[0];
api.refreshNarrationLine(takeResponseLine, {
  line_id: "s01-l001", selected_take_id: "source-take",
  takes: [{ ...takeResponseLine.takes[0], selected: false, transcript: { available: true, language: "en", reviewed: false, segment_count: 1 } }],
});
assert(takeResponseLine.takes[0].selected, "Take response did not derive selected state from selected_take_id");
assert(takeResponseLine.translated_text === "ආයුබෝවන් ලෝකය", "Take-only response overwrote canonical translated text");
api.setNarrationAudioLanguage("translation");
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const dirtyBeforeReview = api.getState().narrationDraft.texts["s01-l002"];
const reviewRequestsBefore = requests.length;
mockNarrationResponse = (url) => {
  const line = api.getState().narration.lines[0];
  const takes = line.takes.map((take) => ({ ...take, transcript: take.take_id === "source-take" ? reviewedTranscript : take.transcript }));
  if (String(url).endsWith("/review")) return { line_id: line.line_id, selected_take_id: line.selected_take_id, takes };
  if (String(url).endsWith("/narration")) return { ...api.getState().narration, lines: api.getState().narration.lines.map((item) => item.line_id === line.line_id ? { ...item, takes } : item) };
  return null;
};
context.confirmResponse = true;
await api.reviewTakeTranscript(api.getState().narration.lines[0], api.getState().narration.lines[0].takes[0], true);
await new Promise((resolve) => setImmediate(resolve));
mockNarrationResponse = null;
assert(api.getState().narrationDraft.texts["s01-l002"] === dirtyBeforeReview, "Transcript review discarded unrelated unsaved target text");
assert(api.getState().narration.lines[0].takes[0].transcript.reviewed === true, "Transcript review response did not refresh reviewed evidence");
assert(requests.length > reviewRequestsBefore, "Transcript review did not use the existing review route");

const emptyLine = api.getState().narration.lines[1];
const emptyRecord = elements.modal.querySelectorAll(".narration-rerecord")[1];
assert(emptyRecord.disabled, "Record is enabled without required translated text");
api.setNarrationAudioLanguage("source");
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const selectionBeforeSingle = [...api.getState().voiceBatchSelection];
context.confirmResponse = false;
await api.generateVoiceBatch({ lineId: "s01-l001" });
await new Promise((resolve) => setImmediate(resolve));
context.confirmResponse = true;
assert(JSON.stringify([...api.getState().voiceBatchSelection]) === JSON.stringify(selectionBeforeSingle), "Per-line Re-record changed the global paid batch selection");

const flush = () => new Promise((resolve) => setImmediate(resolve));
const decisionRequests = () => requests.filter((request) => String(request.url).includes("/decision"));
const showOverview = async (review) => {
  const next = structuredClone(snapshot);
  for (const stage of next.stages) {
    if (["proposal", "script"].includes(stage.name)) {
      stage.status = "awaiting_human";
      stage.awaiting_human = true;
      stage.awaiting_review = true;
    }
  }
  next.pending_review = review;
  next.progress.active_stage = review.stage;
  mockDecisionResponse = (url, options) => {
    if (options.method !== "POST") return null;
    const body = JSON.parse(options.body);
    return { stage: review.stage, action: body.action, status: body.action === "approve" ? "completed" : "awaiting_human", review_fingerprint: body.review_fingerprint };
  };
  api.applyAggregate(next);
  api.switchTab("overview", { push: false });
  api.render();
  await flush();
};
const findDecisionButton = (label) => elements.view.querySelector(".studio-decision").querySelectorAll("button").find((button) => button.textContent === label);

await showOverview({
  stage: "proposal",
  review_fingerprint: "proposal-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
  runtime_options: ["remotion", "hyperframes", "ffmpeg"],
});
const runtimePicker = elements.view.querySelector(".studio-decision").querySelector('[aria-label="Render runtime for proposal approval"]');
assert(runtimePicker, "Missing-runtime proposal approval has no explicit render-runtime selector");
assert(runtimePicker.value === "", "Candidate runtime was silently selected before explicit approval");
assert(elements.view.querySelector(".studio-decision").textContent.includes("Recommended: hyperframes"), "Candidate runtime recommendation is not visible");
const runtimeGuidance = elements.view.querySelector(".studio-decision").textContent;
assert(runtimeGuidance.includes("React components") && runtimeGuidance.includes("existing scene stack"), "Remotion purpose/tradeoff guidance is missing");
assert(runtimeGuidance.includes("HTML/CSS/GSAP") && runtimeGuidance.includes("more setup and validation"), "HyperFrames purpose/tradeoff guidance is missing");
assert(runtimeGuidance.includes("cuts, trims, and subtitles") && runtimeGuidance.includes("no rich animated scenes"), "FFmpeg purpose/tradeoff guidance is missing");
const proposalDecisionCount = decisionRequests().length;
await findDecisionButton("Approve stage").dispatch("click");
await flush();
assert(decisionRequests().length === proposalDecisionCount, "Missing-runtime proposal approved without an explicit runtime selection");
assert(elements.view.querySelector(".studio-inline-status").textContent.includes("Choose a render runtime"), "Missing runtime selection has no user-visible explanation");
runtimePicker.value = "hyperframes";
runtimePicker.dispatch("change");
await findDecisionButton("Approve stage").dispatch("click");
await flush();
await flush();
const runtimeApproval = decisionRequests().at(-1);
assert(runtimeApproval, "Explicitly selected proposal runtime did not submit approval");
const runtimeApprovalBody = JSON.parse(runtimeApproval.options.body);
assert(runtimeApprovalBody.render_runtime === "hyperframes", "Chosen render_runtime was not sent in the approval decision body");
assert(runtimeApprovalBody.action === "approve" && runtimeApprovalBody.review_fingerprint === "proposal-review", "Runtime approval changed the existing decision contract");

await showOverview({
  stage: "proposal",
  review_fingerprint: "proposal-changes-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
  runtime_options: ["remotion", "hyperframes", "ffmpeg"],
});
const changesDecisionCount = decisionRequests().length;
const changesNote = elements.view.querySelector(".studio-notes");
changesNote.value = "Revise the delivery plan.";
changesNote.dispatch("input");
await findDecisionButton("Request changes").dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === changesDecisionCount + 1, "Requesting changes did not submit without a runtime selection");
const changesBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(changesBody.action === "request_changes" && !Object.hasOwn(changesBody, "render_runtime"), "Requesting changes incorrectly required or sent render_runtime");

await showOverview({
  stage: "script",
  review_fingerprint: "script-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
  runtime_options: ["remotion", "hyperframes", "ffmpeg"],
});
assert(!elements.view.querySelector(".studio-decision").querySelector('[aria-label="Render runtime for proposal approval"]'), "Nonproposal approval exposed proposal runtime selection");
const scriptDecisionCount = decisionRequests().length;
await findDecisionButton("Approve stage").dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === scriptDecisionCount + 1, "Nonproposal approval was blocked by proposal runtime metadata");
const scriptBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(!Object.hasOwn(scriptBody, "render_runtime"), "Nonproposal approval unexpectedly sent render_runtime");

await showOverview({ stage: "proposal", review_fingerprint: "legacy-proposal-review" });
assert(!elements.view.querySelector(".studio-decision").querySelector('[aria-label="Render runtime for proposal approval"]'), "Legacy proposal payload exposed the new runtime selector");
const legacyDecisionCount = decisionRequests().length;
await findDecisionButton("Approve stage").dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === legacyDecisionCount + 1, "Legacy proposal approval regressed");
const legacyBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(!Object.hasOwn(legacyBody, "render_runtime"), "Legacy proposal approval unexpectedly sent render_runtime");

await showOverview({
  stage: "proposal",
  review_fingerprint: "locked-proposal-review",
  render_runtime: "remotion",
  candidate_runtime: "hyperframes",
  runtime_options: ["remotion", "hyperframes", "ffmpeg"],
});
assert(!elements.view.querySelector(".studio-decision").querySelector('[aria-label="Render runtime for proposal approval"]'), "Existing proposal runtime was made editable again");
const lockedDecisionCount = decisionRequests().length;
await findDecisionButton("Approve stage").dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === lockedDecisionCount + 1, "Proposal with an existing runtime was blocked");
const lockedBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(!Object.hasOwn(lockedBody, "render_runtime"), "Existing locked runtime was resent or changed");

const sourceOnlyMismatch = structuredClone(snapshot);
const sourceOnlyStage = sourceOnlyMismatch.stages.find((stage) => stage.name === "narration_lines");
sourceOnlyStage.status = "completed";
sourceOnlyStage.optional_branch = "not_selected";
sourceOnlyStage.approval_status = "not_selected";
sourceOnlyMismatch.narration = {
  found: true, editable: true, title: "Orphaned narration", source_language: "en", target_language: "",
  artifact_digest: "e".repeat(64), line_count: 1,
  lines: [{ line_id: "s01-l001", scene_id: "s01", source_text: "A readable source line.", translated_text: "", source_language: "en", target_language: "", takes: [], selected_take_id: null }],
};
api.applyAggregate(sourceOnlyMismatch);
api.switchTab("overview", { push: false });
const narrationRequestsBeforeSourceOnly = requests.filter((request) => String(request.url).includes("/narration")).length;
await api.openNarrationStudio();
await flush();
assert(!elements.modal.classList.contains("narration-open"), "Source-only mismatch opened the narration workbench");
api.switchTab("narration", { push: false });
await flush();
assert(api.getState().tab === "narration", "Source-only mismatch redirected the visible inactive Narration tab");
assert(context.location.hash === "#narration", "Source-only inactive Narration navigation lost its hash");
const sourceOnlyInactiveTab = elements.tabs.querySelectorAll("button").find((button) => button.textContent === "Narration");
assert(sourceOnlyInactiveTab && sourceOnlyInactiveTab.getAttribute("data-inactive") === "true", "Source-only mismatch hid or activated the Narration tab");
const sourceOnlyInactivePanel = elements.view.querySelector("[data-narration-inactive]");
assert(sourceOnlyInactivePanel, "Source-only mismatch did not render the inactive explanation");
assert(sourceOnlyInactivePanel.textContent.includes("Production narration was not selected for this film"), "Source-only inactive explanation is missing");
assert(sourceOnlyInactivePanel.textContent.includes("Translation, AI33 generation, ASR, and approval are inactive"), "Source-only inactive capabilities are not explained");
assert(sourceOnlyInactivePanel.querySelectorAll("button").length === 1 && sourceOnlyInactivePanel.querySelector("button").textContent === "Back to Workflow", "Source-only inactive panel exposes controls other than Back to Workflow");
assert(!elements.view.textContent.includes("Open production narration workbench"), "Source-only mismatch exposed narration controls");
assert(!elements.view.textContent.match(/Select production narration|prepare lines|Record|Re-record|Generate AI33|AI33 clone voice|Approve stage|Request changes/), "Source-only mismatch exposed production or paid controls");
assert(requests.filter((request) => String(request.url).includes("/narration")).length === narrationRequestsBeforeSourceOnly, "Source-only inactive navigation requested narration data or the AI33 voice catalog");

api.applyAggregate(structuredClone(snapshot));
api.switchTab("overview", { push: false });
api.render();
console.log(JSON.stringify({ ok: true, requests: requests.length, stages: 10, documentEditor: true, conflictSafeSave: true, ephemeralReadingPreview: true, workflowStateUnchanged: true, productionAudioDefaultsToSource: true, bilingualLineTable: true, exactAsrHighlight: true, transportAndSeek: true, attentionSummary: true, takeResponseMerge: true, transcriptReviewPreservesDraft: true, consentIsolation: true, explicitProposalRuntime: true, changesSkipRuntime: true, legacyAndNonproposalDecisionsPreserved: true, sourceOnlyOrphanGuard: true }));
