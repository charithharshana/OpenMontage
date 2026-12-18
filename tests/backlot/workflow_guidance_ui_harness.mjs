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
    this.listeners = {};
    this.className = "";
    this.classList = new ClassList(this);
    this.style = {};
    this.dataset = {};
    this.value = "";
    this.disabled = false;
    this._innerHTML = "";
  }
  append(...children) {
    for (const child of children.flat()) {
      const node = child != null && child.nodeType ? child : new Node("", String(child));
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
  focus() { document.activeElement = this; }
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
    createElement(tag) { return new Node(tag); },
    createTextNode(text) { return new Node("", text); },
    createDocumentFragment() { return new Node("fragment"); },
    addEventListener() {},
  };
  return { document, elements };
}

const stage = (name, status = "pending", extra = {}) => ({
  name,
  label: name.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase()),
  status,
  gate: !["research", "edit", "compose"].includes(name),
  gated: !["research", "edit", "compose"].includes(name),
  approved: status === "completed",
  approval_status: status === "completed" ? (extra.gate === false ? "not_required" : "approved") : "pending",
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
      stage("research", "completed", { gate: false, gated: false, half: "setup" }),
      stage("proposal", "awaiting_human", {
        half: "setup",
        artifacts: [{ name: "proposal_packet", label: "Proposal packet", available: true, title: "Flood map" }],
        documents: [{ doc_id: "proposal", title: "Proposal", kind: "proposal", latest_version: 2 }],
      }),
      stage("script", "pending", { half: "setup" }),
      stage("narration_lines", "pending", { optional: true, half: "production" }),
      stage("scene_plan", "pending", { half: "production" }),
      stage("assets", "pending", { half: "production" }),
      stage("edit", "pending", { gate: false, gated: false, half: "production" }),
      stage("compose", "pending", { gate: false, gated: false, half: "production" }),
      stage("publish", "pending", { half: "production" }),
    ],
    progress: { pipeline_type: "openmontage-studio", pipeline_label: "OpenMontage Studio", active_stage: "proposal", next_action: "Review proposal", setup_documents: [{ doc_id: "proposal", title: "Proposal", latest_version: 1 }] },
    documents: [{ doc_id: "proposal", title: "Proposal", kind: "proposal", latest_version: 2, updated_at: "2026-12-18T00:00:00Z" }],
    channel_profile: { name: "Channel" }, competitors: [], gate_log: [],
    pending_review: { stage: "proposal", review_fingerprint: "review", render_runtime: null, candidate_runtime: "hyperframes", runtime_options: ["hyperframes", "ffmpeg"] },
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
      if (String(url).includes("/api/project/")) payload = { title: "Film", pipeline: { pipeline_type: "openmontage-studio" }, stages: context.__workflowTest ? context.__workflowTest.getState().snapshot.stages : current.stages, last_activity: 0 };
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
    .replace('import { el, fmtAgo, fmtDuration, fmtMoney, getJSON, projectBreadcrumb, projectViewTabs } from "/ui/lib.js";', "");
  vm.runInContext(`${libSource}\n${source}\n;globalThis.__workflowTest = { render, switchTab, applyAggregate, openStudioDoc, loadDoc, loadBoard, renderNarration, boot, getState: () => ({ snapshot, boardState, activeDoc, activeDocId, tab }) , setDocument: (doc) => { activeDoc = doc; activeDocId = doc.doc_id; docDraft = doc.source; docDirty = false; tab = "documents"; }, setDirty: (value) => { docDraft = value == null ? activeDoc.source : value; docDirty = value != null; }, setTab: (value) => { tab = value; } };`, context, { filename: "studio.js" });
  await flush();
  const api = context.__workflowTest;
  const show = async (next) => {
    current = next;
    api.applyAggregate(structuredClone(next));
    await api.loadBoard();
    api.setTab("overview");
    api.render();
  };
  const button = (label) => elements.view.querySelectorAll("button").find((node) => node.textContent === label);

  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "Workflow still renders a setup evidence panel");
  assert.doesNotMatch(elements.view.textContent, /Generated setup artifacts|Setup artifact details|View setup evidence|Project context/, "first-time Workflow still exposes setup evidence copy");
  assert(elements.view.querySelector(".studio-next"), "Workflow next action is missing");
  assert(elements.view.querySelectorAll(".studio-artifact-details").some((node) => node.textContent.includes("Proposal packet")), "stage artifact projection was removed with the setup panel");
  assert(["Workflow", "Documents", "Narration"].every((label) => elements.tabs.querySelectorAll("button").some((node) => node.textContent === label)), "Workflow, Documents, or optional Narration navigation is missing");
  api.switchTab("documents");
  api.render();
  assert(elements.view.querySelector(".studio-docside"), "first-time document workspace is missing");
  assert(elements.view.querySelectorAll(".studio-doc").some((node) => node.textContent.includes("Proposal")), "first-time Documents list is missing without the setup panel");
  assert(elements.view.querySelectorAll("button").some((node) => node.textContent === "Create"), "setup document creation controls are missing");
  assert.equal(elements.view.querySelector(".studio-doclist").childNodes.filter((node) => node.nodeType === 3 && node.textContent === "null").length, 0, "setup Documents list contains a standalone null");
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "setup evidence panel leaked into Documents");
  api.switchTab("overview");
  api.render();

  const decision = elements.view.querySelector(".studio-decision");
  assert(decision, "proposal review did not render");
  assert.match(decision.textContent, /one more confirmation/i, "runtime approval lacks an explicit final confirmation");
  const picker = decision.querySelector('[aria-label="Render runtime for proposal approval"]');
  picker.value = "hyperframes";
  const before = requests.filter((request) => String(request.url).endsWith("/decision")).length;
  context.confirmResponse = false;
  button("Approve stage").dispatch("click");
  await flush();
  assert.equal(requests.filter((request) => String(request.url).endsWith("/decision")).length, before, "runtime approval skipped confirmation");
  assert(context.confirmations.at(-1).includes("hyperframes"), "confirmation does not name the selected runtime");
  assert(context.confirmations.at(-1).includes("locked"), "confirmation does not explain the runtime lock");
  context.confirmResponse = true;
  button("Approve stage").dispatch("click");
  await flush();
  await flush();
  await flush();
  assert.equal(requests.filter((request) => String(request.url).endsWith("/decision")).length, before + 1, "confirmed runtime approval did not submit exactly once");

  const production = structuredClone(api.getState().snapshot);
  production.pending_review = null;
  production.progress.active_stage = "compose";
  production.progress.next_action = "Next: approve narration lines";
  for (const item of production.stages) {
    if (["research", "proposal", "script"].includes(item.name)) Object.assign(item, { status: "completed", approved: true, approval_status: "approved", awaiting_human: false, awaiting_review: false });
    if (item.name === "narration_lines") Object.assign(item, { status: "completed", approval_status: "not_selected", approved: false, awaiting_human: false, awaiting_review: false });
    if (["scene_plan", "assets"].includes(item.name)) Object.assign(item, { status: "completed", approved: true, approval_status: "approved" });
    if (item.name === "edit") Object.assign(item, { status: "completed", approved: true, approval_status: "not_required" });
    if (item.name === "compose") Object.assign(item, { status: "in_progress", approved: false, approval_status: "pending" });
  }
  await show(production);
  assert.match(elements.view.querySelector(".studio-next").textContent, /compose/i, `next-step continuity repeated stale optional narration guidance: ${elements.view.querySelector(".studio-next").textContent}`);
  assert.doesNotMatch(elements.view.querySelector(".studio-next").textContent, /narration/i, "next-step continuity did not use the actual active stage");
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "production Workflow still renders a setup evidence panel");
  assert.doesNotMatch(elements.view.textContent, /Generated setup artifacts|Setup artifact details|View setup evidence|Project context/, "production Workflow still exposes setup evidence copy");
  assert(elements.view.querySelector(".studio-next"), "production Workflow next action is missing");
  assert(!elements.tabs.querySelectorAll("button").some((node) => ["Channel", "Competitors"].includes(node.textContent)), "setup editing tabs remain visible during production");
  api.switchTab("documents");
  api.render();
  assert.equal(elements.view.querySelectorAll("button").some((node) => node.textContent === "Create"), false, "setup document creation remains visible in production");
  assert(elements.view.querySelector(".studio-docside"), "production document workspace was hidden with setup controls");
  assert.doesNotMatch(elements.view.textContent, /Setup artifact details|Generated setup artifacts|Project context/, "Documents sidebar still duplicates setup evidence");
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "setup evidence panel leaked into Documents");
  assert(elements.view.querySelectorAll(".studio-doc").some((node) => node.textContent.includes("Proposal")), "real document list is missing");
  assert.equal(elements.view.querySelector(".studio-doclist").childNodes.filter((node) => node.nodeType === 3 && node.textContent === "null").length, 0, "production Documents list contains a standalone null");
  api.switchTab("overview");
  api.render();

  const complete = structuredClone(production);
  complete.progress.active_stage = null;
  complete.progress.next_action = "Every stage is complete. Review the published export.";
  for (const item of complete.stages) {
    if (item.approval_status !== "not_selected") Object.assign(item, { status: "completed", awaiting_human: false, awaiting_review: false });
  }
  await show(complete);
  assert.match(elements.view.querySelector(".studio-next").textContent, /all applicable stages are complete/i, "completed project invents a placeholder next stage");
  assert.doesNotMatch(elements.view.querySelector(".studio-next").textContent, /brief/i, "completed project reopens definition-only Brief");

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
  assert.match(canonicalPanel.textContent, /automatic stage/i, "automatic apply consequence is not explained");
  assert.match(canonicalPanel.textContent, /awaiting review|recovery/i, "automatic apply does not warn about the current backend recovery state");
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
  assert.equal(requests.filter((request) => String(request.url).endsWith("/apply")).length, applyRequests, "automatic apply skipped its recovery warning");
  assert.match(context.confirmations.at(-1), /automatic|awaiting review|agent/i, "automatic apply warning does not explain the recovery path");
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
  legacy.stages = legacy.stages.map(({ half, approval_status, ...item }) => item);
  await show(legacy);
  assert(elements.view.textContent.includes("Workflow overview"), "legacy board fallback stopped rendering");
  assert.equal(elements.view.querySelectorAll("[data-setup-evidence], [data-setup-context], .studio-setup-disclosure").length, 0, "legacy board fallback still renders a setup evidence panel");
  assert.doesNotMatch(elements.view.textContent, /Generated setup artifacts|Setup artifact details|View setup evidence|Project context/, "legacy board fallback still exposes setup evidence copy");

  const sourceOnly = structuredClone(production);
  sourceOnly.progress.active_stage = "narration_lines";
  sourceOnly.pending_review = { stage: "narration_lines", review_fingerprint: "stale-review" };
  for (const item of sourceOnly.stages) {
    if (["research", "proposal", "script"].includes(item.name)) {
      Object.assign(item, { status: "completed", approved: true, approval_status: "approved", awaiting_human: false, awaiting_review: false });
    }
    if (["scene_plan", "assets", "edit", "compose", "publish"].includes(item.name)) {
      Object.assign(item, { status: "pending", approved: false, approval_status: "pending", awaiting_human: false, awaiting_review: false });
    }
    if (item.name === "narration_lines") {
      Object.assign(item, {
        status: "awaiting_human", optional_branch: "not_selected", approval_status: "not_selected",
        approved: false, awaiting_human: true, awaiting_review: true,
      });
    }
  }
  await show(sourceOnly);
  assert.match(elements.view.querySelector(".studio-next").textContent, /scene plan/i, "source-only narration remains the next required stage");
  assert.doesNotMatch(elements.view.querySelector(".studio-next").textContent, /narration/i, "source-only narration appears in next-action guidance");
  assert(!elements.view.querySelector(".studio-decision"), "source-only narration exposes an approval panel");
  assert.doesNotMatch(elements.view.textContent, /Review gate · Narration/);
  const inactiveNarrationTab = elements.tabs.querySelectorAll("button").find((node) => node.textContent === "Narration");
  assert(inactiveNarrationTab, "source-only film hides the Narration tab");
  assert.equal(inactiveNarrationTab.getAttribute("data-inactive"), "true", "source-only Narration tab is not marked inactive");
  assert(inactiveNarrationTab.classList.contains("inactive"), "source-only Narration tab lacks its inactive style");
  const narrationStep = elements.view.querySelectorAll("li.studio-step").find((node) => node.textContent.includes("Narration"));
  assert(narrationStep.classList.contains("skipped"), "source-only narration is not visually skipped");
  assert(!narrationStep.classList.contains("current"), "source-only narration remains current");
  assert.doesNotMatch(narrationStep.textContent, /Approval required|Waiting for you/);
  const narrationRequestsBeforeInactiveNavigation = requests.filter((request) => String(request.url).includes("/narration")).length;
  inactiveNarrationTab.dispatch("click");
  await flush();
  assert.equal(api.getState().tab, "narration", "source-only Narration navigation redirected away from the inactive tab");
  assert.equal(context.location.hash, "#narration", "source-only Narration navigation did not preserve direct hash navigation");
  const inactivePanel = elements.view.querySelector("[data-narration-inactive]");
  assert(inactivePanel, "source-only Narration tab does not render an inactive panel");
  assert.match(inactivePanel.textContent, /Production narration was not selected for this film/);
  assert.match(inactivePanel.textContent, /Translation, AI33 generation, ASR, and approval are inactive/);
  assert.deepEqual(inactivePanel.querySelectorAll("button").map((node) => node.textContent), ["Back to Workflow"], "source-only inactive panel exposes production or paid controls");
  assert.equal(inactivePanel.querySelectorAll("input, select, textarea, table, [contenteditable]").length, 0, "source-only inactive panel exposes narration workbench fields");
  assert.doesNotMatch(elements.view.textContent, /Open production narration workbench|Select production narration|prepare lines|Record|Re-record|Generate AI33|AI33 clone voice|Approve stage|Request changes/);
  assert.equal(requests.filter((request) => String(request.url).includes("/narration")).length, narrationRequestsBeforeInactiveNavigation, "source-only Narration navigation requested narration data or a voice catalog");
  inactivePanel.querySelector("button").dispatch("click");
  assert.equal(api.getState().tab, "overview", "Back to Workflow did not return to Workflow");
  assert.equal(context.location.hash, "", "Back to Workflow left a stale Narration hash");

  const directNavigationRequests = requests.length;
  context.location.hash = "#narration";
  current = sourceOnly;
  await api.boot();
  await flush();
  assert.equal(api.getState().tab, "narration", "direct #narration boot did not open the inactive tab");
  assert(elements.view.querySelector("[data-narration-inactive]"), "direct #narration boot did not render the inactive explanation");
  assert(elements.tabs.querySelectorAll("button").some((node) => node.textContent === "Narration" && node.getAttribute("aria-selected") === "true"), "direct #narration boot did not select the visible inactive tab");
  const directRequests = requests.slice(directNavigationRequests).map((request) => String(request.url));
  assert(directRequests.some((url) => /^\/api\/studio\/[^/]+$/.test(url)), "direct #narration boot did not load the Studio aggregate");
  assert(!directRequests.some((url) => url.includes("/narration")), `direct #narration boot requested narration data or a voice catalog: ${directRequests.join(", ")}`);
  api.switchTab("documents");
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
    location: { pathname: "/p/film", search: "?static=1" },
    localStorage: { getItem() { return null; }, setItem() {} },
    URLSearchParams, Date, structuredClone,
    fetch: async () => ({ ok: true, json: async () => structuredClone(current) }),
    EventSource: class {},
  };
  context.globalThis = context;
  vm.createContext(context);
  const source = fs.readFileSync(path.join(root, "backlot/ui/board.js"), "utf8")
    .replace(/import\s*\{[\s\S]*?\}\s*from\s*"\/ui\/lib\.js";/, "");
  vm.runInContext(`${libSource}\n${source}\n;globalThis.__boardTest = { renderApprovalReview, renderDrawer, render, renderSlate, renderRail, setState: (value) => { state = normalize(value); selectedStage = value.stages[0]?.name || null; }, getState: () => state };`, context, { filename: "board.js" });
  await flush();
  const api = context.__boardTest;
  current = {
    project_id: "film", title: "Film", pipeline: { pipeline_type: "openmontage-studio", stages: [] },
    stages: [
      { name: "script", status: "awaiting_human", gated: true, produces: ["script"] },
      { name: "narration_lines", status: "awaiting_human", gated: true, human_approved: false, produces: ["narration_lines"], optional_branch: "not_selected", approval_status: "not_selected" },
      { name: "scene_plan", status: "pending", gated: true, produces: ["scene_plan"] },
    ],
    artifacts: { script: { title: "Script", sections: [] } }, media: { renders: [], snapshots: [], music: [] }, events: [],
  };
  api.setState(current);
  const review = api.renderApprovalReview(current);
  assert.match(review.textContent, /scene plan/i, "next-step continuity did not skip the source-only narration branch");
  assert.doesNotMatch(review.querySelector(".approval-review-foot").textContent, /unlocks narration/i, "board promises an unselected optional stage");
  const drawer = api.renderDrawer(current);
  assert(drawer, "stage drawer missing");
  assert.equal(drawer.querySelector(".drawer-raw-artifact"), null, "Board drawer still exposes raw JSON outside advanced Apply");
  assert.doesNotMatch(drawer.textContent, /"sections"\s*:/, "Board drawer renders raw canonical JSON");
  assert(drawer.querySelector(".drawer-artifact-summary"), "readable artifact summary missing");
  assert.match(drawer.textContent, /open studio/i, "artifact drawer lacks a readable next action");
  const proposal = { ...current, stages: [
    { name: "proposal", status: "awaiting_human", gated: true, produces: ["proposal_packet"] },
    { name: "script", status: "pending", gated: true, produces: ["script"] },
  ], artifacts: { proposal_packet: { selected_concept: {}, production_plan: {}, concept_options: [] } } };
  api.setState(proposal);
  const proposalReview = api.renderApprovalReview(api.getState());
  assert.match(proposalReview.textContent, /open Studio to review and approve the proposal/i, "proposal next step is not surfaced");
  assert.doesNotMatch(proposalReview.textContent, /choose (a )?render runtime|one more confirmation/i, "Board invents runtime controls absent from its payload");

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
  return { ok: true };
}

const results = [];
for (const [name, run] of [["studio", studioHarness], ["board", boardHarness]]) {
  try {
    await run();
    results.push({ name, ok: true });
  } catch (error) {
    results.push({ name, ok: false, error: error.message });
  }
}
console.log(JSON.stringify(results));
if (results.some((result) => !result.ok)) process.exitCode = 1;
