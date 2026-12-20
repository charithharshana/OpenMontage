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
    if (key.startsWith("data-")) {
      const name = key.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
      this.dataset[name] = String(value);
    }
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
  getBoundingClientRect() { return { left: 0, right: 100, top: 0, bottom: 100 }; }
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
  getElementById(id) { return elements[id] || null; },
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

const snapshot = {
  pipeline_type: "openmontage-studio",
  stages: [
    { name: "research", label: "Research", status: "completed", artifacts: [], documents: [] },
    { name: "proposal", label: "Proposal", status: "awaiting_human", gate: true, awaiting_human: true, awaiting_review: true,
      artifacts: [{ name: "proposal_packet", label: "Proposal packet", available: true, title: "Flood map", summary: "A community-led explanation of local flood risk.", estimated_usd: 12.5,
        markdown: "# Proposal\n\n## Recommended concept\n\n**Hook:** Readable proposal evidence\n\nA plain explanation that\nwraps across two source lines.\n\n**Core message:** Prepare before the water rises.\n\n**Visual approach:** Design-led maps.\n\n**Approval:** pending" }], documents: [{ doc_id: "proposal", title: "Proposal", kind: "proposal", latest_version: 2, projection_status: "synchronized", available: true }] },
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
let mockTranslationGate = null;
let mockTranslationError = null;
let mockDecisionResponse = null;
let mockDecisionError = null;
let decisionGate = null;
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
  window: {
    addEventListener() {},
    confirm(message) { context.confirmations.push(String(message)); return context.confirmResponse !== false; },
    alert(message) { context.alerts.push(String(message)); },
  },
  confirmResponse: true,
  confirmations: [],
  alerts: [],
  setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
  URLSearchParams,
  Date,
  navigator: { clipboard: { writeText: async (value) => { context.copiedText = value; } } },
  copiedText: "",
  Audio: MockAudio,
  URL: { createObjectURL() { return "blob:mock-take"; }, revokeObjectURL() {} },
  fetch: async (url, options = {}) => {
    requests.push({ url, options });
    let payload = snapshot;
    if (String(url).includes("/api/project/")) payload = board;
    if (String(url).match(/^\/api\/studio\/[^/]+$/) && (!options.method || options.method === "GET")) payload = context.__studioTest ? context.__studioTest.getState().snapshot : snapshot;
    if (String(url).includes("/documents/proposal") && (!options.method || options.method === "GET")) payload = {
      doc_id: "proposal", title: "Proposal", kind: "proposal", version: 2, source: "# Proposal\n\nReadable proposal evidence",
      preview_html: "<h1>Proposal</h1>", sha256: "a".repeat(64), projection_status: "synchronized", versions: [{ version: 2, created_at: new Date().toISOString() }],
    };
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
    if (String(url).endsWith("/narration/voices")) payload = { voices: [{ id: "clone_123", name: "Narrator" }, { id: "clone_456", name: "Aaron Ralby" }], default_voice_id: "clone_456" };
    if (String(url).includes("/narration/translation-models")) payload = { provider: "a6", available: true, models: [{ id: "test-model", name: "A6 Test Model" }, { id: "second-model", name: "A6 Second Model" }], default_model: "test-model", default_language: "si", default_language_name: "Sinhala" };
    if (String(url).endsWith("/narration/translate") && options.method === "POST") {
      if (mockTranslationGate) await mockTranslationGate;
      if (mockTranslationError) return { ok: false, status: 503, statusText: "Service Unavailable", json: async () => ({ detail: mockTranslationError }) };
      payload = {
        saved: false, review_required: true, expected_digest: JSON.parse(options.body).expected_digest,
        source_language: "en", target_language: JSON.parse(options.body).target_language, provider: "a6", model: JSON.parse(options.body).model, cost_status: "unquoted",
        lines: JSON.parse(options.body).line_ids.map((lineId) => ({ line_id: lineId, source_text: "Source", translated_text: `A6 ${lineId}`, translated_text_sha256: "a".repeat(64) })),
      };
    }
    if (String(url).endsWith("/narration/consent-plan") && options.method === "POST") {
      const body = JSON.parse(options.body);
      payload = { ...body, plan_id: "plan-test", expires_at: "2030-01-01T00:00:00Z", lines: [{ line_id: body.line_ids[0], take_id: "take-plan-test", text: "Hello world", text_sha256: "a".repeat(64), output_path: "narration_takes/s01-l001/take-plan-test.mp3" }] };
    }
    if (String(url).endsWith("/narration/voice-batch") && options.method === "POST") payload = { generated: [], consent_scope: JSON.parse(options.body).consent_scope };
    if (mockNarrationResponse && String(url).includes("/narration")) {
      const response = typeof mockNarrationResponse === "function" ? mockNarrationResponse(url, options) : mockNarrationResponse;
      if (response) payload = response;
    }
    if (mockDecisionError && String(url).endsWith("/decision") && options.method === "POST") {
      if (decisionGate) await decisionGate;
      return { ok: false, status: 422, statusText: "Unprocessable Entity", json: async () => mockDecisionError };
    }
    if (mockDecisionResponse && String(url).endsWith("/decision")) {
      if (options.method === "POST" && decisionGate) await decisionGate;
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
const studioCSS = fs.readFileSync(path.join(root, "backlot/ui/studio.css"), "utf8");
const libSource = fs.readFileSync(path.join(root, "backlot/ui/lib.js"), "utf8").replace(/export\s+/g, "");
const studioSource = fs.readFileSync(path.join(root, "backlot/ui/studio.js"), "utf8")
  .replace('import { el, fmtAgo, fmtDuration, fmtMoney, getJSON, projectBreadcrumb, projectViewTabs } from "/ui/lib.js";', "");
vm.runInContext(`${libSource}\n${studioSource}\n;globalThis.__studioTest = { render, switchTab, openStudioDoc, loadDoc, openNarrationStudio, closeNarrationStudio, translateSourceScript, applyAggregate, applyNarration, buildNarrationTrack, syncNarrationPlayback, refreshNarrationLine, reviewTakeTranscript, generateVoiceBatch, saveSelectedNarrationVoice, confirmNarrationVoiceConsent, cancelNarrationVoiceConsent, saveNarration, translateProductionNarration, confirmNarrationTranslation, cancelNarrationTranslation, loadNarrationTranslationModels, setSelectedNarrationVoice: (value) => { selectedNarrationVoiceId = value; }, recoveryCommand, setNarrationAudioLanguage: (value) => { narrationAudioLanguage = value; }, setPlayerTime: (value) => { if (playerAudio) playerAudio.currentTime = value; }, getState: () => ({ snapshot, boardState, activeDoc, docDraft, docDirty, tab, narration, narrationDraft, narrationDirty, narrationAudioLanguage, narrationTrackLineIds, narrationTrackDurations, narrationTrackIndex, narrationTrackActive, activeNarrationLine, activeNarrationTakeId, activeNarrationField, voiceBatchSelection, selectedNarrationVoiceId, selectedNarrationTranslationModel, narrationTranslationModels, narrationRevisionWarning, selectedVoice, voiceBatchBusy, narrationTranslationBusy, narrationTranslationConsent, narrationTranslationStatus, narrationTranslationError, narrationVoiceSaving, narrationVoiceConsent, narrationVoicePlanBusy, narrationVoiceError, narrationStudioOpen, narrationBodyOverflow, scriptTranslation, scriptTranslationBusy, scriptTranslationError, lastAggregateSignature }) };`, context, { filename: "studio.js" });
await new Promise((resolve) => setImmediate(resolve));

const api = context.__studioTest;
const assert = (condition, message) => { if (!condition) throw new Error(message); };
{
  const firstParent = new Node("div");
  const secondParent = new Node("div");
  const movedChild = new Node("span");
  firstParent.append(movedChild);
  secondParent.append(movedChild);
  assert(firstParent.childNodes.length === 0 && secondParent.childNodes[0] === movedChild && movedChild.parentNode === secondParent, "Mock append did not move a child from its previous parent");
  const mockDialog = new Node("dialog");
  mockDialog.show();
  assert(mockDialog.open && mockDialog.hasAttribute("open"), "Mock show did not open and set the open attribute");
  mockDialog.close();
  assert(!mockDialog.open && !mockDialog.hasAttribute("open"), "Mock close did not clear dialog state");
}
const cssRule = (selector, scope = studioCSS) => {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = scope.match(new RegExp(`(?:^|})\\s*${escaped}\\s*\\{([^}]+)\\}`, "m"));
  assert(match, `Missing CSS rule for ${selector}`);
  return match[1];
};
const narrationPopupClass = { controls: "narration-studio-controls", review: "narration-review", settings: "narration-utility" };
const narrationPopup = (name) => elements.modal.querySelector(`#narration-popup-${name}`);
const narrationPanelButton = (name) => elements.modal.querySelector(`[data-narration-panel="${name}"]`);
const openNarrationPopup = async (name) => {
  const popup = narrationPopup(name);
  assert(popup && popup.tagName === "DIALOG", `Narration ${name} popup must be a native dialog`);
  if (!popup.open) await narrationPanelButton(name).dispatch("click");
  assert(popup.open && popup.hasAttribute("open") && narrationPanelButton(name).getAttribute("aria-expanded") === "true", `Narration ${name} dropdown did not expand`);
  return popup;
};
const closeNarrationPopup = async (name) => {
  const popup = narrationPopup(name);
  if (popup.querySelector("[data-narration-translation-consent], [data-narration-voice-consent]")) {
    await popup.querySelector(".narration-popup-close").dispatch("click");
    assert(popup.open && !popup.querySelector("[data-narration-translation-consent], [data-narration-voice-consent]"), `Narration ${name} close did not cancel consent before dismissal`);
  }
  await popup.querySelector(".narration-popup-close").dispatch("click");
  assert(!popup.open && !popup.hasAttribute("open"), `Narration ${name} close button did not call close`);
};
const assertPopupChrome = () => {
  const dialog = elements.modal.querySelector(".narration-studio-dialog");
  const chrome = dialog.querySelector(".narration-compare-chrome");
  const compare = chrome.parentNode;
  const head = chrome.children.find((child) => child.classList.contains("narration-compare-head"));
  const bar = chrome.querySelector(".narration-panel-bar");
  const editor = compare.querySelector(".narration-editor");
  const playback = dialog.querySelector(".narration-playback");
  assert(dialog.tagName === "DETAILS" && dialog.open, "Outer narration details/dialog section must remain expanded");
  assert(head && head.parentNode === chrome && head.querySelector("#narration-compare-title"), "Compare heading must remain a direct chrome child");
  assert(bar.parentNode === chrome && editor.parentNode === compare, "Panel bar must be in chrome and editor below it");
  assert(chrome.children.indexOf(head) < chrome.children.indexOf(bar), "Compare head must precede the panel bar");
  assert(compare.children.indexOf(chrome) < compare.children.indexOf(editor), "Editor must follow the compare chrome");
  assert(JSON.stringify(bar.querySelectorAll("button").map((button) => button.getAttribute("data-narration-panel"))) === JSON.stringify(["controls", "review", "settings"]), "Panel triggers must be Controls, Review, Settings in order");
  assert(JSON.stringify(bar.querySelectorAll("button").map((button) => button.getAttribute("aria-label"))) === JSON.stringify(["Studio controls", "Takes and transcripts", "Project settings & AI narration"]), "Panel trigger accessible names changed");
  assert(playback.parentNode === compare && compare.children.indexOf(playback) > compare.children.indexOf(editor), "Playback must be below the editor");
  const transport = playback.querySelector(".narration-transport");
  assert(transport, "Playback transport wrapper is missing");
  for (const selector of ["play", "previous", "next", "restart"]) assert(transport.querySelector(`[data-narration-${selector}]`), `Transport lost data-narration-${selector}`);
  assert(transport.querySelector(".narration-track-stop"), "Transport lost its Stop action");
  for (const selector of ["save", "seek", "time", "position"]) assert(playback.querySelector(`[data-narration-${selector}]`), `Playback lost data-narration-${selector}`);
  assert(!dialog.querySelector(".narration-disclosure-footer, .narration-compare-primary, .narration-compare-main"), "Old footer or compare-primary/main layout remains");
  const content = dialog.querySelector(".narration-dialog-content");
  for (const name of ["controls", "review", "settings"]) {
    const popup = narrationPopup(name);
    assert(popup && popup.classList.contains(narrationPopupClass[name]), `Narration ${name} popup class is incorrect`);
    assert(popup.parentNode === content && !popup.open, `Narration ${name} popup must be a closed direct dialog-content child`);
    assert(popup.querySelector(".narration-popup-close") && popup.querySelector(".narration-popup-body"), `Narration ${name} popup chrome is incomplete`);
  }
  assert(narrationPopup("controls").querySelector(".narration-popup-body [data-narration-workspace-brief]"), "Workspace brief must be in Controls");
  assert(narrationPopup("controls").querySelector(".narration-popup-body .narration-translation-panel"), "Translation panel must be in Controls");
  assert(narrationPopup("settings").querySelector(".narration-popup-body .narration-modal-toolbar"), "Settings must retain the modal toolbar");
  assert(narrationPopup("settings").querySelector(".narration-popup-body .narration-record-body [data-narration-generate-batch]"), "Settings must retain paid generation controls");
  assertSharedTranslationState("Initial popup layout", "controls");
};
const assertSharedTranslationState = (phase, expectedPopup) => {
  const hosts = elements.modal.querySelectorAll("[data-narration-translation-state]");
  assert(hosts.length === 1, `${phase}: Expected exactly one shared translation-state host`);
  assert(hosts[0].parentNode === narrationPopup(expectedPopup).querySelector(".narration-popup-body"), `${phase}: Translation state moved out of ${expectedPopup}`);
};
const assertTranslationControls = (phase, popup = narrationPopup("controls")) => {
  assert(popup.open, `${phase}: Studio controls popup is not open`);
  const body = popup.querySelector(".narration-popup-body");
  const panel = body.querySelector(".narration-translation-panel");
  const heading = panel.querySelector(".narration-translation-heading");
  const toolbar = panel.querySelector(".narration-translation-toolbar");
  const fields = toolbar.querySelector(".narration-translation-fields");
  const actions = toolbar.querySelector(".narration-translation-actions");
  assert(heading.parentNode === panel && toolbar.parentNode === panel && heading !== toolbar, `${phase}: Heading/help and controls are not separate rows`);
  assert(heading.querySelector("h3") && heading.querySelector(".narration-translation-help"), `${phase}: Translation heading or help is missing`);
  assert(fields.parentNode === toolbar && actions.parentNode === toolbar && fields !== actions, `${phase}: Selectors and actions are not separate rows`);
  assert(fields.querySelector('[aria-label="A6 translation model"]').parentNode.parentNode === fields, `${phase}: Model selector left the fields row`);
  assert(fields.querySelector(".st-language-input").parentNode.parentNode === fields, `${phase}: Target selector left the fields row`);
  assert(actions.querySelector("[data-narration-translate]").parentNode === actions && actions.querySelector("[data-narration-refresh-models]").parentNode === actions, `${phase}: Translate and Refresh are not grouped in one actions row`);
  for (const selector of ['[aria-label="A6 translation model"]', ".st-language-input", "[data-narration-translate]", "[data-narration-refresh-models]"]) assert(body.querySelector(selector), `${phase}: Accessible translation control ${selector} is missing`);
  assertSharedTranslationState(phase, "controls");
};
const popupRule = cssRule(".narration-popup");
assert(/width:\s*min\([^;]*calc\(100vw\s*-\s*24px\)\)/.test(popupRule) && /position:\s*fixed/.test(popupRule) && /overflow:\s*hidden/.test(popupRule), "Narration dropdowns are not bounded to the viewport");
const popupBodyRule = cssRule(".narration-popup-body");
assert(/overflow:\s*auto/.test(popupBodyRule) && /overscroll-behavior:\s*contain/.test(popupBodyRule), "Narration popup body cannot scroll within its dialog");
const panelBarRule = cssRule(".narration-panel-bar");
assert(/display:\s*flex/.test(panelBarRule), "Narration panel triggers do not form a row");
const desktopPlaybackCSS = studioCSS.match(/@media \(min-width: 900px\)\s*\{([\s\S]*?)\n\}/);
assert(desktopPlaybackCSS, "Desktop narration playback layout is missing");
const playbackRule = cssRule(".narration-playback", desktopPlaybackCSS[1]);
assert(/grid-template-columns:\s*auto minmax\(0,\s*1fr\) auto auto/.test(playbackRule), "Desktop playback does not give seek the longer flexible column");
assert(/grid-template-areas:\s*"transport seek time save"/.test(playbackRule), "Desktop playback transport, seek, time, and save are out of order");
const workspaceRule = cssRule(".narration-workspace");
const compareRule = cssRule(".narration-compare");
const editorRule = cssRule(".narration-editor");
const tableRule = cssRule(".narration-script-list");
assert(/display:\s*flex/.test(workspaceRule) && /flex-direction:\s*column/.test(workspaceRule) && /min-height:\s*0/.test(workspaceRule) && /overflow:\s*hidden/.test(workspaceRule), "Workspace cannot shrink around the popup layout");
assert(/flex:\s*1 1 auto/.test(compareRule) && /min-width:\s*0/.test(compareRule) && /min-height:\s*0/.test(compareRule), "Editor compare region is not bounded");
assert(/flex:\s*1 1 auto/.test(editorRule) && /min-height:\s*0/.test(editorRule), "Editor is not bounded during translation updates");
assert(/flex:\s*1 1 auto/.test(tableRule) && /min-height:\s*0/.test(tableRule) && /overflow-y:\s*auto/.test(tableRule), "Narration table does not scroll independently");
const proposalApprovalButton = () => elements.view.querySelector(".studio-decision")?.querySelectorAll("button").find((button) => button.textContent === "Approve proposal");
const approvalButton = () => {
  const button = proposalApprovalButton();
  assert(button, "Expected proposal approval action is missing");
  return button;
};
const changesButton = () => elements.view.querySelector(".studio-decision").querySelectorAll("button").find((button) => button.textContent === "Request changes");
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
const productionLanguage = elements.modal.querySelectorAll("select").find((node) => node.getAttribute("aria-label") === "Target language");
assert(productionLanguage && !productionLanguage.disabled && productionLanguage.value === "si", "New production sessions must default to canonical Sinhala without a saved target language");
assert(productionLanguage.textContent === "Sinhala" && !productionLanguage.textContent.includes("si"), "Target language must display Sinhala instead of raw si");
assert(api.getState().narration.target_language === "", "Sinhala session default must not mutate the saved narration");
const translationModelPicker = elements.modal.querySelector('[aria-label="A6 translation model"]');
assert(translationModelPicker && translationModelPicker.value === "test-model", "Live A6 model catalog did not populate the visible model selector");
const refreshModelsButton = elements.modal.querySelector("[data-narration-refresh-models]");
assert(refreshModelsButton, "Refresh models control is missing");
const modelRequestsBeforeRefresh = requests.filter((request) => String(request.url).includes("/narration/translation-models")).length;
await refreshModelsButton.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(requests.filter((request) => String(request.url).includes("/narration/translation-models?refresh=true")).length === 1, "Refresh models did not bypass the loaded catalog");
assert(requests.filter((request) => String(request.url).includes("/narration/translation-models")).length === modelRequestsBeforeRefresh + 1, "Refresh models made duplicate catalog requests");
translationModelPicker.value = "second-model";
await translationModelPicker.dispatch("change");
assert(api.getState().selectedNarrationTranslationModel === "second-model", "Model selector did not update the next translation model");
translationModelPicker.value = "test-model";
await translationModelPicker.dispatch("change");
assert(elements.modal.querySelector("#narration-compare-title").textContent === "English / Sinhala lines", "Compose-style bilingual heading is missing");
assert(elements.modal.querySelector("[data-narration-translate]"), "One-click production translation action is missing");
assert(elements.modal.querySelector(".narration-studio-heading h2").textContent === "Local narration", "Local narration header is missing");
assertPopupChrome();
assert(narrationPanelButton("review").getAttribute("aria-label") === "Takes and transcripts", "Takes popup label must match the reference");
assert(narrationPopup("review").querySelector("[data-narration-summary]").textContent === "No generated lines yet.", "Empty takes summary must match the reference");
assert(narrationPopup("review").querySelector("[data-narration-summary]").classList.contains("narration-sr-only"), "Review summary must remain screen-reader-only");
assert(narrationPopup("settings").querySelector(".narration-record-body h4").textContent === "AI narration", "AI narration settings label is missing");
assert(narrationPopup("settings").querySelector(".narration-record-summary").getAttribute("role") === "status", "AI narration status must be exposed separately");
assert(elements.modal.querySelector(".narration-project-count").getAttribute("data-state") === "ready" && elements.modal.querySelector(".narration-project-count").textContent === "1 project", "Project status must reflect the loaded project");
assert(narrationPopup("settings").querySelector(".narration-project-name").textContent === "film", "Project settings must display the canonical project ID");
assert(!elements.modal.querySelector("[data-narration-save]").classList.contains("primary"), "Idle Save lines must not use enabled primary styling");
assert(elements.modal.querySelector("[data-narration-compare-status]").classList.contains("narration-sr-only"), "Compose count/duration status must be screen-reader-only like the reference");
assert(elements.modal.querySelector("[data-narration-compare-status]").textContent.includes("1 line · ~"), "Compose line count and estimated duration status is missing");
await openNarrationPopup("controls");
assertTranslationControls("Initial Controls popup");
await closeNarrationPopup("controls");
await openNarrationPopup("review");
assert(narrationPopup("review").open && !narrationPopup("controls").open && !narrationPopup("settings").open, "Opening Review did not dismiss the other popup");
await closeNarrationPopup("review");
await openNarrationPopup("settings");
assertSharedTranslationState("Settings popup", "controls");
await closeNarrationPopup("settings");
await openNarrationPopup("controls");
assert(document.body.style.overflow === "hidden" && api.getState().narrationBodyOverflow === "", "Opening narration did not preserve the original body overflow");
await api.openNarrationStudio();
assert(api.getState().narrationBodyOverflow === "", "Rerendering narration overwrote the saved body overflow");
api.closeNarrationStudio();
assert(document.body.style.overflow === "" && !api.getState().narrationStudioOpen, "Closing narration did not restore body scrolling");
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const workbenchButtons = elements.modal.querySelectorAll("button").map((button) => button.textContent);
assert(!workbenchButtons.some((label) => /save.*translation/i.test(label)), "Source-audio workbench exposes production translation save");
assert(JSON.stringify(api.getState().narration) === narrationBeforeTranslation, "Opening production workbench after reading preview mutated narration");
assert(api.getState().selectedNarrationVoiceId === "", "Backend default voice was silently selected without canonical approval");
assert(elements.modal.querySelector("[data-narration-voice-status]").textContent.includes("No canonical AI33 voice"), "Missing canonical voice is not visible");
const setupVoicePicker = elements.modal.querySelector(".narration-voice-select");
const saveCanonicalVoice = elements.modal.querySelector("[data-narration-save-voice]");
const translateProduction = elements.modal.querySelector("[data-narration-translate]");
const generateProduction = elements.modal.querySelector("[data-narration-generate-batch]");
assert(saveCanonicalVoice.disabled && !translateProduction.disabled, "Sinhala default and live model did not enable Translate while voice save correctly stayed disabled");
setupVoicePicker.value = "clone_123";
await setupVoicePicker.dispatch("change");
productionLanguage.value = "si";
await productionLanguage.dispatch("change");
await new Promise((resolve) => setImmediate(resolve));
assert(!saveCanonicalVoice.disabled, "Selecting a live voice did not enable Save canonical voice");
assert(!elements.modal.querySelector("[data-narration-translate]").disabled, "Sinhala target and live model did not enable Translate");
assert(!generateProduction.disabled, "Setup edits incorrectly disabled Generate before its click-time prerequisite guidance");
audioLanguage.value = "translation";
await audioLanguage.dispatch("change");
await new Promise((resolve) => setImmediate(resolve));
assert(!elements.modal.querySelector("[data-narration-generate-batch]").disabled, "Translated-audio setup with a target language incorrectly disabled Generate");
api.setNarrationAudioLanguage("source");
await api.openNarrationStudio();
const resetSetupVoicePicker = elements.modal.querySelector(".narration-voice-select");
const resetProductionLanguage = elements.modal.querySelector(".st-language-input");
resetSetupVoicePicker.value = "";
resetProductionLanguage.value = "si";
await resetSetupVoicePicker.dispatch("change");
await resetProductionLanguage.dispatch("change");
assert(api.getState().selectedNarrationVoiceId === "", "Setup regression leaked a selected voice into later fixtures");
assert(api.getState().narrationDraft.targetLanguage === "si", "Setup regression did not restore the Sinhala session default");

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
api.applyNarration({ ...narrationFixture, voice_selection: { provider: "ai33", voice_id: "", voice_name: "Batter One", stale: true, stale_reason: "Legacy name has no exact catalog ID" } });
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
assert(api.getState().selectedNarrationVoiceId === "", "Stale Batter One silently selected a default replacement");
assert(elements.modal.querySelector("[data-narration-voice-status]").textContent.includes("Batter One"), "Legacy Batter One stale state is not visible");
const stalePaidRequests = requests.length;
await api.generateVoiceBatch({ lineId: "s01-l001" });
assert(requests.length === stalePaidRequests, "Stale voice reached paid generation");

mockNarrationResponse = (url, options) => {
  if (String(url).endsWith("/narration/voice") && options.method === "PUT") {
    const body = JSON.parse(options.body);
    return { ...api.getState().narration, artifact_digest: "f".repeat(64), voice_selection: { provider: "ai33", voice_id: body.voice_id, voice_name: body.voice_name, stale: false } };
  }
  return null;
};
api.applyNarration(narrationFixture);
api.setSelectedNarrationVoice("clone_456");
await openNarrationPopup("settings");
await api.saveSelectedNarrationVoice();
assert(elements.modal.querySelector('[data-narration-voice-consent="voice"]'), "Canonical voice save did not open inline consent");
assert(narrationPopup("settings").open, "Canonical voice consent did not auto-open Settings");
assertSharedTranslationState("Canonical voice consent", "settings");
assert(requests.filter((request) => String(request.url).endsWith("/narration/voice")).length === 0, "Canonical voice changed before explicit inline consent");
await elements.modal.querySelector("[data-narration-confirm-voice]").dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
mockNarrationResponse = null;
const voiceSave = requests.find((request) => String(request.url).endsWith("/narration/voice"));
assert(voiceSave && JSON.parse(voiceSave.options.body).voice_id === "clone_456" && JSON.parse(voiceSave.options.body).voice_name === "Aaron Ralby", "Canonical voice save did not persist exact catalog identity");
assert(api.getState().narration.voice_selection.voice_id === "clone_456", "Saved canonical voice was not applied");

const workbenchPanel = elements.modal.querySelector(".narration-studio-dialog");
const workbenchTargetCell = elements.modal.querySelector('[data-line-id="s01-l001"] [data-line-field="target"]');
const draftBeforeConsent = JSON.stringify(api.getState().narrationDraft);
const confirmationsBeforeTranslation = context.confirmations.length;
const translationRequestsBeforeConsent = requests.filter((request) => String(request.url).endsWith("/narration/translate")).length;
await elements.modal.querySelector("[data-narration-translate]").dispatch("click");
let consentPanel = elements.modal.querySelector("[data-narration-translation-consent]");
assert(consentPanel, "Translate did not open the in-page consent panel");
assert(narrationPopup("controls").open && consentPanel.closest(".narration-popup") === narrationPopup("controls"), "Translate consent did not auto-open Controls");
assertSharedTranslationState("Translation consent", "controls");
assert(consentPanel.textContent.includes("Send 2 English production narration lines to A6"), "Consent panel omitted the line count and operation");
assert(consentPanel.querySelector("[data-translation-consent-provider]").textContent === "A6", "Consent panel omitted the provider");
assert(consentPanel.querySelector("[data-translation-consent-model]").textContent === "A6 Test Model (test-model)", "Consent panel omitted the exact model identity");
assert(consentPanel.querySelector("[data-translation-consent-revision]").textContent === api.getState().narrationDraft.digest, "Consent panel omitted the narration revision");
assert(consentPanel.querySelector("[data-translation-consent-cost]").textContent.includes("unquoted; account pricing applies"), "Consent panel omitted the cost acknowledgement");
assert(requests.filter((request) => String(request.url).endsWith("/narration/translate")).length === translationRequestsBeforeConsent, "Translation started before explicit in-page consent");
assert(context.confirmations.length === confirmationsBeforeTranslation && context.alerts.length === 0, "Production translation opened a native confirm or alert");
assert(api.getState().narrationStudioOpen && elements.modal.querySelector(".narration-studio-dialog") === workbenchPanel, "Consent replaced or closed the Narration workbench");
assert(elements.modal.querySelector("[data-narration-translate]").disabled && elements.modal.querySelector('[aria-label="A6 translation model"]').disabled, "Consent did not disable translation controls");
assert(workbenchTargetCell.getAttribute("contenteditable") === "false", "Consent left target cells editable");
await elements.modal.querySelector("[data-narration-cancel-translation]").dispatch("click");
assert(!elements.modal.querySelector("[data-narration-translation-consent]"), "Cancel did not close only the consent panel");
assert(narrationPopup("controls").open, "Cancel dismissed the Controls popup instead of only consent");
assertSharedTranslationState("Cancelled translation consent", "controls");
assert(JSON.stringify(api.getState().narrationDraft) === draftBeforeConsent, "Cancel changed the narration draft");
assert(api.getState().narrationStudioOpen && elements.modal.querySelector(".narration-studio-dialog") === workbenchPanel, "Cancel closed or replaced the Narration workbench");
assert(!elements.modal.querySelector("[data-narration-translate]").disabled && workbenchTargetCell.getAttribute("contenteditable") === "true", "Cancel did not restore Studio controls");
assert(requests.filter((request) => String(request.url).endsWith("/narration/translate")).length === translationRequestsBeforeConsent, "Cancel sent a paid translation request");
workbenchTargetCell.textContent = "Unsaved human translation";
await workbenchTargetCell.dispatch("input");
assert(api.getState().narrationDirty, "Dirty-draft fixture did not mark narration unsaved");
await elements.modal.querySelector("[data-narration-translate]").dispatch("click");
consentPanel = elements.modal.querySelector("[data-narration-translation-consent]");
assert(consentPanel.textContent.includes("This replaces unsaved target cells"), "Dirty-draft consent omitted the replacement warning");
await elements.modal.querySelector("[data-narration-cancel-translation]").dispatch("click");
assert(api.getState().narrationDraft.texts["s01-l001"] === "Unsaved human translation" && api.getState().narrationDirty, "Dirty-draft cancel discarded or cleaned the human edit");
assert(requests.filter((request) => String(request.url).endsWith("/narration/translate")).length === translationRequestsBeforeConsent, "Dirty-draft cancel sent a paid request");
workbenchTargetCell.textContent = narrationFixture.lines[0].translated_text;
await workbenchTargetCell.dispatch("input");
assert(!api.getState().narrationDirty, "Dirty-draft fixture did not restore the clean baseline");

await elements.modal.querySelector("[data-narration-translate]").dispatch("click");
const modalQuerySelectorAll = elements.modal.querySelectorAll;
elements.modal.querySelectorAll = function (selector) {
  const matches = modalQuerySelectorAll.call(this, selector);
  if (selector !== ".narration-line-card[data-line-id]") return matches;
  return Object.assign(matches, { find: undefined });
};
const translationRequestsBeforeConfirm = requests.filter((request) => String(request.url).endsWith("/narration/translate")).length;
let releaseTranslation;
mockTranslationGate = new Promise((resolve) => { releaseTranslation = resolve; });
await openNarrationPopup("controls");
assertTranslationControls("Open controls before translation");
const translationConfirmation = elements.modal.querySelector("[data-narration-confirm-translation]").dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assertTranslationControls("Busy translation");
assert(requests.filter((request) => String(request.url).endsWith("/narration/translate")).length === translationRequestsBeforeConfirm + 1, "Confirm did not start exactly one translation request with a browser NodeList");
assert(api.getState().narrationTranslationBusy, "Confirm did not enter the translation busy state");
assert(elements.modal.querySelector("[data-narration-translation-progress]").textContent === "Translating 2 lines with A6 Test Model…", "Visible translating status is missing or inaccurate");
assert(api.getState().narrationStudioOpen && elements.modal.querySelector(".narration-studio-dialog") === workbenchPanel, "Busy translation closed or replaced the Narration workbench");
assert(elements.modal.querySelector('[data-line-id="s01-l001"] [data-line-field="target"]') === workbenchTargetCell, "Busy translation replaced the Narration editor");
assert(elements.modal.querySelector("[data-narration-translate]").disabled && elements.modal.querySelector("[data-narration-save]").disabled, "Busy translation left relevant controls enabled");
assert(workbenchTargetCell.getAttribute("contenteditable") === "false", "Busy translation left target cells editable");
assert(context.confirmations.length === confirmationsBeforeTranslation && context.alerts.length === 0, "Confirm translation opened a native popup");
const translationRequest = requests.find((request) => String(request.url).endsWith("/narration/translate"));
const translationBody = JSON.parse(translationRequest.options.body);
assert(translationRequest && translationBody.paid_translation_consent.confirmed === true, "A6 production translation lacked explicit paid consent");
assert(translationBody.model === "test-model" && translationBody.paid_translation_consent.model === "test-model", "A6 POST or explicit consent omitted the selected model");
releaseTranslation();
await translationConfirmation;
mockTranslationGate = null;
elements.modal.querySelectorAll = modalQuerySelectorAll;
await new Promise((resolve) => setImmediate(resolve));
assertTranslationControls("Completed translation");
assert(!api.getState().narrationTranslationError, `Confirm raised a translation error with a browser NodeList: ${api.getState().narrationTranslationError}`);
assert(!api.getState().narrationTranslationBusy, "Successful translation did not clear busy state");
assert(elements.modal.querySelector("[data-narration-translation-success]").textContent === "Translation complete — review every line, then Save lines", "Visible translation completion/review status is missing");
assert(api.getState().narrationStudioOpen && elements.modal.querySelector(".narration-studio-dialog") === workbenchPanel, "Success closed or replaced the Narration workbench");
assert(elements.modal.querySelector('[data-line-id="s01-l001"] [data-line-field="target"]') === workbenchTargetCell && workbenchTargetCell.textContent.includes("A6 s01-l001"), "Success did not render the result into the existing editable cells");
assert(workbenchTargetCell.getAttribute("contenteditable") === "true", "Successful translation result is not editable");
assert(api.getState().narrationDirty && !elements.modal.querySelector("[data-narration-save]").disabled, "Successful translation did not mark dirty and enable Save lines");
assert(context.confirmations.length === confirmationsBeforeTranslation && context.alerts.length === 0, "Translation completion opened a native popup");
assert(api.getState().narrationDraft.translationProvenance.model === "test-model", "Unsaved A6 draft lost its model provenance");
const provenanceModelPicker = elements.modal.querySelector('[aria-label="A6 translation model"]');
provenanceModelPicker.value = "second-model";
await provenanceModelPicker.dispatch("change");
const requestsBeforeMismatchedSave = requests.filter((request) => request.options.method === "PUT" && String(request.url).match(/\/narration$/)).length;
await api.saveNarration();
await new Promise((resolve) => setImmediate(resolve));
assert(requests.filter((request) => request.options.method === "PUT" && String(request.url).match(/\/narration$/)).length === requestsBeforeMismatchedSave, "Changed model allowed a narration save with stale A6 provenance");
assert(api.getState().narrationDraft.translationProvenance === null, "Mismatched model provenance was not invalidated at save");
provenanceModelPicker.value = "test-model";
await provenanceModelPicker.dispatch("change");
api.getState().narrationDraft.translationProvenance = { provider: "a6", model: "test-model", sourceDigest: api.getState().narrationDraft.digest, targetLanguage: "si", generatedTexts: { "s01-l001": "A6 s01-l001", "s01-l002": "A6 s01-l002" }, generatedTextHashes: { "s01-l001": "a".repeat(64), "s01-l002": "a".repeat(64) } };
assert(api.getState().narrationAudioLanguage === "translation" && api.getState().narrationDraft.texts["s01-l002"] === "A6 s01-l002", "A6 result did not populate editable production cells");
assert(api.getState().narrationDirty, "A6 draft was incorrectly treated as saved production translation");
await api.openNarrationStudio();
assert(elements.modal.querySelector("[data-narration-translation-provenance]").textContent.includes("test-model"), "Visible draft provenance omitted the A6 model");
mockNarrationResponse = (url, options) => {
  if (String(url).match(/\/narration$/) && options.method === "PUT") return { ...api.getState().narration, translation_provenance: JSON.parse(options.body).translation_provenance };
  return null;
};
await api.saveNarration();
await new Promise((resolve) => setImmediate(resolve));
mockNarrationResponse = null;
const narrationSave = requests.find((request) => request.options.method === "PUT" && String(request.url).match(/\/narration$/));
assert(narrationSave && JSON.parse(narrationSave.options.body).translation_provenance.model === "test-model", "Saved translation provenance omitted the selected A6 model");
assert(api.getState().narration.translation_provenance.model === "test-model", "Saved model provenance was not applied to narration state");
await new Promise((resolve) => setImmediate(resolve));
assert(elements.modal.querySelectorAll(".narration-line-card")[0].querySelector('[data-line-field="target"]').getAttribute("contenteditable") === "true", "A6 production cells are not editable");

const errorWorkbench = elements.modal.querySelector(".narration-studio-dialog");
const errorDraft = JSON.stringify(api.getState().narrationDraft);
const errorConfirmations = context.confirmations.length;
const errorRequests = requests.filter((request) => String(request.url).endsWith("/narration/translate")).length;
mockTranslationError = "mock provider unavailable";
await elements.modal.querySelector("[data-narration-translate]").dispatch("click");
await elements.modal.querySelector("[data-narration-confirm-translation]").dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(!api.getState().narrationTranslationBusy, "Failed translation did not clear busy state");
assert(api.getState().narrationStudioOpen && elements.modal.querySelector(".narration-studio-dialog") === errorWorkbench, "Translation error closed or replaced the Narration workbench");
const translationError = elements.modal.querySelector("[data-narration-translation-error]");
assert(translationError && translationError.textContent.includes("Translation failed — mock provider unavailable"), "Translation error is not visible inline");
assert(translationError.querySelector("[data-narration-retry-translation]"), "Inline translation error has no retry action");
assert(!elements.modal.querySelector("[data-narration-translate]").disabled, "Translation error did not restore Translate for retry");
assert(JSON.stringify(api.getState().narrationDraft) === errorDraft, "Failed translation changed the narration draft");
assert(context.confirmations.length === errorConfirmations && context.alerts.length === 0, "Translation error opened a native popup");
mockTranslationError = null;
await translationError.querySelector("[data-narration-retry-translation]").dispatch("click");
assert(elements.modal.querySelector("[data-narration-translation-consent]"), "Retry did not require fresh explicit consent");
assert(requests.filter((request) => String(request.url).endsWith("/narration/translate")).length === errorRequests + 1, "Retry sent a request before fresh consent");
await elements.modal.querySelector("[data-narration-confirm-translation]").dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(requests.filter((request) => String(request.url).endsWith("/narration/translate")).length === errorRequests + 2, "Confirmed retry did not send exactly one mocked request");
assert(!api.getState().narrationTranslationBusy && !elements.modal.querySelector("[data-narration-translation-error]"), "Successful retry retained busy/error state");
assert(elements.modal.querySelector("[data-narration-translation-success]"), "Successful retry did not show completion status");
assert(api.getState().narrationStudioOpen && elements.modal.querySelector(".narration-studio-dialog") === errorWorkbench, "Retry closed or replaced the Narration workbench");
assert(context.confirmations.length === errorConfirmations && context.alerts.length === 0, "Translation retry opened a native popup");
await elements.modal.querySelector("[data-narration-translate]").dispatch("click");
await elements.modal.querySelector("[data-narration-cancel-translation]").dispatch("click");
assert(elements.modal.querySelector("[data-narration-translation-success]").textContent === "Translation complete — review every line, then Save lines", "Cancel did not restore the prior Studio status unchanged");
assert(!elements.modal.querySelector("[data-narration-translation-consent]") && api.getState().narrationStudioOpen, "Second cancel did not preserve the open Studio");

api.setNarrationAudioLanguage("source");
api.applyNarration(narrationFixture);
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
let rows = elements.modal.querySelectorAll(".narration-line-card");
assert(rows.length === 2, "Narration workspace did not render every fixed line");
assert(rows[0].querySelector('[data-line-field="source"]').getAttribute("aria-readonly") === "true", "Canonical source line is editable");
assert(elements.modal.querySelector(".narration-rerecord").textContent === "Regenerate", "Existing take row lacks the Regenerate action");
assert(rows[0].querySelector('[data-line-field="target"]').getAttribute("aria-readonly") === "false", "Target line is not editable while source audio is selected");
assert(elements.modal.textContent.includes("English / Sinhala lines"), "Named English/Sinhala language headers are missing");
assert(elements.modal.querySelector('[data-narration-detailed-summary]').textContent.includes("2 lines · 1 takes · 1 playable · 1 transcribed · 2 need attention"), "Aggregate takes/transcripts/attention summary is inaccurate");
const reviewPopup = await openNarrationPopup("review");
const reviewSummary = reviewPopup.querySelector("[data-narration-summary]");
assert(reviewSummary.textContent === "1 line · 1 playable · 1 transcribed · 2 need attention.", "Generated-line summary differs from the reference");
assert(reviewSummary.classList.contains("narration-sr-only") && !reviewSummary.hidden, "Review popup must retain its screen-reader-only summary");
assert(reviewPopup.querySelector('[data-review-line-id="s01-l001"]').textContent.includes("review transcript"), "Unreviewed ASR is not an attention item in Takes and transcripts");
assert(elements.modal.querySelector('[data-review-line-id="s01-l002"]').textContent.includes("no source take"), "Missing source take is not visible in Takes and transcripts");
assert(rows[0].textContent.includes("2.00 s"), "Take duration is not visible");
assert(rows[0].querySelector(".narration-line-duration").textContent === "2.00 s " && rows[0].querySelector(".narration-line-status").textContent === "Needs transcript review", "Unreviewed generated row metadata does not request transcript review");
assert(rows[1].querySelector(".narration-line-duration").textContent === "— " && rows[1].querySelector(".narration-line-status").textContent === "Not generated", "Empty row metadata differs from the reference");
assert(["Play", "Previous line", "Next line", "Restart", "Stop"].every((label) => elements.modal.querySelectorAll("button").some((button) => button.textContent === label)), "Global transport controls are incomplete");
const playback = elements.modal.querySelector(".narration-playback");
const playbackEditor = elements.modal.querySelector(".narration-editor");
assert(playback.parentNode === playbackEditor.parentNode && playback.parentNode.children.indexOf(playback) > playback.parentNode.children.indexOf(playbackEditor), "Playback toolbar must follow the editor outside Studio popups");
assert(elements.modal.querySelector(".narration-editor-head").textContent.includes("Generated Audio"), "Generated Audio column heading is missing");
assert(rows[0].querySelector(".narration-line-play").getAttribute("aria-label") === "Play line 01", "Row Play label differs from the reference");
assert(rows[0].querySelector(".narration-rerecord").getAttribute("aria-label") === "Regenerate AI narration for line 01", "Row Regenerate label differs from the reference");
await closeNarrationPopup("review");

const playbackNarration = structuredClone(narrationFixture);
playbackNarration.lines[1].takes = [{
  take_id: "second-source-take", selected: true, media_path: "narration_takes/second-source.mp3",
  duration_seconds: 3, language: "en", transcript: null,
  provenance: { generation_language: "source" },
}];
playbackNarration.lines[1].selected_take_id = "second-source-take";
api.applyNarration(playbackNarration, { preserveDraft: false });
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const playbackRows = elements.modal.querySelectorAll(".narration-line-card");
const firstRowPlay = playbackRows[0].querySelector(".narration-line-play");
const playbackRequestCount = requests.length;
const playbackMutationCount = requests.filter((request) => ["POST", "PUT", "PATCH", "DELETE"].includes(request.options.method)).length;
const playbackConfirmationCount = context.confirmations.length;
await firstRowPlay.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(firstRowPlay.getAttribute("aria-label") === "Pause line 01" && firstRowPlay.getAttribute("aria-pressed") === "true", "Row Play did not expose its active Pause state");
assert(playbackRows[0].classList.contains("is-speaking"), "Row Play did not highlight the active line");
assert(!api.getState().narrationTrackActive && api.getState().narrationTrackIndex === -1, "Single-row preview incorrectly started full-track mode");
assert(requests.length === playbackRequestCount + 1 && requests.at(-1).options.method === undefined, "Row Play made unexpected generation or persistence requests");
assert(context.confirmations.length === playbackConfirmationCount && !elements.modal.querySelector("[data-narration-voice-consent], [data-narration-translation-consent]"), "Row Play opened generation consent");
await firstRowPlay.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(firstRowPlay.getAttribute("aria-label") === "Play line 01" && firstRowPlay.getAttribute("aria-pressed") === "false", "Row Pause did not restore Play state");
assert(audioInstances.at(-1).paused, "Row Pause did not pause audio");
assert(playbackRows[0].classList.contains("is-speaking"), "Paused line lost its current-line highlight");
const toolbarPlay = elements.modal.querySelector("[data-narration-play]");
assert(toolbarPlay.getAttribute("aria-label") === "Play narration" && toolbarPlay.textContent === "Play", "Paused preview left toolbar in Pause state");
await toolbarPlay.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(!api.getState().narrationTrackActive && api.getState().narrationTrackIndex === -1, "Toolbar Play incorrectly converted a paused row preview to full-track mode");
assert(toolbarPlay.getAttribute("aria-label") === "Pause narration" && toolbarPlay.textContent === "Pause", "Toolbar Play did not expose Pause state");
await toolbarPlay.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(audioInstances.at(-1).paused && toolbarPlay.getAttribute("aria-label") === "Play narration", "Toolbar Pause did not pause the full track");
await toolbarPlay.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(!audioInstances.at(-1).paused && !api.getState().narrationTrackActive, "Toolbar Play did not resume the paused line preview");
const nextLine = elements.modal.querySelector("[data-narration-next]");
await nextLine.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(api.getState().activeNarrationLine === "s01-l002" && api.getState().narrationTrackIndex === 1, "Next did not move to the next line boundary");
assert(playbackRows[1].classList.contains("is-speaking") && !playbackRows[0].classList.contains("is-speaking"), "Active line highlight did not follow Next");
assert(playbackRows[1].querySelector(".narration-line-play").getAttribute("aria-label") === "Pause line 02", "Next did not update the new row Pause state");
assert(playbackRows[1].querySelectorAll(".is-word-active").length === 0, "Transcript-less line falsely highlighted a word");
const previousLine = elements.modal.querySelector("[data-narration-previous]");
await previousLine.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(api.getState().activeNarrationLine === "s01-l001" && api.getState().narrationTrackIndex === 0, "Previous did not move to the prior line boundary");
api.setPlayerTime(1.6);
await previousLine.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(api.getState().activeNarrationLine === "s01-l001" && audioInstances.at(-1).currentTime === 0, "Previous did not restart the current line after the reference threshold");
api.setPlayerTime(1.2);
await elements.modal.querySelector("[data-narration-restart]").dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(api.getState().activeNarrationLine === "s01-l001" && api.getState().narrationTrackIndex === 0 && audioInstances.at(-1).currentTime === 0, "Restart did not return to the first line boundary");
assert(requests.filter((request) => ["POST", "PUT", "PATCH", "DELETE"].includes(request.options.method)).length === playbackMutationCount, "Playback controls triggered generation or project mutation");
elements.modal.querySelector(".narration-track-stop").dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(audioInstances.at(-1).paused && playbackRows.every((row) => !row.classList.contains("is-speaking")), "Stop did not clear playback and active-line highlighting");

api.applyNarration(narrationFixture, { preserveDraft: false });
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
rows = elements.modal.querySelectorAll(".narration-line-card");

const playButton = elements.modal.querySelector("[data-narration-play]");
await playButton.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
let playerState = api.getState();
assert(playerState.activeNarrationTakeId === "source-take" && playerState.narrationTrackActive, "Global Play did not start the selected source take");
assert(audioInstances.length === 1 && audioInstances[0].paused === false, "Playable take did not use the audio element");
await playButton.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(audioInstances[0].paused && playButton.getAttribute("aria-label") === "Play narration", "Toolbar Pause did not pause the loaded track");
await playButton.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(!audioInstances[0].paused && api.getState().narrationTrackActive && playButton.getAttribute("aria-label") === "Pause narration", "Toolbar Play did not resume the loaded track");
api.setPlayerTime(0.2);
api.syncNarrationPlayback("s01-l001", narrationFixture.lines[0].takes[0]);
const sourceWords = rows[0].querySelector('[data-line-field="source"]').querySelectorAll("[data-word-index]");
const targetWords = rows[0].querySelector('[data-line-field="target"]').querySelectorAll("[data-word-index]");
assert(sourceWords[0].classList.contains("is-word-active") && !sourceWords[1].classList.contains("is-word-active"), "ASR highlight is not bound to the exact current word");
assert(targetWords.every((word) => !word.classList.contains("is-word-active")), "Source ASR proportionally highlighted translated text");
const transcriptWords = elements.modal.querySelector('[data-review-line-id="s01-l001"]').querySelector(".narration-follow").querySelectorAll("[data-word-index]");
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
assert(translationRows[0].querySelector(".narration-line-play").disabled, "Translated-audio mode enabled a source-only row take");
assert(api.getState().narrationTrackLineIds.length === 0, "Translated track incorrectly included source-only takes");
assert(elements.modal.querySelector('[data-review-line-id="s01-l001"]').textContent.includes("no selected translated take"), "Source take incorrectly satisfies translated take status");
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
assert(!elements.modal.querySelector(".narration-line-play").disabled, "Source-audio mode disabled its matching source take");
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
assert(emptyRecord.disabled, "Generate is enabled without required translated text");
api.setNarrationAudioLanguage("source");
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const selectionBeforeSingle = [...api.getState().voiceBatchSelection];
context.confirmResponse = false;
await api.generateVoiceBatch({ lineId: "s01-l001" });
await new Promise((resolve) => setImmediate(resolve));
context.confirmResponse = true;
assert(JSON.stringify([...api.getState().voiceBatchSelection]) === JSON.stringify(selectionBeforeSingle), "Per-line Regenerate changed the global paid batch selection");

mockNarrationResponse = (url, options) => {
  if (String(url).endsWith("/narration/voice") && options.method === "PUT") {
    const body = JSON.parse(options.body);
    return { ...api.getState().narration, voice_selection: { provider: "ai33", voice_id: body.voice_id, voice_name: body.voice_name, stale: false } };
  }
  if (String(url).endsWith("/narration/voice-batch")) return { generated: [] };
  if (String(url).endsWith("/narration")) return api.getState().narration;
  return null;
};
api.setSelectedNarrationVoice("clone_123");
await api.saveSelectedNarrationVoice();
await elements.modal.querySelector("[data-narration-confirm-voice]").dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
context.confirmations = [];
const beforeExactConsent = requests.length;
await elements.modal.querySelector(".narration-rerecord").dispatch("click");
for (let index = 0; index < 12; index += 1) await new Promise((resolve) => setImmediate(resolve));
const planRequest = requests.slice(beforeExactConsent).find((request) => String(request.url).endsWith("/narration/consent-plan"));
assert(planRequest, "Sample generation did not validate an exact plan");
const sampleBatch = requests.slice(beforeExactConsent).find((request) => String(request.url).endsWith("/narration/voice-batch"));
assert(sampleBatch, "Explicit Generate did not proceed to the selected sample");
const sampleBody = JSON.parse(sampleBatch.options.body);
assert(!("confirmed" in sampleBody) && !("authorization_policy" in sampleBody) && sampleBody.consent_scope === "sample" && sampleBody.plan_id === "plan-test", "Generate added a confirmation gate instead of submitting the exact validated sample plan");
assert(sampleBody.lines[0].text === "Hello world" && sampleBody.lines[0].output_path === "narration_takes/s01-l001/take-plan-test.mp3", "Generate omitted exact sample text or output path");
assert(!elements.modal.querySelector("[data-narration-confirm-paid-voice]"), "Generate still requires a second paid confirmation");
assert(elements.modal.querySelectorAll("[data-narration-translation-state]").length === 1, "Direct line Generate duplicated shared translation state");
assert(context.confirmations.length === 0, "Paid sample generation opened a native dialog");
assert(!api.getState().voiceBatchBusy && !api.getState().narrationVoiceConsent, "Completed sample generation left the workbench busy");

const beforeRejectedPlan = requests.length;
mockNarrationResponse = (url, options) => {
  if (String(url).endsWith("/narration/consent-plan")) {
    const body = JSON.parse(options.body);
    return { ...body, plan_id: "plan-test", expires_at: "2030-01-01T00:00:00Z", expected_digest: "f".repeat(64), lines: [{ line_id: body.line_ids[0], take_id: "take-plan-test", text: "Hello world", text_sha256: "a".repeat(64), output_path: "narration_takes/s01-l001/take-plan-test.mp3" }] };
  }
  if (String(url).endsWith("/narration")) return api.getState().narration;
  return null;
};
await elements.modal.querySelector(".narration-rerecord").dispatch("click");
for (let index = 0; index < 12; index += 1) await new Promise((resolve) => setImmediate(resolve));
assert(!requests.slice(beforeRejectedPlan).some((request) => String(request.url).endsWith("/narration/voice-batch")), "Stale plan validation still submitted a generation batch");
assert(api.getState().narrationVoiceError.includes("changed while preparing generation"), "Stale plan validation did not stop with a review error");
assert(!api.getState().voiceBatchBusy && !api.getState().narrationVoiceConsent, "Rejected plan left generation busy or pending confirmation");
mockNarrationResponse = null;

// A fresh page has only the persisted take, not the sample POST response.
{
  const previous = api.getState().narration;
  const selection = api.getState().voiceBatchSelection;
  const oldSelection = [...selection];
  const lines = Array.from({ length: 15 }, (_, i) => ({ ...previous.lines[0], line_id: `line-${i + 1}`,
    source_text: `Line ${i + 1}`, translated_text: `සිංහල වාක්‍යය ${i + 1}`, takes: [], selected_take_id: null }));
  const sample = { kind: "synthetic", take_id: "take-first", sha256: "b".repeat(64), media_path: "narration_takes/line-1/take-first.mp3",
    provenance: { provider: "ai33", voice_id: "clone_123", voice_name: "Narrator", generation_language: "translation",
      settings: { speed: 1 }, generation_text: lines[0].translated_text, narration_digest: previous.artifact_digest,
      consent_output_path: "narration_takes/line-1/take-first.mp3" }, transcript_error: "Local transcription unavailable" };
  lines[0].selected_take_id = sample.take_id;
  lines[0].takes = [sample];
  selection.clear();
  lines.forEach(line => selection.add(line.line_id));
  const fixture = { ...previous, lines, target_language: "si" };
  api.applyNarration(fixture, { preserveDraft: false });
  api.setNarrationAudioLanguage("translation");
  await api.openNarrationStudio();
  const start = requests.length;
  const generate = () => elements.modal.querySelector("[data-narration-generate-batch]").dispatch("click");
  await generate();
  assert(api.getState().narrationVoiceConsent?.kind === "sample-review", "Reload with saved Sinhala take restarted one-line paid sample instead of reviewing remaining 14");
  assert(!requests.slice(start).some(r => /consent-plan|voice-batch/.test(r.url)), "Reopening a sample must not submit it again");
  const missingTranscriptConfirm = elements.modal.querySelector("[data-narration-confirm-sample-review]");
  assert(sample.transcript_error && missingTranscriptConfirm && missingTranscriptConfirm.disabled, "Translated sample review enabled confirmation without a local transcript");
  await elements.modal.querySelector("[data-narration-cancel-voice]").dispatch("click");
  sample.transcript_error = null;
  sample.transcript = { segments: [{ text: lines[0].translated_text }] };
  await generate();
  const transcriptConfirm = elements.modal.querySelector("[data-narration-confirm-sample-review]");
  assert(transcriptConfirm && !transcriptConfirm.disabled, "Translated sample review stayed disabled after a local transcript arrived");
  mockNarrationResponse = url => url.endsWith("/narration") && !url.endsWith("/consent-plan") ? fixture : null;
  await transcriptConfirm.dispatch("click");
  for (let index = 0; index < 12; index += 1) await new Promise((resolve) => setImmediate(resolve));
  assert(!elements.modal.querySelector("[data-narration-confirm-paid-voice]"), "Sample review still requires a second paid confirmation");
  const batches = requests.slice(start).filter(r => r.url.endsWith("/voice-batch")).map(r => JSON.parse(r.options.body));
  assert(batches.length === 1 && batches[0].consent_scope === "batch" && batches[0].generation_language === "translation"
    && batches[0].sample_approval.take_id === sample.take_id && !batches[0].plan_id
    && !("confirmed" in batches[0]) && !("authorization_policy" in batches[0])
    && JSON.stringify(batches[0].line_ids) === JSON.stringify(lines.slice(1).map(line => line.line_id)), "Expected one standing-authorized request for Sinhala lines 02–15 only");
  mockNarrationResponse = null;
  selection.clear();
  oldSelection.forEach(id => selection.add(id));
  api.setNarrationAudioLanguage("source");
  api.applyNarration(previous, { preserveDraft: false });
}

const approvedNarration = {
  ...api.getState().narration,
  setup_locked: true,
  setup_locked_reason: "Narration is approved; canonical setup changes require explicit canonical apply and a new review.",
  revision_document: { doc_id: "narration_lines", latest_version: 3 },
};
api.applyNarration(approvedNarration, { preserveDraft: false });
api.setSelectedNarrationVoice("clone_123");
await api.openNarrationStudio();
await new Promise((resolve) => setImmediate(resolve));
const approvedSetup = elements.modal.querySelector("[data-narration-setup-locked]");
assert(approvedSetup && approvedSetup.textContent.includes("canonical narration revision"), "Approved narration lacks an actionable canonical revision explanation");
assert(elements.modal.querySelector("[data-narration-save-voice]").disabled, "Approved narration enabled canonical voice mutation");
assert(elements.modal.querySelector("[data-narration-translate]").disabled, "Approved narration enabled translation preview");
assert(elements.modal.querySelector(".narration-voice-select").disabled, "Approved narration enabled canonical voice selection");
assert(elements.modal.querySelector(".st-language-input").disabled, "Approved narration enabled target language mutation");
assert(!elements.modal.querySelector("[data-narration-generate-batch]").disabled, "Approval lock incorrectly removed separately consented generation");
const revisionAction = approvedSetup.querySelector("[data-narration-revision-document]");
assert(revisionAction, "Approved narration has no direct canonical revision action");
const originalFetch = context.fetch;
context.fetch = async (url, options = {}) => {
  if (String(url).includes("/documents/narration_lines")) {
    requests.push({ url, options });
    return { ok: true, status: 200, statusText: "OK", json: async () => ({
      doc_id: "narration_lines", title: "Narration", kind: "narration_lines", version: 3,
      source: "# Narration revision", preview_html: "<h1>Narration revision</h1>", sha256: "d".repeat(64),
      projection_status: "draft", versions: [{ version: 3, created_at: new Date().toISOString() }],
    }) };
  }
  return { ok: true, status: 404, statusText: "Not Found", json: async () => ({ detail: "unexpected test request" }) };
};
await revisionAction.dispatch("click");
await new Promise((resolve) => setImmediate(resolve));
assert(api.getState().tab === "documents" && api.getState().activeDoc?.doc_id === "narration_lines", "Canonical revision action did not open the narration document");
assert(requests.some((request) => String(request.url).includes("/documents/narration_lines?version=3")), "Canonical revision action did not open the advertised version");
api.applyNarration(narrationFixture, { preserveDraft: false });
api.setSelectedNarrationVoice("");
context.fetch = originalFetch;

const flush = () => new Promise((resolve) => setImmediate(resolve));
const decisionRequests = () => requests.filter((request) => String(request.url).includes("/decision"));
const showOverview = async (review, pipelineType = "openmontage-studio") => {
  const next = structuredClone(snapshot);
  next.pipeline_type = pipelineType;
  next.progress.pipeline_type = pipelineType;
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
const decisionPanel = () => elements.view.querySelector(".studio-decision");
const runtimePicker = () => decisionPanel().querySelector('[aria-label="Renderer for proposal approval"]');
const assertCleanDecisionCopy = () => assert(!/lib\.checkpoint|fingerprint|artifact|production_plan|render_runtime|schema|payload/i.test(decisionPanel().textContent), "Decision gate exposes technical checkpoint, artifact, schema, or fingerprint copy");

await showOverview({
  stage: "proposal",
  review_fingerprint: "proposal-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
  runtime_options: ["hyperframes", "ffmpeg"],
});
assert(runtimePicker(), "Missing-runtime proposal approval has no explicit renderer selector");
const proposalSummary = decisionPanel().querySelector(".studio-proposal-summary");
assert(proposalSummary, "Proposal review lacks an in-context summary");
assert(proposalSummary.textContent.includes("Flood map"), "Proposal title is missing from the review summary");
assert(proposalSummary.textContent.includes("Recommended concept"), "Recommended concept label is missing");
assert(proposalSummary.textContent.includes("A community-led explanation of local flood risk."), "Recommended concept rationale is missing");
assert(proposalSummary.textContent.includes("Estimated cost: $12.50"), "Estimated proposal cost is missing");
assert(proposalSummary.textContent.includes("Readable proposal evidence"), "Readable review evidence is missing from the decision panel");
assert(!proposalSummary.textContent.includes("# Proposal") && !proposalSummary.textContent.includes("**Hook:**"), "Review summary exposes raw Markdown");
assert(proposalSummary.textContent.includes("A plain explanation that wraps across two source lines."), "Readable projection broke a plain paragraph across source lines");
const reviewDetails = proposalSummary.querySelector("details.studio-review-details");
assert(reviewDetails && !reviewDetails.hasAttribute("open") && reviewDetails.textContent.includes("Readable proposal evidence"), "Full review details are not available in a collapsed same-panel disclosure");
const openProposal = proposalSummary.querySelectorAll("button").find((button) => button.textContent.includes("Proposal"));
assert(openProposal, "Actual proposal document cannot be opened from the review panel");
await openProposal.dispatch("click");
await flush();
assert(api.getState().tab === "documents" && api.getState().activeDoc?.doc_id === "proposal", "Review document action did not open the actual proposal");
api.switchTab("overview", { push: false });
api.render();
assert(!elements.view.querySelectorAll("p.studio-next").length, "Redundant next-step banner remains outside the review panel");
assert(decisionPanel().childNodes.findIndex((node) => node.classList?.contains("studio-runtime-choice"))
  < decisionPanel().childNodes.findIndex((node) => node.classList?.contains("studio-proposal-summary")), "Renderer selector is not presented before long proposal details");
assert(runtimePicker().value === "", "Candidate runtime was silently selected before explicit approval");
assert(decisionPanel().querySelector("label").textContent.includes("Renderer"), "Renderer selector has no visible label");
assert(decisionPanel().textContent.includes("Recommended: HyperFrames"), "Candidate runtime recommendation is not visible");
assert(decisionPanel().textContent.includes("Unavailable renderers are not listed"), "Unavailable renderer choices are not explained");
assert(decisionPanel().textContent.includes("design-led motion") && decisionPanel().textContent.includes("simple cuts"), "Concise renderer guidance is missing");
assertCleanDecisionCopy();
assert(approvalButton().disabled && approvalButton().hasAttribute("disabled"), "Approval is enabled before a deliberate renderer selection");
assert(!changesButton().disabled, "Request changes is unavailable before renderer selection");
const proposalDecisionCount = decisionRequests().length;
await approvalButton().dispatch("click");
await flush();
assert(decisionRequests().length === proposalDecisionCount, "Missing-runtime proposal approved without an explicit renderer selection");
assert(decisionPanel().querySelector(".studio-inline-status").textContent.includes("Choose a renderer"), "Missing renderer selection has no user-visible explanation");
runtimePicker().value = "hyperframes";
runtimePicker().dispatch("change");
assert(!approvalButton().disabled && !approvalButton().hasAttribute("disabled"), "Approval did not enable after an allowed explicit renderer selection");
await approvalButton().dispatch("click");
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
  runtime_options: ["hyperframes", "ffmpeg"],
});
const changesDecisionCount = decisionRequests().length;
const changesNote = elements.view.querySelector(".studio-notes");
changesNote.value = "Revise the delivery plan.";
changesNote.dispatch("input");
await changesButton().dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === changesDecisionCount + 1, "Requesting changes did not submit without a runtime selection");
const changesBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(changesBody.action === "request_changes" && !Object.hasOwn(changesBody, "render_runtime"), "Requesting changes incorrectly required or sent render_runtime");

await showOverview({ stage: "script", review_fingerprint: "script-review" });
assert(!runtimePicker(), "Nonproposal approval exposed proposal runtime selection");
const scriptDecisionCount = decisionRequests().length;
const scriptApprove = decisionPanel().querySelectorAll("button").find((button) => button.textContent === "Approve stage");
await scriptApprove.dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === scriptDecisionCount + 1, "Nonproposal approval was blocked by proposal runtime metadata");
const scriptBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(!Object.hasOwn(scriptBody, "render_runtime"), "Nonproposal approval unexpectedly sent render_runtime");

await showOverview({ stage: "proposal", review_fingerprint: "legacy-proposal-review" });
assert(!runtimePicker(), "Legacy proposal payload exposed the new runtime selector");
assert(!proposalApprovalButton(), "Incompatible proposal still exposes a confusing disabled approval action");
const recovery = decisionPanel().querySelector(".studio-compatibility-recovery");
assert(recovery, "Incompatible proposal has no usable recovery panel");
assert(recovery.textContent.includes("This Studio server cannot safely approve this proposal"), "Incompatible server state is not explained clearly");
assert(recovery.textContent.includes("directory containing modules"), "Recovery instructions do not identify the repository-root starting point");
assert(recovery.textContent.includes("Request changes below remains available"), "Recovery does not preserve the Request changes path");
const recoveryCommand = "Set-Location -LiteralPath \"modules/openmontage\"; python -m backlot studio -- 'film'";
const recoveryFallback = recovery.querySelector("textarea[aria-label=\"PowerShell recovery command\"]");
assert(recoveryFallback && recoveryFallback.value === recoveryCommand, "Recovery command is missing, unsafe, or not selectable");
assert(recoveryFallback.hasAttribute("readonly"), "Recovery fallback is editable instead of readonly");
assert(!recoveryCommand.includes("D:\\openmotion\\modules") && !recoveryCommand.includes("MetafyLabs"), "Recovery command contains a hardcoded machine or user path");
const copyRecovery = recovery.querySelectorAll("button").find((button) => button.textContent === "Copy PowerShell command");
assert(copyRecovery, "Copy PowerShell command action is missing");
await copyRecovery.dispatch("click");
await flush();
assert(context.copiedText === recoveryCommand, "Recovery copy did not copy the exact validated command");
assert(copyRecovery.textContent === "Copied" && recovery.querySelector(".studio-copy-status").textContent.includes("Paste it into Windows PowerShell"), "Recovery copy did not report truthful success");
context.navigator.clipboard.writeText = async () => { throw new Error("denied"); };
await copyRecovery.dispatch("click");
await flush();
assert(copyRecovery.textContent === "Copy PowerShell command", "Failed recovery copy falsely claims success");
assert(recovery.querySelector(".studio-copy-status").textContent.includes("Copy failed"), "Failed recovery copy has no honest error");
assert(recoveryFallback.selected && document.activeElement === recoveryFallback, "Failed recovery copy did not focus and select the manual fallback");
const legacyDecisionCount = decisionRequests().length;
assert(!changesButton().disabled, "Legacy proposal removed Request changes");
assertCleanDecisionCopy();
const legacyNote = elements.view.querySelector(".studio-notes");
legacyNote.value = "Please revise this proposal.";
legacyNote.dispatch("input");
await changesButton().dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === legacyDecisionCount + 1, "Legacy proposal Request changes was blocked");
const legacyBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(legacyBody.action === "request_changes" && !Object.hasOwn(legacyBody, "render_runtime"), "Legacy Request changes sent runtime metadata");

await showOverview({ stage: "proposal", review_fingerprint: "legacy-busy-review" });
let releaseLegacyDecision;
decisionGate = new Promise((resolve) => { releaseLegacyDecision = resolve; });
const legacyBusyCount = decisionRequests().length;
const legacyNoteBusy = elements.view.querySelector(".studio-notes");
legacyNoteBusy.value = "Keep this incompatible-review note.";
legacyNoteBusy.dispatch("input");
const pendingLegacyChanges = changesButton().dispatch("click");
await flush();
assert(changesButton().disabled && elements.view.querySelector(".studio-notes").disabled, "Incompatible Request changes did not disable its controls during submission");
await changesButton().dispatch("click");
assert(decisionRequests().length === legacyBusyCount + 1, "Incompatible Request changes submitted duplicate decisions");
releaseLegacyDecision();
await pendingLegacyChanges;
await flush();
assert(!elements.view.querySelector(".studio-decision").querySelectorAll("button").find((button) => button.textContent === "Request changes").disabled
  && !elements.view.querySelector(".studio-notes").disabled, "Incompatible decision controls did not recover");
decisionGate = null;

await showOverview({
  stage: "proposal",
  review_fingerprint: "null-without-options-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
});
assert(!proposalApprovalButton(), "Incomplete runtime contract still exposes a disabled approval action");
assert(decisionPanel().querySelector(".studio-compatibility-recovery"), "Incomplete null runtime metadata lacks usable recovery UI");
assert(!runtimePicker(), "Null runtime without options exposed an unsafe renderer selector");
assert(!changesButton().disabled, "Incomplete runtime contract removed Request changes");

await showOverview({
  stage: "proposal",
  review_fingerprint: "malformed-options-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
  runtime_options: "hyperframes",
});
assert(!proposalApprovalButton() && decisionPanel().querySelector(".studio-compatibility-recovery"), "Malformed runtime options left a disabled approval dead end");
assert(!changesButton().disabled, "Malformed runtime options removed Request changes");

await showOverview({
  stage: "proposal",
  review_fingerprint: "no-options-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
  runtime_options: [],
});
assert(!proposalApprovalButton() && decisionPanel().querySelector(".studio-compatibility-recovery"), "Empty runtime options left a disabled approval dead end");
assert(!changesButton().disabled, "Empty runtime options removed Request changes");

await showOverview({
  stage: "proposal",
  review_fingerprint: "unavailable-candidate-review",
  render_runtime: null,
  candidate_runtime: "remotion",
  runtime_options: ["hyperframes", "ffmpeg"],
});
assert(decisionPanel().textContent.includes("Remotion was recommended, but it is unavailable now"), "Unavailable recommendation is presented as a valid choice");
assert(approvalButton().disabled, "Unavailable recommendation enabled approval without selection");

await showOverview({
  stage: "proposal",
  review_fingerprint: "locked-proposal-review",
  render_runtime: "remotion",
});
assert(!runtimePicker(), "Existing proposal runtime was made editable again");
assert(decisionPanel().textContent.includes("Renderer: Remotion"), "Prefilled valid runtime is not preserved visibly");
assert(!approvalButton().disabled, "Proposal with an existing runtime was blocked");
assertCleanDecisionCopy();
const lockedDecisionCount = decisionRequests().length;
await approvalButton().dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === lockedDecisionCount + 1, "Proposal with an existing runtime was blocked");
const lockedBody = JSON.parse(decisionRequests().at(-1).options.body);
assert(!Object.hasOwn(lockedBody, "render_runtime"), "Existing locked runtime was resent or changed");

await showOverview({
  stage: "proposal",
  review_fingerprint: "error-review",
  render_runtime: null,
  candidate_runtime: "hyperframes",
  runtime_options: ["hyperframes", "ffmpeg"],
});
runtimePicker().value = "hyperframes";
runtimePicker().dispatch("change");
const errorNote = elements.view.querySelector(".studio-notes");
errorNote.value = "Keep this review note.";
errorNote.dispatch("input");
let releaseDecision;
decisionGate = new Promise((resolve) => { releaseDecision = resolve; });
mockDecisionError = { detail: [{ loc: ["body", "production_plan", "render_runtime"], msg: "Field required", type: "missing" }] };
const errorDecisionCount = decisionRequests().length;
const pendingApproval = approvalButton().dispatch("click");
await flush();
assert(decisionRequests().length === errorDecisionCount + 1, "Error-case approval did not submit once");
assert(approvalButton().disabled && changesButton().disabled, "Decision buttons were not disabled during submission");
assert(approvalButton().getAttribute("aria-busy") === "true" && approvalButton().getAttribute("aria-label") === "Recording Proposal decision", "Approval button did not show its pending state");
await approvalButton().dispatch("click");
await changesButton().dispatch("click");
assert(decisionRequests().length === errorDecisionCount + 1, "Repeat clicks submitted duplicate decisions");
releaseDecision();
await pendingApproval;
await flush();
assert(decisionPanel().querySelector(".studio-notes").value === "Keep this review note.", "Error discarded the review note");
assert(!/production_plan|render_runtime|Field required|"loc"|schema|payload/i.test(decisionPanel().textContent), "Old backend validation dump leaked into the gate");
assert(decisionPanel().textContent.includes("Open a compatible local Studio"), "Old backend error lacks actionable local Studio recovery guidance");
assert(!approvalButton().disabled && !changesButton().disabled, "Buttons did not recover after the error");
mockDecisionError = { detail: "The reviewed document changed; refresh Studio before trying again." };
await approvalButton().dispatch("click");
await flush();
assert(decisionPanel().textContent.includes("The reviewed document changed; refresh Studio before trying again."), "Useful short backend feedback was not preserved");
assert(decisionPanel().querySelector(".studio-notes").value === "Keep this review note.", "Short error discarded the review note");
mockDecisionError = { detail: `Useful context: ${"x".repeat(400)}` };
await approvalButton().dispatch("click");
await flush();
const boundedError = decisionPanel().querySelector(".studio-inline-status").textContent;
assert(boundedError.length <= 300 && boundedError.startsWith("Useful context:"), "Long backend feedback was not bounded safely");
decisionGate = null;
mockDecisionError = null;

const refreshRuntimeState = structuredClone(snapshot);
refreshRuntimeState.pending_review = { stage: "proposal", review_fingerprint: "refresh-review", render_runtime: null, candidate_runtime: "hyperframes", runtime_options: ["hyperframes", "ffmpeg"] };
api.applyAggregate(refreshRuntimeState);
const refreshSignatureBefore = api.getState().lastAggregateSignature;
const refreshRuntimeChanged = structuredClone(refreshRuntimeState);
refreshRuntimeChanged.pending_review.runtime_options = ["ffmpeg"];
api.applyAggregate(refreshRuntimeChanged);
assert(api.getState().lastAggregateSignature !== refreshSignatureBefore, "Refresh signature ignores runtime info");

assert(api.recoveryCommand("film") === recoveryCommand, "Valid project id did not produce the exact recovery command");
assert(api.recoveryCommand("film-name-1") === "Set-Location -LiteralPath \"modules/openmontage\"; python -m backlot studio -- 'film-name-1'", "Valid kebab-case project slug was rejected");
await showOverview({ stage: "proposal", review_fingerprint: "runtime-summary-review", render_runtime: null, candidate_runtime: "hyperframes", runtime_options: ["hyperframes"] });
assert(decisionPanel().querySelector(".studio-proposal-concept"), "Actual concept rationale disappeared from the review summary");
const runtimeSummaryState = structuredClone(snapshot);
runtimeSummaryState.pending_review = { stage: "proposal", review_fingerprint: "runtime-summary-review", render_runtime: null, candidate_runtime: "hyperframes", runtime_options: ["hyperframes"] };
runtimeSummaryState.stages.find((stage) => stage.name === "proposal").artifacts[0].summary = "Selected runtime: hyperframes";
api.applyAggregate(runtimeSummaryState);
api.render();
assert(!decisionPanel().querySelector(".studio-proposal-concept"), "Runtime fallback was falsely labeled as a recommended concept");
for (const unsafeId of ["bad\";calc", "../film", ".", "..", "film.", "film;calc", "film name", "-film", "Film", "film_name", null, 42]) {
  assert(api.recoveryCommand(unsafeId) === "", `Unsafe project id produced a command: ${unsafeId}`);
}

await showOverview({ stage: "proposal", review_fingerprint: "non-studio-review" }, "animated-explainer");
const nonStudioApprove = decisionPanel().querySelectorAll("button").find((button) => button.textContent === "Approve stage");
assert(nonStudioApprove && !nonStudioApprove.disabled, "Non-Studio proposal label or availability changed");
assert(!proposalApprovalButton(), "Non-Studio proposal adopted the Studio-only Approve proposal label");
assert(!decisionPanel().textContent.includes("compatible local Studio"), "Non-Studio proposal shows Studio recovery guidance");
const nonStudioDecisionCount = decisionRequests().length;
await nonStudioApprove.dispatch("click");
await flush();
await flush();
assert(decisionRequests().length === nonStudioDecisionCount + 1, "Non-Studio proposal approval regressed");
assert(!Object.hasOwn(JSON.parse(decisionRequests().at(-1).options.body), "render_runtime"), "Non-Studio proposal sent Studio runtime metadata");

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
assert(!elements.view.textContent.match(/Select production narration|prepare lines|Record|Re-record|Regenerate|Generate AI33|AI33 clone voice|Approve stage|Request changes/), "Source-only mismatch exposed production or paid controls");
assert(requests.filter((request) => String(request.url).includes("/narration")).length === narrationRequestsBeforeSourceOnly, "Source-only inactive navigation requested narration data or the AI33 voice catalog");

api.applyAggregate(structuredClone(snapshot));
api.switchTab("overview", { push: false });
api.render();

const asrFailureNarration = {
  ...narrationFixture,
  lines: [{
    ...narrationFixture.lines[0],
    selected_take_id: "asr-failed-take",
    takes: [{
      take_id: "asr-failed-take", selected: true, media_path: "narration_takes/asr-failed.mp3",
      duration_seconds: 2, language: "en", transcript: null,
      transcript_error: "OSError: torch shared library could not be loaded", needs_transcript_review: true,
      provenance: { provider: "ai33", generation_language: "source" },
    }],
  }],
};
api.applyNarration(asrFailureNarration, { preserveDraft: false });
await api.openNarrationStudio();
await flush();
const asrFailureRow = elements.modal.querySelector('.narration-line-card[data-line-id="s01-l001"]');
assert(asrFailureRow.querySelector(".narration-line-status").textContent === "Generated — transcript unavailable", "ASR failure was mislabeled as no generated take");
assert(!asrFailureRow.querySelector(".narration-line-play").disabled, "Generated take without transcript is not playable");
const asrFailureReview = elements.modal.querySelector('[data-review-line-id="s01-l001"]');
assert(asrFailureReview.textContent.includes("Audio is saved, selected, and playable") && asrFailureReview.textContent.includes("Retry ASR"), "ASR failure lacks visible review/retry guidance");
const requestsBeforeAsrFailurePlay = requests.length;
await asrFailureRow.querySelector(".narration-line-play").dispatch("click");
await flush();
assert(requests.slice(requestsBeforeAsrFailurePlay).some((request) => String(request.url).endsWith("/takes/s01-l001/asr-failed.mp3")), "Play did not request generated audio without transcript");
assert(audioInstances.at(-1).paused === false, "Generated audio without transcript did not play");
assert(api.getState().activeNarrationTakeId === "asr-failed-take", "ASR failure playback did not select the generated take");
assert(api.getState().narrationTrackLineIds.includes("s01-l001"), "ASR failure removed the generated take from the playable track");
assert(asrFailureRow.classList.contains("is-speaking"), "Transcript-less playback did not retain line-level highlighting");
assert(asrFailureRow.querySelectorAll(".is-word-active").length === 0, "Transcript-less playback falsely claimed word timing");
assert(asrFailureRow.querySelector(".narration-line-play").getAttribute("aria-label") === "Pause line 01", "Transcript-less playback did not expose Pause");
assert(requests.slice(requestsBeforeAsrFailurePlay).every((request) => !["POST", "PUT", "PATCH", "DELETE"].includes(request.options.method)), "Transcript-less playback triggered generation or persistence");
await asrFailureRow.querySelector(".narration-line-play").dispatch("click");
await flush();
assert(audioInstances.at(-1).paused && asrFailureRow.querySelector(".narration-line-play").getAttribute("aria-label") === "Play line 01", "Transcript-less Pause did not restore Play");

const legacyUnselectedNarration = {
  ...narrationFixture,
  lines: [{
    ...narrationFixture.lines[0],
    selected_take_id: null,
    takes: [
      { take_id: "legacy-first-take", selected: false, media_path: "narration_takes/legacy-first.mp3", duration_seconds: 2, language: "en", transcript: null, needs_transcript_review: true, provenance: { provider: "ai33", generation_language: "source" } },
      { take_id: "legacy-second-take", selected: false, media_path: "narration_takes/legacy-second.mp3", duration_seconds: 3, language: "en", transcript: null, needs_transcript_review: true, provenance: { provider: "ai33", generation_language: "source" } },
    ],
  }],
};
api.applyNarration(legacyUnselectedNarration, { preserveDraft: false });
const legacyMutationCount = requests.filter((request) => ["POST", "PUT", "PATCH", "DELETE"].includes(request.options.method)).length;
await api.openNarrationStudio();
await flush();
const legacyRow = elements.modal.querySelector('.narration-line-card[data-line-id="s01-l001"]');
assert(legacyRow.querySelector(".narration-line-status").textContent === "Generated — transcript unavailable", "Existing unselected take was mislabeled as not generated");
assert(legacyRow.querySelector(".narration-line-duration").textContent === "2.00 s ", "Row did not use the first available take duration");
assert(!legacyRow.querySelector(".narration-line-play").disabled, "Existing unselected take did not enable row Play");
assert(elements.modal.querySelector('[data-review-line-id="s01-l001"]').textContent.includes("no selected take"), "UI fallback silently satisfied selected-take review semantics");
assert(api.getState().narration.lines[0].selected_take_id === null, "UI fallback persisted or mutated selected_take_id");
assert(api.getState().narration.lines[0].takes.every((take) => take.selected === false), "UI fallback marked a take as selected");
assert(api.getState().narrationTrackLineIds.includes("s01-l001"), "UI fallback omitted the existing take from track playback");
await legacyRow.querySelector(".narration-line-play").dispatch("click");
await flush();
assert(requests.some((request) => String(request.url).endsWith("/takes/s01-l001/legacy-first.mp3")), "Row Play did not use the first available take");
assert(!requests.some((request) => String(request.url).endsWith("/takes/s01-l001/legacy-second.mp3")), "Row Play skipped the first available take");
assert(api.getState().activeNarrationTakeId === "legacy-first-take", "Row Play did not activate the fallback take");
assert(legacyRow.classList.contains("is-speaking") && legacyRow.querySelectorAll(".is-word-active").length === 0, "Fallback playback did not preserve line-only highlighting");
assert(legacyRow.querySelector(".narration-line-play").getAttribute("aria-label") === "Pause line 01", "Fallback playback did not expose Pause");
assert(api.getState().narration.lines[0].selected_take_id === null, "Row Play silently selected the fallback take");
assert(requests.filter((request) => ["POST", "PUT", "PATCH", "DELETE"].includes(request.options.method)).length === legacyMutationCount, "Fallback rendering or playback triggered a provider or persistence call");
await legacyRow.querySelector(".narration-line-play").dispatch("click");
await flush();
assert(audioInstances.at(-1).paused && legacyRow.querySelector(".narration-line-play").getAttribute("aria-label") === "Play line 01", "Fallback Pause did not restore Play");

api.applyAggregate(structuredClone(snapshot));
api.switchTab("overview", { push: false });
api.render();
console.log(JSON.stringify({ ok: true, requests: requests.length, stages: 10, documentEditor: true, conflictSafeSave: true, ephemeralReadingPreview: true, workflowStateUnchanged: true, productionAudioDefaultsToSource: true, bilingualLineTable: true, browserNodeListTranslationConsent: true, nativePopupChrome: true, popupOpenClose: true, sharedTranslationStateMovement: true, popupTranslationBusyComplete: true, directLineConsentOpensSettings: true, cancellationStaysInPopup: true, exactAsrHighlight: true, rowPlayPauseAndConsentIsolation: true, toolbarToggleAndLineBoundaries: true, activeLineHighlight: true, transportAndSeek: true, attentionSummary: true, takeResponseMerge: true, transcriptReviewPreservesDraft: true, generatedTakeWithoutTranscriptPlayable: true, unselectedExistingTakeFallback: true, consentIsolation: true, explicitProposalRuntime: true, proposalReviewSummary: true, changesSkipRuntime: true, incompatibleRecoveryCommand: true, recoveryCopyFallback: true, unsafeProjectIdRejected: true, prefilledRuntimePreserved: true, conciseDecisionErrors: true, repeatSubmissionGuard: true, runtimeRefreshSignature: true, nonStudioDecisionsPreserved: true, sourceOnlyOrphanGuard: true }));
