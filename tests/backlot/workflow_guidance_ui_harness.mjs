import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

let document;

class ClassList {
  constructor(node) { this.node = node; }
  values() { return String(this.node.className || "").split(/\s+/).filter(Boolean); }
  contains(value) { return this.values().includes(value); }
  add(...values) { this.node.className = [...new Set([...this.values(), ...values])].join(" "); }
  remove(...values) { this.node.className = this.values().filter((item) => !values.includes(item)).join(" "); }
  toggle(value, force) {
    const enabled = force === undefined ? !this.contains(value) : Boolean(force);
    if (enabled) this.add(value);
    else this.node.className = this.values().filter((item) => item !== value).join(" ");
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
    this.open = false;
    this.listeners = {};
    this.className = "";
    this.classList = new ClassList(this);
    this.style = {};
    this.dataset = {};
    this._value = "";
    this.disabled = false;
    this.isConnected = true;
    this._innerHTML = "";
  }
  append(...children) {
    for (const child of children.flat()) {
      const node = child != null && child.nodeType ? child : new Node("", String(child));
      node.parentNode = this;
      const markConnected = (child) => {
        child.isConnected = this.isConnected !== false;
        for (const grandchild of child.childNodes) markConnected(grandchild);
      };
      markConnected(node);
      this.childNodes.push(node);
    }
  }
  replaceChildren(...children) { this.clearChildren(); this.append(...children); }
  clearChildren() {
    for (const child of this.childNodes) {
      const markDisconnected = (node) => {
        node.isConnected = false;
        for (const grandchild of node.childNodes) markDisconnected(grandchild);
      };
      markDisconnected(child);
      child.parentNode = null;
    }
    this.childNodes = [];
  }
  setAttribute(key, value) {
    this.attributes[key] = String(value);
    if (key === "class") this.className = String(value);
    if (key.startsWith("data-")) this.dataset[key.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase())] = String(value);
    if (key === "disabled") this.disabled = true;
    if (key === "id") this.id = String(value);
    if (key === "open") this.open = true;
  }
  getAttribute(key) { return this.attributes[key] ?? null; }
  hasAttribute(key) { return Object.hasOwn(this.attributes, key); }
  removeAttribute(key) {
    delete this.attributes[key];
    if (key === "disabled") this.disabled = false;
  }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name, extra = {}) {
    const event = { target: this, preventDefault() {}, ...extra };
    for (const callback of this.listeners[name] || []) callback(event);
  }
  focus() { document.activeElement = this; }
  scrollIntoView() { this.scrolledIntoView = true; }
  select() { this.selected = true; }
  get value() { return this._value; }
  set value(value) { this._value = String(value); }
  get textContent() {
    if (this.nodeType === 3) return this.textValue;
    if (this.tagName === "TEXTAREA") return this.value;
    return this.childNodes.map((child) => child.textContent).join("");
  }
  get visibleTextContent() {
    if (this.nodeType === 3) return this.textValue;
    if (this.tagName === "TEXTAREA") return "";
    if (this.tagName === "DETAILS" && !this.open) return this.childNodes[0]?.visibleTextContent || "";
    return this.childNodes.map((child) => child.visibleTextContent).join("");
  }
  set textContent(value) { this.clearChildren(); if (this.tagName === "TEXTAREA") this.value = value; else if (value) this.append(new Node("", String(value))); }
  get innerHTML() { return this._innerHTML || this.textContent; }
  set innerHTML(value) { this._innerHTML = String(value); this.clearChildren(); }
  matches(selector) {
    return selector.split(",").some((part) => {
      const compound = part.trim();
      const tag = compound.match(/^[a-zA-Z][\w-]*/);
      if (tag && this.tagName !== tag[0].toUpperCase()) return false;
      const classes = [...compound.matchAll(/\.([\w-]+)/g)].map((match) => match[1]);
      if (!classes.every((name) => this.classList.contains(name))) return false;
      const attributes = [...compound.matchAll(/\[([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]"'\s]+)))?\]/g)];
      return attributes.every((match) => {
        const expected = match[2] ?? match[3] ?? match[4];
        return this.hasAttribute(match[1]) && (expected === undefined || this.getAttribute(match[1]) === expected);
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
    return Object.assign(results, { item: (index) => results[index] || null });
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
const boardCssSource = fs.readFileSync(path.join(root, "backlot/ui/board.css"), "utf8");
const flush = () => new Promise((resolve) => setImmediate(resolve));

function makeDocument(ids) {
  const elements = Object.fromEntries(ids.map((id) => [id, new Node("div")]));
  for (const [id, node] of Object.entries(elements)) { node.id = id; node.setAttribute("id", id); node.isConnected = true; }
  const token = new Node("meta");
  token.setAttribute("content", "test-token");
  document = {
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
    createElement(tag) { return new Node(tag); },
    createTextNode(text) { return new Node("", text); },
    createDocumentFragment() { return new Node("fragment"); },
    addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); },
    listeners: {},
  };
  return { document, elements };
}

const stage = (name, status = "pending", extra = {}) => ({
  name,
  label: name.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase()),
  status,
  gate: ["script", "compose"].includes(name),
  gated: ["script", "compose"].includes(name),
  approved: status === "completed" && ["script", "compose"].includes(name),
  approval_status: ["script", "compose"].includes(name)
    ? status === "completed" ? "approved" : "pending"
    : "not_required",
  awaiting_human: status === "awaiting_human",
  awaiting_review: status === "awaiting_human",
  produces: [],
  artifacts: [],
  documents: [],
  ...extra,
});

async function studioHarness() {
  const ids = ["view", "tabs", "crumbs", "projectTabs", "studioTitle", "projectIdLabel", "studioHeaderChips", "studioHeaderStatus", "savedBadge", "savedText", "modal"];
  const { document, elements } = makeDocument(ids);
  let current = {
    stages: [
      stage("research", "completed", { gate: false, gated: false }),
      stage("proposal", "completed", {
        artifacts: [{ name: "proposal_packet", label: "Proposal packet", available: true, title: "Flood map" }],
        documents: [{ doc_id: "proposal", title: "Proposal", kind: "proposal", latest_version: 2 }],
      }),
      stage("script", "pending"),
      stage("narration_lines", "pending", { optional: true }),
      stage("scene_plan", "pending"),
      stage("assets", "pending"),
      stage("edit", "pending", { gate: false, gated: false }),
      stage("compose", "pending", { gate: true, gated: true }),
      stage("publish", "pending", { gate: false, gated: false }),
    ],
    progress: { pipeline_type: "openmontage-studio", pipeline_label: "OpenMontage Studio", active_stage: "proposal", next_action: "Review proposal", setup_documents: [{ doc_id: "proposal", title: "Proposal", latest_version: 1 }] },
    documents: [{ doc_id: "proposal", title: "Proposal", kind: "proposal", latest_version: 2, updated_at: "2026-12-18T00:00:00Z" }],
    channel_profile: { name: "Channel" }, competitors: [], gate_log: [],
    pending_review: null,
    narration: { found: false, lines: [] },
  };
  const requests = [];
  const context = {
    console, document,
    location: { pathname: "/studio/film", search: "", hash: "", assign() {} },
    history: {
      pushState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
      replaceState(_state, _title, url) { context.location.hash = String(url).includes("#") ? `#${String(url).split("#")[1]}` : ""; },
    },
    localStorage: { getItem() { return null; }, setItem() {} },
    sessionStorage: { getItem() { return null; }, setItem() {} },
    window: { addEventListener() {}, confirm() { return context.confirmResponse !== false; } },
    confirmResponse: true,
    confirmations: [],
    setTimeout(callback) { if (callback) setImmediate(callback); return 1; }, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
    URLSearchParams, Date, structuredClone,
    Audio: class { constructor() { this.paused = true; } pause() {} async play() {} },
    URL: { createObjectURL() { return "blob:test"; }, revokeObjectURL() {} },
    fetch: async (url, options = {}) => {
      requests.push({ url, options });
      let payload = current;
      if (String(url).includes("/narration/voices")) payload = [];
      else if (String(url).includes("/narration/translation-models")) payload = { models: [] };
      else if (String(url).includes("/narration")) payload = current.narration;
      else if (String(url).includes("/api/project/")) payload = { title: "Film", pipeline: { pipeline_type: "openmontage-studio" }, stages: context.__workflowTest ? context.__workflowTest.getState().snapshot.stages : current.stages, last_activity: 0 };
      if (String(url).includes("/apply")) payload = { invalidated_stages: [] };
      if (String(url).includes("/documents/")) payload = {
        doc_id: "proposal", title: "Proposal", kind: "proposal", version: 2,
        source: "# Proposal\n\nReadable proposal", preview_html: "<h1>Proposal</h1>",
        sha256: "a".repeat(64), projection_status: "synchronized", canonical_stage: null,
        versions: [
          { version: 1, created_at: "2026-12-17T00:00:00Z" },
          { version: 2, created_at: "2026-12-18T00:00:00Z" },
        ],
      };
      return { ok: true, status: 200, statusText: "OK", json: async () => structuredClone(payload) };
    },
  };
  context.window.confirm = (message) => { context.confirmations.push(message); return context.confirmResponse !== false; };
  context.globalThis = context;
  vm.createContext(context);
  const source = fs.readFileSync(path.join(root, "backlot/ui/studio.js"), "utf8")
    .replace(/import \{[^}]+\} from "\/ui\/lib\.js";/, "");
  vm.runInContext(`${libSource}\n${source}\n;globalThis.__workflowTest = { render, switchTab, applyAggregate, openStudioDoc, loadDoc, loadBoard, renderNarration, boot, getState: () => ({ snapshot, boardState, activeDoc, activeDocId, tab }) , setDocument: (doc) => { activeDoc = doc; activeDocId = doc.doc_id; docDraft = doc.source; docDirty = false; tab = "documents"; }, setDirty: (value) => { docDraft = value == null ? activeDoc.source : value; docDirty = value != null; }, setTab: (value) => { tab = value; } };`, context, { filename: "studio.js" });
  await flush();
  const api = context.__workflowTest;
  const show = async (next) => {
    current = next;
    api.applyAggregate(structuredClone(next));
    await api.loadBoard();
    api.setTab(next.pipeline_type === "openmontage-studio" || next.progress?.pipeline_type === "openmontage-studio" ? "build" : "progress");
    api.render();
  };
  const button = (label) => elements.view.querySelectorAll("button").find((node) => node.textContent === label);

  await show(current);
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "Progress still renders a setup evidence panel");
  assert.doesNotMatch(elements.view.textContent, /Generated setup artifacts|Setup artifact details|View setup evidence|Project context/, "first-time Workflow still exposes setup evidence copy");
  assert(elements.view.querySelector("[data-workflow-context]"), "Workflow next action is missing");
  assert(elements.view.querySelectorAll("button").some((node) => /Open Documents|Review Source Script|Open Build|Open Narration|Open Export/.test(node.textContent)), "compact next-action destination is missing");
  assert.equal(elements.view.querySelectorAll(".studio-artifact-details").length, 0, "Progress still exposes technical artifact projections");
  assert(["Setup", "Documents", "Narration", "Build", "Export"].every((label) => elements.tabs.querySelectorAll("button").some((node) => node.textContent === label)), "Setup, Documents, Narration, Build, or Export navigation is missing");
  assert(!elements.tabs.querySelectorAll("button").some((node) => ["Progress", "Channel", "Competitors"].includes(node.textContent)), "Standalone Progress, Channel, or Competitors remains a primary destination");
  assert(!elements.tabs.querySelectorAll("button").some((node) => node.textContent === "Workflow"), "removed Workflow tab is still visible");
  await api.switchTab("documents");
  api.render();
  assert(elements.view.querySelector(".studio-docside"), "first-time document workspace is missing");
  assert(elements.view.querySelectorAll(".studio-doc").some((node) => node.textContent.includes("Proposal")), "first-time Documents list is missing without the setup panel");
  assert(elements.view.querySelectorAll("button").some((node) => node.textContent === "Create"), "setup document creation controls are missing");
  assert.equal(elements.view.querySelector(".studio-doclist").childNodes.filter((node) => node.nodeType === 3 && node.textContent === "null").length, 0, "setup Documents list contains a standalone null");
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "setup evidence panel leaked into Documents");
  await api.switchTab("build");
  api.render();

  assert(!button("Approve proposal") && !button("Approve stage") && !button("Approve finished video for export"), "ungated Proposal still exposes an approval action");
  assert.equal(elements.view.querySelectorAll(".studio-notes").length, 0, "ungated Proposal still renders a review note");
  await api.switchTab("export");
  assert(elements.view.querySelector(".studio-export-workspace"), "dedicated Export workspace is missing");
  assert(elements.view.textContent.includes("Export is not ready yet") || elements.view.querySelector(".studio-export-panel"), "Export does not explain its current readiness");
  await api.switchTab("build");

  const production = structuredClone(api.getState().snapshot);
  production.pending_review = null;
  production.progress.active_stage = "compose";
  production.progress.next_action = "Next: inspect the finished video";
  for (const item of production.stages) {
    if (["research", "proposal"].includes(item.name)) Object.assign(item, { status: "completed", approved: true, approval_status: "not_required", awaiting_human: false, awaiting_review: false });
    if (item.name === "script") Object.assign(item, { status: "completed", approved: true, approval_status: "approved", awaiting_human: false, awaiting_review: false });
    if (item.name === "narration_lines") Object.assign(item, { status: "completed", approval_status: "not_selected", approved: false, awaiting_human: false, awaiting_review: false });
    if (["scene_plan", "assets", "edit"].includes(item.name)) Object.assign(item, { status: "completed", approved: true, approval_status: "not_required" });
    if (item.name === "compose") Object.assign(item, { status: "in_progress", approved: false, approval_status: "pending" });
  }
  await show(production);
  assert.match(elements.view.querySelector(".studio-workflow-next").querySelector("p").textContent, /finished video|compose/i, `next-step continuity repeated stale optional narration guidance: ${elements.view.querySelector(".studio-workflow-next").querySelector("p").textContent}`);
  assert.doesNotMatch(elements.view.querySelector(".studio-workflow-next").querySelector("p").textContent, /narration/i, "next-step continuity did not use the actual active stage");

  const pendingNarration = structuredClone(production);
  pendingNarration.progress.active_stage = "narration_lines";
  pendingNarration.progress.next_action = "Open Narration Studio and explicitly confirm the current narration before scene planning, rendering, or export can continue.";
  for (const item of pendingNarration.stages) {
    if (item.name === "narration_lines") Object.assign(item, { status: "pending", completed: false, optional_branch: "selected", approval_status: "not_required", approved: false, awaiting_human: false, awaiting_review: false });
    if (item.name === "assets") Object.assign(item, { status: "in_progress", completed: false, approved: false, approval_status: "not_required" });
    if (["edit", "compose"].includes(item.name)) Object.assign(item, { status: "pending", completed: false, approved: false, approval_status: item.name === "compose" ? "pending" : "not_required" });
  }
  await show(pendingNarration);
  assert.match(elements.view.querySelector(".studio-workflow-next").querySelector("p").textContent, /open Narration Studio and explicitly confirm/i, "pending narration did not take precedence over downstream production");
  assert.doesNotMatch(elements.view.querySelector(".studio-workflow-next").querySelector("p").textContent, /assets is in progress/i, "pending narration was hidden by an in-progress downstream stage");
  assert(button("Open via Narration Studio"), "pending narration next action does not reopen Narration Studio");
  const pendingNarrationTab = elements.tabs.querySelectorAll("button").find((node) => node.textContent === "Narration");
  assert(pendingNarrationTab && pendingNarrationTab.getAttribute("data-inactive") !== "true", "pending narration hides its required Narration destination");

  await show(production);
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "production Workflow still renders a setup evidence panel");
  assert.doesNotMatch(elements.view.textContent, /Generated setup artifacts|Setup artifact details|View setup evidence|Project context/, "production Workflow still exposes setup evidence copy");
  assert(elements.view.querySelector("[data-workflow-context]"), "production Workflow next action is missing");
  await api.switchTab("setup");
  assert(["Channel", "Competitors"].every((label) => elements.view.querySelector(".studio-setup-nav")?.textContent.includes(label)), "grouped Setup hides Channel or Competitors after early stages");
  await api.switchTab("build");
  await api.switchTab("documents");
  api.render();
  assert(elements.view.querySelectorAll("button").some((node) => node.textContent === "Create"), "continuous workflow removes document creation after early stages");
  assert(elements.view.querySelector(".studio-docside"), "production document workspace was hidden with setup controls");
  assert.doesNotMatch(elements.view.textContent, /Setup artifact details|Generated setup artifacts|Project context/, "Documents sidebar still duplicates setup evidence");
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "setup evidence panel leaked into Documents");
  assert(elements.view.querySelectorAll(".studio-doc").some((node) => node.textContent.includes("Proposal")), "real document list is missing");
  assert.equal(elements.view.querySelector(".studio-doclist").childNodes.filter((node) => node.nodeType === 3 && node.textContent === "null").length, 0, "production Documents list contains a standalone null");
  await api.switchTab("build");
  api.render();

  const complete = structuredClone(production);
  complete.progress.active_stage = null;
  complete.progress.next_action = "Every stage is complete. Review the local export.";
  for (const item of complete.stages) {
    if (item.approval_status !== "not_selected") Object.assign(item, { status: "completed", awaiting_human: false, awaiting_review: false });
  }
  await show(complete);
  assert.match(elements.view.textContent, /production work is complete/i, "completed project invents a placeholder next stage");
  assert.doesNotMatch(elements.view.querySelector(".studio-workflow-next").querySelector("p").textContent, /brief/i, "completed project reopens definition-only Brief");

  await show(production);
  const automaticDoc = {
    doc_id: "edit", title: "Edit", kind: "edit", version: 1, source: "# Edit", preview_html: "<p>Edit</p>", sha256: "a".repeat(64), projection_status: "synchronized", versions: [], canonical_stage: "edit",
    canonical_artifact: { name: "edit_decisions", sha256: "b".repeat(64), artifact: { version: "1.0" } },
  };
  api.setDocument(automaticDoc);
  api.render();
  const canonicalPanel = elements.view.querySelector(".studio-canonical-panel");
  assert(canonicalPanel, "automatic canonical panel missing");
  assert.equal(canonicalPanel.tagName, "DETAILS", "canonical Apply is no longer an advanced disclosure");
  assert.equal(canonicalPanel.hasAttribute("open"), false, "canonical Apply is expanded by default");
  assert.doesNotMatch(canonicalPanel.textContent, /reopens this gate/i, "automatic apply copy falsely says approval is normally required");
  assert.match(canonicalPanel.textContent, /without an approval gate/i, "ungated apply consequence is not explained");
  const applyButton = elements.view.querySelectorAll("button").find((node) => node.textContent === "Validate + apply structured JSON");
  const canonicalEditor = elements.view.querySelector("#canonicalArtifactEditor");
  const validCanonicalJSON = canonicalEditor.value;
  canonicalEditor.value = "{invalid";
  const invalidConfirmations = context.confirmations.length;
  applyButton.dispatch("click");
  await flush();
  assert.equal(context.confirmations.length, invalidConfirmations, "invalid JSON triggered confirmation before validation");
  assert.equal(requests.filter((request) => String(request.url).endsWith("/apply")).length, 0, "invalid JSON reached Apply");
  canonicalEditor.value = validCanonicalJSON;
  context.confirmResponse = false;
  const applyRequests = requests.filter((request) => String(request.url).endsWith("/apply")).length;
  applyButton.dispatch("click");
  await flush();
  assert.equal(requests.filter((request) => String(request.url).endsWith("/apply")).length, applyRequests, "ungated apply skipped its revision warning");
  assert.match(context.confirmations.at(-1), /without an approval gate|dependent work/i, "ungated apply warning does not explain revision consequences");
  context.confirmResponse = true;

  const gatedDoc = { ...automaticDoc, doc_id: "script", title: "Script", kind: "script", canonical_stage: "script", canonical_artifact: { name: "script", sha256: "c".repeat(64), artifact: { version: "1.0" } } };
  api.setDocument(gatedDoc);
  api.render();
  assert.match(elements.view.querySelector(".studio-canonical-panel").textContent, /reopens this gate|review this stage again/i, "gated apply copy lost its review requirement");
  const gatedApplyRequestsBeforeDirty = requests.filter((request) => String(request.url).endsWith("/apply")).length;
  const gatedApplyButtonForDirtyCheck = elements.view.querySelectorAll("button").find((node) => node.textContent === "Validate + apply structured JSON");
  context.__workflowTest.setDirty("# unsaved draft");
  context.confirmResponse = false;
  const dirtyConfirmations = context.confirmations.length;
  gatedApplyButtonForDirtyCheck.dispatch("click");
  await flush();
  assert.equal(context.confirmations.length, dirtyConfirmations + 1, "dirty draft did not retain its existing warning");
  assert.match(context.confirmations.at(-1), /unsaved Markdown/i, "automatic warning replaced the dirty-draft warning");
  assert.equal(requests.filter((request) => String(request.url).endsWith("/apply")).length, gatedApplyRequestsBeforeDirty, "cancelled dirty draft reached Apply");
  context.confirmResponse = true;
  context.__workflowTest.setDirty(null);
  const gatedApplyRequests = requests.filter((request) => String(request.url).endsWith("/apply")).length;
  const gatedConfirmations = context.confirmations.length;
  const gatedApplyButton = elements.view.querySelectorAll("button").find((node) => node.textContent === "Validate + apply structured JSON");
  gatedApplyButton.dispatch("click");
  await flush();
  assert.equal(requests.filter((request) => String(request.url).endsWith("/apply")).length, gatedApplyRequests + 1, "gated apply did not submit exactly once");
  assert.equal(context.confirmations.length, gatedConfirmations, "gated apply gained an unrelated confirmation");

  const legacy = structuredClone(production);
  delete legacy.progress;
  legacy.stages = legacy.stages.map(({ approval_status, ...item }) => item);
  await show(legacy);
  assert(elements.view.textContent.includes("Production progress"), "legacy board fallback stopped rendering");
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "legacy board fallback still renders a setup evidence panel");
  assert.doesNotMatch(elements.view.textContent, /Generated setup artifacts|Setup artifact details|View setup evidence|Project context/, "legacy board fallback still exposes setup evidence copy");

  const sourceOnly = structuredClone(production);
  sourceOnly.progress.active_stage = "narration_lines";
  sourceOnly.progress.next_action = "Open Narration Studio and explicitly confirm the current narration before scene planning, rendering, or export can continue.";
  sourceOnly.narration = {
    found: true, editable: true, title: "Narration", source_language: "en", target_language: "si",
    artifact_digest: "a".repeat(64), artifact_revision: "1", line_count: 1, revision_document: { doc_id: "script", latest_version: 1 },
    lines: [{ line_id: "s1-l001", scene_id: "s1", source_text: "Source line", translated_text: "Translated line", takes: [] }],
  };
  sourceOnly.pending_review = null;
  for (const item of sourceOnly.stages) {
    if (["research", "proposal"].includes(item.name)) {
      Object.assign(item, { status: "completed", approved: true, approval_status: "not_required", awaiting_human: false, awaiting_review: false });
    }
    if (item.name === "script") {
      Object.assign(item, { status: "completed", approved: true, approval_status: "approved", awaiting_human: false, awaiting_review: false });
    }
    if (["scene_plan", "assets", "edit", "compose", "publish"].includes(item.name)) {
      Object.assign(item, { status: "pending", approved: false, approval_status: ["compose"].includes(item.name) ? "pending" : "not_required", awaiting_human: false, awaiting_review: false });
    }
    if (item.name === "narration_lines") {
      Object.assign(item, {
        status: "in_progress", completed: false, optional_branch: "not_selected", approval_status: "stale",
        approved: false, awaiting_human: false, awaiting_review: false,
      });
    }
  }
  await show(sourceOnly);
  assert.match(elements.view.querySelector(".studio-workflow-next").querySelector("p").textContent, /narration/i, "legacy source-only narration did not remain the next required stage");
  assert(!button("Approve finished video for export") && elements.view.querySelectorAll(".studio-notes").length === 0, "unconfirmed narration exposes a downstream approval panel");
  const narrationTab = elements.tabs.querySelectorAll("button").find((node) => node.textContent === "Narration");
  assert(narrationTab && narrationTab.getAttribute("data-inactive") !== "true", "legacy source-only Narration tab is hidden instead of reopened");
  const narrationGroup = elements.view.querySelector('[data-workflow-group="narration"]');
  assert(narrationGroup && !narrationGroup.classList.contains("complete"), "legacy source-only narration is incorrectly shown as complete");
  narrationTab.dispatch("click");
  await flush();
  assert.equal(api.getState().tab, "narration", "legacy source-only Narration navigation was redirected");
  assert.equal(context.location.hash, "#narration", "Narration recovery did not preserve direct hash navigation");
  assert(!elements.view.querySelector("[data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]"), "legacy source-only project renders a narration confirmation panel");
  assert(elements.view.textContent.includes("Open production narration workbench"), "legacy source-only project lacks the target workbench launch action");
  assert(!elements.view.querySelector("[data-narration-inactive]"), "legacy source-only project still renders the removed inactive panel");
  assert(elements.view.querySelector(".studio-tablewrap"), "legacy source-only project lost the standard Narration table");

  const directNavigationRequests = requests.length;
  context.location.hash = "#narration";
  current = sourceOnly;
  await api.boot();
  await flush();
  assert.equal(api.getState().tab, "narration", "direct #narration boot did not reopen Narration Studio");
  assert(!elements.view.querySelector("[data-simple-narration-workflow], .simple-narration-continuation, [data-narration-complete]"), "direct #narration boot rendered a narration confirmation panel");
  assert(!elements.view.querySelector("[data-narration-inactive]"), "direct #narration boot restored the removed inactive panel");
  assert(elements.tabs.querySelectorAll("button").some((node) => node.textContent === "Narration" && node.getAttribute("aria-selected") === "true"), "direct #narration boot did not select Narration");
  const directRequests = requests.slice(directNavigationRequests).map((request) => String(request.url));
  assert(directRequests.some((url) => /^\/api\/studio\/[^/]+$/.test(url)), "direct #narration boot did not load the Studio aggregate");
  assert(elements.view.querySelector("[data-open-via-narration-studio]"), "direct #narration boot did not load aggregate narration recovery state");
  assert(button("Open production narration workbench"), "direct #narration boot lost the target workbench launcher");
  assert(!button("Open via Narration Studio"), "direct #narration boot retained the replacement launcher label");
  await api.switchTab("documents");
  await api.openStudioDoc("proposal", 1);
  assert.equal(api.getState().tab, "documents", "document navigation no longer opens Documents");
  assert.equal(api.getState().activeDocId, "proposal", "document navigation opened the wrong document");
  assert.equal(elements.view.querySelector(".studio-version").querySelectorAll("option").length, 2, "document version history is unavailable");
  assert(elements.view.querySelector("textarea"), "document editor is unavailable after navigation");

  return { ok: true };
}

async function boardHarness() {
  const { document, elements } = makeDocument(["app", "modal", "player"]);
  let current;
  const context = {
    console, document,
    location: { pathname: "/p/one-storm-one-street", search: "?static=1" },
    localStorage: { getItem() { return null; }, setItem() {} },
    URLSearchParams, Date, structuredClone,
    navigator: { clipboard: { writeText: async () => {} } },
    fetch: async () => ({ ok: true, json: async () => structuredClone(current) }),
    EventSource: class {},
  };
  context.keydown = (extra) => {
    const event = { key: "", preventDefault() {}, ...extra };
    for (const callback of document.listeners.keydown || []) callback(event);
  };
  context.globalThis = context;
  vm.createContext(context);
  const source = fs.readFileSync(path.join(root, "backlot/ui/board.js"), "utf8")
    .replace(/import\s*\{[\s\S]*?\}\s*from\s*"\/ui\/lib\.js";/, "");
  vm.runInContext(`${libSource}\n${source}\n;globalThis.__boardTest = { proposalApprovalState, renderApprovalReview, renderDecisions, renderDrawer, render, renderSlate, renderRail, toggleDrawer, setState: (value, stage = value.stages[0]?.name || null) => { state = normalize(value); selectedStage = stage; }, getState: () => state, getSelection: () => selectedStage };`, context, { filename: "board.js" });
  await flush();
  const api = context.__boardTest;
  current = {
    project_id: "film", title: "Film", pipeline: { pipeline_type: "openmontage-studio", stages: [] },
    stages: [
      { name: "script", status: "awaiting_human", gated: true, produces: ["script"] },
      { name: "narration_lines", status: "pending", gated: false, produces: ["narration_lines"], optional_branch: "selected", approval_status: "not_required" },
      { name: "scene_plan", status: "pending", gated: true, produces: ["scene_plan"] },
    ],
    artifacts: { script: { title: "Script", sections: [] } }, media: { renders: [], snapshots: [], music: [] }, events: [],
  };
  api.setState(current);
  const review = api.renderApprovalReview(current);
  assert.match(review.textContent, /scene plan|narration/i, "next-step continuity omitted the actual downstream stage");
  const drawer = api.renderDrawer(current);
  assert(drawer, "stage drawer missing");
  assert.equal(drawer.classList.contains("drawer-wide"), false, "ordinary stage drawer inherited decision_log layout");
  assert.equal(drawer.querySelector(".drawer-scroll-region"), null, "ordinary stage drawer inherited bounded decision scrolling");
  assert.equal(drawer.querySelector(".drawer-actions"), null, "ordinary stage drawer gained a duplicate action footer");
  assert.equal(drawer.querySelector(".drawer-raw-artifact"), null, "Board drawer still exposes raw JSON outside advanced Apply");
  assert.doesNotMatch(drawer.textContent, /"sections"\s*:/, "Board drawer renders raw canonical JSON");
  assert(drawer.querySelector(".drawer-artifact-summary"), "readable artifact summary missing");
  assert.match(drawer.textContent, /review in studio/i, "artifact drawer lacks a readable next action");
  const proposal = { ...current, stages: [
    { name: "proposal", status: "awaiting_human", gated: false, produces: ["proposal_packet"] },
    { name: "script", status: "pending", gated: true, produces: ["script"] },
  ], artifacts: { proposal_packet: { selected_concept: {}, production_plan: {}, concept_options: [] } } };
  api.setState(proposal);
  const proposalReview = api.renderApprovalReview(api.getState());
  assert.match(proposalReview.textContent, /agent recovery|automatic/i, "legacy ungated proposal checkpoint lacks recovery guidance");
  assert.doesNotMatch(proposalReview.textContent, /pending approval|record the decision/i, "legacy ungated proposal is presented as a human gate");
  assert.match(proposalReview.querySelector(".approval-review-foot").textContent, /ask the agent|restore the automatic checkpoint/i, "legacy ungated proposal lacks recovery guidance");
  assert.doesNotMatch(proposalReview.querySelector(".approval-review-foot").textContent, /after approval|record the decision/i, "legacy ungated proposal exposes decision guidance");
  const proposalOnlyDrawer = api.renderDrawer(api.getState());
  assert.equal(proposalOnlyDrawer.classList.contains("drawer-wide"), false, "proposal-only drawer changed layout without decision_log");
  assert.equal(proposalOnlyDrawer.querySelector(".drawer-actions"), null, "proposal-only drawer gained decision_log actions");
  const proposalOnlyLink = proposalOnlyDrawer.querySelector(".drawer-studio-link");
  assert.equal(proposalOnlyLink?.textContent, "Open in Studio", "proposal-only drawer lost its Studio action");
  assert.equal(proposalOnlyLink?.parentNode, proposalOnlyDrawer.querySelector(".drawer-body"), "proposal-only Studio action moved into decision_log footer");

  const automatic = { ...current, stages: [
    { name: "assets", status: "completed", gated: true, human_approved: true, produces: ["asset_manifest"] },
    { name: "edit", status: "awaiting_human", gated: false, human_approved: false, produces: ["edit_decisions"] },
    { name: "compose", status: "pending", gated: false, produces: ["render_report"] },
  ], artifacts: { edit_decisions: { version: "1.0", cuts: [] } } };
  api.setState(automatic);
  assert.match(api.renderApprovalReview(api.getState()).textContent, /agent recovery|automatic/i, "automatic recovery state lacks recovery guidance");
  assert.doesNotMatch(api.renderApprovalReview(api.getState()).textContent, /pending approval/i, "automatic recovery state is presented as a human approval gate");
  assert.doesNotMatch(api.renderSlate(api.getState()).textContent, /awaiting you/i, "automatic recovery state says the user must approve");
  assert.match(api.renderRail(api.getState()).textContent, /agent|automatic|recovery/i, "automatic recovery state has no next-step guidance");

  const legacy = structuredClone(current);
  legacy.stages = [
    { name: "script", status: "awaiting_human", gated: true, produces: ["script"] },
    { name: "scene_plan", status: "pending", gated: true, produces: ["scene_plan"] },
  ];
  api.setState(legacy);
  assert.match(api.renderApprovalReview(api.getState()).textContent, /scene plan/i, "legacy next-stage fallback regressed");
  const otherPipeline = { ...legacy, pipeline: { pipeline_type: "documentary-montage", stages: [] }, stages: [
    { name: "edit", status: "awaiting_human", gated: true, produces: ["edit_decisions"] },
    { name: "compose", status: "pending", gated: false, produces: ["render_report"] },
  ], artifacts: { edit_decisions: { version: "1.0", cuts: [{ id: "cut-1" }] } } };
  api.setState(otherPipeline);
  assert.match(api.renderApprovalReview(api.getState()).textContent, /pending approval/i, "non-Studio gated edit was hidden");
  assert.match(api.renderSlate(api.getState()).textContent, /awaiting you/i, "non-Studio gate lost its awaiting status");

  const summary = "Research confirms that one inch of rain over one acre is 27,154 gallons, and shows how runoff moves through a residential street.";
  const researchOnly = {
    project_id: "one-storm-one-street", title: "One Storm, One Street",
    pipeline: { pipeline_type: "openmontage-studio", stages: [] },
    stages: [
      { name: "research", status: "completed", gated: false, produces: ["research_brief"], review: { decision: "PASS", critical: 0, suggestions: 0, nitpicks: 0 }, partial_progress: { step: "research reviewed and complete; proposal not started pending explicit render-runtime choice" } },
      { name: "proposal", status: "pending", gated: false, produces: ["proposal_packet"] },
      { name: "script", status: "pending", gated: true, produces: ["script"] },
    ],
    artifacts: { research_brief: {
      topic: "How one storm moves across a residential street",
      research_summary: summary,
      data_points: [{ claim: "One acre-inch is 27,154 gallons." }, { claim: "Impervious cover speeds runoff." }],
      sources: [{ title: "USGS", url: "https://example.test/usgs" }, { title: "EPA", url: "https://example.test/epa" }, { title: "FEMA", url: "https://example.test/fema" }],
      angles_discovered: [
        { name: "Follow One Inch Across One Acre", hook: "Make rainfall volume visible." },
        { name: "The Street Is a Fast Lane", hook: "Follow runoff from roof to drain." },
      ],
    } },
    media: { renders: [], snapshots: [], music: [] }, events: [], has_pipeline_state: true,
  };
  api.setState(researchOnly, null);
  api.render();
  assert.equal(api.getSelection(), null, "default Overview unexpectedly opened a stage drawer");
  const landing = elements.app.querySelector(".research-landing");
  assert(landing, "default post-research Overview has no research landing");
  assert.match(landing.textContent, /Research complete/i);
  assert(landing.textContent.includes(summary), "real research summary is missing");
  assert.match(landing.textContent, /2data points/);
  assert.match(landing.textContent, /3sources/);
  assert.match(landing.textContent, /2story angles/);
  assert.match(landing.textContent, /Follow One Inch Across One Acre/);
  assert.match(landing.textContent, /Next: prepare the proposal/);
  assert.match(landing.textContent, /paste it into the same Kilo conversation/i);
  assert.match(landing.textContent, /complete it without an approval gate, then continue at Script/i);
  const layoutChildren = landing.querySelector(".research-layout").childNodes;
  assert.equal(layoutChildren[0].className, "research-next", "primary action is not first in mobile DOM order");
  assert.equal(layoutChildren[1].className, "research-evidence", "research evidence should follow the action on mobile");
  const actionChildren = landing.querySelector(".research-next").childNodes;
  const copyIndex = actionChildren.findIndex((node) => node.textContent === "Copy proposal prompt");
  const guidanceIndex = actionChildren.findIndex((node) => /paste it into the same Kilo conversation/i.test(node.textContent));
  assert(copyIndex >= 0 && guidanceIndex >= 0 && copyIndex < guidanceIndex, "copy action should precede longer guidance");
  const nextText = landing.querySelector(".research-next").visibleTextContent;
  assert(!nextText.includes("How one storm moves across a residential street"), "topic is duplicated in the action panel");
  assert.doesNotMatch(nextText, /render runtime|Remotion|HyperFrames|recommend/i, "raw runtime guidance clutters the primary action");
  assert.equal(landing.querySelector(".research-topic"), null, "research topic duplicates the project header");
  assert.match(landing.querySelector(".research-evidence").textContent, /Remotion|story angles|data points/i, "research results are not discoverable");
  const promptDisclosure = landing.querySelector(".research-prompt-disclosure");
  assert(promptDisclosure, "long prompt is not collapsible");
  assert.equal(promptDisclosure.open, false, "long prompt should start collapsed");
  assert.equal(promptDisclosure.querySelector("summary").textContent, "Show prompt");
  const prompt = landing.querySelector(".research-prompt");
  assert(prompt, "selectable proposal prompt fallback is missing");
  assert.match(prompt.textContent, /\/openmontage-video Resume/);
  assert.match(prompt.textContent, /one-storm-one-street/);
  assert.match(prompt.textContent, /at the proposal stage/);
  assert.doesNotMatch(prompt.textContent, /proposal stage only|\/openmontage-video-(?:setup|production)/);
  assert.match(prompt.textContent, /existing research brief and research/i);
  assert.match(prompt.textContent, /Remotion and HyperFrames/);
  assert.match(prompt.textContent, /recommendation/);
  assert.match(prompt.textContent, /record the person's explicit runtime choice/i);
  assert.match(prompt.textContent, /Proposal is ungated/);
  assert.match(prompt.textContent, /Do not run paid actions before their exact plans are validated/);
  const studioLink = landing.querySelectorAll("a").find((node) => node.getAttribute("href") === "/studio/one-storm-one-street");
  assert(studioLink, "working Studio workflow link is missing");
  assert.equal(studioLink.textContent, "Open Studio");
  const copyButton = landing.querySelectorAll("button").find((node) => node.textContent === "Copy proposal prompt");
  assert(copyButton, "Copy proposal prompt action is missing");
  const copied = [];
  context.navigator.clipboard.writeText = async (text) => { copied.push(text); };
  copyButton.dispatch("click");
  await flush();
  assert.deepEqual(copied, [prompt.textContent], "copy action did not copy the exact visible prompt");
  assert.equal(copyButton.textContent, "Copied", "copy success was not visible");
  assert.equal(promptDisclosure.open, false, "successful copy unexpectedly expanded the long prompt");
  const copyStatus = landing.querySelector('[role="status"]');
  assert(copyStatus && /copied/i.test(copyStatus.textContent), "copy success was not announced accessibly");
  context.navigator.clipboard.writeText = async () => { throw new Error("denied"); };
  copyButton.dispatch("click");
  await flush();
  assert.match(landing.textContent, /Copy failed. The prompt is open below. Select the text and copy it manually/i, "copy failure lacks a selectable-text recovery");
  assert.equal(promptDisclosure.open, true, "clipboard failure did not auto-open the prompt");
  assert.equal(prompt.selected, true, "clipboard failure did not select the prompt text");
  assert.equal(prompt.getAttribute("readonly"), "", "prompt fallback is not selectable text");
  assert.equal(document.activeElement, prompt, "clipboard failure did not focus the prompt");

  const fullVisualApproach = "Open on an original acre grid filling with one inch of rain, then divide the water into conceptual paths: some infiltrates, some runs across roofs and pavement, and some reaches inlets and storm sewers. Use animated brackets and a restrained water-level accent; never route the full acre-inch through one drain. Keep every label readable on a narrow phone and preserve the complete explanatory sequence through the final receiving-water shot without truncating the planned visual approach.";
  const decisionSubjects = [
    "Proposal concept direction",
    "Composition render runtime",
    "Composition authoring mode",
    "Creative renderer family",
    "Visual playbook starting point",
    "Music source for silent source-only film",
    "Production narration",
    "Zero-paid-spend production path",
  ];
  const decisions = decisionSubjects.map((subject, index) => ({
    decision_id: `d-proposal-${String(index + 1).padStart(3, "0")}`,
    stage: "proposal",
    category: ["concept_selection", "render_runtime_selection", "composition_mode", "renderer_family_selection", "playbook_selection", "music_source", "voice_selection", "budget_tradeoff"][index],
    subject,
    options_considered: [
      { option_id: `option-${index}-a`, label: `${subject} recommended label`, score: 0.9, reason: `${subject} option rationale remains complete and readable.` },
      { option_id: `option-${index}-b`, label: `${subject} alternative label`, score: 0.4, reason: "Alternative tradeoff.", rejected_because: "Not the current recommendation." },
    ],
    selected: index < 3 ? "pending" : `option-${index}-a`,
    reason: `${subject} decision reason is preserved without shortening.`,
    user_visible: true,
    user_approved: index === 7,
    confidence: 0.9,
  }));
  const fullProposal = {
    project_id: "one-storm-one-street",
    title: "One Storm, One Street",
    pipeline: { pipeline_type: "openmontage-studio", stages: [] },
    stages: [
      { name: "research", status: "completed", gated: false, produces: ["research_brief"] },
      { name: "proposal", status: "in_progress", gated: false, produces: ["proposal_packet", "decision_log"], versions: 2, timestamp: "2026-12-18T15:10:36Z" },
      { name: "script", status: "pending", gated: true, produces: ["script"] },
    ],
    artifacts: {
      proposal_packet: {
        version: "1.0",
        concept_options: [
          { id: "c1", title: "27,154 Gallons: Where the Rain Goes", hook: "One inch of rain on one acre is 27,154 gallons. Where does it go?", visual_approach: fullVisualApproach, target_audience: "Curious YouTube viewers", target_duration_seconds: 60, key_points: ["USGS calculates 27,154 gallons per acre-inch.", "Impervious cover speeds runoff.", "Drainage capacity can be exceeded."], core_message: "Rainfall divides among several paths.", cta: "Check local drainage guidance.", tone: "calm and precise", grounded_in: ["USGS acre-inch calculation"], why_this_works: "The verified acre-inch calculation supplies a memorable scale." },
          { id: "c2", title: "The Street Is a Fast Lane", hook: "Follow rain from roof to drain.", visual_approach: "Follow one conceptual street section from rooftop to receiving stream.", target_audience: "Local residents", target_duration_seconds: 60, key_points: ["Roofs reduce infiltration.", "Inlets connect streets to sewers."], core_message: "The street is connected infrastructure.", cta: "Trace the visible path near your home.", tone: "guided and practical", grounded_in: ["USGS infiltration factors"], why_this_works: "A continuous route makes the mechanism visible." },
          { id: "c3", title: "Outside the Line on the Map", hook: "Flood risk does not stop at a map boundary.", visual_approach: "Replace the binary map boundary with three preparedness panels.", target_audience: "Residents outside mapped high-risk areas", target_duration_seconds: 60, key_points: ["Flood claims occur outside high-risk areas.", "Never enter floodwater."], core_message: "Preparedness matters beyond mapped zones.", cta: "Review local flood information.", tone: "direct and reassuring", grounded_in: ["FEMA claims guidance"], why_this_works: "The claims average challenges a specific misconception." },
        ],
        selected_concept: { concept_id: "c2", rationale: "Agent recommendation for the editable proposal; the person can change or replace it through canonical apply." },
        production_plan: {
          pipeline: "openmontage-studio",
          playbook: "minimalist-diagram",
          decision_log_ref: "D:\\private\\projects\\one-storm-one-street\\decision_log.json",
          composition_mode: "atelier",
          renderer_family: "explainer-data",
          stages: [{ stage: "compose", tools: [{ tool_name: "video_compose", role: "Raw provider tool details should not fill the review." }] }],
          quality_tradeoffs: [{ tradeoff: "Atelier costs more iteration than templates.", recommendation: "Propose atelier; this is not approval.", quality_impact: "More bespoke design effort." }],
          alternative_paths: [{ description: "Original local diagrams with the runtime chosen later.", total_cost_usd: 0, quality_level: "premium", what_changes: "More setup and validation responsibility." }],
        },
        cost_estimate: { total_estimated_usd: 0, budget_cap_usd: 0, budget_verdict: "within_budget", line_items: [{ tool: "local_authoring", operation: "Author original diagrams", estimated_usd: 0, notes: "No paid provider call." }] },
        approval: { status: "pending", user_notes: "No approval or runtime selection has been recorded." },
        metadata: {
          proposal_revision: 3,
          runtime_review: {
            candidate_runtime: "hyperframes",
            approved_runtime: null,
            render_runtime_locked: false,
            recommendation_is_not_selection: true,
            presentation: {
              hyperframes: { available: true, best_for: "Original map-like vector motion.", tradeoff: "Low memory can delay rendering.", recommendation: "Conditionally recommended, not selected." },
              remotion: { available: false, best_for: "React components after setup.", tradeoff: "Dependencies are not installed.", rejected_because: "Runtime unavailable on this machine." },
            },
          },
          preflight: { verdict: "degraded", runtime_warnings: ["HyperFrames has limited available memory.", "Chrome headless shell will download on first render."] },
        },
      },
      decision_log: { version: "1.0", project_id: "one-storm-one-street", decisions },
    },
    media: { renders: [], snapshots: [], music: [] }, events: [],
  };
  api.setState(fullProposal, "proposal");
  const fullDrawer = api.renderDrawer(api.getState());
  const proposalSummary = fullDrawer.querySelector('[data-artifact="proposal_packet"]');
  const decisionSummary = fullDrawer.querySelector('[data-artifact="decision_log"]');
  assert(proposalSummary && decisionSummary, "proposal and decision_log both need readable full-artifact sections");
  assert(fullDrawer.classList.contains("drawer-wide"), "decision_log full artifact still renders as a narrow stage drawer");
  assert(fullDrawer.querySelector(".drawer-body.drawer-scroll-region"), "decision_log full artifact lacks a bounded internal scroll region");
  assert(fullDrawer.querySelector(".drawer-actions"), "decision_log full artifact lacks a persistent action region");
  assert.equal(decisionSummary.querySelectorAll(".approval-decision").length, 8, "full decision_log drawer does not render all eight saved decisions");
  assert(decisionSummary.querySelector(".current-decisions"), "decision_log drawer lacks a compact current-decision grid");
  assert.equal(proposalSummary.querySelectorAll(".approval-concept").length, 3, "full proposal drawer hides concept options");

  for (const concept of fullProposal.artifacts.proposal_packet.concept_options) {
    assert(proposalSummary.textContent.includes(concept.title), `concept title missing: ${concept.title}`);
    assert(proposalSummary.textContent.includes(concept.visual_approach), `concept visual approach was truncated: ${concept.id}`);
    assert(proposalSummary.textContent.includes(concept.why_this_works), `concept rationale was truncated: ${concept.id}`);
    assert(proposalSummary.querySelectorAll("details").some((node) => node.textContent.includes(concept.core_message) && node.textContent.includes(concept.cta)), `concept supporting details are not expandable: ${concept.id}`);
  }
  for (const decision of decisions) {
    const row = decisionSummary.querySelectorAll(".approval-decision").find((node) => node.textContent.includes(decision.subject));
    assert(row, `saved decision missing: ${decision.subject}`);
    assert(row.textContent.includes(decision.reason), `decision reason missing: ${decision.subject}`);
    const disclosures = row.querySelectorAll("details");
    assert(disclosures.every((node) => !node.open), `decision supporting details start expanded: ${decision.subject}`);
    const optionDetails = disclosures[0];
    assert(optionDetails?.textContent.includes(decision.options_considered[0].reason), `option rationale is not expandable: ${decision.subject}`);
    assert.equal(optionDetails.open, false, `option rationale starts expanded: ${decision.subject}`);
    if (decision.selected === "pending") assert.match(row.visibleTextContent, /No selection yet/, `pending decision invents a selected option: ${decision.subject}`);
    else assert(row.visibleTextContent.includes(decision.options_considered[0].label), `selected option label missing from compact summary: ${decision.subject}`);
    assert.match(row.querySelector(".approval-decision-state").textContent, decision.selected === "pending" ? /pending/i : decision.user_approved ? /approved/i : /selected/i, `decision state is misleading: ${decision.subject}`);
  }
  assert.match(proposalSummary.textContent, /Editable proposal · ungated/i, "editable proposal is presented as an approval gate");
  assert.match(proposalSummary.textContent, /Recommended/i, "unrecorded concept recommendation is presented as selected");
  assert.match(proposalSummary.textContent, /HyperFrames/i, "runtime supporting information is missing");
  assert.match(proposalSummary.textContent, /Recommended · HyperFrames/i, "runtime candidate is presented as a confirmed selection");
  assert.match(proposalSummary.textContent, /estimated cost/i, "cost supporting information is missing");
  assert.match(proposalSummary.textContent, /revision 3/i, "actual proposal revision is missing");
  assert.match(proposalSummary.textContent, /limited available memory/i, "relevant runtime warning is missing");
  assert.doesNotMatch(fullDrawer.textContent, /Item \d+|D:\\private|decision_log_ref|tool_name|video_compose|provider_menu_summary|torch|shm\.dll|raw provider tool details/i, "full drawer exposes placeholders, raw paths, tool dumps, or unrelated warnings");
  assert.doesNotMatch(proposalSummary.textContent, /\.\.\.|…$/, "full proposal drawer truncates recommendation text");
  const revisedProposal = structuredClone(fullProposal);
  revisedProposal.artifacts.decision_log.decisions.push({
    ...structuredClone(decisions[0]),
    decision_id: "d-proposal-009",
    selected: "option-0-b",
    reason: "The concept direction was revised after review.",
  });
  api.setState(revisedProposal, "proposal");
  const revisedDrawer = api.renderDrawer(api.getState());
  const currentDecisions = revisedDrawer.querySelector(".current-decisions");
  const decisionHistory = revisedDrawer.querySelector(".decision-history");
  assert(currentDecisions && decisionHistory, "revised decision history is not separated from current decisions");
  assert.equal(currentDecisions.querySelectorAll(".approval-decision").length, 8, "current decision grid hides a current decision");
  assert.equal(decisionHistory.querySelectorAll(".approval-decision").length, 1, "superseded decision revision is missing from history");
  assert.equal(decisionHistory.open, false, "full decision history starts as one long stream");
  assert.match(currentDecisions.textContent, /revised after review/i, "latest decision revision is not shown as current");
  assert.doesNotMatch(decisionHistory.visibleTextContent, /Proposal concept direction/, "collapsed history exposes the long prior decision stream");
  const railDecisions = api.renderDecisions(api.getState());
  const railCards = railDecisions.querySelectorAll(".decision-rail-card");
  assert.equal(railCards.length, 9, "right rail does not retain all current decisions plus earlier history");
  assert.equal(railCards.filter((node) => !node.parentNode || node.parentNode.className !== "decision-rail-history-list").length, 8, "right rail hides a current decision");
  assert(railCards.every((node) => !node.open), "right rail decision details start expanded");
  assert.equal(railDecisions.querySelector("details.decision-rail-history")?.open, false, "right rail renders the full history stream by default");
  assert.equal(railDecisions.querySelector("details.decision-rail-history").querySelectorAll(".decision").length, 1, "right rail history does not retain the superseded revision");
  assert.equal(railDecisions.querySelector(".panel-head .meta").textContent, "8 current · 1 earlier", "right rail does not distinguish current decisions from earlier revisions");
  api.setState(fullProposal, "proposal");
  const drawerLinks = fullDrawer.querySelectorAll("a").filter((node) => node.getAttribute("href") === "/studio/one-storm-one-street");
  assert.equal(drawerLinks.length, 1, "drawer duplicates Studio links instead of one Review in Studio action");
  assert.equal(drawerLinks[0].textContent, "Open in Studio");
  assert.equal(drawerLinks[0].parentNode, fullDrawer.querySelector(".drawer-actions"), "Open in Studio is outside the sticky action region");
  assert.match(boardCssSource, /\.drawer\.drawer-wide\s*\{[^}]*width:\s*min\(1100px,\s*100%\)/s, "decision_log drawer has no 1100px responsive width contract");
  assert.match(boardCssSource, /\.drawer\.drawer-wide\s+\.drawer-body\s*\{[^}]*max-height:\s*min\(70vh,\s*52rem\)[^}]*overflow-y:\s*auto/s, "decision_log drawer has no bounded internal scroll contract");
  assert.match(boardCssSource, /\.drawer\.drawer-wide\s+\.drawer-head\s*\{[^}]*position:\s*sticky/s, "decision_log drawer header is not sticky");
  assert.match(boardCssSource, /\.drawer\.drawer-wide\s+\.drawer-actions\s*\{[^}]*position:\s*sticky/s, "decision_log drawer actions are not sticky");
  assert.match(boardCssSource, /@media\s*\(min-width:\s*760px\)\s*\{[\s\S]*?\.drawer-wide\s+\.approval-decisions\s*\{[^}]*grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/, "desktop decision cards do not use a compact two-column grid");
  assert.match(boardCssSource, /@media\s*\(max-width:\s*520px\)\s*\{[\s\S]*?\.drawer-wide\s+\.approval-decisions\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)/, "mobile decision cards do not stack without overflow");
  assert.match(boardCssSource, /@media\s*\(min-width:\s*901px\)\s*\{[^}]*\.decision-rail-body\s*\{[^}]*max-height:[^}]*overflow-y:\s*auto/s, "desktop decisions rail has no bounded scrolling");
  assert.match(boardCssSource, /\.decision-rail-summary\s*\{[^}]*min-height:\s*44px/s, "decision disclosures lack a 44px touch target");
  const closeButton = fullDrawer.querySelector("button.drawer-close");
  assert(closeButton, "drawer Close is not a labelled keyboard button");
  assert.equal(closeButton.textContent, "Close");
  assert.equal(closeButton.getAttribute("aria-label"), "Close proposal drawer");

  const fullOverview = api.renderApprovalReview(api.getState());
  assert.equal(fullOverview, null, "ungated proposal renders an approval overview");
  assert.match(proposalSummary.textContent, /Editable proposal · ungated/i, "drawer presents proposal as an approval gate");
  assert.match(proposalSummary.textContent, /The Street Is a Fast Lane/, "drawer omits the readable recommended concept");
  assert(proposalSummary.textContent.includes(fullProposal.artifacts.proposal_packet.selected_concept.rationale), "drawer truncates the recommendation rationale");
  assert.doesNotMatch(proposalSummary.querySelector('.artifact-approval-state').textContent, /Approved|Item \d+/, "drawer retains confirmed approval labels");
  assert.match(proposalSummary.textContent, /Recommended · HyperFrames/i, "drawer presents the runtime candidate as confirmed");

  api.setState(fullProposal, null);
  api.render();
  const openFullArtifact = [...elements.app.querySelectorAll(".stage")].find((node) => node.getAttribute("data-stage-name") === "proposal");
  openFullArtifact.focus();
  openFullArtifact.dispatch("click");
  const renderedClose = elements.app.querySelector("button.drawer-close");
  assert.equal(document.activeElement, renderedClose, "opening the full drawer did not move focus into it");
  assert.equal(elements.app.querySelector(".drawer").scrolledIntoView, true, "opening the full drawer did not keep it in view");
  renderedClose.dispatch("click");
  assert.equal(api.getSelection(), null, "Close button did not close the drawer");
  const proposalTrigger = [...elements.app.querySelectorAll(".stage")].find((node) => node.getAttribute("data-stage-name") === "proposal");
  assert.equal(document.activeElement, proposalTrigger, "closing the drawer did not restore focus to its trigger");
  proposalTrigger.focus();
  api.toggleDrawer("proposal");
  context.keydown({ key: "Escape" });
  assert.equal(api.getSelection(), null, "Escape did not close the full drawer");
  const escapeReturnTrigger = [...elements.app.querySelectorAll(".stage")].find((node) => node.getAttribute("data-stage-name") === "proposal");
  assert.equal(document.activeElement, escapeReturnTrigger, "Escape did not restore drawer focus");
  assert.equal(escapeReturnTrigger.isConnected, true, "Escape restored focus to a disconnected trigger");

  api.toggleDrawer("proposal");
  elements.modal.classList.add("open");
  context.keydown({ key: "Escape" });
  assert.equal(elements.modal.classList.contains("open"), false, "Escape did not close the script modal");
  assert.equal(api.getSelection(), "proposal", "closing a modal also closed the underlying stage drawer");
  context.keydown({ key: "Escape" });
  assert.equal(api.getSelection(), null, "second Escape did not close the remaining drawer");

  const approvedProposal = structuredClone(fullProposal);
  approvedProposal.stages[1].status = "completed";
  approvedProposal.stages[1].human_approved = true;
  approvedProposal.stages[1].approved = true;
  approvedProposal.artifacts.proposal_packet.approval.status = "approved";
  approvedProposal.artifacts.proposal_packet.production_plan.render_runtime = "hyperframes";
  approvedProposal.artifacts.proposal_packet.metadata.runtime_review.approved_runtime = "hyperframes";
  approvedProposal.artifacts.proposal_packet.metadata.runtime_review.render_runtime_locked = true;
  approvedProposal.artifacts.decision_log.decisions[0].options_considered[0].option_id = "c2";
  approvedProposal.artifacts.decision_log.decisions[0].options_considered[0].label = "The Street Is a Fast Lane";
  approvedProposal.artifacts.decision_log.decisions[0].selected = "c2";
  approvedProposal.artifacts.decision_log.decisions[0].user_approved = true;
  const receiptlessApprovedProposal = structuredClone(approvedProposal);
  const completedProposalState = api.proposalApprovalState(receiptlessApprovedProposal.artifacts.proposal_packet, receiptlessApprovedProposal.stages[1]);
  assert.equal(completedProposalState.approved, false, "completed proposal was treated as an approval gate");
  assert.equal(completedProposalState.currency, "complete", "completed proposal did not use ungated completion state");
  assert.equal(completedProposalState.label, "Proposal complete · ungated", "completed proposal label is misleading");
  api.setState(receiptlessApprovedProposal, "proposal");
  const receiptlessDrawer = api.renderDrawer(api.getState());
  assert.match(receiptlessDrawer.querySelector('[data-artifact="proposal_packet"] .artifact-approval-state').textContent, /Proposal complete · ungated/, "completed drawer presented approval as a gate");
  assert.match(receiptlessDrawer.querySelector('[data-artifact="proposal_packet"]').textContent, /Continue in the same conversation at Script/, "completed proposal lacks continuation guidance");
  assert.match(receiptlessDrawer.querySelector('[data-artifact="proposal_packet"]').textContent, /Selected/, "recorded concept selection was not preserved");
  assert.match(receiptlessDrawer.querySelector('[data-artifact="proposal_packet"]').textContent, /Selected · hyperframes/i, "recorded runtime selection was not preserved");

  approvedProposal.stages[1].approval_status = "approved";
  approvedProposal.stages[1].approval_receipt = { receipt_id: "receipt-1", action: "approve", approved_fingerprint: "current" };
  const historicalApproval = api.proposalApprovalState(approvedProposal.artifacts.proposal_packet, approvedProposal.stages[1]);
  assert.equal(historicalApproval.approved, false, "legacy Proposal receipt created a new gate");
  assert.equal(historicalApproval.historicalApproval, true, "legacy Proposal receipt history was discarded");
  api.setState(approvedProposal, "proposal");
  const approvedDrawer = api.renderDrawer(api.getState());
  assert.match(approvedDrawer.querySelector('[data-artifact="proposal_packet"] .artifact-approval-state').textContent, /^Proposal complete · ungated/, "legacy receipt changed proposal gate copy");
  assert.match(approvedDrawer.querySelector('[data-artifact="decision_log"]').querySelector(".approval-decision").textContent, /The Street Is a Fast Lane/, "approved decision does not resolve its selected option label");

  for (const approvalStatus of ["legacy", "stale", "approved"]) {
    const proposalWithStatus = structuredClone(receiptlessApprovedProposal);
    proposalWithStatus.stages[1].approval_status = approvalStatus;
    const approval = api.proposalApprovalState(proposalWithStatus.artifacts.proposal_packet, proposalWithStatus.stages[1]);
    assert.equal(approval.approved, false, `${approvalStatus} proposal was treated as an approval gate`);
    assert.equal(approval.label, "Proposal complete · ungated", `${approvalStatus} proposal has misleading approval copy`);
  }

  const pendingApproval = api.proposalApprovalState(fullProposal.artifacts.proposal_packet, fullProposal.stages[1]);
  assert.equal(pendingApproval.approved, false, "active proposal was treated as approved");
  assert.equal(pendingApproval.currency, "editable", "active proposal currency changed");
  assert.equal(pendingApproval.label, "Editable proposal · ungated", "active proposal label changed");
  const completedPendingProposal = structuredClone(fullProposal);
  completedPendingProposal.stages[1].status = "completed";
  completedPendingProposal.stages[1].human_approved = false;
  const completedPendingApproval = api.proposalApprovalState(completedPendingProposal.artifacts.proposal_packet, completedPendingProposal.stages[1]);
  assert.equal(completedPendingApproval.label, "Proposal complete · ungated", "completed proposal lacked ungated completion copy");
  api.setState(completedPendingProposal, "proposal");
  const completedPendingDrawer = api.renderDrawer(api.getState());
  assert.match(completedPendingDrawer.querySelector('[data-artifact="proposal_packet"]').textContent, /Recommended/, "completed proposal recommendation was presented as selected");
  assert.match(completedPendingDrawer.querySelector('[data-artifact="proposal_packet"]').textContent, /Recommended · HyperFrames/i, "runtime candidate was presented as a confirmed selection");

  const statusOnlyApproval = structuredClone(receiptlessApprovedProposal);
  statusOnlyApproval.stages[1].approval_status = "approved";
  assert.equal(api.proposalApprovalState(statusOnlyApproval.artifacts.proposal_packet, statusOnlyApproval.stages[1]).approved, false, "approval status created a Proposal gate");
  const contradictoryApproval = structuredClone(approvedProposal);
  contradictoryApproval.stages[1].human_approved = false;
  assert.equal(api.proposalApprovalState(contradictoryApproval.artifacts.proposal_packet, contradictoryApproval.stages[1]).approved, false, "legacy receipt created a Proposal gate");
  const wrongActionReceipt = structuredClone(approvedProposal);
  wrongActionReceipt.stages[1].approval_receipt.action = "request_changes";
  assert.equal(api.proposalApprovalState(wrongActionReceipt.artifacts.proposal_packet, wrongActionReceipt.stages[1]).approved, false, "receipt action created a Proposal gate");

  const nonStudioProposal = structuredClone(receiptlessApprovedProposal);
  nonStudioProposal.pipeline.pipeline_type = "documentary-montage";
  assert.equal(api.proposalApprovalState(nonStudioProposal.artifacts.proposal_packet, nonStudioProposal.stages[1], nonStudioProposal.pipeline.pipeline_type).approved, true, "non-Studio checkpoint approval regressed");
  const nonStudioDrawerState = structuredClone(nonStudioProposal);
  api.setState(nonStudioDrawerState, "proposal");
  assert.match(api.renderDrawer(api.getState()).querySelector('[data-artifact="proposal_packet"] .artifact-approval-state').textContent, /^Approved/, "non-Studio drawer lost checkpoint approval");

  const pendingSelectionMetadata = structuredClone(receiptlessApprovedProposal);
  pendingSelectionMetadata.artifacts.proposal_packet.approval.status = "pending";
  delete pendingSelectionMetadata.artifacts.proposal_packet.production_plan.render_runtime;
  pendingSelectionMetadata.artifacts.proposal_packet.metadata.runtime_review.approved_runtime = null;
  pendingSelectionMetadata.artifacts.proposal_packet.metadata.selection_state = {
    concept: "schema_required_agent_recommendation_c2_not_locked_human_choice_pending",
    render_runtime: "unselected_human_choice_required_during_studio_approval",
  };
  api.setState(pendingSelectionMetadata, "proposal");
  const pendingSelectionDrawer = api.renderDrawer(api.getState());
  assert.match(pendingSelectionDrawer.querySelector('[data-artifact="proposal_packet"]').textContent, /Recommended/, "pending selection metadata was treated as a recorded concept selection");
  assert.doesNotMatch(pendingSelectionDrawer.querySelector('[data-artifact="proposal_packet"]').textContent, /Selected · hyperframes/i, "unselected runtime metadata was treated as a recorded runtime selection");

  const railOpenedProposal = structuredClone(fullProposal);
  api.setState(railOpenedProposal, null);
  api.render();
  const proposalRailStage = [...elements.app.querySelectorAll(".stage")].find((node) => node.getAttribute("data-stage-name") === "proposal");
  proposalRailStage.focus();
  proposalRailStage.dispatch("click");
  elements.app.querySelector("button.drawer-close").dispatch("click");
  assert.equal(document.activeElement, [...elements.app.querySelectorAll(".stage")].find((node) => node.getAttribute("data-stage-name") === "proposal"), "rail-opened drawer restored focus to the wrong trigger type");

  const sparseLegacy = structuredClone(fullProposal);
  sparseLegacy.artifacts.proposal_packet = { selected_concept: {}, production_plan: {}, cost_estimate: {}, approval: { status: "pending" }, concept_options: [] };
  sparseLegacy.artifacts.decision_log = { decisions: [] };
  api.setState(sparseLegacy, "proposal");
  const sparseDrawer = api.renderDrawer(api.getState());
  assert.equal(sparseDrawer.querySelectorAll("details").length, 0, "sparse legacy proposal renders empty disclosures");
  assert.doesNotMatch(sparseDrawer.textContent, /Quality tradeoffs \(0\)|Alternative paths \(0\)|Cost items \(0\)|Render runtime/, "sparse legacy proposal invents empty supporting sections");

  api.setState(researchOnly, "research");
  api.render();
  assert(elements.app.querySelector(".drawer"), "selected research drawer regressed");
  assert.equal(elements.app.querySelector(".research-landing"), null, "selected stage no longer shows the focused drawer");

  for (const proposalStatus of ["in_progress", "failed", "awaiting_human", "completed"]) {
    const later = structuredClone(researchOnly);
    later.stages[1].status = proposalStatus;
    if (proposalStatus === "awaiting_human" || proposalStatus === "completed") later.artifacts.proposal_packet = { production_plan: {} };
    api.setState(later, null);
    api.render();
    assert.equal(elements.app.querySelector(".research-landing"), null, `stale research handoff leaked into ${proposalStatus} proposal`);
    assert.doesNotMatch(elements.app.textContent, /Copy proposal prompt|\/openmontage-video-(?:setup|production)/, `stale proposal prompt leaked into ${proposalStatus} proposal`);
    if (["in_progress", "failed"].includes(proposalStatus)) {
      assert.match(elements.app.textContent, proposalStatus === "failed" ? /Proposal needs attention/i : /Proposal in progress/i, `${proposalStatus} proposal has no useful empty-state status`);
    }
    if (proposalStatus === "completed") {
      assert.match(elements.app.textContent, /Proposal complete/);
      assert.doesNotMatch(elements.app.querySelector(".proposal-state").textContent, /approved/i, "completed checkpoint without a receipt was presented as approved");
    }
  }

  const activeScript = structuredClone(researchOnly);
  activeScript.stages[1].status = "completed";
  activeScript.stages[2].status = "in_progress";
  api.setState(activeScript, null);
  api.render();
  assert.match(elements.app.textContent, /Script in progress/);
  assert.doesNotMatch(elements.app.textContent, /Copy proposal prompt|\/openmontage-video-(?:setup|production)/, "active script retained the stale proposal handoff");

  const readyScript = structuredClone(activeScript);
  readyScript.stages[2].status = "awaiting_human";
  api.setState(readyScript, null);
  api.render();
  assert.equal(elements.app.querySelector(".proposal-state"), null, "later review gate was duplicated by a status panel");
  assert.match(elements.app.querySelector(".approval-review").textContent, /script is ready for your review/i);
  assert.doesNotMatch(elements.app.textContent, /Copy proposal prompt|\/openmontage-video-(?:setup|production)/, "gated script retained the stale proposal handoff");

  const completedScript = structuredClone(activeScript);
  completedScript.stages[2].status = "completed";
  completedScript.stages[2].human_approved = true;
  api.setState(completedScript, null);
  api.render();
  assert.doesNotMatch(elements.app.textContent, /Proposal complete|Copy proposal prompt|\/openmontage-video-(?:setup|production)/, "advanced script retained an earlier proposal panel");

  const receiptlessProposal = structuredClone(researchOnly);
  receiptlessProposal.stages[1].status = "completed";
  receiptlessProposal.stages[1].human_approved = true;
  api.setState(receiptlessProposal, null);
  api.render();
  assert.match(elements.app.querySelector(".proposal-state").textContent, /Proposal complete/, "receiptless legacy approval was not described neutrally");
  assert.doesNotMatch(elements.app.querySelector(".proposal-state").textContent, /approved/i, "receiptless legacy approval was presented as verified");

  const statusOnlyProposal = structuredClone(receiptlessProposal);
  statusOnlyProposal.stages[1].approval_status = "approved";
  api.setState(statusOnlyProposal, null);
  api.render();
  assert.match(elements.app.querySelector(".proposal-state").textContent, /Proposal complete/, "approval status without a receipt was treated as verified");
  assert.doesNotMatch(elements.app.querySelector(".proposal-state").textContent, /approved/i, "approval status without a receipt produced approval copy");

  const verifiedProposal = structuredClone(receiptlessProposal);
  verifiedProposal.stages[1].approved = true;
  verifiedProposal.stages[1].approval_status = "approved";
  verifiedProposal.stages[1].approval_receipt = { receipt_id: "receipt-1", action: "approve" };
  api.setState(verifiedProposal, null);
  api.render();
  assert.match(elements.app.querySelector(".proposal-state").textContent, /Proposal complete/, "legacy Proposal receipt was acknowledged as a current gate");
  assert.doesNotMatch(elements.app.querySelector(".proposal-state").textContent, /Proposal approved|recorded Studio approval/, "legacy Proposal receipt created approval copy");
  return { ok: true };
}

const results = [];
for (const [name, run] of [["studio", studioHarness], ["board", boardHarness]]) {
  try {
    await run();
    results.push({ name, ok: true });
  } catch (error) {
    results.push({ name, ok: false, error: error.message, stack: error.stack });
  }
}
console.log(JSON.stringify(results));
if (results.some((result) => !result.ok)) process.exitCode = 1;
