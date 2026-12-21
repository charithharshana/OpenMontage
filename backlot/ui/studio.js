// Backlot Studio — versioned documents, stage progress, narration takes, and
// the Script/finished-video checks. SSE refreshes use the same focused/dirty
// editor guards as the heartbeat fallback.

import { el, fmtAgo, fmtDuration, fmtMoney, getJSON, projectBreadcrumb, projectViewTabs, subscribe } from "/ui/lib.js";

const rawId = location.pathname.split("/studio/")[1] || "";
const projectId = decodeURIComponent(rawId);
const pid = encodeURIComponent(projectId);
const tokenMeta = document.querySelector('meta[name="backlot-token"]');
const TOKEN = tokenMeta ? tokenMeta.getAttribute("content") : "";

const view = document.getElementById("view");
const tabsNav = document.getElementById("tabs");
const crumbsHost = document.getElementById("crumbs");
const projectTabsHost = document.getElementById("projectTabs");
const titleEl = document.getElementById("studioTitle");
const projectIdLabel = document.getElementById("projectIdLabel");
const headerChips = document.getElementById("studioHeaderChips");
const headerStatus = document.getElementById("studioHeaderStatus");
const savedBadge = document.getElementById("savedBadge");
const savedText = document.getElementById("savedText");

const THEME_KEY = "backlot.theme";
document.documentElement.dataset.theme = localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";

let tab = "documents";
let legacyStatusView = false;
let legacyStatusHash = "";
let snapshot = null;          // /api/studio payload
let boardState = null;        // /api/project state (read-only)
let activeDocId = null;
let activeDoc = null;         // {version, source, preview_html, versions}
let docDraft = null;          // string while editing
let docDirty = false;
let docSaving = false;
let docPreviewTimer = null;
let docPreviewSequence = 0;
let docActionError = "";
let scriptTranslation = null;
let scriptTranslationError = "";
let scriptTranslationBusy = false;
let narrationPreparing = false;
let narrationCompleting = false;
let narrationWorkflowStatus = "";
let setupSection = "channel";
let channelDraft = null;
let channelDirty = false;
let narration = null;
let narrationDraft = null;    // {digest, targetLanguage, texts: {lineId: string}}
let narrationDirty = false;
let narrationError = "";
let narrationSaving = false;
let busy = false;
let refreshing = false;
let deleteDialogOpen = false;
let deleteSucceeded = false;
let lastAggregateSignature = "";
let newActivity = false;
// Gate notes and focused or dirty editors survive background refresh.
const decisionNotes = new Map();
let refreshTimer = null;
let eventSource = null;
let refreshGeneration = 0;
let refreshQueued = false;
let finishedVideoPlayed = false;
let finishedVideoUrl = "";
let finishedVideoSha256 = "";

// Reusable profile library (OpenMontage-wide, stored outside any project).
// Each kind loads lazily the first time its tab renders.
const library = {
  channels: { items: null, error: "", loading: false },
  competitors: { items: null, error: "", loading: false },
};

const authHeaders = (extra = {}) => ({ "X-Backlot-Token": TOKEN, ...extra });

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: authHeaders(options.headers || {}),
  });
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    let structuredDetail = false;
    try {
      const body = await res.json();
      if (body && typeof body.detail === "string") detail = body.detail;
      else if (body && body.detail != null) structuredDetail = true;
    } catch { /* non-JSON error */ }
    const error = new Error(detail);
    error.structuredDetail = structuredDetail;
    throw error;
  }
  return res.status === 204 ? null : res.json();
}

const sendJSON = (path, method, body) => api(path, {
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

function setBadge(text, tone = "") {
  savedText.textContent = text;
  savedBadge.classList.toggle("idle", tone !== "ok" && tone !== "warn");
  savedBadge.style.color = tone === "warn" ? "var(--amber)" : tone === "err" ? "var(--red)" : "";
}

function flash(text, tone = "ok") {
  setBadge(text, tone);
  const feedback = narrationStudioOpen && activeNarrationPopup()?.querySelector(".narration-popup-feedback");
  if (feedback) {
    feedback.textContent = text;
    feedback.dataset.tone = tone;
  }
  setTimeout(() => { if (!docDirty && !channelDirty && !narrationDirty) setBadge("READY"); }, 2600);
}

function isDirty() {
  return docDirty || channelDirty || narrationDirty;
}

function guardUnsaved(next) {
  if (!isDirty()) return true;
  return window.confirm("Discard unsaved changes and continue?");
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

const STUDIO_TABS = [
  ["setup", "Setup", "Channel and competitor context"],
  ["documents", "Documents", "Source Script and versioned production documents"],
  ["narration", "Narration", "Narration lines, production translation, voice takes, and transcripts"],
  ["build", "Build", "Scenes, assets, edit, and finished-video review"],
  ["export", "Export", "Reviewed local delivery"],
];
const GENERIC_TABS = [
  ["documents", "Documents", "Versioned project documents and stage checks"],
  ["progress", "Progress", "Stage progress and direct document links"],
  ["channel", "Channel", "Channel profile and reusable library"],
  ["competitors", "Competitors", "Competitor profiles and snapshots"],
  ["narration", "Narration", "Optional production narration and local takes"],
];
const HASH_ALIASES = {
  overview: "build",
  workflow: "build",
  progress: "build",
  channel: "setup",
  competitors: "setup",
};

function pipelineType() {
  return (snapshot && snapshot.progress && snapshot.progress.pipeline_type)
    || (snapshot && snapshot.pipeline_type)
    || (boardState && boardState.pipeline && boardState.pipeline.pipeline_type)
    || "";
}

function isSimplePipeline() {
  return pipelineType() === "openmontage-simple";
}

function visibleTabs() {
  return isStudioPipeline() || isSimplePipeline() ? STUDIO_TABS : GENERIC_TABS;
}

function tabFromHash() {
  const name = location.hash.replace(/^#/, "");
  legacyStatusView = (isStudioPipeline() || isSimplePipeline()) && ["progress", "overview", "workflow"].includes(name);
  legacyStatusHash = legacyStatusView ? name : "";
  if (!isStudioPipeline() && !isSimplePipeline()) {
    if (name === "overview" || name === "workflow") return "progress";
    return GENERIC_TABS.some(([id]) => id === name) ? name : "documents";
  }
  if (name === "channel") setupSection = "channel";
  if (name === "competitors") setupSection = "competitors";
  const resolved = HASH_ALIASES[name] || name;
  return STUDIO_TABS.some(([id]) => id === resolved) ? resolved : "documents";
}

function syncTabHash({ push = false } = {}) {
  const preserveLegacy = legacyStatusView && (isStudioPipeline() || isSimplePipeline());
  const legacyHash = legacyStatusHash || "progress";
  const suffix = tab === "documents" && !preserveLegacy ? "" : `#${preserveLegacy ? legacyHash : tab}`;
  const url = location.pathname + location.search + suffix;
  if (location.pathname + location.search + location.hash === url) return;
  if (push) history.pushState(null, "", url);
  else history.replaceState(null, "", url);
}

function sourceOnlyNarrationSelected(stages) {
  return (isStudioPipeline() || isSimplePipeline()) && (stages || []).some((stage) => stage.name === "narration_lines"
    && (stage.optional_branch === "not_selected" || stage.approval_status === "not_selected"));
}

function renderTabs() {
  tabsNav.innerHTML = "";
  const stages = (snapshot && snapshot.stages) || (boardState && boardState.stages) || [];
  const sourceOnly = sourceOnlyNarrationSelected(stages);
  for (const [id, label, hint] of visibleTabs()) {
    const inactive = sourceOnly && id === "narration";
    tabsNav.append(el("button", {
      type: "button",
      class: `studio-tab${tab === id ? " on" : ""}${inactive ? " inactive" : ""}`,
      role: "tab",
      title: inactive ? "Production narration was not selected for this film" : hint,
      "aria-selected": tab === id ? "true" : "false",
      "data-inactive": inactive ? "true" : null,
      onclick: () => switchTab(id),
    }, label));
  }
}

async function switchTab(next, { push = true } = {}) {
  const recorderCancellable = (simpleRecording?.recorder || simpleRecordingStarting) && !simpleRecordingUploading && !narrationCompleting && !narrationConsentConflictBlocked() && !narrationVoiceConsent;
  if (narrationInteractionBlocked({ recordingPreview: true }) && !recorderCancellable) return;
  const previousNavigation = {
    tab, legacyStatusView, legacyStatusHash, setupSection,
    hash: location.hash,
  };
  const navigationGeneration = ++bootGeneration;
  if ((isStudioPipeline() || isSimplePipeline()) && ["progress", "overview", "workflow"].includes(next)) {
    legacyStatusView = true;
    legacyStatusHash = next;
    next = "build";
  } else {
    legacyStatusView = false;
    legacyStatusHash = "";
  }
  if ((isStudioPipeline() || isSimplePipeline()) && (next === "channel" || next === "competitors")) {
    setupSection = next === "channel" ? "channel" : "competitors";
    next = "setup";
  }
  if (!visibleTabs().some(([id]) => id === next)) {
    tabFromHash();
    renderTabs();
    render();
    return;
  }
  if (next === tab) {
    syncTabHash({ push });
    render();
    return;
  }
  if (!guardUnsaved(next)) {
    if (navigationGeneration === bootGeneration) {
      tab = previousNavigation.tab;
      legacyStatusView = previousNavigation.legacyStatusView;
      legacyStatusHash = previousNavigation.legacyStatusHash;
      setupSection = previousNavigation.setupSection;
      if (location.hash !== previousNavigation.hash) history.replaceState(null, "", `${location.pathname}${location.search}${previousNavigation.hash}`);
      renderTabs();
      render();
    }
    return;
  }
  if (simpleRecording || recorderCancellable) releaseSimpleRecording();
  if (narrationStudioOpen) closeNarrationStudio();
  if (tab === "narration") stopNarrationTrack();
  narrationStudioOpen = false;
  docDirty = false;
  channelDirty = false;
  if (narrationDirty) resetNarrationDraft();
  tab = next;
  syncTabHash({ push });
  renderTabs();
  render();
  if (next === "documents" && !activeDoc) {
    await openPreferredInitialDocument();
    if (navigationGeneration === bootGeneration && tab === "documents") render();
  }
  if (next === "setup" || next === "channel" || next === "competitors") {
    for (const kind of ["channels", "competitors"]) {
      if (!library[kind].items && !library[kind].loading) {
        loadLibrary(kind).then(() => { if (tab === "setup" || tab === kind.slice(0, -1)) render(); });
      }
    }
  }
  if (next === "narration" && !sourceOnlyNarrationSelected((snapshot && snapshot.stages) || (boardState && boardState.stages) || [])) {
    api(`/api/studio/${pid}/narration`).then((fresh) => {
      if (tab === "narration" && navigationGeneration === bootGeneration && !narrationDirty) { applyNarration(fresh); render(); }
    }).catch((err) => {
      if (tab === "narration" && navigationGeneration === bootGeneration) { narrationError = String(err.message || err); render(); }
    });
  }
}

// Stage buttons open a versioned document through the guarded API;
// no session token is placed in a document URL.
async function openStudioDoc(docId, version) {
  const recorderCancellable = (simpleRecording?.recorder || simpleRecordingStarting) && !simpleRecordingUploading && !narrationCompleting && !narrationConsentConflictBlocked() && !narrationVoiceConsent;
  if (narrationInteractionBlocked({ recordingPreview: true }) && !recorderCancellable) return;
  if (!guardUnsaved(docId)) return;
  if (simpleRecording || recorderCancellable) releaseSimpleRecording();
  try {
    await loadDoc(docId, version);
    if (tab === "narration") stopNarrationTrack();
    if (narrationStudioOpen) closeNarrationStudio();
    narrationStudioOpen = false;
    legacyStatusView = false;
    legacyStatusHash = "";
    tab = "documents";
    syncTabHash({ push: true });
    renderTabs();
    render();
    flash(`Opened ${activeDoc.title || docId}`, "ok");
  } catch (err) {
    flash(String(err.message || err), "err");
  }
}

// ---------------------------------------------------------------------------
// Data
// ---------------------------------------------------------------------------

async function loadStudio() {
  const fresh = await api(`/api/studio/${pid}`);
  if (!fresh.narration && narration) fresh.narration = narration;
  snapshot = fresh;
  if (!narrationDirty) {
    narration = snapshot.narration;
    resetNarrationDraft();
  } else {
    snapshot.narration = narration;
  }
  lastAggregateSignature = aggregateSignature(snapshot);
  return snapshot;
}

// Live refresh uses existing SSE plus focus/visibility/heartbeat fallback.
// Only Progress content and the Documents list are candidates for replacement;
// focused or dirty editors keep their DOM and receive a latest-version notice.

const REFRESH_INTERVAL_MS = 5000;

function aggregateSignature(payload) {
  if (!payload) return "";
  const stages = (payload.stages || []).map((stage) => [
    stage.name,
    stage.status,
    stage.timestamp,
    stage.human_approved,
    stage.approved,
    stage.optional_branch,
    stage.approval_status,
    stage.approval_receipt && [stage.approval_receipt.receipt_id, stage.approval_receipt.approved_fingerprint],
    stage.error,
    stage.finished_video && [stage.finished_video.path, stage.finished_video.sha256, stage.finished_video.error],
    (stage.artifacts || []).map((artifact) => [
      artifact.name,
      artifact.available,
      artifact.sha256,
      (artifact.export_media || []).map((media) => [media.path, media.size, media.mtime]),
    ]),
    (stage.documents || []).map((doc) => [doc.doc_id, doc.latest_version]),
  ]);
  const docs = (payload.documents || []).map((doc) => [doc.doc_id, doc.latest_version, doc.updated_at]);
  const channel = payload.channel_profile || {};
  const competitors = (payload.competitors || []).map(
    (item) => [item.id, item.updated_at, (item.snapshots || []).length],
  );
  const pending = payload.pending_review || null;
  const review = pending ? [
    pending.review_fingerprint,
    pending.stage,
  ] : "";
  return JSON.stringify([stages, docs, channel.name, channel.updated_at, competitors, review]);
}

function isSafeToReplace(node) {
  if (!node || !node.isConnected) return false;
  const active = document.activeElement;
  // Replacing a subtree that contains focus would move the caret or drop a
  // keyboard user's place, so never do it — show the notice instead.
  return !active || active === document.body || !node.contains(active);
}

function clearActivityNotice() {
  const notice = document.getElementById("studioActivity");
  if (notice) notice.remove();
  newActivity = false;
}

function showActivityNotice() {
  if (!newActivity || document.getElementById("studioActivity")) return;
  view.prepend(el("div", {
    id: "studioActivity",
    class: "studio-activity",
    role: "status",
  },
    el("span", {}, "A newer version is available. Your focused or unsaved editor was preserved."),
    el("button", {
      type: "button",
      class: "studio-btn",
      onclick: () => {
        if (!guardUnsaved("refresh")) return;
        // The user chose to discard: reset drafts to the last saved state so
        // the forced refresh has nothing left to protect.
        docDirty = false;
        docDraft = activeDoc ? activeDoc.source : null;
        channelDirty = false;
        channelDraft = null;
        resetNarrationDraft();
        clearActivityNotice();
        refreshAggregate({ force: true });
      },
    }, "Refresh view")));
}

function applyAggregate(fresh) {
  if (scriptTranslation) {
    const currentScript = (fresh.stages || []).find((stage) => stage.name === "script");
    const currentArtifact = (currentScript && currentScript.artifacts || []).find((artifact) => artifact.name === "script");
    if (currentArtifact && currentArtifact.sha256 && currentArtifact.sha256 !== scriptTranslation.digest) {
      scriptTranslation = null;
      scriptTranslationError = "Source Script changed; the temporary reading translation was cleared. Create a new reading translation if needed.";
    }
  }
  if (!narrationDirty && !narrationStudioOpen) {
    snapshot = fresh;
    narration = fresh.narration;
    resetNarrationDraft();
  } else {
    if (narrationStudioOpen && narrationDraft && fresh.narration && narrationDraft.digest !== fresh.narration.artifact_digest) {
      narrationRevisionWarning = "Narration changed on disk. Reload before saving or generating; this workbench still shows the older revision.";
    }
    const preserved = narration;
    snapshot = fresh;
    snapshot.narration = preserved;
    if (narrationStudioOpen && narrationDraft && fresh.narration && narrationDraft.digest === fresh.narration.artifact_digest) {
      narration = fresh.narration;
      snapshot.narration = narration;
    }
  }
  lastAggregateSignature = aggregateSignature(fresh);
}

async function refreshAggregate({ force = false } = {}) {
  if (refreshing || busy || deleteDialogOpen) return false;
  const editorProtected = editorProtectionActive();
  if (narrationStudioOpen && editorProtected) return false;
  refreshing = true;
  const generation = ++refreshGeneration;
  try {
    const fresh = await api(`/api/studio/${pid}`);
    if (generation !== refreshGeneration || busy || deleteDialogOpen) return false;
    const currentEditorProtected = editorProtectionActive();
    if (currentEditorProtected !== editorProtected) {
      if (currentEditorProtected) {
        newActivity = true;
        showActivityNotice();
        return true;
      }
    }
    const signature = aggregateSignature(fresh);
    if (!force && signature === lastAggregateSignature) return false;
    // Work out what may be re-rendered BEFORE touching state. Only the
    // Progress content and the Documents list are candidates; a focused
    // textarea, a gate note, or a microphone capture always survives.
    let plan = null;
    if (!editorProtected && tab === "progress") {
      const host = view.querySelector("[data-studio-progress]");
      if (host && isSafeToReplace(host)) plan = { kind: "progress", host };
    } else if (!editorProtected && tab === "documents") {
      const host = view.querySelector("[data-studio-doclist]");
      if (host && isSafeToReplace(host)) plan = { kind: "docside", host };
    }
    if (!plan && force && !editorProtected) plan = { kind: "render" };
    if (plan) {
      applyAggregate(fresh);
      clearActivityNotice();
      if (plan.kind === "progress") plan.host.replaceChildren(renderOverview());
      else if (plan.kind === "docside") spliceDocumentSide(plan.host);
      else render();
      return true;
    }
    if (editorProtected) {
      // Keep the focused or dirty editor DOM exactly as it is and offer a
      // manual latest-version refresh. The notice never steals focus.
      newActivity = true;
      showActivityNotice();
    } else {
      applyAggregate(fresh);
    }
    return true;
  } catch {
    return false;
  } finally {
    refreshing = false;
    if (refreshQueued) {
      refreshQueued = false;
      refreshAggregate();
    }
  }
}

function requestAggregateRefresh() {
  refreshGeneration += 1;
  if (refreshing || busy || deleteDialogOpen) {
    refreshQueued = true;
    return;
  }
  refreshAggregate();
}

function startBackgroundRefresh() {
  if (eventSource && typeof eventSource.close === "function") eventSource.close();
  eventSource = subscribe(`/api/project/${pid}/events`, requestAggregateRefresh);
  if (refreshTimer) clearInterval(refreshTimer);
  refreshTimer = setInterval(() => {
    if (document.visibilityState !== "visible") return;
    if (busy || refreshing || deleteDialogOpen) return;
    refreshAggregate();
  }, REFRESH_INTERVAL_MS);
  window.addEventListener("focus", () => {
    if (document.visibilityState === "visible") refreshAggregate();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") refreshAggregate();
  });
}

function applyNarration(next, { preserveDraft = true } = {}) {
  const previousDraft = narrationDraft;
  const wasDirty = narrationDirty;
  narration = next;
  if (snapshot) snapshot.narration = next;
  if (!wasDirty || !preserveDraft) {
    narrationVoiceConsent = null;
    resetNarrationDraft();
  }
  else if (previousDraft) {
    narrationDraft = {
      ...previousDraft,
      digest: (narration && narration.artifact_digest) || previousDraft.digest,
      base: Object.fromEntries((narration.lines || []).map((line) => [line.line_id, line.translated_text || ""])),
      baseSources: Object.fromEntries((narration.lines || []).map((line) => [line.line_id, line.source_text || ""])),
    };
  }
}

function resetNarrationDraft() {
  const lines = (narration && narration.lines) || [];
  const texts = {};
  const sources = {};
  const savedTargetLanguage = (narration && narration.target_language) || "";
  const defaultTargetLanguage = savedTargetLanguage || (narration && narration.default_target_language) || "si";
  for (const line of lines) { texts[line.line_id] = line.translated_text || ""; sources[line.line_id] = line.source_text || ""; }
  narrationDraft = {
    digest: (narration && narration.artifact_digest) || "",
    targetLanguage: defaultTargetLanguage,
    baseTargetLanguage: defaultTargetLanguage,
    base: { ...texts },
    texts,
    baseSources: { ...sources },
    sources,
  };
  narrationDirty = false;
  narrationError = "";
  if (!narrationTranslationBusy) {
    narrationTranslationConsent = null;
    narrationTranslationStatus = "";
    narrationTranslationError = "";
  }
}

function markNarrationDirty() {
  narrationDirty = true;
  setBadge("UNSAVED", "warn");
}

async function loadBoard() {
  boardState = await getJSON(`/api/project/${pid}/state`);
  return boardState;
}

async function loadDoc(docId, version) {
  const suffix = version ? `?version=${version}` : "";
  activeDoc = await api(`/api/studio/${pid}/documents/${encodeURIComponent(docId)}${suffix}`);
  activeDocId = docId;
  docDraft = activeDoc.source;
  docDirty = false;
  docActionError = "";
  scriptTranslation = null;
  scriptTranslationError = "";
}

async function loadLibrary(kind) {
  const slot = library[kind];
  if (slot.loading || slot.items) return slot;
  slot.loading = true;
  try {
    const payload = await api(`/api/studio-library/${kind}`);
    slot.items = (kind === "channels" ? payload.channels : payload.competitors) || [];
    slot.error = "";
  } catch (err) {
    slot.error = String(err.message || err);
  } finally {
    slot.loading = false;
  }
  return slot;
}

async function refreshLibrary(kind) {
  library[kind].items = null;
  library[kind].error = "";
  return loadLibrary(kind);
}

function libraryCard(kind, entry, detail, onCopy) {
  return el("div", { class: "studio-card studio-library-card" },
    el("div", { class: "studio-row" },
      el("h4", {}, entry.name || entry.id),
      entry.platform ? el("span", { class: "chip" }, entry.platform) : null,
      el("div", { style: "flex:1" }),
      el("button", { type: "button", class: "studio-btn primary", onclick: onCopy }, "Copy to project")),
    detail ? el("p", { class: "studio-muted" }, detail) : null,
    entry.notes ? el("p", { class: "studio-muted" }, entry.notes) : null,
    el("span", { class: "sd-meta" },
      `${kind === "channels" ? "reusable channel" : "reusable competitor"} · ${entry.id}` +
      (entry.updated_at ? ` · updated ${new Date(entry.updated_at).toLocaleString()}` : "")));
}

function librarySection(kind, label, onChanged) {
  const slot = library[kind];
  const list = el("div", { class: "studio-library-list" });
  const describe = (entry) => (kind === "channels"
    ? [entry.audience, entry.tone, (entry.languages || []).join(", ")].filter(Boolean).join(" · ")
    : [entry.url, (entry.tags || []).join(", "), `${(entry.snapshots || []).length} snapshots`].filter(Boolean).join(" · "));
  const copy = (entry) => async () => {
    if (!guardUnsaved()) return;
    try {
      if (kind === "channels") {
        const saved = await api(`/api/studio/${pid}/library/channel/${encodeURIComponent(entry.id)}`, { method: "PUT" });
        snapshot.channel_profile = saved;
        channelDraft = null;
        flash(`Channel snapshot copied from “${entry.name || entry.id}”`, "ok");
      } else {
        await api(`/api/studio/${pid}/library/competitors/${encodeURIComponent(entry.id)}`, { method: "POST" });
        await loadStudio();
        flash(`Competitor snapshot copied from “${entry.name || entry.id}”`, "ok");
      }
      render();
    } catch (err) { flash(String(err.message || err), "err"); }
  };
  if (slot.error) {
    list.append(el("p", { class: "studio-muted" }, `Reusable library unavailable — ${slot.error}`));
  } else if (!slot.items) {
    list.append(el("p", { class: "studio-muted" },
      slot.loading ? "Loading reusable profiles…" : "Reusable profiles have not loaded yet."));
    if (!slot.loading) {
      list.append(el("button", {
        type: "button",
        class: "studio-btn",
        onclick: async () => { await loadLibrary(kind); render(); },
      }, `Load reusable ${label}`));
    }
  } else if (!slot.items.length) {
    list.append(el("p", { class: "studio-muted" },
      `No reusable ${label} saved yet. Use “${kind === "channels" ? "Save to reusable library" : "Add + reusable"}” to store the current profile.`));
  } else {
    for (const entry of slot.items) list.append(libraryCard(kind, entry, describe(entry), copy(entry)));
  }
  if (onChanged) {
    list.append(el("div", { class: "studio-row" },
      el("button", {
        type: "button",
        class: "studio-btn",
        onclick: async () => { await refreshLibrary(kind); onChanged(); },
      }, `Refresh reusable ${label}`)));
  }
  return list;
}

async function saveChannelToLibrary(profile) {
  const payload = {
    name: profile.name, handle: profile.handle, platform: profile.platform,
    audience: profile.audience, tone: profile.tone, niche: profile.niche,
    languages: profile.languages, cadence: profile.cadence, notes: profile.notes,
  };
  const sourceId = profile.library_source && profile.library_source.id;
  let saved;
  if (sourceId) {
    const overwrite = window.confirm(
      `Update the reusable profile “${sourceId}” with this project's values?\n\n` +
      "Other films that already copied it keep their own snapshots.",
    );
    saved = overwrite
      ? await sendJSON(`/api/studio-library/channels/${encodeURIComponent(sourceId)}`, "PUT", payload)
      : await sendJSON("/api/studio-library/channels", "POST", payload);
  } else {
    saved = await sendJSON("/api/studio-library/channels", "POST", payload);
  }
  library.channels.items = null;
  return saved;
}

// ---------------------------------------------------------------------------
// Progress: step tracker, direct document links, and the two Studio checks
// ---------------------------------------------------------------------------

const WORKSPACE_STAGES = [
  { key: "brief", label: "Brief", docId: "brief", empty: "No Brief document yet. The agent prepares the channel, audience, runtime, and delivery brief for editing." },
  { key: "research", label: "Research", empty: "Research has not produced a readable brief yet." },
  { key: "proposal", label: "Proposal", empty: "No Proposal document yet. The agent prepares concepts and production choices for editing." },
  { key: "script", label: "Source Script", empty: "No Source Script has been prepared for review yet." },
  { key: "narration_lines", label: "Narration lines (optional)", optional: true, empty: "Production narration was not selected. You can continue without generated narration or prepare Narration lines in Narration Studio." },
  { key: "scene_plan", label: "Scene Plan", empty: "No Scene Plan has been prepared yet." },
  { key: "assets", label: "Assets", empty: "No production assets have been prepared yet." },
  { key: "edit", label: "Edit", empty: "No edit decisions have been prepared yet." },
  { key: "compose", label: "Finished video", empty: "The finished video is not ready for review yet." },
  { key: "publish", label: "Local export", empty: "No local export package yet. Export follows the finished-video check; external publishing is out of scope." },
];

function workspaceStages() {
  const actualStages = (snapshot && snapshot.stages) || boardState && boardState.stages || [];
  const actual = new Map(actualStages.map((stage) => [stage.name, stage]));
  const definitions = actualStages.length
    ? [...WORKSPACE_STAGES.filter((definition) => actual.has(definition.key)),
      ...actualStages.filter((stage) => !WORKSPACE_STAGES.some((definition) => definition.key === stage.name)).map((stage) => ({
        key: stage.name,
        label: stage.label || stage.name.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase()),
        optional: Boolean(stage.optional),
        empty: "This production work has not been prepared yet.",
      })),
      ...WORKSPACE_STAGES.filter((definition) => !actual.has(definition.key))]
    : WORKSPACE_STAGES;
  return definitions.map((definition) => {
    const stage = actual.get(definition.key) || {};
    const documents = definition.docId
      ? ((snapshot && snapshot.documents) || []).filter((doc) => doc.doc_id === definition.docId || doc.kind === definition.docId)
      : stage.documents || [];
    return {
      name: definition.key,
      label: definition.label,
      status: stage.status || "pending",
      gate: typeof stage.gate === "boolean" ? stage.gate : typeof stage.gated === "boolean" ? stage.gated : !((isStudioPipeline() || isSimplePipeline()) && AUTOMATIC_STAGE_NAMES.has(definition.key)),
      gated: typeof stage.gated === "boolean" ? stage.gated : typeof stage.gate === "boolean" ? stage.gate : !((isStudioPipeline() || isSimplePipeline()) && AUTOMATIC_STAGE_NAMES.has(definition.key)),
      approved: Boolean(stage.approved),
      approval_status: stage.approval_status || "pending",
      approval_receipt: stage.approval_receipt || null,
      review_fingerprint: stage.review_fingerprint || null,
      finished_video: stage.finished_video || null,
      awaiting_human: Boolean(stage.awaiting_human),
      awaiting_review: Boolean(stage.awaiting_review),
      optional_branch: stage.optional_branch || null,
      produces: stage.produces || [],
      artifacts: stage.artifacts || [],
      documents,
      optional: Boolean(definition.optional || stage.optional),
      empty: definition.empty,
      error: stage.error || "",
      timestamp: stage.timestamp || null,
      placeholder: !actual.has(definition.key),
    };
  });
}


const STEP_ICONS = {
  completed: "✓",
  in_progress: "◉",
  awaiting_human: "◆",
  failed: "✕",
  pending: "○",
};

function isStudioPipeline() {
  return pipelineType() === "openmontage-studio";
}

function editorProtectionActive() {
  const activeMedia = Array.from(view.querySelectorAll("video")).some((video) => !video.paused && !video.ended);
  return activeMedia || Boolean(view.querySelector("textarea:focus, input:focus, select:focus, [contenteditable=\"true\"]:focus")) || isDirty() || docDirty || docSaving || narrationDirty || narrationSaving || narrationInteractionBlocked();
}

function needsHumanReview(step) {
  if (!step || step.optional_branch === "not_selected" || step.approval_status === "not_selected") return false;
  if (isSimplePipeline()) return false;
  if (!isStudioPipeline()) return Boolean(step.awaiting_human || step.awaiting_review || step.status === "awaiting_human");
  return ["script", "compose"].includes(step.name)
    && (step.awaiting_human || step.awaiting_review || step.status === "awaiting_human");
}

function automaticReviewPending(stageName) {
  const stages = (snapshot && snapshot.stages) || (boardState && boardState.stages) || [];
  const step = stages.find((item) => item.name === stageName);
  return Boolean(step && needsHumanReview(step));
}

function stepStatusText(step) {
  if (step.optional_branch === "not_selected" || step.approval_status === "not_selected") return "Source-only · narration not selected";
  if (step.approval_status === "stale") return "Review again · newer revision";
  if (needsHumanReview(step)) return "Waiting for you";
  if (step.optional && step.status === "pending") return "Optional · select in Narration when ready";
  if (step.status === "completed") {
    if (needsHumanReview(step)) return "Waiting for you";
    if (["script", "compose"].includes(step.name) && step.approved) return "Approved";
    return "Complete";
  }
  if (step.status === "in_progress") return "In progress";
  if (step.status === "failed") return "Failed";
  if (step.status === "pending") return "Not started";
  return step.status || "Unknown";
}
function stepTone(step) {
  if (step.optional_branch === "not_selected" || step.approval_status === "not_selected") return "skipped";
  if (needsHumanReview(step)) return "awaiting_human";
  return step.status || "pending";
}

function stepDocChip(ref) {
  return el("button", {
    type: "button",
    class: "chip studio-doclink",
    "aria-label": `Open document ${ref.title || ref.doc_id} version ${ref.latest_version} in the editor`,
    onclick: () => openStudioDoc(ref.doc_id, ref.latest_version),
  }, `${ref.title || ref.doc_id} · v${ref.latest_version}`);
}

function conciseError(error) {
  const message = String(error && error.message || error || "").trim();
  if (!message) return "The change could not be recorded. Try again.";
  return message.length > 300 ? `${message.slice(0, 297)}…` : message;
}

function readableMarkdown(markdown) {
  const lines = String(markdown || "").replace(/\r\n?/g, "\n").split("\n");
  const content = el("div", { class: "studio-readable-projection" });
  const inline = (value) => String(value).replace(/\*\*([^*]+)\*\*/g, "$1").replace(/`([^`]+)`/g, "$1");
  let list = null;
  let paragraph = [];
  const flushParagraph = () => {
    if (paragraph.length) content.append(el("p", {}, inline(paragraph.join(" "))));
    paragraph = [];
  };
  const flushList = () => { if (list) content.append(list); list = null; };
  const flushText = () => { flushParagraph(); flushList(); };
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) { flushText(); continue; }
    const bullet = line.match(/^[-*]\s+(.+)$/);
    if (bullet) {
      flushParagraph();
      if (!list) list = el("ul", {});
      list.append(el("li", {}, inline(bullet[1])));
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.+)$/);
    if (heading) {
      flushText();
      const level = Math.min(6, heading[1].length + 2);
      content.append(el(`h${level}`, {}, inline(heading[2])));
      continue;
    }
    const field = line.match(/^\*\*([^*]+):?\*\*\s*(.*)$/);
    if (field) {
      flushText();
      content.append(el("p", {}, el("span", {},
        el("strong", {}, `${field[1].replace(/:$/, "")}:`), field[2] ? ` ${inline(field[2])}` : "")));
      continue;
    }
    flushList();
    paragraph.push(line);
  }
  flushText();
  return content;
}

const AUTOMATIC_STAGE_NAMES = new Set(["research", "proposal", "scene_plan", "narration_lines", "assets", "edit", "publish"]);

function automaticStage(step) {
  if (!step) return false;
  if (typeof step.gate === "boolean") return !step.gate;
  if (typeof step.gated === "boolean") return !step.gated;
  return (isStudioPipeline() || isSimplePipeline()) && AUTOMATIC_STAGE_NAMES.has(step.name);
}

const RUNTIME_LABELS = {
  remotion: "Remotion",
  hyperframes: "HyperFrames",
  ffmpeg: "FFmpeg",
};
const RUNTIME_GUIDANCE = {
  remotion: "Best for React scenes, charts, and captions; less suited to HTML/CSS-led designs.",
  hyperframes: "Best for design-led motion and kinetic typography; needs more setup and validation.",
  ffmpeg: "Best for simple cuts, trims, and subtitles; no rich animated scenes.",
};
const runtimeLabel = (runtime) => RUNTIME_LABELS[runtime] || String(runtime || "").replace(/_/g, " ");
const recoveryGuidance = "This Studio server cannot safely approve this proposal. Open a compatible local Studio, then return to this review. Request changes below remains available.";

function genericDecisionPanel(st) {
  const review = (snapshot && snapshot.pending_review) || null;
  const runtimeProposal = Boolean(!isStudioPipeline() && review && review.stage === "proposal" && st.name === "proposal");
  const hasRuntimeKey = runtimeProposal && Object.hasOwn(review, "render_runtime");
  const legacyContract = runtimeProposal && !hasRuntimeKey;
  const runtimeMissing = hasRuntimeKey && review.render_runtime === null;
  const invalidRuntime = hasRuntimeKey && !runtimeMissing && (typeof review.render_runtime !== "string" || !review.render_runtime);
  const runtimeContractComplete = hasRuntimeKey && Object.hasOwn(review, "candidate_runtime") && Array.isArray(review.runtime_options);
  const runtimeOptions = runtimeMissing && runtimeContractComplete
    ? [...new Set(review.runtime_options.filter((runtime) => typeof runtime === "string" && runtime.length > 0))]
    : [];
  const noUsableRuntime = runtimeMissing && runtimeContractComplete && !runtimeOptions.length;
  const incompatibleContract = runtimeProposal && (legacyContract || invalidRuntime || runtimeMissing && (!runtimeContractComplete || noUsableRuntime));
  const notes = el("textarea", {
    class: "studio-input studio-notes",
    rows: "3",
    placeholder: "Optional note for approval; required when requesting changes.",
    "aria-label": `Review note for the ${st.label || st.name} stage`,
  });
  notes.value = decisionNotes.get(st.name) || "";
  notes.addEventListener("input", () => decisionNotes.set(st.name, notes.value));
  const runtimePicker = runtimeMissing && runtimeOptions.length ? el("select", {
    id: `runtime-choice-${st.name}`,
    class: "studio-input studio-runtime-picker",
    "aria-label": "Renderer for proposal approval",
  },
    el("option", { value: "" }, "Choose a renderer"),
    ...runtimeOptions.map((runtime) => el("option", { value: runtime }, runtimeLabel(runtime)))) : null;
  const status = el("span", { class: "studio-inline-status", role: "status", "aria-live": "polite" });
  if (runtimePicker) {
    runtimePicker.value = "";
    runtimePicker.addEventListener("change", () => {
      if (runtimeOptions.includes(runtimePicker.value)) status.textContent = `${runtimeLabel(runtimePicker.value)} selected. Approval will lock this choice.`;
      else status.textContent = "Choose a renderer before approving this proposal.";
      syncButtons();
    });
  }
  if (runtimeMissing && runtimeContractComplete) status.textContent = "Choose a renderer before approving this proposal.";
  const approveButton = incompatibleContract ? null : el("button", {
    type: "button",
    class: "studio-btn primary",
    onclick: () => act("approve"),
  }, "Approve stage");
  const changesButton = el("button", {
    type: "button",
    class: "studio-btn",
    onclick: () => act("request_changes"),
  }, "Request changes");
  function syncButtons() {
    const selected = runtimePicker ? runtimePicker.value : "";
    const blocked = runtimeMissing && !runtimeOptions.includes(selected);
    if (approveButton) {
      approveButton.disabled = busy || blocked;
      if (approveButton.disabled) approveButton.setAttribute("disabled", "");
      else approveButton.removeAttribute("disabled");
      approveButton.textContent = "Approve stage";
      approveButton.setAttribute("aria-label", busy ? `Recording ${st.label || st.name} decision` : approveButton.textContent);
      approveButton.setAttribute("aria-busy", busy ? "true" : "false");
    }
    changesButton.disabled = busy;
    if (busy) changesButton.setAttribute("disabled", "");
    else changesButton.removeAttribute("disabled");
    notes.disabled = busy;
    if (runtimePicker) runtimePicker.disabled = busy;
  }
  syncButtons();
  const act = async (action) => {
    if (busy) return;
    const feedback = notes.value.trim();
    if (action === "request_changes" && !feedback) {
      status.textContent = "Add a note describing the changes.";
      return;
    }
    if (!review || review.stage !== st.name) {
      status.textContent = "This review is out of date — refresh Studio.";
      return;
    }
    const selectedRuntime = runtimePicker ? runtimePicker.value : "";
    const runtimeRequired = action === "approve" && runtimeMissing;
    if (runtimeRequired && !runtimeOptions.includes(selectedRuntime)) {
      status.textContent = "Choose a renderer before approving this proposal.";
      syncButtons();
      return;
    }
    if (runtimeRequired && !window.confirm(
      `Approve this proposal with ${runtimeLabel(selectedRuntime)}?\n\n` +
      "This renderer is locked into the approved proposal. Later changes require a new proposal revision and explicit re-approval.",
    )) {
      status.textContent = "Approval cancelled. No renderer was selected or changed.";
      return;
    }
    busy = true;
    let recorded = false;
    status.textContent = action === "approve" ? `Approving ${st.label || st.name}…` : "Recording requested changes…";
    syncButtons();
    try {
      const body = { action, feedback, review_fingerprint: review.review_fingerprint };
      if (runtimeRequired) body.render_runtime = selectedRuntime;
      await sendJSON(`/api/studio/${pid}/stages/${encodeURIComponent(st.name)}/decision`, "POST", body);
      decisionNotes.delete(st.name);
      await Promise.all([loadStudio(), loadBoard()]);
      lastAggregateSignature = aggregateSignature(snapshot);
      newActivity = false;
      recorded = true;
    } catch (err) {
      status.textContent = conciseError(err);
    } finally {
      busy = false;
      syncButtons();
    }
    if (recorded) {
      flash(action === "approve" ? `${st.label || st.name} approved` : "Changes requested", "ok");
      render();
    }
  };
  return el("div", { class: "studio-decision studio-next" },
    el("div", { class: "studio-decision-title" }, `Review · ${st.label || st.name}`),
    incompatibleContract ? el("p", { class: "studio-error" }, recoveryGuidance) : el("p", { class: "studio-muted" }, "Approval records your decision for the exact revision currently shown. Refresh if the proposal changes."),
    hasRuntimeKey && !runtimeMissing && typeof review.render_runtime === "string" && review.render_runtime
      ? el("p", { class: "studio-muted" }, `Renderer: ${runtimeLabel(review.render_runtime)}. This choice is already set and will be preserved.`)
      : null,
    runtimeMissing && runtimeContractComplete ? el("div", { class: "studio-runtime-choice" },
      el("p", { class: "studio-muted" }, "Choose the renderer for this film. Approval locks your choice; requesting changes does not require one."),
      runtimePicker ? el("label", { class: "studio-field", for: runtimePicker.id }, "Renderer", runtimePicker) : null,
      el("div", { class: "studio-muted" }, runtimeOptions.map((runtime) =>
        el("p", {}, `${runtimeLabel(runtime)}: ${RUNTIME_GUIDANCE[runtime] || "Ask the agent about this renderer's purpose and tradeoffs before choosing."}`)))) : null,
    notes,
    el("div", { class: "studio-row" }, approveButton, changesButton),
    status,
  );
}

function decisionPanel(st, { inline = false } = {}) {
  if (isSimplePipeline()) return null;
  if (!isStudioPipeline()) return genericDecisionPanel(st);
  if (!["script", "compose"].includes(st.name)) return null;
  const globalReview = (snapshot && snapshot.pending_review) || null;
  const review = globalReview && globalReview.stage === st.name
    ? globalReview
    : st.review_fingerprint ? { stage: st.name, review_fingerprint: st.review_fingerprint } : null;
  if (!review) return null;
  const compose = st.name === "compose";
  const video = compose ? (st.finished_video || {}) : null;
  const notes = el("textarea", {
    class: "studio-input studio-notes", rows: "3",
    placeholder: "Optional note; required when requesting changes.",
    "aria-label": `Review note for ${st.label || st.name}`,
  });
  notes.value = decisionNotes.get(st.name) || "";
  notes.addEventListener("input", () => decisionNotes.set(st.name, notes.value));
  const status = el("p", { class: "studio-inline-status", role: "status", "aria-live": "polite" });
  const player = compose && !video.error && video.path ? el("video", {
    class: "studio-finished-video", controls: "controls", preload: "metadata",
    "aria-label": "Finished video to inspect before local export",
    onended: () => {
      if (player.currentSrc !== finishedVideoUrl || !finishedVideoSha256 || video.sha256 !== finishedVideoSha256) return;
      finishedVideoPlayed = true;
      approve.disabled = busy;
      status.textContent = "Playback finished. Inspect the documents, then approve the finished video for local export.";
    },
  }) : null;
  if (player) {
    finishedVideoPlayed = false;
    finishedVideoSha256 = typeof video.sha256 === "string" ? video.sha256 : "";
    if (!finishedVideoSha256) {
      status.textContent = "The current video identity is unavailable. Reload before review.";
      approve.disabled = true;
    }
    fetch(`/api/studio/${pid}/finished-video`, { headers: authHeaders() }).then(async (res) => {
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      const blob = await res.blob();
      if (!player.isConnected) return;
      if (finishedVideoUrl) URL.revokeObjectURL(finishedVideoUrl);
      finishedVideoUrl = URL.createObjectURL(blob);
      player.src = finishedVideoUrl;
    }).catch((err) => { status.textContent = `Video unavailable: ${err.message || err}`; approve.disabled = true; });
  }
  const approve = el("button", {
    type: "button", class: "studio-btn primary", disabled: compose ? "disabled" : null,
    onclick: () => act("approve"),
  }, compose ? "Approve finished video for export" : "Approve script");
  const changes = el("button", { type: "button", class: "studio-btn", onclick: () => act("request_changes") }, "Request changes");
  const documentButtons = (st.documents || []).filter((doc) => doc.doc_id).map((doc) => el("button", {
    type: "button", class: "studio-btn", onclick: () => openStageDocument(doc.doc_id),
  }, `Open ${doc.title || doc.doc_id}`));
  async function act(action) {
    if (busy) return;
    const feedback = notes.value.trim();
    if (action === "request_changes" && !feedback) { status.textContent = "Add a note describing the changes."; return; }
    if (compose && action === "approve" && (!finishedVideoPlayed || !finishedVideoSha256 || finishedVideoSha256 !== video.sha256 || !player || player.ended !== true || player.currentSrc !== finishedVideoUrl)) { status.textContent = "Play the current finished video through to the end and inspect it before approval."; return; }
    busy = true;
    approve.disabled = true;
    changes.disabled = true;
    status.textContent = action === "approve" ? "Recording your review…" : "Recording requested changes…";
    try {
      await sendJSON(`/api/studio/${pid}/stages/${encodeURIComponent(st.name)}/decision`, "POST", {
        action, feedback, review_fingerprint: review.review_fingerprint,
        ...(compose && action === "approve" ? { finished_video_played: true, finished_video_sha256: finishedVideoSha256 } : {}),
      });
      decisionNotes.delete(st.name);
      finishedVideoPlayed = false;
      await Promise.all([loadStudio(), loadBoard()]);
      newActivity = false;
      flash(action === "approve" ? `${st.label || st.name} approved` : "Changes requested", "ok");
      render();
    } catch (err) {
      status.textContent = conciseError(err);
    } finally {
      busy = false;
      approve.disabled = busy || (compose && !finishedVideoPlayed);
      changes.disabled = busy;
    }
  }
  return el("section", { class: `studio-decision studio-next${inline ? " studio-inline-approval" : ""}`, "aria-label": `${st.label || st.name} review`, "data-inline-script-approval": inline && !compose ? "1" : null },
    el("h3", {}, compose ? "Finished video check" : "Source Script review"),
    el("p", {}, compose
      ? "Play and inspect this exact rendered video. Approval allows the subsequent local export; it does not upload anything."
      : "Review the Source Script above. Approval applies to this exact revision; request changes with a note for the next revision."),
    compose && video.error ? el("p", { class: "studio-error" }, video.error) : null,
    compose && !video.error ? el("div", { class: "studio-video-facts" },
      el("span", {}, video.name || "Finished video"),
      video.duration_seconds ? el("span", {}, `Duration: ${fmtDuration(video.duration_seconds)}`) : null,
      video.resolution ? el("span", {}, `Resolution: ${video.resolution}`) : null,
      typeof video.has_audio === "boolean" ? el("span", {}, video.has_audio ? "Audio present" : "No audio detected") : null,
      video.bytes ? el("span", {}, `Size: ${(video.bytes / 1048576).toFixed(1)} MB`) : null) : null,
    player,
    documentButtons.length && !inline ? el("div", { class: "studio-row" }, documentButtons) : !inline ? el("p", { class: "studio-muted" }, "Open the matching stage document from Build before approving.") : null,
    notes,
    el("div", { class: "studio-row" }, approve, changes),
    status,
  );
}

function approvalReceipt(step) {
  if (!step.approval_receipt) return null;
  return el("p", { class: "studio-muted", "data-receipt-recorded": "true" },
    step.approval_status === "stale" ? "A newer revision needs review." : "Review recorded for this revision.");
}

async function openStageDocument(docId) {
  await openStudioDoc(docId);
}

async function openStageWorkspace(step) {
  if (step.name === "narration_lines") {
    await switchTab("narration");
    return;
  }
  const doc = (step.documents || []).find((item) => item.doc_id);
  if (doc) {
    await openStudioDoc(doc.doc_id);
    return;
  }
  const expected = {
    research: "research-brief", proposal: "proposal", script: "script",
    scene_plan: "scene-plan", narration_lines: "narration-lines", assets: "asset-manifest",
    edit: "edit-decisions", compose: "final-review", publish: "publish-log",
  }[step.name];
  if (expected) flash(`${step.label || step.name} has no saved document yet. Ask the agent to prepare it.`, "warn");
}

function exportMediaActions(artifact) {
  if (!artifact || !Array.isArray(artifact.export_media) || !artifact.export_media.length) return null;
  return el("section", { class: "studio-export-media", "aria-label": "Local export video actions" },
    el("p", { class: "studio-muted" }, "Videos discovered in the recorded local export path. Open or download the exact exported files; this does not create another approval."),
    ...artifact.export_media.map((media) => {
      if (!media || typeof media.path !== "string" || !media.path) return null;
      const href = `/media/${pid}/${media.path.split("/").map(encodeURIComponent).join("/")}`;
      const name = typeof media.name === "string" && media.name ? media.name : media.path.split("/").pop();
      return el("div", { class: "studio-export-file" },
        el("span", { class: "studio-export-path" }, media.path),
        el("div", { class: "studio-export-actions" },
          el("a", {
            class: "studio-btn", href, target: "_blank", rel: "noopener",
            "data-export-action": "open", "aria-label": `Open video ${name} in a new tab`,
          }, "Open video"),
          el("a", {
            class: "studio-btn", href, download: name,
            "data-export-action": "download", "aria-label": `Download video ${name}`,
          }, "Download video")));
    }));
}

function localExportPanel(step) {
  if (isSimplePipeline()) return null;
  if (step.name !== "publish" || !isStudioPipeline()) return null;
  const compose = workspaceStages().find((stage) => stage.name === "compose") || {};
  const approved = compose.status === "completed" && compose.approved === true
    && compose.approval_status === "approved" && Boolean(compose.approval_receipt?.receipt_id);
  const exportPaths = (step.artifacts || []).flatMap((artifact) =>
    String(artifact.markdown || "").match(/\*\*Export:\*\*\s*`([^`]+)`/g) || [])
    .map((match) => match.match(/`([^`]+)`/)[1]);
  const title = el("input", { class: "studio-input", value: (snapshot && snapshot.channel_profile && snapshot.channel_profile.title) || "", "aria-label": "Local export title" });
  const status = el("p", { class: "studio-inline-status", role: "status", "aria-live": "polite" });
  const button = el("button", { type: "button", class: "studio-btn primary", disabled: !approved ? "disabled" : null }, step.status === "completed" ? "Export again" : "Export locally");
  button.addEventListener("click", async () => {
    if (!title.value.trim()) { status.textContent = "Enter a title for the local export."; return; }
    button.disabled = true;
    status.textContent = "Verifying the approved video and creating the local package…";
    try {
      await sendJSON(`/api/studio/${pid}/publish/export`, "POST", { title: title.value.trim() });
      await Promise.all([loadStudio(), loadBoard()]);
      flash("Local export completed", "ok");
      render();
    } catch (error) {
      status.textContent = conciseError(error);
      button.disabled = false;
    }
  });
  return el("section", { class: "studio-decision studio-export-panel", "aria-label": "Local export" },
    el("h3", {}, "Local export"),
    el("p", {}, approved
      ? "The finished video has been reviewed. Create a local package from that exact approved file; nothing is uploaded."
      : "Review and approve the finished video in Compose before exporting locally."),
    approved ? el("div", { class: "studio-row" }, title, button) : null,
    ...(step.artifacts || []).map(exportMediaActions),
    exportPaths.length && !(step.artifacts || []).some((artifact) => Array.isArray(artifact.export_media) && artifact.export_media.length)
      ? el("p", { class: "studio-muted studio-export-path" }, `Recorded local export: ${exportPaths.join(", ")}`)
      : null,
    status);
}

function progressStep(step, number, isCurrent) {
  const tone = stepTone(step);
  const items = [];
  items.push(el("span", { class: "studio-step-num", "aria-hidden": "true" }, String(number)));
  items.push(el("span", { class: "studio-step-icon", "aria-hidden": "true" }, STEP_ICONS[tone] || "○"));
  items.push(el("div", { class: "studio-step-body" },
    el("div", { class: "studio-step-head" },
      el("span", { class: "studio-step-name" }, step.label || step.name),
      isCurrent && step.optional_branch !== "not_selected" && step.approval_status !== "not_selected" ? el("span", { class: "studio-step-current" }, "Current step") : null,
      el("span", { class: "studio-step-status" }, stepStatusText(step)),
      el("button", {
        type: "button", class: "studio-btn studio-stage-open",
        onclick: () => openStageWorkspace(step),
        "aria-label": `Open ${step.label || step.name} ${step.name === "narration_lines" ? "in Narration" : "documents"}`,
      }, step.name === "narration_lines" ? "Open Narration" : "Open document"),
      step.optional_branch === "not_selected" || step.approval_status === "not_selected"
        ? el("span", { class: "studio-gate auto" }, "Optional branch not selected")
        : step.optional && step.status === "pending"
          ? el("span", { class: "studio-gate auto" }, "Optional")
          : automaticStage(step)
            ? el("span", { class: "studio-gate auto" }, "No approval")
            : el("span", { class: "studio-gate" }, "Approval required")),
    step.status === "in_progress" && step.partial_progress
      ? el("p", { class: "studio-muted" }, partialProgressText(step.partial_progress))
      : null,
    step.error ? el("p", { class: "studio-error" }, step.error) : null,
    step.error ? null : step.documents && step.documents.length
      ? el("div", { class: "studio-chips" }, el("span", { class: "studio-chip-label" }, "Documents"),
        ...step.documents.map((doc) => el("button", {
          type: "button", class: "studio-btn", onclick: () => openStageDocument(doc.doc_id),
        }, doc.title || doc.doc_id)))
      : el("p", { class: "studio-muted studio-stage-empty" }, step.empty || "No document has been saved for this stage yet."),
    localExportPanel(step),
    approvalReceipt(step)));
  return el("li", {
    class: `studio-step ${tone}${needsHumanReview(step) ? " focus" : ""}${isCurrent && step.optional_branch !== "not_selected" && step.approval_status !== "not_selected" ? " current" : ""}`,
    "aria-current": isCurrent && step.optional_branch !== "not_selected" && step.approval_status !== "not_selected" ? "step" : null,
  }, ...items);
}

function partialProgressText(partial) {
  if (!partial || typeof partial !== "object") return "";
  const parts = [];
  for (const [key, value] of Object.entries(partial)) {
    if (typeof value === "number" || typeof value === "string" || typeof value === "boolean") {
      parts.push(`${key.replace(/_/g, " ")}: ${value}`);
    }
  }
  return parts.slice(0, 4).join(" · ");
}

function progressGroup(title, stages, counter, activeName) {
  if (!stages.length) return null;
  // role="list" keeps list semantics in browsers that drop them when the
  // marker is hidden; each status is also plain text inside the item.
  const list = el("ol", { class: "studio-progress", role: "list", "aria-label": title });
  for (const step of stages) {
    counter.value += 1;
    list.append(progressStep(step, counter.value, step.name === activeName));
  }
  return el("section", { class: "studio-phase" },
    el("h3", { class: "studio-phase-title" }, title),
    list);
}

function awaitingStep() {
  if (!isStudioPipeline() && !isSimplePipeline()) {
    const review = (snapshot && snapshot.pending_review) || null;
    const stages = (snapshot && snapshot.stages) || (boardState && boardState.stages) || [];
    return review
      ? stages.find((step) => step.name === review.stage && needsHumanReview(step)) || null
      : stages.find(needsHumanReview) || null;
  }
  const stages = workspaceStages();
  const review = (snapshot && snapshot.pending_review) || null;
  if (review && !["script", "compose"].includes(review.stage)) return null;
  return (review
    ? stages.find((step) => step.name === review.stage && needsHumanReview(step))
    : stages.find(needsHumanReview)) || null;
}

function firstApplicableIncompleteStage(stages) {
  return stages.find((step, index) => !step.placeholder && step.status !== "completed"
    && step.optional_branch !== "not_selected" && step.approval_status !== "not_selected"
    && !(step.name === "narration_lines" && step.status === "pending" && step.optional
      && stages.slice(index + 1).some((later) => later.status !== "pending"))) || null;
}

function progressFallback() {
  if (!boardState) {
    return {
      stages: [],
      pipelineLabel: (snapshot && snapshot.progress && snapshot.progress.pipeline_label) || "",
      nextAction: (snapshot && snapshot.progress && snapshot.progress.next_action) || "",
      activeStage: null,
    };
  }
  const stages = (boardState.stages || []).map((step) => ({
    name: step.name,
    label: step.name.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()),
    status: step.status,
    gate: typeof step.gated === "boolean" ? step.gated : !((isStudioPipeline() || isSimplePipeline()) && AUTOMATIC_STAGE_NAMES.has(step.name)),
    optional: Boolean(step.optional),
    approved: Boolean(step.human_approved),
    approval_status: step.approval_status || (step.optional_branch === "not_selected" ? "not_selected" : "pending"),
    optional_branch: step.optional_branch || null,
    awaiting_human: step.status === "awaiting_human" && step.optional_branch !== "not_selected",
    awaiting_review: step.status === "awaiting_human" && step.optional_branch !== "not_selected",
    produces: step.produces || [],
    artifacts: [],
    documents: [],
    error: step.error || "",
    gate_skipped: Boolean(step.gate_skipped),
  }));
  return {
    stages,
    pipelineLabel: (boardState.pipeline && boardState.pipeline.pipeline_type) || "",
    nextAction: "",
    activeStage: (firstApplicableIncompleteStage(stages) || {}).name || null,
  };
}

function nextWorkflowAction(stages, fallback) {
  if (isSimplePipeline()) {
    const current = firstApplicableIncompleteStage(stages);
    if (current?.name === "narration_lines") return "Next: finish Narration Studio with Done or Skip to continue to Scene Plan.";
    if (current) return `Next: continue ${current.label || current.name.replace(/_/g, " ")} with the workflow agent.`;
    return "Next: the production workflow is complete.";
  }
  if (!isStudioPipeline()) return fallback;
  const review = stages.find(needsHumanReview);
  const current = firstApplicableIncompleteStage(stages);
  const label = (step) => step.label || step.name.replace(/_/g, " ");
  if (review?.name === "script") return "Next: review and approve the Source Script in Documents.";
  if (review?.name === "compose") return "Next: inspect and approve the finished video in Build.";
  if (review) return `Next: review ${label(review)}.`;
  if (current?.name === "narration_lines") return "Next: prepare Narration lines or continue without production narration.";
  if (current && current.status === "in_progress") return `Next: ${label(current)} is in progress. This page refreshes automatically.`;
  if (current && ["scene_plan", "assets", "edit"].includes(current.name)) return `Next: continue ${label(current)} in Build.`;
  if (current?.name === "compose") return "Next: review the finished video in Build.";
  if (current?.name === "publish") return "Next: create the local package in Export.";
  if (current) return `Next: continue ${label(current)} in Documents.`;
  return "Next: the production work is complete. Review the local package in Export.";
}

function workflowDestination(step) {
  if (!step) return { tab: "documents", label: "Open Documents" };
  if (step.name === "script" || ["research", "proposal", "brief"].includes(step.name)) return { tab: "documents", label: step.name === "script" ? "Review Source Script" : "Open Documents" };
  if (step.name === "narration_lines") return { tab: "narration", label: "Open Narration" };
  if (step.name === "publish") return { tab: "export", label: "Open Export" };
  return { tab: "build", label: step.name === "compose" ? "Review finished video" : "Open Build" };
}

function compactWorkflow() {
  if (!isStudioPipeline() && !isSimplePipeline()) return null;
  const stages = workspaceStages().filter((step) => !step.placeholder);
  const current = stages.find(needsHumanReview) || firstApplicableIncompleteStage(stages);
  const destination = workflowDestination(current);
  const complete = stages.filter((step) => step.status === "completed" && step.optional_branch !== "not_selected" && step.approval_status !== "not_selected").length;
  const applicable = stages.filter((step) => step.optional_branch !== "not_selected" && step.approval_status !== "not_selected").length;
  const groups = [
    { label: "Setup", names: ["research", "proposal"], tab: "setup" },
    { label: "Script", names: ["script"], tab: "documents" },
    { label: "Narration", names: ["narration_lines"], tab: "narration" },
    { label: "Build", names: ["scene_plan", "assets", "edit", "compose"], tab: "build" },
    { label: "Export", names: ["publish"], tab: "export" },
  ];
  return el("section", { class: "studio-workflow-context", "aria-label": "Production next action", "data-workflow-context": "1" },
    el("div", { class: "studio-workflow-groups", role: "list", "aria-label": "Workspace summary" },
      groups.map((group) => {
        const members = stages.filter((step) => group.names.includes(step.name));
        if (!members.length) return null;
        const done = members.every((step) => step.status === "completed" || step.optional_branch === "not_selected" || step.approval_status === "not_selected");
        const attention = members.some(needsHumanReview);
        return el("button", {
          type: "button", role: "listitem",
          class: `studio-workflow-group${done ? " complete" : ""}${attention ? " attention" : ""}`,
          "data-workflow-group": group.label.toLowerCase(),
          "aria-label": `${group.label}: ${attention ? "review needed" : done ? "complete" : "in progress or not started"}`,
          onclick: () => switchTab(group.tab),
        }, el("span", { "aria-hidden": "true" }, done ? "✓" : attention ? "◆" : "○"), group.label);
      })),
    el("div", { class: "studio-workflow-next" },
      el("span", { class: "studio-workflow-count" }, `${complete} of ${applicable} production items complete`),
      el("p", { role: "status" }, nextWorkflowAction(stages, "")),
      current ? el("button", { type: "button", class: "studio-btn primary", onclick: () => switchTab(destination.tab) }, destination.label) : el("button", { type: "button", class: "studio-btn", onclick: () => switchTab("export") }, "Open Export")));
}

function renderOverview({ compact = false } = {}) {
  if (!snapshot && !boardState) return el("div", { class: "studio-muted" }, "Loading board state…");
  const hasAggregate = Boolean(snapshot && snapshot.stages && snapshot.stages.length);
  const aggregate = hasAggregate
    ? {
      stages: snapshot.stages,
      pipelineLabel: (snapshot.progress && snapshot.progress.pipeline_label) || "",
      nextAction: (snapshot.progress && snapshot.progress.next_action) || "",
      activeStage: (snapshot.progress && snapshot.progress.active_stage) || null,
    }
    : progressFallback();
  const pipelineType = (snapshot && snapshot.progress && snapshot.progress.pipeline_type)
    || (boardState && boardState.pipeline && boardState.pipeline.pipeline_type)
    || "unknown";
  const studioPipeline = pipelineType === "openmontage-studio";
  const stages = studioPipeline ? workspaceStages() : aggregate.stages || [];
  const awaiting = awaitingStep();

  const counter = { value: 0 };
  const nextAction = nextWorkflowAction(stages, aggregate.nextAction);

  const gateLog = (snapshot && snapshot.gate_log) || [];
  const log = gateLog.length
    ? el("div", { class: "studio-log" },
      el("div", { class: "studio-subtitle" }, "Recent review notes"),
      ...gateLog.slice().reverse().slice(0, 8).map((entry) => el("div", { class: "studio-log-row" },
        el("b", {}, entry.stage === "compose" ? "Finished video" : entry.stage === "script" ? "Script" : entry.stage || ""),
        el("span", {}, entry.action === "approve" ? "approved" : "changes requested"),
        entry.feedback ? el("span", { class: "studio-muted" }, `— ${entry.feedback}`) : null)))
    : null;

  const trackedStages = stages.filter((step) => !step.placeholder
    && step.optional_branch !== "not_selected" && step.approval_status !== "not_selected");
  const done = trackedStages.filter((step) => step.status === "completed").length;

  if (compact && studioPipeline) {
    return el("div", { class: "studio-stack studio-compact-status" },
      compactWorkflow(),
      el("p", { class: "studio-muted" }, "This compact status keeps older Progress links working. Use the workspace tabs to edit, review, and produce."),
      awaiting && awaiting.name !== "script" ? decisionPanel(awaiting) : null,
      log,
      projectDangerCard());
  }

  return el("div", { class: "studio-stack" },
    studioPipeline ? compactWorkflow() : null,
    el("div", { class: "studio-hero" },
      el("div", { class: "studio-eyebrow" }, "LOCAL PRODUCTION"),
      el("h2", {}, "Production progress"),
      el("div", { class: "studio-pills" },
        el("span", { class: "chip" },
          aggregate.pipelineLabel || (boardState && boardState.pipeline.pipeline_type) || "unknown"),
        el("span", { class: "chip" }, `${done} of ${trackedStages.length} steps complete`),
        aggregate.activeStage && firstApplicableIncompleteStage(stages)?.name === aggregate.activeStage
          ? el("span", { class: "chip" }, `Current: ${workspaceStages().find((stage) => stage.name === aggregate.activeStage)?.label || aggregate.activeStage.replace(/_/g, " ")}`)
          : null,
        el("span", { class: "chip" },
          `updated ${boardState && boardState.last_activity ? new Date(boardState.last_activity * 1000).toLocaleString() : "—"}`)),
    ),
    nextAction && !awaiting ? el("p", { class: "studio-next", role: "status" }, nextAction) : null,
    awaiting ? decisionPanel(awaiting) : el("p", { class: "studio-muted" },
      "No stage is awaiting review. Progress refreshes while the agent works."),
    !hasAggregate
      ? el("p", { class: "studio-muted" },
        "Showing the board rail while the Studio progress aggregate loads.")
      : null,
    progressGroup(
      "Workflow steps",
      stages,
      counter,
      aggregate.activeStage,
    ),
    log,
    projectDangerCard(),
  );
}


// ---------------------------------------------------------------------------
// Permanent project deletion
//
// Deliberately the last card in the Studio: one clearly labelled button opens
// a modal that spells out what is destroyed, requires the exact slug typed,
// and requires a separate acknowledgement checkbox. The only request this
// sends is DELETE /api/studio/<id> with the token header; the server re-checks
// everything before removing exactly one project directory.
// ---------------------------------------------------------------------------

function projectDangerCard() {
  return el("section", { class: "studio-danger-zone", "aria-labelledby": "studioDangerTitle" },
    el("h3", { id: "studioDangerTitle" }, "Danger zone"),
    el("p", { class: "studio-muted" },
      "Deleting this project permanently removes its folder from the projects root, including renders, " +
      "generated assets, documents, gate history, and recorded narration takes. You can also remove its " +
      "export folder in the confirmation dialog. This cannot be undone."),
    el("div", { class: "studio-row" },
      el("button", {
        type: "button",
        class: "studio-btn danger",
        id: "deleteProjectBtn",
        onclick: openDeleteDialog,
      }, "Delete project permanently"),
      el("span", { class: "studio-muted" }, `Project id: ${projectId}`)));
}

const modalHost = document.getElementById("modal");
let deleteTrigger = null;
let deleteInFlight = false;

function closeDeleteDialog() {
  if (!modalHost || !deleteDialogOpen || deleteInFlight) return;
  deleteDialogOpen = false;
  modalHost.classList.remove("open");
  modalHost.replaceChildren();
  document.body.style.overflow = "";
  if (deleteTrigger && deleteTrigger.isConnected) deleteTrigger.focus();
  deleteTrigger = null;
}

async function deleteProjectForever(statusEl, button, typed, acknowledged, deleteExports) {
  if (busy || deleteInFlight) return;
  if (typed !== projectId) {
    statusEl.textContent = `Type the project id exactly: ${projectId}`;
    return;
  }
  if (!acknowledged) {
    statusEl.textContent = "Check the acknowledgement box to continue.";
    return;
  }
  busy = true;
  deleteInFlight = true;
  button.disabled = true;
  statusEl.textContent = deleteExports
    ? "Deleting project and export folder…"
    : "Deleting project permanently…";
  try {
    const result = await sendJSON(`/api/studio/${pid}`, "DELETE", {
      confirm_project_id: projectId,
      acknowledge_permanent_delete: true,
      delete_exports: deleteExports,
    });
    deleteSucceeded = true;
    try {
      sessionStorage.setItem("backlot.deletedProject", projectId);
      sessionStorage.setItem("backlot.deletedProjectExports", result && result.deleted_exports ? "1" : "0");
    } catch { /* notice is optional */ }
    location.assign("/");
  } catch (err) {
    const message = String(err.message || err);
    statusEl.textContent = /404/.test(message)
      ? "This project no longer exists — it may already have been deleted. Reload the library."
      : `Delete failed: ${message}`;
    button.disabled = false;
    busy = false;
    deleteInFlight = false;
  }
}

function openDeleteDialog() {
  if (!modalHost || busy) return;
  deleteDialogOpen = true;
  deleteTrigger = document.getElementById("deleteProjectBtn");
  const typedInput = el("input", {
    type: "text",
    class: "studio-input",
    id: "deleteConfirmInput",
    autocomplete: "off",
    spellcheck: "false",
    "aria-describedby": "deleteConfirmHelp",
  });
  const acknowledgeBox = el("input", {
    type: "checkbox",
    id: "deleteAcknowledge",
  });
  const deleteExportsBox = el("input", {
    type: "checkbox",
    id: "deleteExports",
  });
  const status = el("p", { class: "studio-error", role: "alert", "aria-live": "assertive" });
  const confirmBtn = el("button", {
    type: "button",
    class: "studio-btn danger",
    disabled: true,
    onclick: () => deleteProjectForever(
      status, confirmBtn, typedInput.value.trim(), acknowledgeBox.checked, deleteExportsBox.checked),
  }, "Delete permanently");
  const syncConfirm = () => {
    confirmBtn.disabled = typedInput.value.trim() !== projectId || !acknowledgeBox.checked;
  };
  typedInput.addEventListener("input", syncConfirm);
  acknowledgeBox.addEventListener("change", syncConfirm);
  if (isDirty()) {
    status.textContent = "You have unsaved changes; they will be lost with the project.";
  }
  const cancelBtn = el("button", {
    type: "button",
    class: "studio-btn",
    onclick: closeDeleteDialog,
  }, "Cancel");
  const panel = el("div", {
    class: "modal-page studio-delete-dialog",
    role: "dialog",
    "aria-modal": "true",
    "aria-labelledby": "deleteDialogTitle",
    "aria-describedby": "deleteDialogEffects",
  },
    el("h2", { id: "deleteDialogTitle" }, `Permanently delete “${projectId}”?`),
    el("p", { id: "deleteDialogEffects", class: "studio-muted" },
      "This removes the entire project folder from the projects root. " +
      "Renders, generated assets, documents, gate decisions and history, and recorded narration takes " +
      "are destroyed. Files outside this project and the Backlot cache are not touched unless you " +
      `check the box below to also delete the project's export folder (exports/${projectId} by default). ` +
      "This action cannot be undone or recovered from Backlot."),
    el("label", { class: "studio-field", for: "deleteConfirmInput" },
      el("span", {}, `Type the project id “${projectId}” to confirm`),
      typedInput),
    el("p", { class: "studio-muted", id: "deleteConfirmHelp" },
      "The Delete button stays available only after the id matches exactly and the acknowledgement box is checked."),
    el("label", { class: "studio-delete-ack", for: "deleteAcknowledge" },
      acknowledgeBox,
      el("span", {}, "I understand this permanently deletes the project and cannot be undone.")),
    el("label", { class: "studio-delete-ack", for: "deleteExports" },
      deleteExportsBox,
      el("span", {}, `Also delete the export folder (exports/${projectId})`)),
    status,
    el("div", { class: "studio-row" }, cancelBtn, confirmBtn));
  modalHost.replaceChildren(
    el("span", { class: "modal-close", role: "button", tabindex: "0",
      onclick: closeDeleteDialog,
      onkeydown: (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); closeDeleteDialog(); } } },
    "ESC · CLOSE"),
    panel);
  modalHost.classList.add("open");
  typedInput.focus();
}

// Modal keyboard/backdrop handling for the delete dialog only; Escape returns
// focus to the invoking button instead of leaving it on a detached node, and
// Tab cycles inside the dialog so focus never lands on the page behind it.
modalHost?.addEventListener("click", (event) => {
  if (event.target !== modalHost) return;
  if (narrationStudioOpen) closeNarrationStudio();
  else closeDeleteDialog();
});
document.addEventListener("keydown", (event) => {
  if (narrationStudioOpen) {
    const dropdown = activeNarrationPopup();
    if (dropdown && event.key === "Escape") {
      event.preventDefault();
      dismissNarrationPopup(dropdown, { cancelOnly: true, returnFocus: true });
      return;
    }
    if (event.key === "Escape") { closeNarrationStudio(); return; }
    if (event.key !== "Tab") return;
    const panel = modalHost?.querySelector(".narration-studio-dialog");
    const focusable = panel ? [...panel.querySelectorAll("button, input, textarea, select, [contenteditable='true'], summary, [tabindex]:not([tabindex='-1'])")].filter((node) => !node.disabled && !node.closest("[hidden]") && node.getClientRects().length > 0) : [];
    if (!focusable.length) return;
    if (event.shiftKey && document.activeElement === focusable[0]) { event.preventDefault(); focusable.at(-1).focus(); }
    else if (!event.shiftKey && document.activeElement === focusable.at(-1)) { event.preventDefault(); focusable[0].focus(); }
    return;
  }
  if (!deleteDialogOpen) return;
  if (event.key === "Escape") {
    closeDeleteDialog();
    return;
  }
  if (event.key !== "Tab") return;
  const panel = modalHost?.querySelector(".studio-delete-dialog");
  if (!panel) return;
  const focusable = [...panel.querySelectorAll("button, input, [tabindex]:not([tabindex='-1'])")]
    .filter((node) => !node.disabled);
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
});


// ---------------------------------------------------------------------------
// Documents: source + preview, version list
// ---------------------------------------------------------------------------

function canonicalStageDocuments() {
  const supplied = (snapshot && snapshot.documents) || [];
  if (!isSimplePipeline()) return supplied;
  const documents = new Map(supplied.map((doc) => [doc.doc_id, doc]));
  for (const stage of (snapshot && snapshot.stages) || []) {
    for (const doc of stage.documents || []) {
      if (doc.doc_id && !documents.has(doc.doc_id)) documents.set(doc.doc_id, doc);
    }
  }
  return [...documents.values()].sort((left, right) => {
    const stages = (snapshot && snapshot.stages) || [];
    const leftStage = stages.findIndex((stage) => (stage.documents || []).some((doc) => doc.doc_id === left.doc_id));
    const rightStage = stages.findIndex((stage) => (stage.documents || []).some((doc) => doc.doc_id === right.doc_id));
    return (leftStage < 0 ? stages.length : leftStage) - (rightStage < 0 ? stages.length : rightStage)
      || String(left.title || left.doc_id).localeCompare(String(right.title || right.doc_id));
  });
}

function availableDocument(doc) {
  if (!doc?.doc_id || doc.available === false) return false;
  if (doc.available === true || doc.read_only === true || doc.projection_status === "canonical") return true;
  return doc.latest_version == null || Number(doc.latest_version) > 0;
}

function preferredInitialDocuments() {
  const stages = (snapshot && snapshot.stages) || (boardState && boardState.stages) || [];
  const descriptors = new Map();
  const supplied = [
    ...canonicalStageDocuments(),
    ...stages.flatMap((stage) => stage.documents || []),
  ];
  for (const doc of supplied) {
    if (availableDocument(doc) && !descriptors.has(doc.doc_id)) descriptors.set(doc.doc_id, doc);
  }
  const documents = [...descriptors.values()];
  const candidates = [];
  const append = (doc) => {
    if (doc && !candidates.some((item) => item.doc_id === doc.doc_id)) candidates.push(doc);
  };
  const progress = (snapshot && snapshot.progress) || snapshot || {};
  const currentStages = [...new Set([progress.active_stage, progress.awaiting_human_stage].filter(Boolean))];
  for (const name of currentStages) {
    const stage = stages.find((item) => item.name === name);
    for (const doc of stage?.documents || []) {
      if (availableDocument(doc)) append(doc);
    }
    for (const doc of documents) {
      if (doc.canonical_stage === name || doc.doc_id === name) append(doc);
    }
    if (name === "narration_lines") {
      for (const doc of documents) {
        if (doc.doc_id === "script" || doc.kind === "script" || doc.canonical_stage === "script") append(doc);
      }
    }
  }
  for (const doc of documents) append(doc);
  return candidates;
}

async function openPreferredInitialDocument() {
  if (activeDoc) return true;
  let lastError = null;
  for (const doc of preferredInitialDocuments()) {
    try {
      await loadDoc(doc.doc_id, doc.latest_version || undefined);
      return true;
    } catch (err) {
      lastError = `${doc.title || doc.doc_id}: ${err.message || err}`;
    }
  }
  if (lastError) docActionError = `Could not open an available document (${lastError}).`;
  return false;
}

function renderDocumentList() {
  const docs = canonicalStageDocuments();
  const list = el("div", { class: "studio-doclist" });
  if (!docs.length) {
    list.append(el("p", { class: "studio-muted" }, isSimplePipeline()
      ? "Canonical stage documents will appear here when the backend provides them."
      : "No documents yet. Create one to keep research or scripts under version control."));
  }
  for (const doc of docs) {
    list.append(el("button", {
      type: "button",
      class: `studio-doc${activeDocId === doc.doc_id ? " on" : ""}`,
      onclick: async () => {
        if (!guardUnsaved(doc.doc_id)) return;
        try { await loadDoc(doc.doc_id); render(); } catch (err) { flash(String(err.message || err), "err"); }
      },
    },
      el("span", { class: "sd-title" }, doc.title || doc.doc_id),
      el("span", { class: "sd-meta" }, `${doc.kind || "doc"} · v${doc.latest_version || 0} · ${doc.updated_at ? new Date(doc.updated_at).toLocaleString() : "—"}`),
    ));
  }
  if (isSimplePipeline()) {
    list.append(el("p", { class: "studio-muted", "data-simple-documents-note": "1" },
      "Canonical stage documents are read-only here. Production changes remain with the workflow agent."));
    return list;
  }
  const nameInput = el("input", {
    class: "studio-input",
    placeholder: "new-document-id (kebab-case)",
    pattern: "[a-z0-9][a-z0-9-]*",
  });
  list.append(el("div", { class: "studio-row" },
    nameInput,
    el("button", {
      type: "button",
      class: "studio-btn",
      onclick: async () => {
        const docId = nameInput.value.trim().toLowerCase();
        if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(docId)) { flash("Use kebab-case ids", "warn"); return; }
        if (!guardUnsaved(docId)) return;
        try {
          await sendJSON(`/api/studio/${pid}/documents/${encodeURIComponent(docId)}`, "PUT", {
            content: "<!-- new document -->\n\n# " + docId.replace(/-/g, " ") + "\n",
            title: docId.replace(/-/g, " ").replace(/\b\w/g, (c) => c.toUpperCase()),
            kind: "doc",
            note: "created in Backlot Studio",
          });
          await loadStudio();
          await loadDoc(docId);
          flash("Document created", "ok");
          render();
        } catch (err) { flash(String(err.message || err), "err"); }
      },
    }, "Create")));
  return list;
}

function scheduleDocumentPreview(preview, source) {
  if (docPreviewTimer) clearTimeout(docPreviewTimer);
  const sequence = ++docPreviewSequence;
  docPreviewTimer = setTimeout(async () => {
    try {
      const result = await sendJSON(`/api/studio/${pid}/documents/preview`, "POST", { content: source.value });
      if (sequence === docPreviewSequence) preview.innerHTML = result.preview_html || "";
    } catch (err) {
      if (sequence === docPreviewSequence) preview.textContent = `Preview unavailable: ${err.message || err}`;
    }
  }, 180);
}

function renderScriptTranslationPanel() {
  if (activeDocId !== "script" || activeDoc.kind !== "script") return null;
  const canonical = activeDoc.canonical_artifact || null;
  const targetInput = el("input", {
    class: "studio-input st-language-input",
    "aria-label": "Reading preview language",
    placeholder: "Language tag or name, e.g. si or Sinhala",
    disabled: scriptTranslationBusy ? "disabled" : null,
  });
  targetInput.value = scriptTranslation ? scriptTranslation.targetLanguage : "";
  const children = [
    el("summary", {}, "Optional reading translation · ephemeral UI only"),
    el("p", { class: "studio-muted" },
      "Explicitly translate the canonical source Script for personal comprehension. This is not a workflow branch, narration selection, source revision, production artifact, checkpoint, approval, or handoff input. The result stays in this open page/session only and is never saved. A separately requested narrated-audio language is chosen only in the optional Narration workbench."),
    el("div", { class: "studio-row" },
      el("label", { class: "studio-field st-language-field" }, el("span", {}, "Read source Script in"), targetInput),
      el("button", {
        type: "button", class: "studio-btn primary",
        disabled: scriptTranslationBusy || !canonical ? "disabled" : null,
        onclick: () => translateSourceScript(targetInput.value),
      }, scriptTranslationBusy ? "Requesting A6 preview…" : "Preview source Script translation")),
    !canonical ? el("p", { class: "studio-muted" }, "A canonical source Script is required before an explicit reading preview can run.") : null,
    scriptTranslationError ? el("p", { class: "studio-error", role: "alert" }, scriptTranslationError) : null,
  ];
  if (scriptTranslation) {
    const result = el("div", { class: "studio-stack", "data-script-translation": "1" },
      el("p", { class: "studio-inline-status", role: "status" },
        `Ephemeral ${scriptTranslation.targetLanguage} reading preview · ${scriptTranslation.model || "A6"} · source digest ${String(scriptTranslation.digest).slice(0, 12)}… · not saved`));
    for (const section of activeDoc.canonical_artifact.artifact.sections || []) {
      result.append(el("section", { class: "studio-card" },
        el("h4", {}, section.label || section.id),
        el("p", {}, section.text || ""),
        el("p", { class: "studio-muted" }, scriptTranslation.texts[section.id] || "No translation returned for this section.")));
    }
    children.push(result);
    children.push(el("button", {
      type: "button", class: "studio-btn", onclick: () => { scriptTranslation = null; scriptTranslationError = ""; render(); },
    }, "Clear reading preview"));
  }
  return el("details", { class: "studio-card script-reading-preview", open: scriptTranslation ? "open" : null }, ...children);
}

async function translateSourceScript(selectedTarget) {
  if (!activeDoc || activeDocId !== "script" || scriptTranslationBusy) return;
  const targetLanguage = String(selectedTarget || "").trim();
  if (!targetLanguage) { scriptTranslationError = "Enter a language only for this explicit reading preview."; render(); return; }
  const canonical = activeDoc.canonical_artifact || null;
  if (!canonical) { scriptTranslationError = "A canonical source Script is required."; render(); return; }
  if (!window.confirm(`Send the canonical source Script to A6API for an ephemeral ${targetLanguage} reading preview? Pricing is not quoted here. Nothing will be saved or added to production; this does not select narration or another audio language.`)) return;
  scriptTranslationBusy = true;
  scriptTranslationError = "";
  try {
    const result = await sendJSON(`/api/studio/${pid}/documents/script/translate`, "POST", {
      expected_artifact_digest: canonical.sha256,
      target_language: targetLanguage,
    });
    const texts = {};
    for (const section of result.sections || []) texts[section.section_id] = section.translated_text;
    scriptTranslation = {
      digest: result.expected_artifact_digest,
      targetLanguage: result.target_language,
      model: result.model,
      texts,
    };
    flash("Ephemeral reading preview ready · not saved · workflow unchanged", "ok");
  } catch (err) {
    scriptTranslationError = String(err.message || err);
  } finally {
    scriptTranslationBusy = false;
    render();
  }
}

async function applyActiveDocumentArtifact(status) {
  if (!activeDoc || docSaving || !activeDoc.canonical_stage) return;
  const stage = ((snapshot && snapshot.stages) || []).find((item) => item.name === activeDoc.canonical_stage)
    || ((boardState && boardState.stages) || []).find((item) => item.name === activeDoc.canonical_stage);
  const isAutomaticStage = isStudioPipeline() && (stage
    ? automaticStage(stage)
    : AUTOMATIC_STAGE_NAMES.has(activeDoc.canonical_stage));
  // Finding 13: warn and preserve a dirty Markdown draft before apply
  // re-derives the projection from canonical JSON, which would overwrite
  // unsaved editor content.
  if (docDirty && docDraft != null && docDraft !== activeDoc.source) {
    const proceed = window.confirm(
      "You have unsaved Markdown projection edits. Applying canonical JSON will re-derive the readable projection and discard those unsaved edits.\n\nSave the projection first if you want to keep them. Continue with apply?"
    );
    if (!proceed) { status.textContent = "Apply cancelled — unsaved projection edits preserved."; return; }
  }
  const canonical = activeDoc.canonical_artifact || activeDoc.candidate_artifact || null;
  const editor = document.getElementById("canonicalArtifactEditor");
  let artifact;
  try { artifact = JSON.parse(editor ? editor.value : JSON.stringify(canonical ? canonical.artifact : {}, null, 2)); }
  catch (err) { status.textContent = `Structured JSON is invalid: ${err.message || err}`; return; }
  if (isAutomaticStage && !window.confirm(
    `Apply this revision to ${activeDoc.canonical_stage}?\n\n` +
    "The stage will be validated and saved without an approval gate. Dependent work may need to be regenerated or reviewed again.",
  )) {
    status.textContent = "Apply cancelled. The stage was not changed.";
    return;
  }
  docSaving = true;
  status.textContent = "Validating and applying canonical JSON…";
  try {
    const result = await sendJSON(`/api/studio/${pid}/documents/${encodeURIComponent(activeDocId)}/apply`, "POST", {
      expected_version: activeDoc.version,
      expected_sha256: activeDoc.sha256,
      expected_artifact_digest: activeDoc.canonical_artifact ? activeDoc.canonical_artifact.sha256 : null,
      expected_candidate_digest: activeDoc.candidate_artifact ? activeDoc.candidate_artifact.sha256 : null,
      artifact,
      note: "explicit canonical apply from Backlot Studio",
    });
    await loadStudio();
    await loadDoc(activeDocId);
    docActionError = isAutomaticStage
      ? `Revision saved to ${activeDoc.canonical_stage}${result.invalidated_stages && result.invalidated_stages.length ? `; dependent work to review again: ${result.invalidated_stages.join(", ")}` : ""}.`
      : result.invalidated_stages && result.invalidated_stages.length
        ? `Revision saved. Review this stage again; dependent work invalidated: ${result.invalidated_stages.join(", ")}.`
        : "Revision saved. Review this stage again.";
    flash(isAutomaticStage ? "Revision saved" : "Revision saved · review required", isAutomaticStage ? "ok" : "warn");
    docSaving = false;
    render();
  } catch (err) {
    docActionError = String(err.message || err);
    status.textContent = docActionError;
    docSaving = false;
    render();
  }
}

function scriptReviewStatus() {
  const stage = workspaceStages().find((step) => step.name === "script");
  if (!stage) return { text: "Source Script review is not available yet.", tone: "pending", stage: null };
  if (stage.approval_status === "approved" && !needsHumanReview(stage)) return { text: "Approved for this revision", tone: "approved", stage };
  if (stage.approval_status === "stale") return { text: "Changes requested or a newer revision needs review", tone: "stale", stage };
  if (needsHumanReview(stage)) return { text: "Waiting for your review", tone: "awaiting", stage };
  if (stage.status === "completed") return { text: "Ready for review", tone: "awaiting", stage };
  return { text: "Source Script is not ready for approval", tone: "pending", stage };
}

function structuredScriptArtifact(doc) {
  return doc?.canonical_artifact?.artifact || null;
}

function renderSimpleScriptNarrationAction() {
  if (!isSimplePipeline() || activeDocId !== "script" || activeDoc.kind !== "script") return null;
  const narrationStage = workspaceStages().find((step) => step.name === "narration_lines");
  const resolved = narrationStage && (narrationStage.status === "completed" || narrationStage.optional_branch === "not_selected" || narrationStage.approval_status === "not_selected");
  return el("section", { class: "studio-card", "aria-label": "Simple narration workflow", "data-simple-script-narration": "1" },
    el("h3", {}, "Narration"),
    el("p", { class: "studio-muted" }, resolved
      ? "Narration is resolved for this workflow. Continue with the next stage using the workflow agent."
      : "Compare the source with Sinhala narration, optionally generate existing-clone voice audio, review transcripts and playback, then explicitly continue or skip."),
    resolved ? null : el("div", { class: "studio-row" },
      el("button", {
        type: "button", class: "studio-btn primary", "data-open-script-narration": "1",
        disabled: narrationPreparing || docDirty || docSaving ? "disabled" : null,
        onclick: () => openScriptNarrationStudio(),
      }, narrationPreparing ? "Preparing Narration…" : narration?.found ? "Open Narration Studio" : "Prepare and open Narration Studio"),
      el("button", {
        type: "button", class: "studio-btn", disabled: narrationCompleting || narrationInteractionBlocked() ? "disabled" : null,
        onclick: () => completeSimpleNarration("skip"),
      }, "Skip narration — continue source-only")),
    docDirty ? el("p", { class: "studio-muted" }, "Save or discard projection edits before opening Narration Studio.") : null,
    narrationWorkflowStatus ? el("p", { class: "studio-inline-status", role: "status", "data-narration-workflow-status": "1" }, narrationWorkflowStatus) : null,
    narrationError ? el("p", { class: "studio-error", role: "alert" }, narrationError) : null);
}

function renderInlineScriptApproval() {
  if (!isStudioPipeline() || activeDocId !== "script" || activeDoc.kind !== "script") return null;
  const review = scriptReviewStatus();
  const stage = review.stage;
  const currentVersion = activeDoc.version;
  const scriptStage = workspaceStages().find((step) => step.name === "script");
  const latest = ((snapshot && snapshot.documents) || []).find((doc) => doc.doc_id === "script")
    || (scriptStage && scriptStage.documents || []).find((doc) => doc.doc_id === "script");
  const availableVersions = (activeDoc.versions || []).map((item) => Number(item.version)).filter(Number.isFinite);
  const localLatest = availableVersions.length ? Math.max(...availableVersions) : currentVersion;
  const viewingCurrent = Boolean(latest?.latest_version)
    ? Number(latest.latest_version) === currentVersion
    : currentVersion === localLatest;
  const canReview = viewingCurrent && !docDirty && !docSaving && stage && (needsHumanReview(stage) || stage.approval_status === "approved" || stage.approval_status === "stale");
  return el("section", { class: "studio-script-review-footer", "aria-labelledby": "script-review-title", "data-script-review-footer": "1" },
    el("div", { class: "studio-script-review-status" },
      el("h3", { id: "script-review-title" }, "Source Script approval"),
      el("span", { class: `chip review-${review.tone}`, role: "status" }, review.text),
      el("span", { class: "studio-muted" }, `Viewing version ${currentVersion}${viewingCurrent ? "" : " · open the latest version to review"}`)),
    !viewingCurrent ? el("p", { class: "studio-muted" }, "Approval is available only on the latest saved Source Script revision.") : null,
    docDirty ? el("p", { class: "studio-muted" }, "Save or discard your projection edits before recording a review.") : null,
    canReview && (needsHumanReview(stage) || stage.approval_status === "stale") ? decisionPanel(stage, { inline: true }) : null,
    canReview && stage.approval_status === "approved" && !needsHumanReview(stage) ? el("p", { class: "studio-muted" }, "This revision is approved. Save and apply a newer revision to reopen review.") : null,
    !canReview && viewingCurrent && !docDirty && stage && !needsHumanReview(stage) && stage.approval_status !== "approved" ? el("p", { class: "studio-muted" }, "Prepare and apply the current Source Script before requesting approval.") : null,
    viewingCurrent && !docDirty && structuredScriptArtifact(activeDoc) ? el("div", { class: "studio-row" },
      el("button", {
        type: "button", class: "studio-btn primary", "data-open-script-narration": "1",
        disabled: narrationPreparing ? "disabled" : null,
        onclick: () => openScriptNarrationStudio(),
      }, narrationPreparing ? "Preparing Narration…" : narration?.found ? "Open Narration Studio before accepting Script" : "Prepare and open Narration Studio before accepting Script"),
      el("span", { class: "studio-muted" }, "Review the written Script, translate and prepare production lines, generate and transcribe takes, and preview them here. This does not approve the Script or advance later stages."),
      narrationError ? el("p", { class: "studio-error", role: "alert" }, narrationError) : null) : null);
}

function renderDocumentEditor() {
  if (!activeDoc) {
    return el("div", { class: "studio-empty" },
      el("p", {}, "Select a document or create one."),
      el("p", { class: "studio-muted" }, docActionError || "Choose a production document to review its current version and earlier versions."));
  }

  const source = el("textarea", {
    class: "studio-input studio-doc-source",
    spellcheck: "false",
    readonly: isSimplePipeline() ? "readonly" : null,
    "aria-readonly": isSimplePipeline() ? "true" : "false",
    oninput: (e) => {
      if (isSimplePipeline()) return;
      docDraft = e.target.value;
      docDirty = docDraft !== activeDoc.source;
      docActionError = "";
      setBadge(docDirty ? "UNSAVED PROJECTION" : "SAVED", docDirty ? "warn" : "");
      scheduleDocumentPreview(preview, source);
    },
  });
  source.value = docDraft != null ? docDraft : activeDoc.source;

  const preview = el("div", { class: "studio-doc-preview" });
  preview.innerHTML = activeDoc.preview_html || "";

  const picker = el("select", {
    class: "studio-input studio-version",
    onchange: async (e) => {
      const version = Number(e.target.value) || null;
      if (!guardUnsaved()) { e.target.value = String(activeDoc.version); return; }
      try { await loadDoc(activeDocId, version); render(); } catch (err) { flash(String(err.message || err), "err"); }
    },
  });
  for (const version of (activeDoc.versions || []).slice().reverse()) {
    const option = el("option", { value: String(version.version) },
      `v${version.version} · ${new Date(version.created_at).toLocaleString()}`);
    if (version.version === activeDoc.version) option.selected = true;
    picker.append(option);
  }

  const actionStatus = el("p", { class: "studio-inline-status", role: "status" }, docActionError);
  const canonical = activeDoc.canonical_artifact || null;
  const candidate = activeDoc.candidate_artifact || null;
  const structuredArtifact = canonical || candidate;
  const stage = ((snapshot && snapshot.stages) || []).find((item) => item.name === activeDoc.canonical_stage)
    || ((boardState && boardState.stages) || []).find((item) => item.name === activeDoc.canonical_stage);
  const isAutomaticStage = activeDoc.canonical_stage && isStudioPipeline() && (stage ? automaticStage(stage) : AUTOMATIC_STAGE_NAMES.has(activeDoc.canonical_stage));
  const canonicalEditor = activeDoc.canonical_stage && !isSimplePipeline() ? el("textarea", {
    id: "canonicalArtifactEditor",
    class: "studio-input studio-doc-source studio-canonical-source",
    spellcheck: "false",
    "aria-label": "Structured canonical JSON to apply explicitly",
  }) : null;
  if (canonicalEditor) canonicalEditor.value = JSON.stringify(structuredArtifact ? structuredArtifact.artifact : {}, null, 2);
  return el("div", { class: "studio-stack studio-doc-editor", "data-document-id": activeDocId },
    el("div", { class: "studio-row studio-dochead" },
      el("h3", {}, activeDocId === "script" ? "Source Script" : activeDoc.title || activeDoc.doc_id),
      el("span", { class: "chip" }, activeDoc.kind || "doc"),
      el("span", { class: `chip projection-${activeDoc.projection_status || "draft"}` }, activeDoc.projection_status || "draft"),
      el("span", { class: "sd-meta" }, activeDoc.read_only || isSimplePipeline() ? "Canonical" : `Version ${activeDoc.version}`),
      el("div", { class: "spacer", style: "flex:1" }),
      isSimplePipeline() ? null : picker,
      isSimplePipeline() ? null : el("button", {
        type: "button",
        class: "studio-btn primary",
        disabled: docSaving ? "disabled" : null,
        onclick: async () => {
          if (!activeDoc || docSaving) return;
          const content = source.value;
          const base = { version: activeDoc.version, sha256: activeDoc.sha256 };
          docSaving = true;
          actionStatus.textContent = "Saving projection…";
          try {
            activeDoc = await sendJSON(`/api/studio/${pid}/documents/${encodeURIComponent(activeDocId)}`, "PUT", {
              content,
              title: activeDoc.title,
              kind: activeDoc.kind,
              expected_version: base.version,
              expected_sha256: base.sha256,
              note: "editable readable projection; canonical JSON unchanged",
            });
            docDraft = activeDoc.source;
            docDirty = false;
            docActionError = activeDoc.projection_status === "draft"
              ? "Projection saved as draft. Canonical JSON is unchanged; explicitly apply structured JSON and review again."
              : "Projection synchronized with the canonical artifact.";
            await loadStudio();
            flash(`Saved projection v${activeDoc.version} · ${activeDoc.projection_status}`, activeDoc.projection_status === "draft" ? "warn" : "ok");
            docSaving = false;
            render();
          } catch (err) {
            docActionError = `${err.message || err} Your edits remain in the editor; reload before retrying.`;
            actionStatus.textContent = docActionError;
            flash("Projection not saved · conflict", "err");
            docSaving = false;
            render();
          }
        },
      }, docSaving ? "Saving…" : "Save projection")),
    actionStatus,
    isSimplePipeline() ? null : renderScriptTranslationPanel(),
    el("div", { class: "studio-docpanes" },
      el("div", { class: "studio-pane" },
        el("div", { class: "studio-pane-head" }, isSimplePipeline() ? "CANONICAL STAGE DOCUMENT · READ ONLY" : activeDocId === "script" ? "SOURCE SCRIPT · EDITABLE DOCUMENT" : "EDITABLE DOCUMENT"),
        source),
      el("div", { class: "studio-pane" },
        el("div", { class: "studio-pane-head" }, isSimplePipeline() ? "CANONICAL DOCUMENT PREVIEW" : "PREVIEW · UNSAVED CHANGES"),
        preview)),
    activeDoc.canonical_stage && !isSimplePipeline() ? el("details", { class: "studio-canonical-panel" },
      el("summary", {}, canonical ? "Edit production data (advanced)" : candidate ? "Review candidate production data (advanced)" : `Create ${activeDoc.canonical_stage} production data (advanced)`),
      el("p", { class: "studio-muted" }, isAutomaticStage
        ? "Applying validates and saves this stage without an approval gate, re-derives the readable document, and marks dependent work for review."
        : canonical
          ? "Production source of truth. Applying validates this exact structured object, writes canonical JSON, re-derives the readable projection, reopens this gate, and invalidates dependent approvals."
          : candidate
            ? "Saved agent-authored candidate. Review this exact structured JSON, then explicitly apply it to create the canonical artifact and open the human gate. Applying does not approve the stage."
            : "No canonical artifact exists yet. For Script, paste the agent-authored structured JSON prepared from the approved brief/research/proposal. Studio has no source-script LLM tool. Applying validates it and opens the human gate; it does not approve it."),
      canonicalEditor,
      el("button", {
        type: "button", class: "studio-btn", disabled: docSaving ? "disabled" : null,
        onclick: () => applyActiveDocumentArtifact(actionStatus),
      }, "Validate + apply structured JSON")) : null,
    el("p", { class: "studio-muted" }, isSimplePipeline()
      ? "This is the backend-provided canonical stage document. It is read-only in simple mode."
      : "Save creates a new document version. Preview leaves raw HTML escaped. Advanced production-data changes still require explicit apply."),
    renderInlineScriptApproval(),
    renderSimpleScriptNarrationAction(),
  );
}

// ---------------------------------------------------------------------------
// Channel profile
// ---------------------------------------------------------------------------

const CHANNEL_FIELDS = [
  ["name", "Channel name", "text"],
  ["handle", "Handle", "text"],
  ["platform", "Primary platform", "text"],
  ["niche", "Niche", "text"],
  ["audience", "Audience", "textarea"],
  ["tone", "Voice / tone", "textarea"],
  ["languages", "Languages (comma separated)", "text"],
  ["cadence", "Publishing cadence", "text"],
  ["notes", "Notes", "textarea"],
];

function provenanceChip(source) {
  if (!source || !source.id) return null;
  const label = source.edited
    ? `edited copy of reusable “${source.id}”`
    : `snapshot of reusable “${source.id}”`;
  return el("span", { class: "chip" }, label);
}

function renderChannel() {
  if (!channelDraft) {
    const profile = (snapshot && snapshot.channel_profile) || {};
    channelDraft = {
      ...profile,
      languages: Array.isArray(profile.languages) ? profile.languages.join(", ") : profile.languages || "",
    };
    channelDirty = false;
  }
  const source = (snapshot && snapshot.channel_profile && snapshot.channel_profile.library_source) || null;
  const fields = CHANNEL_FIELDS.map(([key, label, kind]) => {
    const input = kind === "textarea"
      ? el("textarea", {
        class: "studio-input",
        rows: "3",
        oninput: (e) => { channelDraft[key] = e.target.value; markChannelDirty(); },
      })
      : el("input", {
        class: "studio-input",
        oninput: (e) => { channelDraft[key] = e.target.value; markChannelDirty(); },
      });
    input.value = channelDraft[key] != null ? channelDraft[key] : "";
    return el("label", { class: "studio-field" }, el("span", {}, label), input);
  });

  const saveProject = async () => {
    const saved = await sendJSON(`/api/studio/${pid}/channel`, "PUT", channelDraft);
    snapshot.channel_profile = saved;
    channelDraft = { ...saved, languages: (saved.languages || []).join(", ") };
    channelDirty = false;
    return saved;
  };

  return el("div", { class: "studio-stack" },
    el("div", { class: "studio-row" },
      el("h3", {}, "Channel profile"),
      provenanceChip(source),
      el("div", { style: "flex:1" }),
      el("button", {
        type: "button",
        class: "studio-btn primary",
        onclick: async () => {
          try {
            await saveProject();
            flash("Channel profile saved", "ok");
            render();
          } catch (err) { flash(String(err.message || err), "err"); }
        },
      }, "Save profile"),
      el("button", {
        type: "button",
        class: "studio-btn",
        onclick: async () => {
          try {
            const saved = await saveProject();
            const reusable = await saveChannelToLibrary(saved);
            flash(`Stored as reusable channel “${reusable.id}”`, "ok");
            await refreshLibrary("channels");
            render();
          } catch (err) { flash(String(err.message || err), "err"); }
        },
      }, "Save to reusable library")),
    el("p", { class: "studio-muted" },
      "Project-local snapshot used for research and script context. Copying a reusable profile writes an independent snapshot here; " +
      "later library edits never change this project, and editing this profile never changes the reusable one."),
    el("div", { class: "studio-grid" }, fields),
    el("div", { class: "studio-card" },
      el("div", { class: "studio-row" },
        el("h4", {}, "Reusable channel profiles"),
        el("span", { class: "chip" }, "OpenMontage-wide · .backlot/studio")),
      el("p", { class: "studio-muted" },
        "Shared across films on this machine. Copying writes a project snapshot; the project keeps working if the library entry is renamed or removed."),
      librarySection("channels", "channel profiles", render)),
  );
}

function markChannelDirty() {
  channelDirty = true;
  setBadge("UNSAVED", "warn");
}

// ---------------------------------------------------------------------------
// Competitors
// ---------------------------------------------------------------------------

function snapshotRow(competitor, take) {
  const metrics = Object.entries(take.metrics || {})
    .map(([key, value]) => `${key}: ${value}`).join(" · ");
  return el("div", { class: "studio-log-row" },
    el("span", { class: "mono" }, take.taken_at || ""),
    el("span", {}, take.source || "manual"),
    metrics ? el("span", { class: "studio-muted" }, metrics) : null,
    take.notes ? el("span", { class: "studio-muted" }, `— ${take.notes}`) : null);
}

function renderCompetitors() {
  const competitors = (snapshot && snapshot.competitors) || [];
  const cards = competitors.map((competitor) => {
    const takes = (competitor.snapshots || []).slice().reverse();
    const metricsInput = el("input", {
      class: "studio-input",
      placeholder: "followers=12000, posts=340",
    });
    const notesInput = el("input", { class: "studio-input", placeholder: "Snapshot note" });
    return el("div", { class: "studio-card" },
      el("div", { class: "studio-row" },
        el("h4", {}, competitor.name || competitor.id),
        provenanceChip(competitor.library_source),
        competitor.url ? el("a", { class: "chip", href: competitor.url, target: "_blank", rel: "noreferrer" }, "open") : null,
        el("div", { style: "flex:1" }),
        el("button", {
          type: "button",
          class: "studio-btn",
          onclick: async () => {
            const payload = {
              name: competitor.name, url: competitor.url,
              tags: competitor.tags, notes: competitor.notes,
              snapshots: competitor.snapshots || [],
            };
            try {
              const source = competitor.library_source;
              let reusable;
              if (source && source.id) {
                const overwrite = window.confirm(
                  `Update the reusable profile “${source.id}” with this project's values?\n\n` +
                  "Other films that already copied it keep their own snapshots.",
                );
                reusable = overwrite
                  ? await sendJSON(`/api/studio-library/competitors/${encodeURIComponent(source.id)}`, "PUT", payload)
                  : await sendJSON("/api/studio-library/competitors", "POST", payload);
              } else {
                reusable = await sendJSON("/api/studio-library/competitors", "POST", payload);
              }
              await refreshLibrary("competitors");
              flash(`Stored as reusable competitor “${reusable.id}”`, "ok");
              render();
            } catch (err) { flash(String(err.message || err), "err"); }
          },
        }, "Save to library"),
        el("button", {
          type: "button",
          class: "studio-btn danger",
          onclick: async () => {
            if (!window.confirm(`Delete ${competitor.name || competitor.id}?`)) return;
            try {
              await api(`/api/studio/${pid}/competitors/${encodeURIComponent(competitor.id)}`, { method: "DELETE" });
              await loadStudio();
              flash("Competitor removed", "ok");
              render();
            } catch (err) { flash(String(err.message || err), "err"); }
          },
        }, "Delete")),
      (competitor.tags || []).length
        ? el("div", { class: "studio-pills" }, competitor.tags.map((tag) => el("span", { class: "chip" }, tag)))
        : null,
      competitor.notes ? el("p", { class: "studio-muted" }, competitor.notes) : null,
      el("div", { class: "studio-subtitle" }, `Snapshots (${takes.length})`),
      ...takes.slice(0, 6).map((take) => snapshotRow(competitor, take)),
      el("div", { class: "studio-row" },
        metricsInput,
        notesInput,
        el("button", {
          type: "button",
          class: "studio-btn",
          onclick: async () => {
            const metrics = {};
            for (const part of metricsInput.value.split(",")) {
              const [key, value] = part.split("=");
              if (key && value != null && value.trim() !== "" && !Number.isNaN(Number(value))) {
                metrics[key.trim()] = Number(value);
              }
            }
            try {
              await sendJSON(`/api/studio/${pid}/competitors/${encodeURIComponent(competitor.id)}/snapshots`, "POST", {
                metrics,
                notes: notesInput.value,
                source: "manual",
              });
              await loadStudio();
              flash("Snapshot recorded", "ok");
              render();
            } catch (err) { flash(String(err.message || err), "err"); }
          },
        }, "Add snapshot")),
    );
  });

  const name = el("input", { class: "studio-input", placeholder: "Competitor name" });
  const url = el("input", { class: "studio-input", placeholder: "https://…" });
  const notes = el("input", { class: "studio-input", placeholder: "Why they matter" });
  const tags = el("input", { class: "studio-input", placeholder: "tags, comma separated" });

  return el("div", { class: "studio-stack" },
    el("p", { class: "studio-muted" },
      "Manual competitor profiles with timestamped metric snapshots. Stored in the project; nothing is fetched automatically."),
    el("div", { class: "studio-card" },
      el("h4", {}, "Add competitor"),
      el("div", { class: "studio-grid" }, name, url, notes, tags),
      el("div", { class: "studio-row" },
        el("button", {
          type: "button",
          class: "studio-btn primary",
          onclick: async () => {
            try {
              const created = await sendJSON(`/api/studio/${pid}/competitors`, "POST", {
                name: name.value, url: url.value, notes: notes.value, tags: tags.value,
              });
              await loadStudio();
              flash(`Competitor “${created.name || created.id}” added`, "ok");
              render();
            } catch (err) { flash(String(err.message || err), "err"); }
          },
        }, "Add"),
        el("button", {
          type: "button",
          class: "studio-btn",
          onclick: async () => {
            try {
              const created = await sendJSON(`/api/studio/${pid}/competitors`, "POST", {
                name: name.value, url: url.value, notes: notes.value, tags: tags.value,
              });
              const reusable = await sendJSON("/api/studio-library/competitors", "POST", {
                id: created.id,
                name: created.name,
                url: created.url,
                notes: created.notes,
                tags: created.tags,
                snapshots: created.snapshots || [],
              });
              await refreshLibrary("competitors");
              await loadStudio();
              flash(`Stored as reusable competitor “${reusable.id}”`, "ok");
              render();
            } catch (err) { flash(String(err.message || err), "err"); }
          },
        }, "Add + reusable"))),
    ...cards,
    el("div", { class: "studio-card" },
      el("div", { class: "studio-row" },
        el("h4", {}, "Reusable competitor profiles"),
        el("span", { class: "chip" }, "OpenMontage-wide · .backlot/studio")),
      el("p", { class: "studio-muted" },
        "Shared across films on this machine. Copying writes an independent project snapshot with library provenance; later library edits never change this project."),
      librarySection("competitors", "competitor profiles", render)),
  );
}

function renderSetup() {
  const select = (section) => {
    if (!guardUnsaved(section)) return;
    channelDirty = false;
    channelDraft = null;
    setupSection = section;
    const hash = section === "channel" ? "channel" : "competitors";
    history.replaceState(null, "", `${location.pathname}${location.search}#${hash}`);
    render();
  };
  return el("div", { class: "studio-stack studio-setup-workspace" },
    el("div", { class: "studio-setup-heading" },
      el("div", {},
        el("h2", {}, "Setup"),
        el("p", { class: "studio-muted" }, "Keep the channel identity and competitor context together before scripting and production.")),
      el("div", { class: "studio-setup-nav", role: "tablist", "aria-label": "Setup sections" },
        el("button", { type: "button", role: "tab", class: `studio-tab${setupSection === "channel" ? " on" : ""}`, "aria-selected": setupSection === "channel" ? "true" : "false", onclick: () => select("channel") }, "Channel"),
        el("button", { type: "button", role: "tab", class: `studio-tab${setupSection === "competitors" ? " on" : ""}`, "aria-selected": setupSection === "competitors" ? "true" : "false", onclick: () => select("competitors") }, "Competitors"))),
    setupSection === "competitors" ? renderCompetitors() : renderChannel());
}

// ---------------------------------------------------------------------------
// Narration: independently selected production lines + AI33 clone-voice takes
// ---------------------------------------------------------------------------

function takeMediaPath(lineId, take) {
  const filename = String(take.media_path || "").split("/").pop();
  return `/api/studio/${pid}/takes/${encodeURIComponent(lineId)}/${encodeURIComponent(filename)}`;
}

let playerAudio = null;
let playerURL = null;
let activeNarrationLine = null;
let activeNarrationTakeId = null;
let activeNarrationField = "source";
let narrationTrackActive = false;
let narrationPlayToken = 0;
const narrationMeasuredDurations = new Map();
let narrationStudioOpen = false;
let narrationBodyOverflow = "";
let voiceBatchBusy = false;
let voiceBatchSelection = null;
let narrationAudioLanguage = "source";
let narrationVoices = null;
let narrationVoiceCatalogError = "";
let narrationVoiceCatalogLoading = null;
let selectedNarrationVoiceId = "";
let narrationTrackLineIds = [];
let narrationTrackDurations = [];
let narrationTrackIndex = -1;
const narrationVoiceSettings = { speed: 1 };
const narrationOutputLocations = { takes_root: "narration_takes", format: "mp3" };
let narrationTranslationBusy = false;
let narrationTranslationConsent = null;
let narrationTranslationStatus = "";
let narrationTranslationError = "";
let narrationTranslationModels = null;
let narrationTranslationModelsLoading = null;
let selectedNarrationTranslationModel = "";
let narrationTranslationModelError = "";
let narrationVoiceSaving = false;
let narrationVoiceConsent = null;
let narrationVoicePlanBusy = false;
let narrationVoiceError = "";
const SIMPLE_AUDIO_TYPES = ["audio/webm", "audio/ogg", "audio/wav", "audio/x-wav", "audio/wave", "audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/aac", "audio/flac"];
const SIMPLE_AUDIO_MAX_BYTES = 32 * 1024 * 1024;
const SIMPLE_AUDIO_MAX_SECONDS = 3600;
let simpleRecording = null;
let simpleRecordingLineId = "";
let simpleRecordingStream = null;
let simpleRecordingSession = 0;
let simpleRecordingChunks = [];
let simpleRecordingBytes = 0;
let simpleRecordingStartedAt = 0;
let simpleRecordingTimer = null;
let simpleRecordingPreviewURL = "";
let simpleRecordingBusy = false;
let simpleRecordingStarting = false;
let simpleRecordingUploading = false;
let simpleRecordingError = "";

function narrationConsentConflictBlocked() {
  return narrationTranslationBusy || Boolean(narrationTranslationConsent) || voiceBatchBusy || narrationVoiceSaving || narrationVoicePlanBusy;
}

function narrationInteractionBlocked({ recordingPreview = false } = {}) {
  return narrationCompleting || narrationConsentConflictBlocked() || Boolean(narrationVoiceConsent) || simpleRecordingBusy
    || Boolean(simpleRecording?.recorder) || Boolean(simpleRecording?.blob) && !recordingPreview;
}

function narrationRenderBlocked() {
  return !narrationStudioOpen || !narrationDraft || narrationCompleting || narrationConsentConflictBlocked() || Boolean(narrationVoiceConsent);
}

function narrationLanguageName(value) {
  const normalized = normalizeNarrationLanguage(value);
  const names = { en: "English", si: "Sinhala", ta: "Tamil", es: "Spanish", fr: "French", de: "German", hi: "Hindi", ar: "Arabic", ja: "Japanese", ko: "Korean", zh: "Chinese", pt: "Portuguese", it: "Italian", ru: "Russian", nl: "Dutch", sv: "Swedish" };
  return names[normalized] || String(value || "").trim();
}
let narrationRevisionWarning = "";
let narrationReviewNotice = "";
async function playTake(lineId, take, { track = false, at = 0, play = true } = {}) {
  if (!take || !take.media_path) { flash("No generated audio is available for this take", "warn"); return; }
  const token = ++narrationPlayToken;
  narrationTrackActive = track;
  try {
    const res = await fetch(takeMediaPath(lineId, take), { headers: authHeaders() });
    if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
    const blob = await res.blob();
    if (token !== narrationPlayToken) return;
    const line = (narration.lines || []).find((item) => item.line_id === lineId);
    activeNarrationField = narrationTakeField(line, take);
    if (!track) narrationTrackIndex = -1;
    if (!playerAudio) playerAudio = new Audio();
    if (playerURL) URL.revokeObjectURL(playerURL);
    playerURL = URL.createObjectURL(blob);
    playerAudio.pause();
    playerAudio.src = playerURL;
    playerAudio.currentTime = 0;
    activeNarrationLine = lineId;
    activeNarrationTakeId = take.take_id;
    playerAudio.ontimeupdate = () => { syncNarrationPlayback(lineId, take); updateNarrationPlayer(); };
    playerAudio.onloadedmetadata = () => {
      if (token !== narrationPlayToken) return;
      const duration = Number(playerAudio.duration);
      if (Number.isFinite(duration) && duration > 0) narrationMeasuredDurations.set(take.take_id, duration);
      const offset = Math.max(0, Number(at) || 0);
      playerAudio.currentTime = Number.isFinite(duration) && duration > 0 ? Math.min(offset, duration) : offset;
      syncNarrationPlayback(lineId, take);
      updateNarrationPlayer();
    };
    playerAudio.onplay = () => { if (token === narrationPlayToken) updateNarrationPlayer(); };
    playerAudio.onpause = () => { if (token === narrationPlayToken) updateNarrationPlayer(); };
    playerAudio.onended = () => {
      if (token !== narrationPlayToken) return;
      syncNarrationPlayback(lineId, take);
      if (track && narrationTrackIndex + 1 < narrationTrackLineIds.length) {
        playNarrationLine(narrationTrackIndex + 1);
      } else {
        activeNarrationLine = null;
        activeNarrationTakeId = null;
        narrationTrackActive = false;
        narrationTrackIndex = -1;
        syncNarrationPlayback(null, null);
        updateNarrationPlayer();
      }
    };
    if (play) await playerAudio.play();
    if (token !== narrationPlayToken) return;
    syncNarrationPlayback(lineId, take);
    updateNarrationPlayer();
  } catch (err) {
    if (token !== narrationPlayToken) return;
    narrationTrackActive = false;
    activeNarrationLine = null;
    activeNarrationTakeId = null;
    narrationTrackIndex = -1;
    syncNarrationPlayback(null, null);
    updateNarrationPlayer();
    flash(`Playback failed: ${err.message}`, "err");
  }
}

function narrationLineIcon(kind) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "narration-line-icon");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const paths = kind === "controls" ? [{ d: "M2 5h3m3 0h6M2 11h6m3 0h3M5 3.5h3v3H5zM8 9.5h3v3H8z" }]
    : kind === "close" ? [{ d: "M4 4l8 8M12 4l-8 8" }]
    : kind === "review" ? [{ d: "M2 7v2m3-5v8m3-10v12m3-9v6m3-4v2" }]
    : kind === "previous" ? [{ d: "M3 3v10M13 3 6 8l7 5Z" }]
    : kind === "next" ? [{ d: "M13 3v10M3 3l7 5-7 5Z" }]
    : kind === "stop" ? [{ d: "M3.5 3.5h9v9h-9z", filled: true }]
    : kind === "settings" ? [{ d: "M5.5 4a2.5 2.5 0 0 1 5 0v4a2.5 2.5 0 0 1-5 0zM3 8a5 5 0 0 0 10 0M8 13v1.5" }]
    : kind === "play" ? [{ d: "M5 3.5 12.5 8 5 12.5Z", filled: true }]
    : kind === "pause" ? [{ d: "M5 3.5v9M11 3.5v9" }]
      : [{ d: "M12.7 6.1A5 5 0 1 0 13 9.6" }, { d: "M12.7 2.8v3.4H9.3" }];
  paths.forEach((shape) => {
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", shape.d);
    if (shape.filled) path.setAttribute("class", "narration-line-icon-fill");
    svg.append(path);
  });
  return svg;
}

function selectedNarrationTake(line) {
  return (line.takes || []).find((take) => take.take_id === line.selected_take_id) || null;
}

function displayNarrationTake(line, field = null) {
  const selected = selectedNarrationTake(line);
  const displayed = selected || (line.selected_take_id ? null : (line.takes || []).find((take) => take.media_path && take.status !== "failed") || null);
  if (displayed && field && narrationTakeField(line, displayed) !== field) return null;
  return displayed;
}

function playbackNarrationTake(line) {
  const field = narrationAudioLanguage === "translation" ? "target" : "source";
  return displayNarrationTake(line, field);
}

function normalizeNarrationLanguage(value) {
  const raw = String(value || "").trim().toLocaleLowerCase();
  const aliases = { english: "en", sinhala: "si", tamil: "ta", spanish: "es", french: "fr", german: "de", hindi: "hi", arabic: "ar", japanese: "ja", korean: "ko", chinese: "zh", portuguese: "pt", italian: "it", russian: "ru", dutch: "nl", swedish: "sv" };
  if (aliases[raw]) return aliases[raw];
  const namedTag = raw.match(/\(([a-z]{2,3})(?:[-_][a-z0-9]+)*\)/);
  if (namedTag) return namedTag[1];
  const regionalTag = raw.match(/^([a-z]{2,3})(?:[-_](?:[a-z]{2}|\d{3}))?$/);
  return regionalTag ? regionalTag[1] : raw;
}

function narrationTakeField(line, take) {
  const provenance = take && take.provenance || {};
  if (provenance.generation_language === "translation") return "target";
  if (provenance.generation_language === "source") return "source";
  const takeLanguage = normalizeNarrationLanguage(take && take.language);
  const sourceLanguage = normalizeNarrationLanguage(line && line.source_language || narration.source_language);
  const targetLanguage = normalizeNarrationLanguage(line && line.target_language || narration.target_language);
  return targetLanguage && takeLanguage === targetLanguage && takeLanguage !== sourceLanguage ? "target" : "source";
}

function narrationTakeLanguage(line, take) {
  return narrationTakeField(line, take) === "target"
    ? line.target_language || narration.target_language || take && take.language || ""
    : line.source_language || narration.source_language || take && take.language || "";
}

function narrationLanguagesMatch(left, right) {
  const a = normalizeNarrationLanguage(left);
  const b = normalizeNarrationLanguage(right);
  return Boolean(a && b && a === b);
}

function narrationTranscriptWords(transcript) {
  return ((transcript && transcript.segments) || []).flatMap((segment) => segment.words || []);
}

function narrationHasTranscript(take) {
  const transcript = take && take.transcript;
  return Boolean(transcript && (transcript.available === true || (transcript.segments || []).length > 0 || transcript.text));
}

function narrationTakeDuration(take) {
  const reported = Number(take && (take.duration_seconds || (take.transcript && take.transcript.duration_seconds)));
  if (Number.isFinite(reported) && reported > 0) return reported;
  const measured = narrationMeasuredDurations.get(take && take.take_id);
  return Number.isFinite(measured) && measured > 0 ? measured : null;
}

function formatNarrationTakeDuration(take) {
  const duration = narrationTakeDuration(take);
  return duration === null ? "—" : `${duration.toFixed(2)} s`;
}

function narrationTakeStateLabel(line, take) {
  if (!take || !take.media_path) return { text: "Not generated", state: "empty" };
  if (take.speech_mismatch) return { text: "Speech mismatch · check voice and language", state: "warn" };
  if (take.status === "failed") return { text: "Generation failed", state: "error" };
  if (take.transcript_error || take.transcript && take.transcript.error) return { text: "Generated — transcript unavailable", state: "warn" };
  if (!narrationHasTranscript(take)) return { text: "Generated — transcript unavailable", state: "warn" };
  if (take.transcript.reviewed !== true || take.needs_transcript_review) return { text: "Needs transcript review", state: "warn" };
  if (take.transcript.match === false) return { text: "Check wording", state: "warn" };
  return { text: "Generated", state: "ready" };
}

function narrationAttention(line) {
  const reasons = [];
  const activeField = narrationAudioLanguage === "translation" ? "target" : "source";
  const selected = selectedNarrationTake(line);
  const takes = line.takes || [];
  const relevantTakes = takes.filter((take) => narrationTakeField(line, take) === activeField);
  if (!relevantTakes.length) reasons.push(`no ${activeField === "target" ? "translated" : "source"} take`);
  if (!selected) reasons.push("no selected take");
  else if (narrationTakeField(line, selected) !== activeField) reasons.push(`no selected ${activeField === "target" ? "translated" : "source"} take`);
  if (activeField === "target" && !(narrationDraft.texts[line.line_id] || "").trim()) reasons.push("translation missing");
  for (const take of relevantTakes) {
    const number = takes.indexOf(take) + 1;
    const isSelected = selected && take.take_id === selected.take_id;
    if (take.speech_mismatch) reasons.push(`T${number} speech differs from the sentence`);
    else if (take.transcript_error || take.transcript && take.transcript.error) reasons.push(`T${number} transcript unavailable; retry ASR`);
    else if (!narrationHasTranscript(take)) reasons.push(`T${number} transcript missing`);
    else if (isSelected && (take.transcript.reviewed !== true || take.needs_transcript_review)) reasons.push(`T${number} review transcript`);
  }
  return [...new Set(reasons)];
}

function narrationSummary() {
  const lines = (narration && narration.lines) || [];
  const takes = lines.flatMap((line) => line.takes || []);
  const playable = takes.filter((take) => take.media_path).length;
  const transcripts = takes.filter(narrationHasTranscript).length;
  const attention = lines.filter((line) => narrationAttention(line).length).length;
  if (!takes.length) return "No generated lines yet.";
  return `${takes.length} ${takes.length === 1 ? "line" : "lines"} · ${playable} playable · ${transcripts} transcribed${attention ? ` · ${attention} ${attention === 1 ? "needs" : "need"} attention` : ""}.`;
}

function narrationDetailedSummary() {
  const lines = (narration && narration.lines) || [];
  const takes = lines.flatMap((line) => line.takes || []);
  const playable = takes.filter((take) => take.media_path).length;
  const transcripts = takes.filter(narrationHasTranscript).length;
  const attention = lines.filter((line) => narrationAttention(line).length).length;
  return `${lines.length} ${lines.length === 1 ? "line" : "lines"} · ${takes.length} takes · ${playable} playable · ${transcripts} transcribed${attention ? ` · ${attention} need attention` : " · no attention flags"}`;
}

function refreshNarrationLine(line, updated) {
  const freshLine = (updated.lines || []).find((item) => item.line_id === line.line_id) || null;
  if (freshLine) Object.assign(line, freshLine);
  if (updated.selected_take_id !== undefined) line.selected_take_id = updated.selected_take_id;
  if (updated.takes) line.takes = updated.takes;
  line.takes = (line.takes || []).map((take) => ({ ...take, selected: take.take_id === line.selected_take_id }));
  if (narration) narration.lines = narration.lines.map((item) => item.line_id === line.line_id ? line : item);
}

async function reviewTakeTranscript(line, take, reviewed) {
  if (narrationInteractionBlocked()) return;
  if (reviewed && !window.confirm(`Mark take ${take.take_id} transcript as reviewed against the audio? This records transcript review evidence for the selected take.`)) return;
  try {
    const updated = await sendJSON(
      `/api/studio/${pid}/narration/${encodeURIComponent(line.line_id)}/takes/${encodeURIComponent(take.take_id)}/review`,
      "POST", { reviewed, actor: "Studio reviewer" },
    );
    refreshNarrationLine(line, updated);
    const currentTake = (line.takes || []).find((item) => item.take_id === take.take_id);
    const fresh = await api(`/api/studio/${pid}/narration`);
    const freshLine = (fresh.lines || []).find((item) => item.line_id === line.line_id);
    if (freshLine) {
      const freshTake = (freshLine.takes || []).find((item) => item.take_id === take.take_id);
      if (freshTake && currentTake) currentTake.transcript = freshTake.transcript;
      if (line.selected_take_id === take.take_id) line.follow_transcript = freshTake && freshTake.transcript;
    }
    flash(reviewed ? "Transcript review recorded" : "Transcript marked for review", "ok");
  } catch (err) { flash(String(err.message || err), "err"); }
  if (narrationStudioOpen) openNarrationStudio(); else render();
}

function takeChips(line) {
  const takes = line.takes || [];
  if (!takes.length) return el("span", { class: "studio-muted" }, "No takes");
  const mutationBlocked = narrationInteractionBlocked();
  const wrap = el("div", { class: "studio-takes" });
  takes.forEach((take, index) => {
    const number = index + 1;
    const transcript = take.transcript || null;
    const hasTranscript = narrationHasTranscript(take);
    wrap.append(el("span", {
      class: `studio-take${take.selected ? " on" : ""}`,
      title: `${take.created_at || "Take"} · ${formatNarrationTakeDuration(take)}\n${narrationTakeField(line, take) === "target" ? "Translated" : "Source"} take`,
    },
      el("button", {
        type: "button", class: "st-play", title: `Play take ${number}`, "aria-label": `Play take ${number} for ${line.line_id}`,
        disabled: !take.media_path ? "disabled" : null,
        onclick: () => playTake(line.line_id, take),
      }, narrationLineIcon("play")),
      el("button", {
        type: "button", class: "st-pick", title: take.selected ? "Selected take" : "Use this take",
        "aria-pressed": take.selected ? "true" : "false", disabled: mutationBlocked ? "disabled" : null,
        onclick: async () => {
          try {
            const updated = await api(
              `/api/studio/${pid}/narration/${encodeURIComponent(line.line_id)}/takes/${encodeURIComponent(take.take_id)}/select`,
              { method: "POST" },
            );
            refreshNarrationLine(line, updated);
            flash(`Take ${number} selected`, "ok");
            if (narrationStudioOpen) openNarrationStudio(); else render();
          } catch (err) { flash(String(err.message || err), "err"); }
        },
      }, `T${number} · ${formatNarrationTakeDuration(take)}`),
      el("span", { class: "studio-muted narration-take-language" }, narrationTakeField(line, take) === "target" ? "target" : "source"),
      hasTranscript
        ? el("button", {
          type: "button", class: `st-review${transcript.reviewed ? " reviewed" : ""}`,
          title: transcript.reviewed ? "Transcript reviewed; mark for review again" : "Review transcript evidence against the audio",
          disabled: mutationBlocked ? "disabled" : null,
          onclick: () => reviewTakeTranscript(line, take, !transcript.reviewed),
        }, transcript.reviewed ? "Reviewed" : "Review ASR")
        : el("button", {
          type: "button", class: "st-pick", title: take.transcript_error || "Transcribe locally",
          disabled: mutationBlocked ? "disabled" : null,
          onclick: () => transcribeTake(line, take),
        }, take.transcript_error ? "Retry ASR" : "Transcribe"),
      el("button", {
        type: "button", class: "st-del", title: `Delete take ${number}`, "aria-label": `Delete take ${number} for ${line.line_id}`,
        disabled: mutationBlocked ? "disabled" : null,
        onclick: async () => {
          if (!window.confirm(`Delete take ${number}?`)) return;
          try {
            const updated = await api(
              `/api/studio/${pid}/narration/${encodeURIComponent(line.line_id)}/takes/${encodeURIComponent(take.take_id)}`,
              { method: "DELETE" },
            );
            refreshNarrationLine(line, updated);
            flash("Take deleted", "ok");
            if (narrationStudioOpen) openNarrationStudio(); else render();
          } catch (err) { flash(String(err.message || err), "err"); }
        },
      }, narrationLineIcon("close")),
    ));
  });
  return wrap;
}

function narrationSetupChangeBlocked() {
  return !narration || narration.editable !== true || Boolean(narrationRevisionWarning);
}

function narrationCanonicalVoiceMatches() {
  const canonicalVoice = narration && narration.voice_selection;
  const selected = selectedVoice();
  return Boolean(canonicalVoice && !canonicalVoice.stale && selected
    && canonicalVoice.voice_id === selected.id && canonicalVoice.voice_name === selected.name);
}

function narrationBatchBlocked() {
  return narrationInteractionBlocked() || !narration || narration.editable !== true || Boolean(narrationRevisionWarning);
}

// Rebuild the batch from saved takes. Playback and transcript checks remain
// available, but no narration approval or reviewed sample gates generation.
function narrationBatchPlan(language = narrationAudioLanguage) {
  const voice = selectedVoice();
  const remaining = [];
  let sample = null;
  let count = 0;
  let mismatch = null;
  for (const line of narration.lines) {
    const take = selectedNarrationTake(line);
    const p = take?.provenance;
    const selected = voiceBatchSelection?.has(line.line_id);
    if (selected) count++;
    const text = language === "translation" ? line.translated_text : line.source_text;
    const matches = voice && take?.kind === "synthetic" && take.sha256 && take.media_path
      && p?.provider === "ai33" && p.voice_id === voice.id && p.voice_name === voice.name
      && p.narration_digest === narrationDraft.digest && p.generation_language === language
      && p.generation_text === text && p.settings?.speed === narrationVoiceSettings.speed
      && take.media_path.endsWith(`.${narrationOutputLocations.format}`);
    if (selected && (!matches || take.speech_mismatch)) remaining.push(line.line_id);
    if (matches && take.speech_mismatch) {
      if (selected && !mismatch) mismatch = line.line_id;
      continue;
    }
    if (matches && p.consent_output_path === take.media_path && (!sample || take.created_at > sample.createdAt)) {
      sample = { lineId: line.line_id, takeId: take.take_id, sha256: take.sha256, text, outputPath: take.media_path, createdAt: take.created_at };
    }
  }
  return { sample, remaining, count, mismatch };
}

function updateNarrationBatchControls(button, summary) {
  const { remaining, count, mismatch } = narrationBatchPlan();
  const pending = remaining.length;
  const language = narrationLanguageName(narrationAudioLanguage === "translation" ? narrationDraft.targetLanguage : narration.source_language);
  summary.textContent = `${count} of ${narration.lines.length} lines selected · ${language} · ${pending} remaining. Change selection in Takes and transcripts.`;
  if (mismatch) {
    const number = narration.lines.findIndex(line => line.line_id === mismatch) + 1;
    summary.textContent = `Line ${number} does not match the ${language} script. Check the voice and language, then use Regenerate on that line before continuing.`;
    button.disabled = true;
    button.textContent = "Check the mismatched take first";
    return;
  }
  button.disabled = narrationBatchBlocked() || !pending;
  button.textContent = !count ? "Select lines first" : !pending ? "All selected lines generated"
    : `Generate ${language} audio (${pending} remaining)…`;
}

function narrationLineGenerationBlocked(line) {
  const requiredText = narrationAudioLanguage === "translation"
    ? narrationDraft.texts[line.line_id] ?? line.translated_text ?? ""
    : narrationDraft.sources[line.line_id] ?? line.source_text ?? "";
  return narrationBatchBlocked() || !requiredText.trim() || !narrationCanonicalVoiceMatches()
    || (narrationAudioLanguage === "translation" && (narrationDirty || !narrationDraft.targetLanguage.trim()));
}

function syncNarrationDirtyState() {
  if (!narrationDraft) return;
  const textChanged = Object.keys(narrationDraft.texts).some((id) => narrationDraft.texts[id] !== (narrationDraft.base[id] || ""));
  const languageChanged = narrationDraft.targetLanguage.trim() !== narrationDraft.baseTargetLanguage;
  narrationDirty = textChanged || languageChanged || Boolean(narrationDraft.translationProvenance);
  setBadge(narrationDirty ? "UNSAVED" : "READY", narrationDirty ? "warn" : "");
  const setupBlocked = narrationSetupChangeBlocked();
  const translationInteractionBlocked = narrationInteractionBlocked();
  const save = document.querySelector("[data-narration-save]");
  if (save && !narrationSaving) save.disabled = translationInteractionBlocked || !narrationDirty || setupBlocked;
  const dirty = modalHost.querySelector(".narration-unsaved");
  if (dirty) dirty.hidden = !narrationDirty;
  const saveVoice = document.querySelector("[data-narration-save-voice]");
  if (saveVoice && !narrationVoiceSaving) saveVoice.disabled = translationInteractionBlocked || setupBlocked || !selectedVoice();
  const translate = document.querySelector("[data-narration-translate]");
  if (translate && !translationInteractionBlocked) translate.disabled = setupBlocked || !narrationDraft.targetLanguage.trim() || !selectedNarrationTranslationModel || Boolean(narrationTranslationModelsLoading);
  const refreshModels = document.querySelector("[data-narration-refresh-models]");
  if (refreshModels) refreshModels.disabled = Boolean(narrationTranslationModelsLoading) || translationInteractionBlocked;
  const generateBatch = document.querySelector("[data-narration-generate-batch]");
  if (generateBatch) updateNarrationBatchControls(generateBatch, modalHost.querySelector(".narration-record-summary"));
  document.querySelectorAll(".narration-line-card[data-line-id]").forEach((row) => {
    const line = (narration.lines || []).find((item) => item.line_id === row.dataset.lineId);
    const button = row.querySelector(".narration-rerecord");
    if (line && button) button.disabled = narrationLineGenerationBlocked(line);
  });
  document.querySelectorAll("[data-narration-summary]").forEach((node) => { node.textContent = narrationSummary(); });
  document.querySelectorAll("[data-narration-detailed-summary]").forEach((node) => { node.textContent = narrationDetailedSummary(); });
}

function narrationTargetCell(line) {
  const editable = narrationStudioOpen && !narrationTranslationBusy && !narrationTranslationConsent && narration && narration.editable === true && !narrationRevisionWarning;
  const value = narrationDraft && narrationDraft.texts[line.line_id] != null
    ? narrationDraft.texts[line.line_id]
    : line.translated_text || "";
  const targetLanguage = narrationDraft && narrationDraft.targetLanguage || line.target_language || narration.target_language || "si";
  const targetName = narrationLanguageName(targetLanguage);
  const cell = el("div", {
    class: `st-target-input narration-line-text${editable ? " is-editable" : ""}`,
    contenteditable: editable ? "true" : "false",
    role: "textbox",
    "aria-multiline": "true",
    "aria-readonly": editable ? "false" : "true",
    "aria-label": `${editable ? "Editable production narration translation" : "Read-only saved translation"} for line ${line.line_id}`,
    "data-line-field": "target",
    lang: targetLanguage,
    "data-placeholder": editable ? `${targetName} line…` : "No saved translation",
    "data-empty": value ? "false" : "true",
    tabindex: editable ? "0" : "-1",
    oninput: (event) => {
      if (!narrationDraft || !editable || narrationInteractionBlocked()) return;
      narrationDraft.texts[line.line_id] = event.target.textContent;
      event.target.dataset.empty = event.target.textContent ? "false" : "true";
      syncNarrationDirtyState();
      const row = event.target.closest(".narration-line-card");
      if (row) row.dataset.targetText = event.target.textContent;
    },
    onfocusout: (event) => {
      if (!editable || !narrationDraft || narrationInteractionBlocked()) return;
      const value = narrationDraft.texts[line.line_id] || "";
      if (event.target.textContent !== value) return;
      event.target.replaceChildren(narrationWordNodes(value, "target"));
    },
  }, narrationWordNodes(value, "target"));
  return cell;
}

function narrationSourceCell(line) {
  const value = narrationDraft.sources[line.line_id] || line.source_text || "";
  return el("div", {
    class: "narration-line-text narration-source-text",
    role: "textbox",
    "aria-readonly": "true",
    "aria-label": `Read-only ${line.source_language || narration.source_language || "source"} narration for ${line.line_id}`,
    "data-line-field": "source",
    tabindex: "-1",
  }, narrationWordNodes(value, "source"));
}

function narrationRow(line) {
  return el("tr", {},
    el("td", { class: "mono" }, line.line_id),
    el("td", { class: "st-source" }, line.source_text || "—"),
    el("td", { class: "st-target" }, narrationTargetCell(line)),
    el("td", { class: "st-direction" },
      [line.speaker, line.direction].filter(Boolean).join(" · ") || "—"),
    el("td", {}, takeChips(line)),
  );
}

function narrationChanges() {
  if (!narrationDraft) return [];
  return (narration.lines || [])
    .filter((line) => (narrationDraft.texts[line.line_id] || "") !== (line.translated_text || ""))
    .map((line) => ({
      line_id: line.line_id,
      translated_text: narrationDraft.texts[line.line_id] || "",
    }));
}

async function saveNarration() {
  if (!narrationStudioOpen || !narrationDraft || narrationSaving || narrationInteractionBlocked()) return;
  if (narrationSetupChangeBlocked()) { flash("Reload the editable narration revision before saving", "warn"); return; }
  const changes = narrationChanges();
  const provenance = narrationDraft.translationProvenance;
  const targetLanguage = narrationDraft.targetLanguage.trim();
  if (provenance && (!provenance.model || !provenance.sourceDigest || changes.some((line) => {
    if (!line.translated_text) return false;
    const generatedText = provenance.generatedTexts && provenance.generatedTexts[line.line_id];
    const hash = provenance.generatedTextHashes && provenance.generatedTextHashes[line.line_id];
    return !generatedText || !/^[a-f0-9]{64}$/.test(hash || "");
  }))) {
    narrationDraft.translationProvenance = null;
    flash("A6 draft provenance is incomplete; translate again before saving with model lineage", "warn");
    syncNarrationDirtyState();
    openNarrationStudio();
    return;
  }
  if (provenance && (provenance.targetLanguage !== targetLanguage || provenance.model !== selectedNarrationTranslationModel)) {
    narrationDraft.translationProvenance = null;
    flash("Translation model or language changed; translate again to retain A6 provenance", "warn");
    syncNarrationDirtyState();
    openNarrationStudio();
    return;
  }
  const languageChanged = targetLanguage !== narrationDraft.baseTargetLanguage;
  if (!changes.length && !languageChanged && !provenance) {
    narrationDirty = false;
    setBadge("READY");
    render();
    return;
  }
  narrationSaving = true;
  narrationError = "";
  narrationTranslationStatus = "";
  narrationTranslationError = "";
  flash("SAVING", "warn");
  try {
    const saved = await sendJSON(`/api/studio/${pid}/narration`, "PUT", {
      expected_digest: narrationDraft.digest,
      target_language: targetLanguage,
      lines: changes,
      ...(provenance ? {
        translation_provenance: {
          provider: "a6", model: provenance.model,
          source_digest: provenance.sourceDigest, target_language: provenance.targetLanguage,
          lines: Object.fromEntries(changes.filter((line) => line.translated_text).map((line) => [line.line_id, {
            generated_text: provenance.generatedTexts[line.line_id],
            generated_text_sha256: provenance.generatedTextHashes[line.line_id],
            edited_in_backlot: narrationDraft.texts[line.line_id] !== provenance.generatedTexts[line.line_id],
          }])),
        },
      } : {}),
    });
    narrationSaving = false;
    narrationDirty = false;
    narrationRevisionWarning = "";
    applyNarration(saved);
    // The artifact write invalidates any rendered review fingerprint; refresh
    // the aggregate so the Progress tab shows the revision now on disk.
    try { await loadStudio(); } catch { /* keep the saved narration on screen */ }
    const parts = [];
    if (changes.length) parts.push(`${changes.length} narration line${changes.length === 1 ? "" : "s"}`);
    if (languageChanged) parts.push(`target language ${targetLanguage || "cleared"}`);
    flash(`Saved ${parts.join(" · ")}`, "ok");
  } catch (err) {
    narrationSaving = false;
    narrationError = String(err.message || err);
    flash("TRANSLATIONS NOT SAVED", "err");
  }
  if (narrationStudioOpen) openNarrationStudio();
  else render();
}

async function reloadNarration() {
  if (narrationInteractionBlocked()) return;
  if (narrationDirty && !window.confirm("Discard unsaved translation edits and reload from disk?")) return;
  narrationTranslationStatus = "";
  narrationTranslationError = "";
  try {
    const fresh = await api(`/api/studio/${pid}/narration`);
    applyNarration(fresh, { preserveDraft: false });
    const saved = fresh.voice_selection;
    selectedNarrationVoiceId = saved && saved.voice_id && (narrationVoices || []).some((voice) => voice.id === saved.voice_id && voice.name === saved.voice_name) ? saved.voice_id : "";
    narrationRevisionWarning = "";
    narrationReviewNotice = "";
    flash("Narration reloaded", "ok");
  } catch (err) {
    narrationError = String(err.message || err);
    flash("Reload failed", "err");
  }
  if (narrationStudioOpen) openNarrationStudio();
  else render();
}

function simpleNarrationResolved() {
  const stage = workspaceStages().find((step) => step.name === "narration_lines");
  return Boolean(stage && (stage.status === "completed" || stage.optional_branch === "not_selected" || stage.approval_status === "not_selected"));
}

function simpleNarrationWorkflowPanel() {
  if (!isSimplePipeline()) return null;
  const resolved = simpleNarrationResolved();
  return el("section", { class: "studio-card simple-narration-continuation", "aria-label": "Continue workflow", "data-simple-narration-workflow": "1" },
    el("div", { class: "simple-narration-continuation-copy" },
      el("h3", {}, resolved ? "Narration resolved" : "Continue after narration"),
      el("p", { class: "studio-muted" }, resolved
        ? "Use the workflow agent to resume the next stage."
        : "Closing does not advance. Choose Done or Skip when ready.")),
    narrationWorkflowStatus ? el("p", { class: "studio-inline-status", role: "status", "data-narration-workflow-status": "1" }, narrationWorkflowStatus) : null,
    resolved ? null : el("div", { class: "studio-row" },
      el("button", {
        type: "button", class: "studio-btn primary", "data-narration-complete": "done",
        disabled: narrationCompleting || narrationInteractionBlocked() || !narration?.found ? "disabled" : null,
        onclick: () => completeSimpleNarration("done"),
      }, narrationCompleting ? "Continuing…" : "Done — continue workflow"),
      el("button", {
        type: "button", class: "studio-btn", "data-narration-complete": "skip",
        disabled: narrationCompleting || narrationInteractionBlocked() ? "disabled" : null,
        onclick: () => completeSimpleNarration("skip"),
      }, "Skip narration — continue source-only")),
    narrationError ? el("p", { class: "studio-error", role: "alert" }, narrationError) : null);
}

function renderNarration() {
  const stages = (snapshot && snapshot.stages) || (boardState && boardState.stages) || [];
  if (sourceOnlyNarrationSelected(stages)) {
    return el("section", { class: "studio-empty", "data-narration-inactive": "true", "aria-labelledby": "narration-inactive-title" },
      simpleNarrationWorkflowPanel(),
      el("h3", { id: "narration-inactive-title" }, "Production narration was not selected for this film"),
      el("p", { class: "studio-muted" }, "Production translation, AI33 generation, and ASR are inactive for this source-only film. The Source Script remains available in Documents."),
      el("button", { type: "button", class: "studio-btn primary", onclick: () => switchTab("documents") }, "Open Source Script"));
  }
  if (!narration) return el("div", { class: "studio-stack" }, simpleNarrationWorkflowPanel(), el("div", { class: "studio-muted" }, "Loading narration…"));
  if (!narration.found) {
    const scriptStage = stages.find((stage) => stage.name === "script");
    const scriptDocument = (snapshot && snapshot.documents || []).find((doc) => doc.doc_id === "script" || doc.kind === "script")
      || (scriptStage && scriptStage.documents || []).find((doc) => doc.doc_id === "script" || doc.kind === "script");
    const scriptArtifact = (scriptStage && scriptStage.artifacts || []).find((artifact) => artifact.name === "script" && artifact.available);
    const writtenScriptReady = Boolean(scriptDocument || scriptArtifact);
    return el("div", { class: "studio-empty" },
      simpleNarrationWorkflowPanel(),
      el("p", {}, "No production narration_lines artifact yet."),
      el("p", { class: "studio-muted" },
        "Prepare editable Narration lines from the written Source Script before accepting it. " +
        "Translation, AI33 takes, transcription, and preview stay in Narration Studio; preparing them does not approve the Script or advance later stages."),
      writtenScriptReady
        ? el("div", { class: "studio-row" },
          el("button", { type: "button", class: "studio-btn primary", disabled: narrationPreparing ? "disabled" : null, onclick: openScriptNarrationStudio }, narrationPreparing ? "Preparing Narration…" : "Prepare Narration lines from written Script"),
          narrationError ? el("p", { class: "studio-error", role: "alert" }, narrationError) : null)
        : el("p", { class: "studio-muted" }, "Write and apply the Source Script before preparing Narration."));
  }
  if (!narrationDraft) resetNarrationDraft();
  const sourceLanguage = narration.source_language || "Source";
  const targetLanguage = narration.target_language || "Translation";
  const header = el("tr", {},
    el("th", {}, "Line"), el("th", {}, sourceLanguage), el("th", {}, `${targetLanguage} · read-only here`),
    el("th", {}, "Direction"), el("th", {}, "AI33 takes"));
  const rows = (narration.lines || []).map(narrationRow);
  return el("div", { class: "studio-stack" },
    simpleNarrationWorkflowPanel(),
    el("div", { class: "studio-row" },
      el("h3", {}, narration.title || "Production narration lines"),
      el("span", { class: "chip" }, `${narration.line_count} lines`),
      el("span", { class: "chip" }, sourceLanguage),
      targetLanguage !== "Translation" ? el("span", { class: "chip" }, targetLanguage) : null,
      el("div", { style: "flex:1" })),
    el("p", { class: "narration-summary", role: "status", "data-narration-summary": "1" }, narrationSummary()),
    el("div", { class: "studio-row narration-launch-row" },
      el("button", { type: "button", class: "studio-btn primary", onclick: openNarrationStudio }, "Open production narration workbench"),
      el("button", { type: "button", class: "studio-btn", onclick: reloadNarration }, "Reload"),
      el("span", { class: "studio-muted" }, "Persistent source/target lines · takes · local transcript review · standing-authorized AI33 generation")),
    el("p", { class: "studio-muted" },
      "Opening this tab does not create or select narration. Source text and stable line IDs remain canonical and read-only; production translation editing is available inside the explicitly opened workbench. Script reading previews never enter this production state."),
    narrationError ? el("p", { class: "studio-error", role: "alert" }, narrationError) : null,
    el("div", { class: "studio-tablewrap" },
      el("table", { class: "studio-table" }, el("thead", {}, header), el("tbody", {}, rows))),
  );
}

async function selectSourceOnlyBranch() {
  if (!window.confirm("Continue as a source-only film? Production narration, AI33 generation, and ASR will be explicitly not selected. Script reading translation is unrelated and remains an ephemeral UI aid. This does not approve the Script or later stages.")) return;
  try {
    await sendJSON(`/api/studio/${pid}/narration/branch`, "POST", { branch: "not_selected", actor: "Studio reviewer" });
    await loadStudio();
    flash("Source-only production branch selected · no narration generated", "ok");
  } catch (err) { narrationError = String(err.message || err); flash(narrationError, "err"); }
  render();
}

async function prepareNarration() {
  await openScriptNarrationStudio();
}

function simpleNarrationNextStage(result) {
  const next = result && (result.next_stage || result.nextStage || (result.workflow && result.workflow.next_stage))
    || (snapshot && snapshot.progress && snapshot.progress.active_stage)
    || ((snapshot && snapshot.stages) || []).find((stage) => stage.status !== "completed" && stage.optional_branch !== "not_selected" && stage.approval_status !== "not_selected")?.name;
  const stage = ((snapshot && snapshot.stages) || []).find((item) => item.name === next);
  const label = stage && stage.label || String(next || "").replace(/_/g, " ");
  const detail = String(result && (result.next_action || result.message || (result.workflow && result.workflow.next_action)) || "").trim();
  if (next) {
    const prefix = detail ? `${detail}${/[.!?]$/.test(detail) ? " " : ". "}` : "Narration recorded. ";
    return `${prefix}Next stage: ${label}. Resume the workflow with the agent.`;
  }
  return detail || "Narration recorded. Refresh Studio to see the next workflow stage.";
}

async function completeSimpleNarration(action) {
  if (!isSimplePipeline() || !["done", "skip"].includes(action) || narrationCompleting || narrationInteractionBlocked() || simpleNarrationResolved()) return;
  if (narrationDirty) {
    narrationError = "Save or discard unsaved narration edits before continuing.";
    narrationWorkflowStatus = narrationError;
    if (narrationStudioOpen) await openNarrationStudio(); else render();
    return;
  }
  const expectedDigest = narrationDraft?.digest || narration?.artifact_digest || "";
  if (action === "done" && (!narration?.found || !expectedDigest)) {
    narrationError = "Prepare narration and reload its current digest before choosing Done.";
    if (narrationStudioOpen) await openNarrationStudio(); else render();
    return;
  }
  narrationCompleting = true;
  narrationError = "";
  narrationWorkflowStatus = action === "done" ? "Recording narration completion…" : "Recording source-only continuation…";
  if (narrationStudioOpen) await openNarrationStudio(); else render();
  try {
    const result = await sendJSON(`/api/studio/${pid}/narration/complete`, "POST", action === "done"
      ? { action, expected_digest: expectedDigest }
      : { action });
    await Promise.all([loadStudio(), loadBoard()]);
    narrationWorkflowStatus = simpleNarrationNextStage(result);
    flash(action === "done" ? "Narration complete · workflow ready to continue" : "Narration skipped · source-only workflow ready", "ok");
  } catch (err) {
    narrationError = String(err.message || err);
    narrationWorkflowStatus = narrationError;
    flash("Workflow did not advance", "err");
  } finally {
    narrationCompleting = false;
    if (narrationStudioOpen) await openNarrationStudio(); else render();
  }
}

async function toggleNarrationPlayback() {
  if (playerAudio && activeNarrationLine) {
    if (!playerAudio.paused) {
      playerAudio.pause();
      return;
    }
    if (!playerAudio.ended) {
      try { await playerAudio.play(); }
      catch (err) { flash(`Playback failed: ${err.message}`, "err"); }
      updateNarrationPlayer();
      return;
    }
  }
  buildNarrationTrack();
  const index = narrationTrackActive && narrationTrackIndex >= 0 ? narrationTrackIndex : 0;
  await playNarrationLine(index);
}

function updateNarrationPlayer() {
  if (!narrationStudioOpen) return;
  const play = document.querySelector("[data-narration-play]");
  const previous = document.querySelector("[data-narration-previous]");
  const next = document.querySelector("[data-narration-next]");
  const restart = document.querySelector("[data-narration-restart]");
  const stop = document.querySelector(".narration-track-stop");
  const seek = document.querySelector("[data-narration-seek]");
  const time = document.querySelector("[data-narration-time]");
  const position = document.querySelector("[data-narration-position]");
  if (!play || !seek || !time) return;
  buildNarrationTrack();
  const current = playerAudio && Number.isFinite(playerAudio.currentTime) ? playerAudio.currentTime : 0;
  const duration = narrationTrackDurations.reduce((sum, value) => sum + value, 0);
  const activeTrackIndex = activeNarrationLine ? narrationTrackLineIds.indexOf(activeNarrationLine) : -1;
  const trackIndex = narrationTrackActive && narrationTrackIndex >= 0 ? narrationTrackIndex : activeTrackIndex;
  let absolute = trackIndex >= 0 ? current : 0;
  for (let index = 0; index < trackIndex; index += 1) absolute += narrationTrackDurations[index] || 0;
  const playing = Boolean(playerAudio && !playerAudio.paused && activeNarrationLine);
  if (play.getAttribute("aria-pressed") !== String(playing)) {
    play.replaceChildren(narrationLineIcon(playing ? "pause" : "play"), el("span", {}, playing ? "Pause" : "Play"));
  }
  play.setAttribute("aria-label", playing ? "Pause narration" : "Play narration");
  play.setAttribute("aria-pressed", playing ? "true" : "false");
  play.disabled = !narrationTrackLineIds.length && !activeNarrationLine;
  if (stop) stop.hidden = !activeNarrationLine;
  if (previous) previous.disabled = !narrationTrackLineIds.length;
  if (next) next.disabled = !narrationTrackLineIds.length || trackIndex < 0 || trackIndex >= narrationTrackLineIds.length - 1;
  if (restart) restart.disabled = !narrationTrackLineIds.length;
  document.querySelectorAll(".narration-line-card[data-line-id]").forEach((row) => {
    const line = (narration.lines || []).find((item) => item.line_id === row.dataset.lineId);
    const displayed = line && playbackNarrationTake(line);
    const lineNumber = String((narration.lines || []).indexOf(line) + 1).padStart(2, "0");
    const button = row.querySelector(".narration-line-play");
    if (!button) return;
    const linePlaying = Boolean(playing && activeNarrationLine === row.dataset.lineId);
    const label = `${linePlaying ? "Pause" : "Play"} line ${lineNumber}`;
    button.replaceChildren(narrationLineIcon(linePlaying ? "pause" : "play"));
    button.title = label;
    button.setAttribute("aria-label", label);
    button.setAttribute("aria-pressed", linePlaying ? "true" : "false");
    button.disabled = !displayed || !displayed.media_path;
  });
  const completeDurations = narrationTrackLineIds.length > 0 && narrationTrackDurations.every((value) => Number.isFinite(value) && value > 0);
  seek.disabled = !completeDurations;
  seek.value = duration ? String(Math.round(Math.min(1, absolute / duration) * 1000)) : "0";
  seek.setAttribute("aria-valuetext", `${fmtDuration(absolute)} of ${fmtDuration(duration)}`);
  time.textContent = `${fmtDuration(absolute)} / ${fmtDuration(duration)}`;
  if (position) {
    position.textContent = trackIndex >= 0
      ? `Line ${trackIndex + 1} of ${narrationTrackLineIds.length} · ${narrationAudioLanguage === "translation" ? "translated" : "source"} audio`
      : `${narrationTrackLineIds.length} playable takes`;
  }
}

async function loadNarrationVoices() {
  const stages = (snapshot && snapshot.stages) || (boardState && boardState.stages) || [];
  if (sourceOnlyNarrationSelected(stages)) return [];
  if (narrationVoices) return narrationVoices;
  if (narrationVoiceCatalogLoading) return narrationVoiceCatalogLoading;
  const request = (async () => {
    narrationVoiceCatalogError = "";
    try {
      const result = await api(`/api/studio/${pid}/narration/voices`);
      narrationVoices = result.voices || [];
      const saved = narration && narration.voice_selection;
      if (!selectedNarrationVoiceId && saved && saved.voice_id && narrationVoices.some((voice) => voice.id === saved.voice_id && voice.name === saved.voice_name)) {
        selectedNarrationVoiceId = saved.voice_id;
      }
      return narrationVoices;
    } catch (err) {
      narrationVoices = [];
      narrationVoiceCatalogError = String(err.message || err);
      return narrationVoices;
    } finally {
      narrationVoiceCatalogLoading = null;
    }
  })();
  narrationVoiceCatalogLoading = request;
  return request;
}

async function saveSelectedNarrationVoice() {
  if (narrationInteractionBlocked() || narrationVoiceConsent) return;
  narrationVoiceError = "";
  if (narrationRevisionWarning) { flash("Reload the changed narration revision before saving voice", "warn"); return; }
  if (!narration || narration.editable !== true) { flash("Narration setup is not editable", "warn"); return; }
  const voice = selectedVoice();
  if (!voice || !narrationDraft) { flash("Choose a voice from the live AI33 catalog", "warn"); return; }
  narrationVoiceConsent = { kind: "voice", voice: { id: voice.id, name: voice.name }, digest: narrationDraft.digest };
  refreshNarrationTranslationState({ focus: "voice-consent" });
}

function cancelNarrationVoiceConsent() {
  if (narrationConsentConflictBlocked()) return;
  const selector = narrationVoiceConsent?.kind === "voice" ? "[data-narration-save-voice]" : "[data-narration-generate-batch]";
  narrationVoiceConsent = null;
  refreshNarrationTranslationState();
  modalHost.querySelector(selector)?.focus();
}

async function confirmNarrationVoiceConsent() {
  const consent = narrationVoiceConsent;
  if (!consent || voiceBatchBusy || narrationVoiceSaving || !narrationDraft) return;
  if (consent.kind === "voice") {
    const voice = selectedVoice();
    if (narrationRevisionWarning || narrationDraft.digest !== consent.digest || !voice || voice.id !== consent.voice.id || voice.name !== consent.voice.name || narrationSetupChangeBlocked()) {
      narrationVoiceConsent = null;
      narrationVoiceError = "Voice or narration revision changed. Review the current Studio state and confirm again.";
      refreshNarrationTranslationState();
      return;
    }
    narrationVoiceConsent = null;
    narrationVoiceSaving = true;
    narrationVoiceError = "";
    narrationError = "";
    refreshNarrationTranslationState();
    try {
      const saved = await sendJSON(`/api/studio/${pid}/narration/voice`, "PUT", {
        expected_digest: consent.digest, voice_id: voice.id, voice_name: voice.name,
      });
      applyNarration(saved, { preserveDraft: false });
      selectedNarrationVoiceId = voice.id;
      narrationRevisionWarning = "";
      narrationReviewNotice = saved.review_notice || "Voice saved. Reload affected reviews before approval.";
      flash(`Saved canonical AI33 voice ${voice.name} (${voice.id}) · re-review required`, "ok");
    } catch (err) { narrationVoiceError = String(err.message || err); }
    finally { narrationVoiceSaving = false; }
    if (narrationStudioOpen) openNarrationStudio(); else render();
    return;
  }
  if (narrationRevisionWarning || narrationDraft.digest !== consent.digest || narrationConsentConflictBlocked()) {
    narrationVoiceConsent = null;
    narrationVoiceError = "Narration changed before the selected generation. Review the current Studio state and explicitly select Generate again.";
    refreshNarrationTranslationState();
    return;
  }
  const voice = selectedVoice();
  if (!voice || voice.id !== consent.voice.id || voice.name !== consent.voice.name || !narrationCanonicalVoiceMatches()) {
    narrationVoiceConsent = null;
    narrationVoiceError = "The canonical voice changed. Save and review the exact voice again before generation.";
    refreshNarrationTranslationState();
    return;
  }
  narrationVoiceConsent = null;
  await executeNarrationVoiceBatch(consent);
}

function selectedNarrationTranslationModelDetails() {
  return (narrationTranslationModels || []).find((model) => model.id === selectedNarrationTranslationModel) || null;
}

async function loadNarrationTranslationModels(force = false) {
  if (narrationTranslationModelsLoading) return narrationTranslationModelsLoading;
  if (narrationTranslationModels && !force) return narrationTranslationModels;
  const request = (async () => {
    narrationTranslationModelError = "";
    try {
      const result = await api(`/api/studio/${pid}/narration/translation-models${force ? "?refresh=true" : ""}`);
      narrationTranslationModels = (result.models || []).filter((model) => model && model.id && model.name);
      const preferred = narrationDraft && narrationDraft.translationProvenance && narrationDraft.translationProvenance.model;
      const saved = narration && narration.translation_provenance && narration.translation_provenance.model;
      const candidates = [selectedNarrationTranslationModel, preferred, saved, result.default_model, narrationTranslationModels[0] && narrationTranslationModels[0].id];
      selectedNarrationTranslationModel = candidates.find((id) => narrationTranslationModels.some((model) => model.id === id)) || "";
      return narrationTranslationModels;
    } catch (err) {
      narrationTranslationModels = [];
      selectedNarrationTranslationModel = "";
      narrationTranslationModelError = `A6 model catalog unavailable: ${err.message}`;
      return narrationTranslationModels;
    } finally {
      narrationTranslationModelsLoading = null;
    }
  })();
  narrationTranslationModelsLoading = request;
  return request;
}

async function refreshNarrationModels(event) {
  if (narrationTranslationModelsLoading || narrationInteractionBlocked()) return;
  const request = loadNarrationTranslationModels(true);
  event.target.textContent = "Refreshing…";
  refreshNarrationTranslationState();
  await request;
  if (narrationStudioOpen) await openNarrationStudio();
}

function narrationVoiceConsentContent(consent) {
  const detail = (label, value) => el("div", {}, el("dt", {}, label), el("dd", {}, value));
  if (consent.kind === "voice") {
    return el("section", { class: "narration-translation-consent", role: "dialog", "aria-modal": "false", "aria-labelledby": "narration-voice-consent-title", "data-narration-voice-consent": "voice" },
      el("h3", { id: "narration-voice-consent-title" }, "Confirm canonical AI33 voice"),
      el("p", {}, `Save ${consent.voice.name} (${consent.voice.id}) as this film's canonical voice?`),
      el("dl", { class: "narration-translation-consent-details" }, detail("Narration revision", consent.digest)),
      el("p", { class: "narration-translation-consent-warning" }, "This appends a voice_selection decision and changes the narration revision. Approvals bound to the old revision must be reviewed again. This validates voice identity only; generation uses the standing AI33/A6 authorization."),
      el("div", { class: "narration-translation-consent-actions" },
        el("button", { type: "button", class: "studio-btn primary", "data-narration-confirm-voice": "1", onclick: confirmNarrationVoiceConsent }, "Save canonical voice"),
        el("button", { type: "button", class: "studio-btn", "data-narration-cancel-voice": "1", onclick: cancelNarrationVoiceConsent }, "Cancel")));
  }
  return el("section", { class: "narration-translation-consent", role: "status", "aria-live": "polite", "data-narration-voice-consent": consent.kind },
    el("p", {}, "Generating the explicitly selected AI33 audio. Exact revision, voice, lines, settings, and output paths are validated; no automatic retry."));
}

function narrationTranslationStateContent() {
  if (narrationVoiceConsent) return narrationVoiceConsentContent(narrationVoiceConsent);
  if (voiceBatchBusy) return el("p", { class: "studio-inline-status narration-translation-progress", role: "status", "aria-live": "polite", "data-narration-voice-progress": "1" }, "Generating selected AI33 audio — no automatic retry…");
  if (narrationVoiceSaving) return el("p", { class: "studio-inline-status narration-translation-progress", role: "status", "aria-live": "polite", "data-narration-voice-progress": "1" }, "Saving canonical AI33 voice…");
  if (narrationVoicePlanBusy) return el("p", { class: "studio-inline-status narration-translation-progress", role: "status", "aria-live": "polite", "data-narration-voice-plan-progress": "1" }, "Validating the selected AI33 generation…");
  if (narrationVoiceError) return el("div", { class: "studio-error narration-translation-error", role: "alert", "data-narration-voice-error": "1" }, el("p", {}, narrationVoiceError));
  const consent = narrationTranslationConsent;
  if (consent) {
    const detail = (label, value, key) => el("div", {},
      el("dt", {}, label),
      el("dd", { [`data-translation-consent-${key}`]: "1" }, value));
    return el("section", {
      class: "narration-translation-consent", role: "dialog", "aria-modal": "false",
      "aria-labelledby": "narration-translation-consent-title", "data-narration-translation-consent": "1",
    },
      el("h3", { id: "narration-translation-consent-title" }, "Confirm paid A6 translation"),
      el("p", {}, `Send ${consent.lineIds.length} English production narration lines to A6 for translation into ${consent.targetLanguage}?`),
      el("dl", { class: "narration-translation-consent-details" },
        detail("Provider", "A6", "provider"),
        detail("Model", `${consent.model.name} (${consent.model.id})`, "model"),
        detail("Narration revision", consent.digest, "revision"),
        detail("Cost", "unquoted; account pricing applies.", "cost")),
      consent.replaceDirty ? el("p", { class: "narration-translation-consent-warning" }, "This replaces unsaved target cells with a new A6 draft. Cancel to keep your current edits, or save them before translating.") : null,
      el("p", { class: "studio-muted" }, "The result is an unsaved editable draft. Review every line, then use Save lines to store it as reviewed production translation."),
      el("div", { class: "narration-translation-consent-actions" },
        el("button", { type: "button", class: "studio-btn primary", "data-narration-confirm-translation": "1", onclick: confirmNarrationTranslation }, "Confirm translation"),
        el("button", { type: "button", class: "studio-btn", "data-narration-cancel-translation": "1", onclick: cancelNarrationTranslation }, "Cancel")));
  }
  if (narrationTranslationBusy) {
    return el("p", { class: "studio-inline-status narration-translation-progress", role: "status", "aria-live": "polite", "data-narration-translation-progress": "1" }, narrationTranslationStatus);
  }
  if (narrationTranslationError) {
    return el("div", { class: "studio-error narration-translation-error", role: "alert", "data-narration-translation-error": "1" },
      el("p", {}, `Translation failed — ${narrationTranslationError}`),
      el("button", { type: "button", class: "studio-btn", "data-narration-retry-translation": "1", onclick: translateProductionNarration }, "Retry translation"));
  }
  if (narrationTranslationStatus) {
    return el("p", { class: "studio-inline-status narration-translation-complete", role: "status", "aria-live": "polite", "data-narration-translation-success": "1" }, narrationTranslationStatus);
  }
  return null;
}

function refreshNarrationTranslationState({ focus = "none" } = {}) {
  const host = modalHost.querySelector("[data-narration-translation-state]");
  if (host) {
    const content = narrationTranslationStateContent();
    host.replaceChildren(...(content ? [content] : []));
    // Per-line generation starts in the table, not in the settings popup.
    if (narrationVoiceConsent || narrationVoicePlanBusy || narrationVoiceSaving || voiceBatchBusy) {
      showNarrationPopup("settings");
    } else if (narrationTranslationConsent || narrationTranslationBusy) {
      showNarrationPopup("controls");
    }
    const popup = activeNarrationPopup();
    if (popup) {
      popup.querySelector(".narration-popup-feedback").textContent = "";
      popup.querySelector(".narration-popup-close").disabled = narrationInteractionBlocked() && !narrationVoiceConsent && !narrationTranslationConsent;
      popup.querySelector(".narration-popup-body").scrollTop = 0;
    }
  }
  const interactionBlocked = narrationInteractionBlocked();
  const setupBlocked = narrationSetupChangeBlocked();
  syncNarrationDirtyState();
  const translate = modalHost.querySelector("[data-narration-translate]");
  if (translate) {
    translate.disabled = interactionBlocked || setupBlocked || !narrationDraft.targetLanguage.trim() || !selectedNarrationTranslationModel || Boolean(narrationTranslationModelsLoading);
    translate.textContent = narrationTranslationBusy ? "Translating…" : narrationTranslationError ? "Retry translation" : `Translate ${narrationLanguageName(narration.source_language || "en")} to ${narrationLanguageName(narrationDraft.targetLanguage || "si")}`;
  }
  const model = modalHost.querySelector('[aria-label="A6 translation model"]');
  if (model) model.disabled = interactionBlocked || setupBlocked || Boolean(narrationTranslationModelsLoading) || !narrationTranslationModels || !narrationTranslationModels.length;
  const target = modalHost.querySelector('[aria-label="Target language"]');
  if (target) target.disabled = interactionBlocked || setupBlocked;
  const audio = modalHost.querySelector('[aria-label="Production narration audio language"]');
  if (audio) {
    audio.disabled = interactionBlocked;
    audio.value = narrationAudioLanguage;
  }
  const voice = modalHost.querySelector(".narration-voice-select");
  if (voice) voice.disabled = interactionBlocked || setupBlocked || narrationVoiceSaving;
  const close = modalHost.querySelector(".narration-close");
  if (close) close.disabled = interactionBlocked;
  const reload = modalHost.querySelector("[data-narration-reload]");
  if (reload) reload.disabled = interactionBlocked;
  const saveVoiceButton = modalHost.querySelector("[data-narration-save-voice]");
  if (saveVoiceButton) saveVoiceButton.disabled = interactionBlocked || setupBlocked || !selectedVoice();
  modalHost.querySelectorAll('[data-line-field="target"]').forEach((cell) => {
    const editable = !interactionBlocked && narration && narration.editable === true && !narrationRevisionWarning;
    cell.classList.toggle("is-editable", Boolean(editable));
    cell.setAttribute("contenteditable", editable ? "true" : "false");
    cell.setAttribute("aria-readonly", editable ? "false" : "true");
    const lineId = cell.closest(".narration-line-card").dataset.lineId;
    const line = (narration.lines || []).find((item) => item.line_id === lineId);
    const targetLanguage = narrationDraft.targetLanguage || line && line.target_language || narration.target_language || "si";
    cell.setAttribute("aria-label", `${editable ? "Editable production narration translation" : "Read-only saved translation"} for line ${lineId}`);
    cell.setAttribute("lang", targetLanguage);
    cell.setAttribute("data-placeholder", editable ? `${narrationLanguageName(targetLanguage)} line…` : "No saved translation");
    cell.setAttribute("tabindex", editable ? "0" : "-1");
  });
  // Start at the terms, not the generation action, even when the details need scrolling.
  if (focus === "consent" || focus === "voice-consent") {
    const heading = host?.querySelector("h3");
    if (heading) {
      heading.setAttribute("tabindex", "-1");
      heading.focus();
    }
  }
  if (focus === "translate" && translate) translate.focus();
}

async function translateProductionNarration() {
  if (narrationInteractionBlocked()) return;
  narrationVoiceError = "";
  if (narrationRevisionWarning) { flash("Reload the changed narration revision before translating", "warn"); return; }
  if (!narration || narration.editable !== true) { flash("Narration setup is not editable", "warn"); return; }
  const targetLanguage = narrationDraft && narrationDraft.targetLanguage.trim();
  const model = selectedNarrationTranslationModelDetails();
  if (!targetLanguage || !narrationDraft) { flash("Choose the target production language first", "warn"); return; }
  if (!model) { flash("Choose an available A6 translation model or Refresh models", "warn"); return; }
  const sourceLanguage = String(narration.source_language || "en").toLowerCase();
  if (!["en", "en-us", "en-gb", "english"].includes(sourceLanguage)) { flash("One-click production translation currently requires English source lines", "warn"); return; }
  narrationTranslationConsent = {
    lineIds: (narration.lines || []).map((line) => line.line_id),
    targetLanguage,
    model: { id: model.id, name: model.name },
    digest: narrationDraft.digest,
    replaceDirty: narrationDirty,
    previousStatus: narrationTranslationStatus,
    previousError: narrationTranslationError,
  };
  narrationTranslationStatus = "";
  narrationTranslationError = "";
  refreshNarrationTranslationState({ focus: "consent" });
}

function cancelNarrationTranslation() {
  if (narrationTranslationBusy) return;
  const consent = narrationTranslationConsent;
  narrationTranslationConsent = null;
  narrationTranslationStatus = consent ? consent.previousStatus : "";
  narrationTranslationError = consent ? consent.previousError : "";
  refreshNarrationTranslationState({ focus: "translate" });
}

async function confirmNarrationTranslation() {
  const consent = narrationTranslationConsent;
  if (!consent || narrationTranslationBusy || !narrationDraft) return;
  if (narrationRevisionWarning || narrationDraft.digest !== consent.digest || narrationDraft.targetLanguage.trim() !== consent.targetLanguage || selectedNarrationTranslationModel !== consent.model.id) {
    narrationTranslationConsent = null;
    narrationTranslationError = "Translation settings or narration revision changed. Review the current Studio state and retry.";
    refreshNarrationTranslationState({ focus: "translate" });
    return;
  }
  narrationTranslationConsent = null;
  narrationTranslationBusy = true;
  narrationTranslationError = "";
  narrationTranslationStatus = `Translating ${consent.lineIds.length} lines with ${consent.model.name}…`;
  refreshNarrationTranslationState();
  try {
    const result = await sendJSON(`/api/studio/${pid}/narration/translate`, "POST", {
      expected_digest: consent.digest, target_language: consent.targetLanguage, model: consent.model.id, line_ids: consent.lineIds,
      paid_translation_consent: {
        confirmed: true, provider: "a6", operation: "narration_translation", cost_acknowledged: true,
        expected_digest: consent.digest, target_language: consent.targetLanguage, model: consent.model.id,
      },
    });
    const generatedTexts = {};
    const generatedTextHashes = {};
    for (const line of result.lines || []) {
      narrationDraft.texts[line.line_id] = line.translated_text;
      const row = Array.from(modalHost.querySelectorAll(".narration-line-card[data-line-id]")).find((item) => item.dataset.lineId === line.line_id);
      const cell = row && row.querySelector('[data-line-field="target"]');
      if (cell) {
        cell.replaceChildren(narrationWordNodes(line.translated_text, "target"));
        cell.dataset.empty = line.translated_text ? "false" : "true";
        cell.closest(".narration-line-card").dataset.targetText = line.translated_text;
      }
      generatedTexts[line.line_id] = line.translated_text;
      generatedTextHashes[line.line_id] = line.translated_text_sha256 || "";
    }
    narrationDraft.translationProvenance = { provider: "a6", model: result.model || consent.model.id, sourceDigest: result.expected_digest, targetLanguage: result.target_language, generatedTexts, generatedTextHashes };
    selectedNarrationTranslationModel = result.model || consent.model.id;
    narrationAudioLanguage = "translation";
    narrationTranslationStatus = "Translation complete — review every line, then Save lines";
    syncNarrationDirtyState();
    flash("Translation complete — review every line, then Save lines", "ok");
  } catch (err) {
    narrationTranslationStatus = "";
    narrationTranslationError = String(err.message || err);
  } finally {
    narrationTranslationBusy = false;
    refreshNarrationTranslationState();
  }
}

function selectedVoice() {
  return (narrationVoices || []).find((voice) => voice.id === selectedNarrationVoiceId) || null;
}

function buildNarrationTrack() {
  const previousIndex = narrationTrackIndex >= 0 ? narrationTrackLineIds[narrationTrackIndex] : null;
  narrationTrackLineIds = [];
  narrationTrackDurations = [];
  const activeField = narrationAudioLanguage === "translation" ? "target" : "source";
  for (const line of (narration && narration.lines) || []) {
    const take = playbackNarrationTake(line);
    if (!take || !take.media_path || narrationTakeField(line, take) !== activeField) continue;
    narrationTrackLineIds.push(line.line_id);
    const reported = Number(take.duration_seconds || line.duration_seconds || (take.transcript && take.transcript.duration_seconds));
    const measured = narrationMeasuredDurations.get(take.take_id);
    narrationTrackDurations.push(Number.isFinite(reported) && reported > 0 ? reported : Number.isFinite(measured) ? measured : 0);
  }
  narrationTrackIndex = previousIndex ? narrationTrackLineIds.indexOf(previousIndex) : -1;
  return narrationTrackDurations.reduce((sum, duration) => sum + duration, 0);
}

async function playNarrationLine(index, at = 0, play = true) {
  buildNarrationTrack();
  if (index < 0 || index >= narrationTrackLineIds.length) {
    flash("No selected takes match this audio language", "warn");
    return;
  }
  narrationTrackIndex = index;
  const lineId = narrationTrackLineIds[index];
  const line = narration.lines.find((item) => item.line_id === lineId);
  const take = line && playbackNarrationTake(line);
  if (!take) return;
  await playTake(lineId, take, { track: true, at, play });
  updateNarrationPlayer();
}

async function toggleNarrationLine(lineId) {
  const line = (narration.lines || []).find((item) => item.line_id === lineId);
  const take = line && playbackNarrationTake(line);
  if (!take || !take.media_path) return;
  if (activeNarrationLine === lineId && activeNarrationTakeId === take.take_id && playerAudio) {
    if (!playerAudio.paused) {
      playerAudio.pause();
      return;
    }
    narrationTrackActive = false;
    narrationTrackIndex = -1;
    try { await playerAudio.play(); }
    catch (err) { flash(`Playback failed: ${err.message}`, "err"); }
    updateNarrationPlayer();
    return;
  }
  await playTake(lineId, take);
}

function seekNarrationTrack(event) {
  const total = buildNarrationTrack();
  if (!total || !narrationTrackLineIds.length || narrationTrackDurations.some((duration) => !Number.isFinite(duration) || duration <= 0)) {
    flash("Seek needs a known duration for every selected take", "warn");
    return;
  }
  let remaining = Number(event.target.value) / 1000 * total;
  let index = 0;
  while (index < narrationTrackDurations.length - 1 && remaining >= narrationTrackDurations[index]) {
    remaining -= narrationTrackDurations[index];
    index += 1;
  }
  playNarrationLine(index, remaining);
}

async function stepNarrationTrack(direction) {
  buildNarrationTrack();
  if (!narrationTrackLineIds.length) return;
  const playing = Boolean(playerAudio && !playerAudio.paused && activeNarrationLine);
  const currentIndex = activeNarrationLine ? narrationTrackLineIds.indexOf(activeNarrationLine) : -1;
  const index = narrationTrackActive && narrationTrackIndex >= 0 ? narrationTrackIndex : currentIndex;
  if (index < 0) {
    await playNarrationLine(direction > 0 ? 0 : narrationTrackLineIds.length - 1, 0, playing);
    return;
  }
  const currentTime = playerAudio && Number.isFinite(playerAudio.currentTime) ? playerAudio.currentTime : 0;
  if (direction < 0 && (currentTime > 1.5 || index === 0)) {
    await playNarrationLine(index, 0, playing);
    return;
  }
  const next = index + direction;
  if (next < 0 || next >= narrationTrackLineIds.length) return;
  await playNarrationLine(next, 0, playing);
}

function restartNarrationTrack() {
  narrationTrackIndex = -1;
  playNarrationLine(0);
}

function stopNarrationTrack() {
  narrationPlayToken += 1;
  narrationTrackActive = false;
  if (playerAudio) {
    playerAudio.pause();
    playerAudio.onended = null;
    playerAudio.ontimeupdate = null;
    playerAudio.onloadedmetadata = null;
    playerAudio.onplay = null;
    playerAudio.onpause = null;
    playerAudio.currentTime = 0;
  }
  activeNarrationLine = null;
  activeNarrationTakeId = null;
  narrationTrackIndex = -1;
  syncNarrationPlayback(null, null);
  updateNarrationPlayer();
}

function activeNarrationPopup() {
  return [...modalHost.querySelectorAll(".narration-popup")].find((popup) => popup.open);
}

function narrationPopupTrigger(popup) {
  return modalHost.querySelector(`[aria-controls="${popup.id}"]`);
}

function positionNarrationPopup(popup) {
  const anchor = narrationPopupTrigger(popup).getBoundingClientRect();
  const top = anchor.bottom + 6;
  popup.style.top = `${top}px`;
  popup.style.right = `${Math.max(12, Math.min(window.innerWidth - anchor.right, window.innerWidth - popup.offsetWidth - 12))}px`;
  popup.style.maxHeight = `calc(100dvh - ${top + 12}px)`;
}

function dismissNarrationPopup(popup, { cancelOnly = false, returnFocus = false } = {}) {
  const confirming = narrationTranslationConsent || narrationVoiceConsent;
  if (narrationTranslationConsent) cancelNarrationTranslation();
  if (narrationVoiceConsent) cancelNarrationVoiceConsent();
  if ((confirming && cancelOnly) || narrationInteractionBlocked()) return;
  const trigger = narrationPopupTrigger(popup);
  popup.close();
  trigger.setAttribute("aria-expanded", "false");
  popup.querySelector(".narration-popup-feedback").textContent = "";
  if (returnFocus) trigger.focus();
}

window.addEventListener("resize", () => {
  const popup = narrationStudioOpen && activeNarrationPopup();
  if (popup) positionNarrationPopup(popup);
});

document.addEventListener("pointerdown", (event) => {
  if (!narrationStudioOpen || event.target.closest("[data-narration-panel]")) return;
  const popup = activeNarrationPopup();
  if (popup && !popup.contains(event.target)) dismissNarrationPopup(popup);
});

function showNarrationPopup(key) {
  const popup = modalHost.querySelector(`#narration-popup-${key}`);
  if (!popup) return;
  const current = activeNarrationPopup();
  if (current && current !== popup) {
    current.close();
    narrationPopupTrigger(current).setAttribute("aria-expanded", "false");
  }
  const state = modalHost.querySelector("[data-narration-translation-state]");
  const voiceState = narrationVoiceConsent || narrationVoiceSaving || voiceBatchBusy || narrationVoicePlanBusy || narrationVoiceError;
  if (key === (voiceState ? "settings" : "controls")) {
    popup.querySelector(".narration-popup-body").append(state);
  }
  if (!popup.open) {
    narrationPopupTrigger(popup).setAttribute("aria-expanded", "true");
    popup.show();
    positionNarrationPopup(popup);
    popup.querySelector(".narration-popup-body").scrollTop = 0;
  }
}

function narrationPopup(key, className, label, shortLabel, ...children) {
  const id = `narration-popup-${key}`;
  const trigger = el("button", {
    type: "button", class: "studio-btn narration-panel-trigger", "data-narration-panel": key,
    "aria-haspopup": "dialog", "aria-expanded": "false", "aria-controls": id, "aria-label": label, title: label,
    onclick: () => {
      const current = activeNarrationPopup();
      if (current) dismissNarrationPopup(current);
      if (current !== popup && !narrationInteractionBlocked()) showNarrationPopup(key);
    },
  }, narrationLineIcon(key), el("span", { class: "narration-panel-label" }, label),
    el("span", { class: "narration-panel-short", "aria-hidden": "true" }, shortLabel));
  const dismiss = () => dismissNarrationPopup(popup, { returnFocus: true, cancelOnly: true });
  const popup = el("dialog", {
    id, class: `narration-popup ${className}`, "aria-labelledby": `${id}-title`,
  },
    el("div", { class: "narration-popup-heading" }, narrationLineIcon(key),
      el("h3", { id: `${id}-title` }, label),
      el("button", { type: "button", class: "narration-popup-close", "aria-label": `Close ${label}`, onclick: dismiss }, narrationLineIcon("close"))),
    el("div", { class: "narration-popup-feedback", role: "status" }),
    el("div", { class: "narration-popup-body" }, el("div", { class: "narration-popup-options" }, ...children)));
  return { trigger, popup };
}

function releaseSimpleRecording({ keepPreview = false, stopping = false } = {}) {
  simpleRecordingSession += 1;
  const recorder = simpleRecording?.recorder;
  if (recorder) {
    recorder.ondataavailable = null;
    recorder.onstop = null;
    recorder.onerror = null;
    if (!stopping && recorder.state && recorder.state !== "inactive") recorder.stop();
  }
  simpleRecording = null;
  if (simpleRecordingStream) for (const track of simpleRecordingStream.getTracks()) track.stop();
  simpleRecordingStream = null;
  simpleRecordingChunks = [];
  simpleRecordingBytes = 0;
  if (simpleRecordingTimer) clearInterval(simpleRecordingTimer);
  simpleRecordingTimer = null;
  if (simpleRecordingPreviewURL && !keepPreview) URL.revokeObjectURL(simpleRecordingPreviewURL);
  if (!keepPreview) simpleRecordingPreviewURL = "";
}

function closeNarrationStudio() {
  if (narrationCompleting || narrationConsentConflictBlocked() || Boolean(narrationVoiceConsent) || simpleRecordingUploading) return;
  if (narrationDirty && !window.confirm("Close with unsaved production translation edits?")) return;
  releaseSimpleRecording();
  simpleRecordingError = "";
  stopNarrationTrack();
  narrationStudioOpen = false;
  narrationTranslationStatus = "";
  narrationTranslationError = "";
  modalHost.classList.remove("open");
  modalHost.classList.remove("narration-open");
  document.body.style.overflow = narrationBodyOverflow;
  modalHost.replaceChildren();
  render();
}

function simpleRecordingLanguage(line) {
  const value = narrationAudioLanguage === "translation"
    ? line.target_language || narrationDraft?.targetLanguage || narration.target_language || "si"
    : line.source_language || narration.source_language || "en";
  return normalizeNarrationLanguage(value).replace(/[^a-z0-9-]/g, "").slice(0, 40) || "und";
}

function simpleRecordingHeaderLabel(value) {
  return String(value || "Browser recording").replace(/[\r\n\0]/g, " ").slice(0, 120) || "Browser recording";
}

function setSimpleRecordingPreview(blob, lineId, label) {
  if (simpleRecordingPreviewURL) URL.revokeObjectURL(simpleRecordingPreviewURL);
  simpleRecordingPreviewURL = URL.createObjectURL(blob);
  simpleRecording = {
    lineId,
    blob,
    label: simpleRecordingHeaderLabel(label),
    language: simpleRecordingLanguage((narration.lines || []).find((line) => line.line_id === lineId) || {}),
    duration: 0,
    previewReady: false,
  };
  simpleRecordingError = "";
}

async function chooseSimpleRecording(lineId, file) {
  if (!isSimplePipeline() || !file || simpleRecordingBusy || narrationInteractionBlocked()) return;
  const mime = String(file.type || "").split(";")[0].toLowerCase();
  if (!SIMPLE_AUDIO_TYPES.includes(mime)) { simpleRecordingError = "Choose WebM, Ogg, WAV, MP3, M4A, AAC, or FLAC audio."; await openNarrationStudio(); return; }
  if (!file.size || file.size > SIMPLE_AUDIO_MAX_BYTES) { simpleRecordingError = "Audio must be non-empty and no larger than 32 MiB."; await openNarrationStudio(); return; }
  releaseSimpleRecording();
  const session = simpleRecordingSession;
  simpleRecordingLineId = lineId || simpleRecordingLineId || narration.lines[0]?.line_id || "";
  setSimpleRecordingPreview(file, simpleRecordingLineId, file.name || "Chosen audio");
  await openNarrationStudio();
  const preview = modalHost.querySelector("audio[aria-label='Preview audio before explicit submit']");
  if (preview) {
    try {
      if (preview.readyState < 1) {
        await new Promise((resolve, reject) => {
          const timeout = setTimeout(() => reject(new Error("Audio metadata was not readable.")), 10000);
          preview.addEventListener("loadedmetadata", () => { clearTimeout(timeout); resolve(); }, { once: true });
          preview.addEventListener("error", () => { clearTimeout(timeout); reject(new Error("Audio preview could not be decoded.")); }, { once: true });
          preview.load();
        });
      }
      if (session !== simpleRecordingSession || !narrationStudioOpen) return;
      if (simpleRecording) {
        simpleRecording.duration = Number(preview.duration);
        simpleRecording.previewReady = Number.isFinite(simpleRecording.duration) && simpleRecording.duration > 0;
      }
      if (!simpleRecording?.previewReady) throw new Error("Audio duration is unavailable.");
    } catch (err) {
      if (session !== simpleRecordingSession || !narrationStudioOpen) return;
      simpleRecordingError = `${err.message || err} Choose a valid supported audio file.`;
      releaseSimpleRecording();
    }
  }
  if (session === simpleRecordingSession && narrationStudioOpen) await openNarrationStudio();
}

async function startSimpleRecording(lineId) {
  if (!isSimplePipeline() || simpleRecordingBusy || narrationInteractionBlocked()) return;
  simpleRecordingLineId = lineId || simpleRecordingLineId || narration.lines[0]?.line_id || "";
  if (!simpleRecordingLineId) { simpleRecordingError = "Prepare narration lines before recording."; await openNarrationStudio(); return; }
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
    simpleRecordingError = "Browser recording is unavailable. Choose an audio file instead.";
    await openNarrationStudio();
    return;
  }
  releaseSimpleRecording();
  simpleRecordingBusy = true;
  simpleRecordingStarting = true;
  simpleRecordingError = "";
  const session = ++simpleRecordingSession;
  await openNarrationStudio();
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    if (session !== simpleRecordingSession || !narrationStudioOpen) {
      for (const track of stream.getTracks()) track.stop();
      return;
    }
    const preferred = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/ogg"].find((mime) => MediaRecorder.isTypeSupported(mime));
    if (!preferred) throw new Error("This browser has no supported audio recording format. Choose an audio file instead.");
    simpleRecordingStream = stream;
    simpleRecordingChunks = [];
    simpleRecordingBytes = 0;
    simpleRecordingStartedAt = Date.now();
    const recorder = new MediaRecorder(stream, { mimeType: preferred });
    simpleRecording = { lineId: simpleRecordingLineId, recorder, mimeType: preferred.split(";")[0], duration: 0 };
    recorder.ondataavailable = (event) => {
      if (!event.data?.size || !simpleRecording?.recorder) return;
      simpleRecordingBytes += event.data.size;
      if (simpleRecordingBytes > SIMPLE_AUDIO_MAX_BYTES) {
        simpleRecordingError = "Recording exceeded 32 MiB and was discarded without submitting.";
        releaseSimpleRecording();
        openNarrationStudio();
        return;
      }
      simpleRecordingChunks.push(event.data);
    };
    recorder.onstop = () => {
      if (session !== simpleRecordingSession || !narrationStudioOpen) return;
      const capture = simpleRecording;
      const chunks = simpleRecordingChunks;
      const startedAt = simpleRecordingStartedAt;
      const duration = (Date.now() - startedAt) / 1000;
      releaseSimpleRecording({ keepPreview: true, stopping: true });
      const blob = new Blob(chunks, { type: capture?.mimeType || preferred.split(";")[0] });
      if (!blob.size || blob.size > SIMPLE_AUDIO_MAX_BYTES || !(duration > 0) || duration > SIMPLE_AUDIO_MAX_SECONDS) {
        if (simpleRecordingPreviewURL) URL.revokeObjectURL(simpleRecordingPreviewURL);
        simpleRecordingPreviewURL = "";
        simpleRecordingError = "Recording must be non-empty, no longer than 60 minutes, and no larger than 32 MiB.";
      } else {
        setSimpleRecordingPreview(blob, capture.lineId, "Browser recording");
        simpleRecording.duration = duration;
        simpleRecording.previewReady = true;
      }
      if (narrationStudioOpen) openNarrationStudio();
    };
    recorder.onerror = () => {
      if (session !== simpleRecordingSession || !narrationStudioOpen) return;
      simpleRecordingError = "Browser recording failed. Your previous audio was not submitted.";
      releaseSimpleRecording();
      if (narrationStudioOpen) openNarrationStudio();
    };
    recorder.start(250);
    simpleRecordingTimer = setInterval(() => {
      if (!simpleRecording) return;
      simpleRecording.duration = (Date.now() - simpleRecordingStartedAt) / 1000;
      if (simpleRecording.duration >= SIMPLE_AUDIO_MAX_SECONDS) stopSimpleRecording();
      else {
        const status = modalHost.querySelector("[data-simple-recording-status]");
        if (status) status.textContent = `Recording ${fmtDuration(simpleRecording.duration)} · maximum 60:00`;
      }
    }, 250);
  } catch (err) {
    if (session === simpleRecordingSession) simpleRecordingError = `Microphone unavailable: ${err.message || err}. Choose an audio file instead.`;
    releaseSimpleRecording();
  } finally {
    simpleRecordingBusy = false;
    simpleRecordingStarting = false;
    if (narrationStudioOpen) await openNarrationStudio(); else render();
  }
}

function stopSimpleRecording() {
  if (simpleRecording?.recorder?.state && simpleRecording.recorder.state !== "inactive") simpleRecording.recorder.stop();
}

async function submitSimpleRecording() {
  const capture = simpleRecording;
  if (!isSimplePipeline() || !capture?.blob || !capture.lineId || !capture.previewReady || simpleRecordingBusy || narrationInteractionBlocked({ recordingPreview: true })) return;
  if (!narrationDraft || narrationDirty || narrationRevisionWarning) { simpleRecordingError = "Save or reload narration before submitting audio."; await openNarrationStudio(); return; }
  const digest = narrationDraft?.digest || narration?.artifact_digest || "";
  if (!digest || digest !== narration?.artifact_digest) { simpleRecordingError = "Reload the current narration revision before submitting audio."; await openNarrationStudio(); return; }
  const duration = Number(capture.duration);
  if (!capture.blob.size || capture.blob.size > SIMPLE_AUDIO_MAX_BYTES || !Number.isFinite(duration) || !(duration > 0) || duration > SIMPLE_AUDIO_MAX_SECONDS) {
    simpleRecordingError = "Preview a valid non-empty recording within the 32 MiB and 60-minute limits before submitting.";
    await openNarrationStudio();
    return;
  }
  simpleRecordingBusy = true;
  simpleRecordingUploading = true;
  simpleRecordingError = "";
  await openNarrationStudio();
  let uploadAccepted = false;
  try {
    const digestBytes = new Uint8Array(await crypto.subtle.digest("SHA-256", await capture.blob.arrayBuffer()));
    const sha256 = Array.from(digestBytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    const result = await api(`/api/studio/${pid}/narration/${encodeURIComponent(capture.lineId)}/takes`, {
      method: "POST",
      headers: {
        "Content-Type": capture.blob.type.split(";")[0],
        "X-Narration-Digest": digest,
        "X-Take-Label": capture.label,
        "X-Take-Language": capture.language,
        "X-Take-Duration-Seconds": String(duration),
        "X-Take-Sha256": sha256,
      },
      body: capture.blob,
    });
    uploadAccepted = true;
    let selected = result.line?.selected_take_id === result.take?.take_id;
    if (!selected && result.take?.take_id) {
      const selection = await sendJSON(`/api/studio/${pid}/narration/${encodeURIComponent(capture.lineId)}/takes/${encodeURIComponent(result.take.take_id)}/select`, "POST", { expected_digest: digest });
      const line = (narration.lines || []).find((item) => item.line_id === capture.lineId);
      if (line) refreshNarrationLine(line, selection);
      selected = selection.selected_take_id === result.take.take_id;
    }
    releaseSimpleRecording();
    const fresh = await api(`/api/studio/${pid}/narration`);
    applyNarration(fresh, { preserveDraft: false });
    flash(selected ? "Audio submitted and selected · review transcript and playback before Done" : "Audio submitted · select it for this line before Done", selected ? "ok" : "warn");
  } catch (err) {
    simpleRecordingError = uploadAccepted
      ? `Audio was accepted, but selection/refresh failed: ${err.message || err}. Reload Narration Studio and inspect takes before retrying; do not submit the same preview again.`
      : String(err.message || err);
    if (uploadAccepted) releaseSimpleRecording();
  } finally {
    simpleRecordingBusy = false;
    simpleRecordingUploading = false;
    if (narrationStudioOpen) await openNarrationStudio(); else render();
  }
}

function simpleRecordingPanel() {
  if (!isSimplePipeline() || simpleNarrationResolved() || !narration?.found || narration.editable === false || !narrationDraft) return null;
  const active = simpleRecording?.recorder && simpleRecording.recorder.state !== "inactive";
  const capture = simpleRecording?.blob ? simpleRecording : null;
  const preview = el("audio", { controls: "controls", preload: "metadata", "aria-label": "Preview audio before explicit submit", src: simpleRecordingPreviewURL || null,
    onloadedmetadata: (event) => {
      if (!simpleRecording || !Number.isFinite(event.target.duration)) return;
      simpleRecording.duration = event.target.duration;
      if (simpleRecording.duration > SIMPLE_AUDIO_MAX_SECONDS) simpleRecordingError = "Audio exceeds the 60-minute limit.";
    },
  });
  return el("section", { class: "studio-card", "aria-label": "Record or choose narration audio", "data-simple-recording-panel": "1" },
    el("h3", {}, "Record or choose audio"),
    el("p", { class: "studio-muted" }, "Simple mode only. Audio stays local until you explicitly submit it. Maximum 32 MiB and 60 minutes; WebM, Ogg, WAV, MP3, M4A, AAC, or FLAC. Submission binds this take to the current narration digest."),
    el("div", { class: "studio-row" },
      el("label", { class: "studio-field" }, el("span", {}, "Audio line"), el("select", { class: "studio-input", "aria-label": "Recording narration line", disabled: simpleRecordingBusy || active || capture ? "disabled" : null,
        onchange: (event) => { simpleRecordingLineId = event.target.value; } },
      ...(narration.lines || []).map((line) => el("option", { value: line.line_id, selected: line.line_id === (simpleRecording?.lineId || simpleRecordingLineId || narration.lines[0]?.line_id) ? "selected" : null }, line.line_id)))),
      el("button", { type: "button", class: "studio-btn", "data-simple-record-start": "1", disabled: simpleRecordingBusy || narrationInteractionBlocked() || active ? "disabled" : null, onclick: () => startSimpleRecording(simpleRecordingLineId || narration.lines[0]?.line_id) }, active ? "Recording…" : "Record browser audio"),
      el("input", { type: "file", accept: SIMPLE_AUDIO_TYPES.join(","), "aria-label": "Choose narration audio", disabled: simpleRecordingBusy || narrationInteractionBlocked() || active ? "disabled" : null,
        onchange: (event) => chooseSimpleRecording(simpleRecordingLineId || narration.lines[0]?.line_id, event.target.files?.[0]) }),
      capture || active ? el("button", { type: "button", class: "studio-btn", disabled: simpleRecordingBusy ? "disabled" : null, onclick: () => { releaseSimpleRecording(); simpleRecordingError = ""; openNarrationStudio(); } }, "Discard preview") : null),
    active ? el("div", { class: "studio-row" },
      el("span", { role: "status", "data-simple-recording-status": "1" }, `Recording ${fmtDuration(simpleRecording.duration)} · maximum 60:00`),
      el("button", { type: "button", class: "studio-btn primary", onclick: stopSimpleRecording }, "Stop and preview")) : null,
    capture ? el("div", { class: "studio-stack" },
      el("label", { class: "studio-field" }, el("span", {}, "Audio line"), el("select", { class: "studio-input", "aria-label": "Audio submission narration line", disabled: simpleRecordingBusy ? "disabled" : null,
        onchange: (event) => { simpleRecording.lineId = event.target.value; simpleRecording.language = simpleRecordingLanguage((narration.lines || []).find((line) => line.line_id === event.target.value) || {}); } },
      ...(narration.lines || []).map((line) => el("option", { value: line.line_id, selected: line.line_id === capture.lineId ? "selected" : null }, line.line_id)))),
      preview,
      el("p", { class: "studio-muted", role: "status" }, `${capture.label} · ${fmtDuration(capture.duration)} · ${capture.blob.size} bytes · not submitted`),
      el("button", { type: "button", class: "studio-btn primary", "data-simple-recording-submit": "1", disabled: simpleRecordingBusy || !capture.previewReady || narrationInteractionBlocked({ recordingPreview: true }) || narrationDirty ? "disabled" : null, onclick: submitSimpleRecording }, simpleRecordingBusy ? "Submitting…" : "Submit audio explicitly")) : null,
    simpleRecordingError ? el("p", { class: "studio-error", role: "alert", "data-simple-recording-error": "1" }, simpleRecordingError) : null);
}

async function openScriptNarrationStudio() {
  if (narrationPreparing || narrationInteractionBlocked()) return;
  if (!narration?.found) {
    const doc = activeDocId === "script" ? activeDoc : await api(`/api/studio/${pid}/documents/script`);
    if (!structuredScriptArtifact(doc)) {
      narrationError = "Save and apply the written Source Script before preparing Narration.";
      render();
      return;
    }
    narrationPreparing = true;
    narrationError = "";
    render();
    try {
      narration = await sendJSON(`/api/studio/${pid}/narration/prepare`, "POST", {});
      snapshot.narration = narration;
      resetNarrationDraft();
      renderTabs();
      render();
      flash("Narration lines prepared from the written Script · Script approval unchanged", "ok");
    } catch (err) {
      narrationError = String(err.message || err);
      flash(narrationError, "err");
    } finally {
      narrationPreparing = false;
      render();
    }
    if (!narration?.found) return;
  }
  await openNarrationStudio();
}

async function openNarrationStudio() {
  if (narrationConsentConflictBlocked()) return;
  const stages = (snapshot && snapshot.stages) || (boardState && boardState.stages) || [];
  if (sourceOnlyNarrationSelected(stages) || !narration || !narration.found || narration.editable === false || !narrationDraft) {
    if (narrationStudioOpen) closeNarrationStudio();
    return;
  }
  if (!narrationStudioOpen) narrationBodyOverflow = document.body.style.overflow || "";
  narrationStudioOpen = true;
  narrationError = "";
  await Promise.all([loadNarrationVoices(), loadNarrationTranslationModels()]);
  if (narrationVoiceCatalogError) narrationError = `AI33 voice catalog unavailable: ${narrationVoiceCatalogError}`;
  if (narrationRenderBlocked()) return;
  const previousPopup = activeNarrationPopup();
  const previousScroll = previousPopup?.querySelector(".narration-popup-body").scrollTop;
  const editorScroll = modalHost.querySelector(".narration-script-list")?.scrollTop;
  const setupBlocked = narrationSetupChangeBlocked();
  const revisionDocument = narration.revision_document;
  const projectCount = (narration.lines || []).length ? 1 : 0;
  const projectServiceState = narrationVoiceCatalogError || narrationTranslationModelError ? "error" : (narrationVoiceCatalogLoading || narrationTranslationModelsLoading) ? "loading" : "ready";
  const projectServiceText = projectServiceState === "error" ? "Catalog unavailable" : projectServiceState === "loading" ? "Loading…" : `${projectCount} ${projectCount === 1 ? "project" : "projects"}`;
  const close = el("button", { type: "button", class: "narration-close", onclick: closeNarrationStudio, "aria-label": "Close local narration", title: "Close local narration" }, narrationLineIcon("close"));
  const target = el("select", {
    class: "studio-input st-language-input", "aria-label": "Target language",
    disabled: setupBlocked || narrationInteractionBlocked() ? "disabled" : null,
    onchange: (event) => {
      narrationDraft.targetLanguage = event.target.value;
      syncNarrationDirtyState();
      openNarrationStudio();
    },
  });
  const selectedTargetLanguage = normalizeNarrationLanguage(narrationDraft.targetLanguage || "si") || "si";
  target.append(el("option", { value: "si" }, "Sinhala"));
  if (selectedTargetLanguage !== "si") target.append(el("option", { value: narrationDraft.targetLanguage || selectedTargetLanguage }, narrationLanguageName(selectedTargetLanguage)));
  target.value = selectedTargetLanguage === "si" ? "si" : narrationDraft.targetLanguage || selectedTargetLanguage;
  const translationModel = el("select", {
    class: "studio-input narration-translation-model", "aria-label": "A6 translation model",
    disabled: setupBlocked || narrationInteractionBlocked() || narrationTranslationModelsLoading || !narrationTranslationModels || !narrationTranslationModels.length ? "disabled" : null,
    onchange: (event) => {
      selectedNarrationTranslationModel = event.target.value;
      syncNarrationDirtyState();
    },
  });
  if (!narrationTranslationModels || !narrationTranslationModels.length) {
    translationModel.append(el("option", { value: "" }, narrationTranslationModelsLoading ? "Checking A6 models…" : "A6 translation unavailable"));
  } else {
    for (const model of narrationTranslationModels) translationModel.append(el("option", { value: model.id }, model.name));
    translationModel.value = selectedNarrationTranslationModel;
  }
  if (voiceBatchSelection === null) {
    voiceBatchSelection = new Set(narration.lines.slice(0, 200).map((line) => line.line_id));
    const translated = narrationBatchPlan("translation");
    if ((translated.sample || translated.mismatch) && !narrationBatchPlan("source").sample) narrationAudioLanguage = "translation";
  }
  const sourceName = narrationLanguageName(narration.source_language || "en");
  const targetName = narrationLanguageName(narrationDraft.targetLanguage || "si");
  const audioLanguage = el("select", {
    class: "studio-input", "aria-label": "Production narration audio language",
    disabled: narrationInteractionBlocked() ? "disabled" : null,
    onchange: (event) => {
      if (narrationDirty && event.target.value === "translation" && !window.confirm("Continue with unsaved translation edits in the editor? Save before generation.")) {
        event.target.value = narrationAudioLanguage;
        return;
      }
      stopNarrationTrack();
      narrationAudioLanguage = event.target.value;
      openNarrationStudio();
    },
  },
    el("option", { value: "source" }, `Source audio · ${sourceName}`),
    el("option", { value: "translation" }, `Translated audio · ${targetName}`));
  audioLanguage.value = narrationAudioLanguage;
  const voicePicker = el("select", { class: "studio-input narration-voice-select", "aria-label": "AI33 clone voice ID", disabled: setupBlocked || narrationVoiceSaving || narrationInteractionBlocked() ? "disabled" : null, onchange: (event) => { selectedNarrationVoiceId = event.target.value; syncNarrationDirtyState(); } });
  voicePicker.append(el("option", { value: "" }, narrationVoices && narrationVoices.length ? "Choose AI33 clone voice" : "AI33 catalog unavailable"));
  for (const voice of narrationVoices || []) voicePicker.append(el("option", { value: voice.id }, `${voice.name} (${voice.id})`));
  if (selectedNarrationVoiceId) voicePicker.value = selectedNarrationVoiceId;
  const totalDuration = buildNarrationTrack();
  const translationStateContent = narrationTranslationStateContent();
  const translationState = el("div", { class: "narration-translation-state", "data-narration-translation-state": "1" }, ...(translationStateContent ? [translationStateContent] : []));
  const saveButton = el("button", {
    type: "button", class: "studio-btn", "data-narration-save": "1",
    "aria-label": "Save production narration lines",
    title: "Save digest-bound production translation edits",
    disabled: narrationSaving || narrationInteractionBlocked() || setupBlocked || !narrationDirty ? "disabled" : null,
    onclick: saveNarration,
  }, "Save lines");
  const projectName = projectId || (snapshot && snapshot.project_id) || (boardState && boardState.title) || "No project selected";
  const lineCount = (narration.lines || []).length;
  const wordCount = (narration.lines || []).reduce((total, line) => total + String(narrationDraft.sources[line.line_id] || line.source_text || "").trim().split(/\s+/).filter(Boolean).length, 0);
  const estimatedDuration = fmtDuration(Math.round((wordCount / 2.6) * 10) / 10);
  const batchSummary = el("p", { class: "studio-muted narration-record-summary", role: "status" });
  const generateBatchButton = el("button", { type: "button", class: "studio-btn primary", "data-narration-generate-batch": "1", onclick: () => generateVoiceBatch({}) });
  updateNarrationBatchControls(generateBatchButton, batchSummary);
  if (narrationCompleting || narrationConsentConflictBlocked() || Boolean(narrationVoiceConsent) || simpleRecordingUploading) close.disabled = true;
  const generationConsent = el("div", { class: "narration-consent", role: "note", "aria-label": "AI narration generation authorization" },
    el("strong", {}, "AI33 generation authorized"),
    el("p", {}, `Standing user authorization covers premium AI33 voice and A6 image generation; no budget or cost confirmation is required. Generate the exact selected sample; after listening, Continue generates the selected remaining lines. Revision, voice, lines, settings, and output paths are validated. ${isSimplePipeline() ? "AI33 generation does not use the separate local recording/import panel" : "No microphone recording or upload"}; no automatic retry for ambiguous outcomes.`));
  const voiceStatus = narration.voice_selection ? el("p", { class: `studio-muted narration-voice-status${narration.voice_selection.stale ? " warn" : ""}`, "data-narration-voice-status": "1" },
    narration.voice_selection.stale
      ? `Choose a voice and save it before generating audio. Saved voice: ${narration.voice_selection.voice_name || "unresolved name"}${narration.voice_selection.voice_id ? ` (${narration.voice_selection.voice_id})` : " (no exact voice ID)"}. ${narration.voice_selection.stale_reason || ""} No default voice will be substituted.`
      : `Canonical AI33 voice: ${narration.voice_selection.voice_name} (${narration.voice_selection.voice_id}). Live catalog must verify it again before generation.`)
    : el("p", { class: "studio-muted narration-voice-status warn", "data-narration-voice-status": "1" }, "No canonical AI33 voice is saved. Choose a live-catalog voice and Save canonical voice; no default will be substituted.");
  const settings = narrationPopup("settings", "narration-utility", "Project settings & AI narration", "Settings & AI",
    el("p", { class: "studio-muted narration-project-name" }, projectName),
    el("div", { class: "studio-row narration-modal-toolbar" },
      el("label", { class: "studio-field" }, el("span", {}, "Audio language"), audioLanguage),
      el("label", { class: "studio-field narration-voice-field" }, el("span", {}, "Voice"), voicePicker),
      el("button", { type: "button", class: "studio-btn", "data-narration-save-voice": "1", disabled: narrationVoiceSaving || narrationInteractionBlocked() || setupBlocked || !selectedVoice() ? "disabled" : null, onclick: saveSelectedNarrationVoice }, narrationVoiceSaving ? "Saving voice…" : "Save canonical voice"),
      el("button", { type: "button", class: "studio-btn", "data-narration-reload": "1", disabled: narrationInteractionBlocked() ? "disabled" : null, onclick: reloadNarration }, "Reload"),
      voiceStatus),
    el("div", { class: "narration-record-body" },
      el("h4", {}, "AI narration"),
      batchSummary,
      generationConsent, generateBatchButton));
  const translationPanel = el("section", { class: "narration-translation-panel", "aria-labelledby": "narration-translation-title" },
    el("div", { class: "narration-translation-heading" },
      el("h3", { id: "narration-translation-title" }, `Translate ${sourceName} source → ${targetName}`),
      el("details", { class: "narration-translation-help" },
        el("summary", { class: "studio-muted" }, "Translation and consent notes"),
        el("p", { class: "studio-muted" }, `A6 fills the editable ${targetName} cells. Review them, then use `, el("strong", {}, "Save lines"), ` to store ${sourceName} and ${targetName} together. Paid translation requires explicit model-specific consent.`)),
      el("details", { class: "narration-editor-help narration-help" },
        el("summary", { class: "studio-muted" }, "Editing, saving, and generation notes"),
        el("p", { class: "studio-muted" }, `Edit ${targetName} in place. ${sourceName} source and line IDs are read-only. Save lines stores both languages together for this project and is digest-bound, not stage approval. Choose the audio language in Project settings & AI narration. Each row's Play uses that generated take; Generate or Regenerate uses the standing AI33 authorization after server-side plan validation. No microphone upload or recording in this workflow.`))),
    el("div", { class: "narration-translation-toolbar", role: "group", "aria-label": `${sourceName} to ${targetName} translation controls` },
      el("div", { class: "narration-translation-fields" },
        el("label", { class: "studio-field" }, el("span", {}, "A6 translation model"), translationModel),
        el("label", { class: "studio-field st-language-field" }, el("span", {}, "Target language"), target)),
      el("div", { class: "narration-translation-actions" },
        el("button", { type: "button", class: "studio-btn primary", "data-narration-translate": "1", disabled: narrationInteractionBlocked() || setupBlocked || !narrationDraft.targetLanguage.trim() || !selectedNarrationTranslationModel || narrationTranslationModelsLoading ? "disabled" : null, onclick: translateProductionNarration }, narrationTranslationBusy ? "Translating…" : narrationTranslationError ? "Retry translation" : `Translate ${sourceName} to ${targetName}`),
        el("button", { type: "button", class: "studio-btn", "data-narration-refresh-models": "1", disabled: narrationTranslationModelsLoading || narrationInteractionBlocked() ? "disabled" : null, onclick: refreshNarrationModels }, narrationTranslationModelsLoading ? "Refreshing…" : "Refresh models"))),
    narrationTranslationModelError ? el("p", { class: "studio-error", role: "alert", "data-narration-model-error": "1" }, narrationTranslationModelError) : null);
  const playback = el("div", { class: "narration-playback", role: "group", "aria-label": "Narration playback controls" },
    el("div", { class: "narration-transport" },
      el("button", { type: "button", class: "studio-btn", "data-narration-play": "1", "aria-label": "Play narration", "aria-pressed": "false", onclick: toggleNarrationPlayback }, narrationLineIcon("play"), el("span", {}, "Play")),
      el("button", { type: "button", class: "studio-btn", "data-narration-previous": "1", "aria-label": "Previous narration line", title: "Previous line", onclick: () => stepNarrationTrack(-1) }, narrationLineIcon("previous"), el("span", {}, "Previous line")),
      el("button", { type: "button", class: "studio-btn", "data-narration-next": "1", "aria-label": "Next narration line", title: "Next line", onclick: () => stepNarrationTrack(1) }, narrationLineIcon("next"), el("span", {}, "Next line")),
      el("button", { type: "button", class: "studio-btn", "data-narration-restart": "1", "aria-label": "Restart the full narration track", title: "Restart", onclick: restartNarrationTrack }, narrationLineIcon("restart"), el("span", {}, "Restart")),
      el("button", { type: "button", class: "studio-btn narration-track-stop", "aria-label": "Stop narration track", title: "Stop", onclick: stopNarrationTrack }, narrationLineIcon("stop"), el("span", {}, "Stop"))),
    el("input", { type: "range", min: "0", max: "1000", value: "0", "aria-label": "Seek full narration track", "data-narration-seek": "1", oninput: seekNarrationTrack }),
    el("span", { class: "studio-muted narration-track-time", "data-narration-time": "1" }, `0:00 / ${fmtDuration(totalDuration)}`),
    saveButton,
    el("span", { class: "studio-muted narration-track-position narration-sr-only", "data-narration-position": "1" }, `${narrationTrackLineIds.length} playable takes`));
  const sourceLanguage = sourceName;
  const targetLanguage = targetName;
  const compareStatus = `${lineCount} ${lineCount === 1 ? "line" : "lines"} · ~${estimatedDuration}${narrationDirty ? " · unsaved" : ""}`;
  const translationProvenance = narrationDraft.translationProvenance ? `Unsaved A6 draft · ${narrationDraft.translationProvenance.model} · review and Save lines`
    : narration.translation_provenance && narration.translation_provenance.model ? `Saved A6 translation · ${narration.translation_provenance.model} · reviewed in Backlot` : "No translation draft";
  const compareHead = el("div", { class: "narration-compare-head" },
    el("h3", { id: "narration-compare-title" }, `${sourceLanguage} / ${targetLanguage} lines`),
    el("span", { class: "narration-unsaved", role: "status", hidden: narrationDirty ? null : "hidden" }, "Unsaved edits"),
    el("p", { class: "studio-muted narration-sr-only", role: "status", "data-narration-compare-status": "1" }, compareStatus),
    narrationDraft.translationProvenance || narration.translation_provenance && narration.translation_provenance.model ? el("p", { class: "studio-muted narration-sr-only", role: "status", "data-narration-translation-provenance": "1" }, translationProvenance) : null);
  const workspaceBrief = el("div", { class: "narration-workspace-brief", "data-narration-workspace-brief": "1" },
    el("div", { class: "narration-workspace-stat" }, el("span", { class: "studio-muted" }, "Workspace"), el("strong", {}, compareStatus)),
    el("div", { class: "narration-workspace-stat" }, el("span", { class: "studio-muted" }, "Translation"), el("strong", {}, translationProvenance)));
  const head = el("div", { class: "narration-editor-head", role: "row" },
    el("span", { role: "columnheader" }, "#"), el("span", { role: "columnheader" }, sourceLanguage), el("span", { role: "columnheader" }, targetLanguage),
    el("span", { role: "columnheader" }, "Generated Audio"));
  const list = el("div", { class: "narration-script-list", "data-narration-script": "1", role: "table", "aria-label": `${sourceLanguage} and ${targetLanguage} narration lines` }, head);
  const reviewItems = [];
  (narration.lines || []).forEach((line, lineIndex) => {
    const selected = selectedNarrationTake(line);
    const displayed = displayNarrationTake(line);
    const playable = playbackNarrationTake(line);
    const transcript = displayed && displayed.transcript && displayed.transcript.segments ? displayed.transcript : null;
    const attention = narrationAttention(line);
    const takeState = narrationTakeStateLabel(line, displayed);
    const duration = displayed ? formatNarrationTakeDuration(displayed) : "—";
    const batchSelect = el("input", {
      type: "checkbox", checked: voiceBatchSelection.has(line.line_id) ? "checked" : null,
      "aria-label": `Include ${line.line_id} in voice generation batch`,
      onchange: (event) => {
        if (event.target.checked && voiceBatchSelection.size >= 200) { event.target.checked = false; flash("AI33 batches are capped at 200 lines", "warn"); return; }
        if (event.target.checked) voiceBatchSelection.add(line.line_id); else voiceBatchSelection.delete(line.line_id);
        updateNarrationBatchControls(generateBatchButton, batchSummary);
      },
    });
    const generationBlocked = narrationLineGenerationBlocked(line);
    const reRecord = el("button", {
      type: "button", class: "studio-btn narration-rerecord",
      disabled: generationBlocked ? "disabled" : null,
      title: generationBlocked ? "Save and provide the required source/translated text before generation" : "Generate or replace this line through the exact AI33 sample and generation-plan flow",
      "aria-label": `${selected ? "Regenerate" : "Generate"} AI narration for line ${String(lineIndex + 1).padStart(2, "0")}`,
      onclick: () => {
        generateVoiceBatch({ lineId: line.line_id });
      },
    }, narrationLineIcon(selected ? "regenerate" : "generate"), selected ? "Regenerate" : "Generate");
    const lineMeta = el("span", { class: "narration-line-meta" },
      el("span", { class: "narration-line-duration" }, `${duration} `),
      el("span", { class: `narration-line-status${takeState.state === "warn" ? " warn" : ""}`, "data-state": takeState.state, title: displayed && displayed.transcript_error || attention.join(" · ") }, takeState.text));
    const lineActions = el("div", { class: "narration-line-actions", role: "cell", "aria-label": `Audio and status for line ${String(lineIndex + 1).padStart(2, "0")}` },
      el("div", { class: "narration-line-primary-actions" },
        el("button", {
          type: "button", class: "studio-btn narration-line-play", disabled: !playable || !playable.media_path ? "disabled" : null,
          "data-play-line": line.line_id,
          title: `Play line ${String(lineIndex + 1).padStart(2, "0")}`,
          "aria-label": `Play line ${String(lineIndex + 1).padStart(2, "0")}`,
          "aria-pressed": "false",
          onclick: () => toggleNarrationLine(line.line_id),
        }, narrationLineIcon("play")),
        reRecord),
      lineMeta);
    const row = el("div", {
      class: `narration-line-card${attention.length ? " needs-attention" : ""}`,
      role: "row", "data-line-id": line.line_id,
      "data-source-text": narrationDraft.sources[line.line_id] || line.source_text || "",
      "data-target-text": narrationDraft.texts[line.line_id] || line.translated_text || "",
    },
      el("div", { class: "narration-line-number", role: "rowheader" }, String(lineIndex + 1).padStart(2, "0")),
      el("div", { class: "narration-line-cell narration-source-cell", role: "cell" }, narrationSourceCell(line)),
      el("div", { class: "narration-line-cell narration-target-cell", role: "cell" }, narrationTargetCell(line)),
      lineActions);
    if (selected && selected.transcript_error) {
      reviewItems.push({ line, lineIndex, transcriptDetails: el("div", { class: "studio-error narration-transcript-error", role: "status", "data-transcript-error-take-id": selected.take_id },
        el("p", {}, `Generated — transcript unavailable. ${selected.transcript_error}`),
        el("p", { class: "studio-muted" }, "Audio is saved, selected, and playable. Retry local ASR, then review the transcript against the audio."),
        el("button", { type: "button", class: "studio-btn", disabled: narrationInteractionBlocked() ? "disabled" : null, onclick: () => transcribeTake(line, selected) }, "Retry ASR")) });
    }
    if (transcript) {
      const follow = el("div", { class: "narration-follow", "data-transcript-take-id": displayed.take_id });
      let transcriptWordOffset = 0;
      transcript.segments.forEach((segment, segmentIndex) => {
        const sentence = el("span", { class: "narration-segment", "data-line-id": line.line_id, "data-start": String(segment.start), "data-end": String(segment.end) });
        if (segment.words && segment.words.length) {
          segment.words.forEach((word, index) => sentence.append(el("span", {
            "data-line-id": line.line_id, "data-start": String(word.start), "data-end": String(word.end),
            "data-segment-index": String(segmentIndex), "data-word-index": String(index),
            "data-transcript-word-index": String(transcriptWordOffset + index),
          }, `${word.word} `)));
          transcriptWordOffset += segment.words.length;
        } else sentence.textContent = segment.text;
        follow.append(sentence, document.createTextNode(" "));
      });
      const transcriptDetails = el("details", { class: "narration-transcript" },
        el("summary", {}, `Local ASR · ${transcript.language || narrationTakeLanguage(line, displayed)} · ${transcript.segments.length} segments · ${transcript.reviewed ? "reviewed" : "needs review"}`),
        follow,
        el("div", { class: "studio-row" },
          el("button", { type: "button", class: "studio-btn", onclick: () => reviewTakeTranscript(line, displayed, !transcript.reviewed) }, transcript.reviewed ? "Mark for review again" : "Confirm transcript reviewed"),
          el("span", { class: "studio-muted" }, "Transcript evidence does not replace narration text or approve the stage.")));
      reviewItems.push({ line, lineIndex, transcriptDetails });
    }
    const reviewControls = el("div", { class: "narration-review-controls" },
      el("div", { class: `narration-line-status${attention.length ? " warn" : ""}` }, attention.length ? `Needs attention: ${attention.join(" · ")}` : displayed ? "Ready for review" : "No takes yet"),
      line.takes?.length ? takeChips(line) : null,
      el("label", { class: "narration-batch-select" }, batchSelect, el("span", {}, "Generation batch")));
    reviewItems.push({ line, lineIndex, reviewControls });
    list.append(row);
  });
  const controls = narrationPopup("controls", "narration-studio-controls", "Studio controls", "Controls", translationPanel, workspaceBrief);
  const review = narrationPopup("review", "narration-review", "Takes and transcripts", "Takes",
    el("span", { class: "narration-sr-only", "data-narration-summary": "1", role: "status" }, narrationSummary()),
    el("div", { class: "narration-review-body" },
      el("p", { class: "studio-muted narration-review-status", "data-narration-detailed-summary": "1", role: "status" }, narrationDetailedSummary()),
      (narration.lines || []).map((line, lineIndex) => el("section", { class: "narration-review-line", "data-review-line-id": line.line_id },
      el("h4", {}, `Line ${String(lineIndex + 1).padStart(2, "0")} · ${line.line_id}`),
      el("p", { class: "studio-muted" }, narrationDraft.sources[line.line_id] || line.source_text || ""),
      reviewItems.filter((item) => item.line === line && item.lineIndex === lineIndex).map((item) => item.transcriptDetails || item.reviewControls)))));
  const panels = [controls, review, settings];
  const panelBar = el("div", { class: "narration-panel-bar", role: "group", "aria-label": "Narration tools" }, panels.map((item) => item.trigger));
  const panel = el("details", { class: "modal-page narration-studio-dialog", open: "open", ontoggle: (event) => { if (!event.target.open) event.target.open = true; } },
    el("summary", { class: "narration-studio-heading", onclick: (event) => event.preventDefault() },
      el("span", { class: "narration-workspace-chevron", "aria-hidden": "true" }),
      el("h2", { id: "narrationStudioTitle" }, "Local narration"),
      el("span", { class: "studio-muted narration-project-count", role: "status", "aria-live": "polite", "data-state": projectServiceState }, projectServiceText)),
    close,
    el("section", { class: "narration-dialog-content", role: "dialog", "aria-modal": "true", "aria-labelledby": "narrationStudioTitle" },
      el("div", { class: "narration-workspace" },
        el("div", { class: `narration-notices${isSimplePipeline() ? " simple-narration-notices" : ""}` },
          simpleNarrationWorkflowPanel(),
          simpleRecordingPanel(),
          narrationError ? el("p", { class: "studio-error", role: "alert" }, narrationError) : null,
          narrationRevisionWarning ? el("p", { class: "studio-error", role: "alert", "data-narration-revision-warning": "1" }, narrationRevisionWarning) : null,
          revisionDocument ? el("button", {
            type: "button", class: "studio-btn", "data-narration-revision-document": revisionDocument.doc_id,
            onclick: async () => {
              if (!guardUnsaved(revisionDocument.doc_id)) return;
              narrationDirty = false;
              closeNarrationStudio();
              await openStudioDoc(revisionDocument.doc_id, revisionDocument.latest_version);
            },
          }, "Open narration script in Documents") : null,
          narrationReviewNotice ? el("p", { class: "studio-muted", role: "status", "data-narration-review-notice": "1" }, narrationReviewNotice) : null),
        el("div", { class: "narration-compare" },
          el("div", { class: "narration-compare-chrome" }, compareHead, panelBar),
          el("div", { class: "narration-editor" }, list),
          playback)),
      panels.map((item) => item.popup)));
  const statePopup = narrationVoiceError ? settings : controls;
  statePopup.popup.querySelector(".narration-popup-body").append(translationState);
  previousPopup?.close();
  modalHost.replaceChildren(panel);
  modalHost.classList.add("open");
  modalHost.classList.add("narration-open");
  document.body.style.overflow = "hidden";
  updateNarrationPlayer();
  if (editorScroll) list.scrollTop = editorScroll;
  const restored = panels.find((item) => item.popup.id === previousPopup?.id);
  if (restored) {
    restored.trigger.focus();
    showNarrationPopup(restored.trigger.dataset.narrationPanel);
    if (previousScroll && !narrationVoiceError) restored.popup.querySelector(".narration-popup-body").scrollTop = previousScroll;
  } else close.focus();
}

// ---------------------------------------------------------------------------
// Render
// ---------------------------------------------------------------------------

function renderDocumentSide() {
  const side = el("div", { class: "studio-docside", "data-studio-doclist": "1" });
  side.append(renderDocumentList());
  return side;
}

// Rebuild the Documents side column in place while the editor pane keeps its
// textarea, caret, and unsaved bytes.
function spliceDocumentSide(host) {
  const fresh = renderDocumentSide();
  host.replaceChildren(...fresh.childNodes);
}

let projectShellSignature = "";

function renderProjectShell() {
  const title = (boardState && boardState.title) || projectId;
  const series = boardState && boardState.series;
  document.title = `Backlot — ${title} · Studio`;
  // Background refreshes call render() often; only rebuild the shell when the
  // identity actually changed so a focused tab link keeps its focus.
  const signature = JSON.stringify({ projectId, title, series });
  if (signature === projectShellSignature) return;
  projectShellSignature = signature;
  titleEl.textContent = title;
  projectIdLabel.textContent = projectId;
  crumbsHost.innerHTML = "";
  crumbsHost.append(projectBreadcrumb(projectId, title, { series }));
  projectTabsHost.innerHTML = "";
  projectTabsHost.append(projectViewTabs(projectId, "studio", { series }));
}

function narrationWordAt(words, time) {
  for (let index = 0; index < words.length; index += 1) {
    const start = Number(words[index].start);
    const end = Number(words[index].end);
    if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
    if (time >= start && time < end) return index;
    if (start > time) break;
  }
  return -1;
}

function narrationDisplayTokens(text) {
  return Array.from(String(text || "").matchAll(/[\p{L}\p{M}\p{N}]+(?:['’\-\u200d][\p{L}\p{M}\p{N}]+)*/gu));
}

function narrationScriptAlignment(text, words) {
  const displayed = narrationDisplayTokens(text).map((match) => normalizeNarrationWord(match[0]));
  const heard = words.map((word) => normalizeNarrationWord(word.word));
  const alignment = new Array(heard.length).fill(-1);
  let cursor = 0;
  heard.forEach((token, wordIndex) => {
    if (!token) return;
    for (let index = cursor; index < displayed.length; index += 1) {
      if (displayed[index] === token) {
        alignment[wordIndex] = index;
        cursor = index + 1;
        break;
      }
    }
  });
  return alignment;
}

function syncNarrationPlayback(lineId, take) {
  const root = document.querySelector(".narration-studio-dialog");
  if (!root) return;
  const currentTime = playerAudio && Number.isFinite(playerAudio.currentTime) ? playerAudio.currentTime : -1;
  const activeTake = take && take.take_id === activeNarrationTakeId ? take : null;
  const words = narrationTranscriptWords(activeTake && activeTake.transcript);
  const heardIndex = activeTake ? narrationWordAt(words, currentTime) : -1;
  root.querySelectorAll(".narration-follow").forEach((follow) => {
    const matchesTake = activeTake && follow.dataset.transcriptTakeId === activeTake.take_id;
    follow.querySelectorAll("[data-line-id]").forEach((node) => {
      const start = Number(node.dataset.start);
      const end = Number(node.dataset.end);
      const active = Boolean(matchesTake && node.dataset.lineId === lineId && currentTime >= start && currentTime <= end);
      node.classList.toggle("is-speaking", active && !node.hasAttribute("data-word-index"));
      if (!node.hasAttribute("data-word-index")) return;
      const wordIndex = Number(node.dataset.transcriptWordIndex);
      node.classList.toggle("is-word-active", Boolean(active && heardIndex === wordIndex));
    });
  });
  root.querySelectorAll(".narration-line-card[data-line-id]").forEach((node) => {
    const activeLine = Boolean(activeTake && node.dataset.lineId === lineId && activeNarrationLine === lineId);
    node.classList.toggle("is-speaking", activeLine);
    if (activeLine && playerAudio && !playerAudio.paused && typeof node.scrollIntoView === "function") node.scrollIntoView({ block: "nearest", behavior: "smooth" });
    const line = (narration.lines || []).find((item) => item.line_id === node.dataset.lineId);
    if (!line) return;
    const expectedLanguage = narrationTakeLanguage(line, activeTake);
    const transcriptLanguage = activeTake && activeTake.transcript && activeTake.transcript.language;
    const languageMatches = narrationLanguagesMatch(transcriptLanguage, expectedLanguage);
    const canHighlight = Boolean(activeLine && activeTake && languageMatches && heardIndex >= 0);
    const activeField = activeNarrationField;
    for (const field of ["source", "target"]) {
      const display = node.querySelector(`[data-line-field="${field}"]`);
      if (!display) continue;
      const text = field === "source" ? node.dataset.sourceText || "" : narrationDraft.texts[line.line_id] || node.dataset.targetText || "";
      const alignment = canHighlight && field === activeField ? narrationScriptAlignment(text, words) : [];
      const tokens = narrationDisplayTokens(text);
      const wordNodes = display.querySelectorAll("[data-word-index]");
      wordNodes.forEach((wordNode, tokenIndex) => {
        const alignedHeardIndex = alignment.findIndex((scriptIndex) => scriptIndex === tokenIndex);
        const active = canHighlight && alignedHeardIndex === heardIndex && tokens[tokenIndex] && normalizeNarrationWord(tokens[tokenIndex][0]) === normalizeNarrationWord(wordNode.textContent);
        wordNode.classList.toggle("is-word-active", Boolean(active));
      });
    }
  });
}

function normalizeNarrationWord(value) {
  return String(value || "").toLocaleLowerCase().replace(/[^\p{L}\p{M}\p{N}]+/gu, "");
}

function narrationWordNodes(text, language) {
  const fragment = document.createDocumentFragment();
  const value = String(text || "");
  let cursor = 0;
  narrationDisplayTokens(value).forEach((match, index) => {
    if (match.index > cursor) fragment.append(document.createTextNode(value.slice(cursor, match.index)));
    fragment.append(el("span", { "data-word-index": String(index), "data-word-language": language }, match[0]));
    cursor = match.index + match[0].length;
  });
  if (cursor < value.length) fragment.append(document.createTextNode(value.slice(cursor)));
  return fragment;
}

async function transcribeTake(line, take) {
  if (narrationInteractionBlocked()) return;
  if (!window.confirm(`Transcribe take ${take.take_id} locally with faster-whisper? Audio stays on this machine. The transcript is review evidence and will not replace the script.`)) return;
  try {
    const result = await sendJSON(
      `/api/studio/${pid}/narration/${encodeURIComponent(line.line_id)}/takes/${encodeURIComponent(take.take_id)}/transcribe`,
      "POST", { language: take.language || line.source_language || null },
    );
    const updatedLine = (result.lines || []).find((item) => item.line_id === line.line_id);
    if (updatedLine) {
      const updatedTake = (updatedLine.takes || []).find((item) => item.take_id === take.take_id);
      if (updatedTake) Object.assign(take, updatedTake);
      Object.assign(line, updatedLine);
    }
    if (narration) narration.lines = narration.lines.map((item) => item.line_id === line.line_id ? line : item);
    if (result.transcript_take && narrationStudioOpen) {
      take.transcript = result.transcript_take.transcript;
      line.followTranscript = result.transcript_take.transcript;
      line.followTakeId = take.take_id;
      const takeIndex = line.takes.findIndex((item) => item.take_id === take.take_id);
      if (takeIndex >= 0) line.takes[takeIndex] = take;
      else line.takes.push(take);
    }
    take.transcript_error = null;
    take.needs_transcript_review = take.transcript && take.transcript.reviewed !== true;
    flash("Transcript saved for review", "ok");
  } catch (err) {
    take.transcript_error = String(err.message || err);
    take.needs_transcript_review = true;
    flash(`Transcription failed: ${err.message || err}; generated audio remains selected and playable`, "err");
  }
  try {
    const fresh = await api(`/api/studio/${pid}/narration`);
    applyNarration(fresh);
  } catch (err) { narrationError = String(err.message || err); }
  if (narrationStudioOpen) openNarrationStudio();
  else render();
}

async function generateVoiceBatch({ lineId = null } = {}) {
  if (!narrationStudioOpen || !narration || !narrationDraft || narrationSaving || narrationInteractionBlocked() || narrationVoiceConsent) return;
  narrationVoiceError = "";
  if (narrationRevisionWarning) { flash("Reload the changed narration revision before generation", "warn"); return; }
  if (narration.editable !== true) { flash("Narration setup is not editable", "warn"); return; }
  const singleLine = Boolean(lineId);
  const generationLanguage = narrationAudioLanguage;
  if (generationLanguage === "translation" && !narrationDraft.targetLanguage.trim()) { flash("Choose the production narration language for translated audio", "warn"); return; }
  if (narrationDirty && generationLanguage === "translation") { flash("Save the production translation before generating audio", "warn"); return; }
  const settings = narrationVoiceSettings;
  const outputLocations = narrationOutputLocations;
  const voice = selectedVoice();
  if (!voice) { flash("Choose a voice from the live AI33 clone catalog", "warn"); return; }
  if (!narrationCanonicalVoiceMatches()) { flash("Save this exact live-catalog voice as canonical before generation", "warn"); return; }
  const { remaining, mismatch } = narrationBatchPlan();
  if (!singleLine && mismatch) { flash("Resolve the mismatched recording before continuing.", "warn"); return; }
  const chosenIds = lineId ? [lineId] : remaining;
  if (!chosenIds.length) { flash("No selected lines need audio. Use Regenerate on a specific line to replace its take.", "warn"); return; }
  if (chosenIds.length > 200) { flash("AI33 batches are capped at 200 lines; select a subset first", "warn"); return; }
  const request = {
    consent_scope: "batch", voice_id: voice.id, voice_name: voice.name,
    line_ids: chosenIds, expected_digest: narrationDraft.digest,
    generation_language: generationLanguage, settings, output_locations: outputLocations,
  };
  await prepareNarrationVoiceBatch(request);
}

async function prepareNarrationVoiceBatch(request) {
  if (narrationConsentConflictBlocked() || !narrationDraft) return;
  narrationVoicePlanBusy = true;
  narrationVoiceError = "";
  narrationError = "";
  refreshNarrationTranslationState();
  try {
    const plan = await sendJSON(`/api/studio/${pid}/narration/consent-plan`, "POST", request);
    const voice = selectedVoice();
    if (narrationRevisionWarning || narrationDraft.digest !== plan.expected_digest || !voice || voice.id !== request.voice_id || voice.name !== request.voice_name || !narrationCanonicalVoiceMatches()) {
      narrationVoiceError = "Voice or narration revision changed while preparing generation. Review the current Studio state and retry.";
      return;
    }
    const consent = {
      kind: "batch", request: { ...request, ...plan },
      voice: { id: voice.id, name: voice.name }, digest: plan.expected_digest,
    };
    narrationVoiceConsent = consent;
    narrationVoicePlanBusy = false;
    await confirmNarrationVoiceConsent();
  } catch (err) { narrationVoiceError = String(err.message || err); }
  finally {
    narrationVoicePlanBusy = false;
    refreshNarrationTranslationState({ focus: "voice-consent" });
  }
}

async function executeNarrationVoiceBatch(consent) {
  voiceBatchBusy = true;
  narrationVoiceError = "";
  narrationError = "";
  refreshNarrationTranslationState();
  try {
    const result = await sendJSON(`/api/studio/${pid}/narration/voice-batch`, "POST", consent.request);
    const updated = await api(`/api/studio/${pid}/narration`);
    applyNarration(updated);
    if (result.failure) narrationVoiceError = `Stopped at ${result.failure.line_id}: ${result.failure.detail || "Generation failed"}. No automatic retry.`;
    const asrFailures = (result.generated || []).filter((item) => item.take && item.take.transcript_error).length;
    flash(`Generated ${result.generated.length} AI33 line${result.generated.length === 1 ? "" : "s"}${asrFailures ? ` · ${asrFailures} transcript unavailable; audio playable and needs ASR review` : ""}${result.failure ? ` · stopped at ${result.failure.line_id}` : ""}`, result.failure || asrFailures ? "warn" : "ok");
  } catch (err) { narrationVoiceError = String(err.message || err); }
  finally { voiceBatchBusy = false; }
  if (narrationStudioOpen) await openNarrationStudio(); else render();
}

function renderProjectHeader() {
  if (!boardState) return;
  const board = boardState.storyboard;
  headerChips.replaceChildren(...[
    el("span", { class: "chip" }, `${boardState.pipeline.pipeline_type} pipeline`),
    board && board.total_duration_seconds
      ? el("span", { class: "chip" }, `${board.scenes.length} scenes · ${fmtDuration(board.total_duration_seconds)}`)
      : null,
    boardState.style_playbook ? el("span", { class: "chip" }, boardState.style_playbook) : null,
  ].filter(Boolean));

  const stages = Array.isArray(boardState.stages) ? boardState.stages : [];
  const awaiting = stages.find(needsHumanReview);
  const inProgress = stages.find((stage) => stage.status === "in_progress" && !sourceOnlyNarrationSelected([stage]));
  const stalled = stages.find((stage) => stage.stalled && !sourceOnlyNarrationSelected([stage]));
  let status;
  if (awaiting) {
    status = el("span", { class: "live" }, el("span", { class: "dot" }), "◈ AWAITING YOU");
  } else if (stalled) {
    status = el("span", { class: "live", style: "color:var(--red)" },
      el("span", { class: "dot", style: "background:var(--red);animation:none" }), "⚠ STALLED?");
  } else if (boardState.live || inProgress) {
    status = el("span", { class: "live" }, el("span", { class: "dot" }), "LIVE");
  } else {
    status = el("span", { class: "live idle" }, el("span", { class: "dot" }),
      `IDLE${boardState.last_activity ? ` · ${fmtAgo(boardState.last_activity).toUpperCase()}` : ""}`);
  }
  const cost = boardState.cost ? el("div", { class: "cost" }) : null;
  if (cost) {
    const spent = boardState.cost.total_spent_usd ?? 0;
    const budget = spent + (boardState.cost.budget_remaining_usd ?? 0);
    const hasBudget = boardState.cost.budget_remaining_usd != null
      && budget > 0;
    const pct = hasBudget && budget > 0 ? Math.min(100, (spent / budget) * 100) : 0;
    cost.append(el("div", { class: "nums" }, el("b", {}, fmtMoney(spent)),
      hasBudget ? el("span", {}, ` / ${fmtMoney(budget)}`) : ""));
    if (hasBudget) cost.append(el("div", { class: "bar" }, el("i", { style: `width:${pct}%` })));
    cost.append(el("div", { class: "label" }, "generation spend"));
  }
  const theme = document.documentElement.dataset.theme === "light" ? "light" : "dark";
  const nextTheme = theme === "light" ? "dark" : "light";
  const themeToggle = el("button", {
    class: "theme-toggle",
    type: "button",
    title: `Switch to ${nextTheme} theme`,
    "aria-label": `Switch to ${nextTheme} theme`,
    "aria-pressed": theme === "light" ? "true" : "false",
    onclick: () => {
      document.documentElement.dataset.theme = nextTheme;
      localStorage.setItem(THEME_KEY, nextTheme);
      renderProjectHeader();
    },
  }, el("span", { class: "theme-toggle-icon", "aria-hidden": "true" }, theme === "light" ? "☾" : "☀"));
  headerStatus.replaceChildren(...[themeToggle, status, cost].filter(Boolean));
}

function studioBuildDocuments() {
  const names = ["research", "proposal", "brief", "scene_plan", "assets", "edit", "compose", "publish_log", "final_review"];
  return (snapshot && snapshot.documents || []).filter((doc) => names.includes(doc.doc_id) || names.includes(doc.kind));
}

function renderBuild() {
  const stages = workspaceStages();
  const buildStages = stages.filter((step) => ["scene_plan", "assets", "edit", "compose"].includes(step.name));
  const current = buildStages.find(needsHumanReview) || firstApplicableIncompleteStage(buildStages);
  const documents = studioBuildDocuments();
  const destination = workflowDestination(current);
  return el("div", { class: "studio-stack studio-build-workspace" },
    compactWorkflow(),
    el("div", { class: "studio-hero" },
      el("div", {}, el("h2", {}, "Build"), el("p", { class: "studio-muted" }, "Scenes, generated assets, the edit, and the finished-video review stay together here.")),
      current ? el("button", { type: "button", class: "studio-btn primary", onclick: () => switchTab(destination.tab) }, destination.label) : null),
    current && needsHumanReview(current) ? decisionPanel(current) : null,
    el("div", { class: "studio-build-grid" },
      el("section", { class: "studio-card" },
        el("h3", {}, "Production work"),
        el("div", { class: "studio-stack" }, buildStages.map((step) => el("button", {
          type: "button", class: "studio-build-item", "data-build-stage": step.name,
          onclick: () => {
            const doc = (snapshot && snapshot.documents || []).find((item) => item.doc_id === step.name || item.canonical_stage === step.name);
            if (doc) openStudioDoc(doc.doc_id, doc.latest_version);
            else openStageWorkspace(step);
          },
        }, el("strong", {}, { scene_plan: "Scene Plan", assets: "Assets", edit: "Edit", compose: "Finished video" }[step.name] || step.label || step.name), el("span", { class: `chip ${stepTone(step)}` }, stepStatusText(step)))))),
      el("section", { class: "studio-card" },
        el("h3", {}, "Build documents"),
        documents.length ? el("div", { class: "studio-stack" }, documents.map((doc) => el("button", {
          type: "button", class: "studio-build-item", onclick: () => openStudioDoc(doc.doc_id, doc.latest_version),
        }, el("strong", {}, doc.title || doc.doc_id), el("span", { class: "studio-muted" }, `Version ${doc.latest_version || 1}`)))) : el("p", { class: "studio-muted" }, "Build documents will appear here when their production work is ready."))),
    projectDangerCard());
}

function renderExport() {
  const stages = workspaceStages();
  const publish = stages.find((step) => step.name === "publish");
  const compose = stages.find((step) => step.name === "compose");
  return el("div", { class: "studio-stack studio-export-workspace" },
    compactWorkflow(),
    el("div", { class: "studio-hero" }, el("div", {},
      el("h2", {}, "Export"),
      el("p", { class: "studio-muted" }, "Create and revisit the local delivery after the finished video has been reviewed."))),
    compose && needsHumanReview(compose) ? decisionPanel(compose) : null,
    publish ? el("ol", { class: "studio-progress studio-export-panel", role: "list", "aria-label": "Local export" }, progressStep(publish, 1, publish.status !== "completed")) : el("div", { class: "studio-empty" },
      el("h3", {}, "Export is not ready yet"),
      el("p", { class: "studio-muted" }, "Complete and review the finished video in Build before creating a local package."),
      el("button", { type: "button", class: "studio-btn primary", onclick: () => switchTab("build") }, "Open Build")),
    projectDangerCard());
}

function render() {
  document.getElementById("studio")?.classList.toggle("documents-active", tab === "documents");
  renderProjectShell();
  renderProjectHeader();
  renderTabs();
  const nodes = [];
  if (tab === "progress" || tab === "build" && legacyStatusView) {
    const host = el("div", { "data-studio-progress": "1", "data-compact-status": legacyStatusView ? "1" : null });
    host.append(renderOverview({ compact: legacyStatusView && (isStudioPipeline() || isSimplePipeline()) }));
    nodes.push(host);
  }
  if (tab === "documents") {
    nodes.push(el("div", { class: "studio-docgrid", "data-studio-documents": "1" }, renderDocumentSide(), renderDocumentEditor()));
  }
  if (tab === "setup") nodes.push(renderSetup());
  if (tab === "channel") nodes.push(renderChannel());
  if (tab === "competitors") nodes.push(renderCompetitors());
  if (tab === "build" && !legacyStatusView) nodes.push(isStudioPipeline() || isSimplePipeline() ? renderBuild() : renderOverview());
  if (tab === "export") nodes.push(renderExport());
  if (tab === "narration") nodes.push(renderNarration());
  if (!narrationStudioOpen) {
    view.innerHTML = "";
    view.append(...nodes.filter(Boolean));
  }
  showActivityNotice();
}

let bootGeneration = 0;

async function boot() {
  const generation = ++bootGeneration;
  if (!TOKEN) {
    view.append(el("div", { class: "studio-empty" }, "Missing Backlot session token. Reload this page from the Backlot server."));
    return;
  }
  try {
    await Promise.all([loadStudio(), loadBoard()]);
  } catch (err) {
    view.innerHTML = "";
    view.append(el("div", { class: "studio-empty" }, `STUDIO UNAVAILABLE — ${err.message || err}`));
    return;
  }
  if (generation !== bootGeneration) return;
  tab = tabFromHash();
  if (tab === "documents") await openPreferredInitialDocument();
  if (generation !== bootGeneration) return;
  syncTabHash();
  render();
  startBackgroundRefresh();
}

window.addEventListener("hashchange", () => {
  const requestedHash = location.hash.replace(/^#/, "");
  const next = tabFromHash();
  const destination = (isStudioPipeline() || isSimplePipeline()) && ["progress", "overview", "workflow"].includes(requestedHash)
    ? requestedHash
    : (isStudioPipeline() || isSimplePipeline()) && ["channel", "competitors"].includes(requestedHash)
      ? requestedHash
      : next;
  if (destination !== tab || legacyStatusView || next !== tab || (isStudioPipeline() || isSimplePipeline()) && tab === "setup") {
    switchTab(destination, { push: false });
  }
});

window.addEventListener("beforeunload", (event) => {
  if (deleteSucceeded) return;
  if (isDirty()) {
    event.preventDefault();
    event.returnValue = "";
  }
});

boot();
