// Backlot project board — renders BoardState and stays live via SSE.

import {
  STAGE_ICONS, el, fmtAgo, fmtClock, fmtDuration, fmtMoney,
  getJSON, mediaURL, projectBreadcrumb, projectViewTabs, subscribe, thumbURL, waveBars,
} from "/ui/lib.js";

const rawProjectPath = location.pathname.split("/p/")[1] || "";
const projectId = decodeURIComponent(rawProjectPath);
const encodedProjectId = encodeURIComponent(projectId);
const isStatic = new URLSearchParams(location.search).has("static");
const app = document.getElementById("app");
const modal = document.getElementById("modal");
const player = document.getElementById("player");

const THEME_KEY = "backlot.theme";
let currentTheme = localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
let state = null;
let selectedStage = null;   // stage drawer open for this stage name
let activeRender = 0;
let replay = null;          // {t0, t1, t, playing} — replay mode when non-null
let firstPaint = true;
let drawerReturnFocus = null;

function applyTheme(theme) {
  currentTheme = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = currentTheme;
  localStorage.setItem(THEME_KEY, currentTheme);
}

function renderThemeToggle() {
  const next = currentTheme === "light" ? "dark" : "light";
  return el("button", {
    class: "theme-toggle",
    type: "button",
    title: `Switch to ${next} theme`,
    "aria-label": `Switch to ${next} theme`,
    "aria-pressed": currentTheme === "light" ? "true" : "false",
    onclick: () => {
      applyTheme(next);
      render();
    },
  }, el("span", { class: "theme-toggle-icon", "aria-hidden": "true" }, currentTheme === "light" ? "☾" : "☀"));
}

applyTheme(currentTheme);

// ---------------------------------------------------------------------------
// header slate
// ---------------------------------------------------------------------------

const AUTOMATIC_STAGE_NAMES = new Set(["research", "proposal", "narration_lines", "scene_plan", "assets", "edit", "publish"]);

function automaticStage(stage, s) {
  if (!stage || !s || s.pipeline?.pipeline_type !== "openmontage-studio") return false;
  if (typeof stage.gated === "boolean") return !stage.gated;
  if (typeof stage.gate === "boolean") return !stage.gate;
  return AUTOMATIC_STAGE_NAMES.has(stage.name);
}

function automaticRecovery(stage, s) {
  return Boolean(automaticStage(stage, s) && stage.status === "awaiting_human");
}

function sourceOnlyNarration(stage, s) {
  if (!stage || !s || s.pipeline?.pipeline_type !== "openmontage-studio"
    || stage.name !== "narration_lines") return false;
  return stage.optional_branch === "not_selected" || stage.approval_status === "not_selected";
}

function needsHumanReview(stage, s) {
  if (!stage || sourceOnlyNarration(stage, s) || automaticRecovery(stage, s)
    || stage.status !== "awaiting_human") return false;
  return s.pipeline?.pipeline_type !== "openmontage-studio"
    || ["script", "compose"].includes(stage.name);
}

function nextApplicableStage(s, stageName) {
  const index = s.stages.findIndex((stage) => stage.name === stageName);
  if (index < 0) return null;
  return s.stages.slice(index + 1).find((stage) => !sourceOnlyNarration(stage, s)) || null;
}

function renderSlate(s) {
  const board = s.storyboard;
  const chips = [
    el("span", { class: "chip" }, `${s.pipeline.pipeline_type} pipeline`),
    board && board.total_duration_seconds
      ? el("span", { class: "chip" }, `${board.scenes.length} scenes · ${fmtDuration(board.total_duration_seconds)}`)
      : null,
    s.style_playbook ? el("span", { class: "chip" }, s.style_playbook) : null,
  ];

  const awaiting = s.stages.find((x) => needsHumanReview(x, s));
  const recovery = s.stages.find((stage) => automaticRecovery(stage, s));
  const inProgress = s.stages.find((x) => x.status === "in_progress" && !sourceOnlyNarration(x, s));
  const stalled = s.stages.find((x) => x.stalled && !sourceOnlyNarration(x, s));
  let liveEl;
  if (awaiting) {
    liveEl = el("span", { class: "live" }, el("span", { class: "dot" }), "◈ AWAITING YOU");
  } else if (recovery) {
    liveEl = el("span", { class: "live" }, el("span", { class: "dot" }), "AGENT RECOVERY");
  } else if (stalled) {
    liveEl = el("span", { class: "live", style: "color:var(--red)" },
      el("span", { class: "dot", style: "background:var(--red);animation:none" }), "⚠ STALLED?");
  } else if (s.live || inProgress) {
    liveEl = el("span", { class: "live" }, el("span", { class: "dot" }), "LIVE");
  } else {
    liveEl = el("span", { class: "live idle" }, el("span", { class: "dot" }),
      `IDLE${s.last_activity ? " · " + fmtAgo(s.last_activity).toUpperCase() : ""}`);
  }

  const cost = el("div", { class: "cost" });
  if (s.cost) {
    const spent = s.cost.total_spent_usd ?? 0;
    const budget = spent + (s.cost.budget_remaining_usd ?? 0);
    const hasBudget = s.cost.budget_remaining_usd != null
      && budget > 0;
    const pct = hasBudget && budget > 0 ? Math.min(100, (spent / budget) * 100) : 0;
    cost.append(el("div", { class: "nums" }, el("b", {}, fmtMoney(spent)),
      hasBudget ? el("span", {}, ` / ${fmtMoney(budget)}`) : ""));
    if (hasBudget) {
      cost.append(el("div", { class: "bar" }, el("i", {
        class: pct > 90 ? "crit" : pct > 75 ? "warn" : "", style: `width:${pct}%`,
      })));
    }
    cost.append(el("div", { class: "label" }, hasBudget ? "generation spend" : "no budget set"));
  }

  return el("header", { class: "slate" },
    el("div", { class: "clapper" }),
    el("div", { class: "slate-id" },
      projectBreadcrumb(s.project_id || projectId, s.title, { series: s.series }),
      el("h1", {}, s.title),
      el("span", { class: "project-id" }, projectId),
    ),
    ...chips,
    el("div", { class: "spacer" }),
    renderThemeToggle(),
    liveEl,
    cost,
  );
}

function renderProjectNav(s) {
  const suffix = isStatic ? "?static=1" : "";
  return el("div", { class: "project-shell" },
    projectViewTabs(s.project_id || projectId, "overview", { series: s.series, suffix }));
}

// ---------------------------------------------------------------------------
// stage rail
// ---------------------------------------------------------------------------

function stageSub(st, s) {
  if (automaticRecovery(st, s)) {
    return "automatic stage\nask agent to restore checkpoint";
  }
  if (sourceOnlyNarration(st, s)) return "source-only · skipped";
  if (needsHumanReview(st, s)) {
    return s.pipeline?.pipeline_type === "openmontage-studio"
      ? "awaiting your review\nopen Studio to decide"
      : "awaiting your approval\nreply in chat to continue";
  }
  if (st.status === "in_progress" && st.stalled) {
    return `stalled? no activity for ${st.stalled_minutes}m\nask the agent for status`;
  }
  if (st.status === "in_progress" && st.partial_progress) {
    const done = st.partial_progress.completed_scene_ids;
    if (Array.isArray(done)) return `${done.length} scene${done.length === 1 ? "" : "s"} done`;
    return "in progress";
  }
  if (st.status === "in_progress") return "in progress";
  if (st.status === "failed" && !sourceOnlyNarration(st, s)) return st.error ? String(st.error).slice(0, 60) : "failed";
  if (st.timestamp) {
    const approved = st.gated && st.human_approved ? " · approved" : "";
    return fmtClock(st.timestamp) + approved;
  }
  return "";
}

function renderRail(s) {
  const rail = el("nav", { class: "rail" });
  for (const [index, st] of s.stages.entries()) {
    const cls = sourceOnlyNarration(st, s) ? "done skipped"
      : automaticRecovery(st, s) ? "active recovery"
      : st.status === "completed" ? "done"
      : st.status === "in_progress" ? (st.stalled ? "active stalled" : "active")
      : needsHumanReview(st, s) ? "await"
      : st.status === "failed" && !sourceOnlyNarration(st, s) ? "failed" : "";
    const icon = sourceOnlyNarration(st, s) ? "—"
      : automaticRecovery(st, s) ? "◉"
      : STAGE_ICONS[st.status] || String(index + 1);
    const node = el("div", {
      class: `stage ${cls}${selectedStage === st.name ? " selected" : ""}${st.undeclared ? " undeclared" : ""}`,
      "data-stage-name": st.name,
      title: st.undeclared ? `"${humanize(st.name)}" ran but isn't declared by this pipeline's manifest` : null,
      role: "button",
      tabindex: "0",
      "aria-pressed": selectedStage === st.name ? "true" : "false",
      "aria-label": `${humanize(st.name)} stage, ${sourceOnlyNarration(st, s) ? "source only, skipped" : automaticRecovery(st, s) ? "automatic, agent recovery needed" : humanize(st.status)}`,
      onclick: () => toggleDrawer(st.name),
      onkeydown: (event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          toggleDrawer(st.name);
        }
      },
    },
      el("span", { class: "line" }),
      el("span", { class: "node" }, icon),
      el("span", { class: "name" }, humanize(st.name)),
      el("span", { class: "sub", style: "white-space:pre-line" },
        st.undeclared ? `${stageSub(st, s)}\nunlisted`.trim() : stageSub(st, s)),
    );
    rail.append(node);
  }
  return rail;
}

function toggleDrawer(stageName) {
  const closing = selectedStage === stageName;
  const opening = selectedStage !== stageName;
  if (opening) {
    const active = document.activeElement;
    drawerReturnFocus = {
      element: active,
      fromReviewTrigger: active?.getAttribute?.("data-drawer-open") === stageName,
    };
  }
  selectedStage = closing ? null : stageName;
  render();
  if (opening) {
    const drawer = app.querySelector(".drawer");
    const close = drawer?.querySelector(".drawer-close");
    drawer?.scrollIntoView({ block: "nearest" });
    close?.focus({ preventScroll: true });
  } else if (closing) {
    const returnTarget = drawerReturnFocus?.element?.isConnected ? drawerReturnFocus.element
      : drawerReturnFocus?.fromReviewTrigger
        ? [...app.querySelectorAll("[data-drawer-open]")].find((node) => node.getAttribute("data-drawer-open") === stageName)
        : [...app.querySelectorAll(".stage")].find((node) => node.getAttribute("data-stage-name") === stageName);
    returnTarget?.focus({ preventScroll: true });
    returnTarget?.scrollIntoView({ block: "nearest" });
    drawerReturnFocus = null;
  }
}

const STAGE_ARTIFACTS = {
  research: ["research_brief"],
  proposal: ["proposal_packet"],
  idea: ["brief"],
  script: ["script"],
  scene_plan: ["scene_plan"],
  assets: ["asset_manifest"],
  edit: ["edit_decisions"],
  compose: ["render_report", "final_review"],
  publish: ["publish_log"],
};

function artifactNamesForStage(st) {
  const declared = Array.isArray(st.produces) ? st.produces : [];
  const fallback = STAGE_ARTIFACTS[st.name] || [];
  return [...new Set([...declared, ...fallback].filter(Boolean))];
}

function reviewMetrics(review) {
  const nested = review && review.summary && typeof review.summary === "object"
    ? review.summary : {};
  return {
    critical: Number((review && review.critical) ?? nested.critical ?? 0),
    suggestions: Number((review && review.suggestions) ?? nested.suggestions ?? 0),
    nitpicks: Number((review && review.nitpicks) ?? nested.nitpicks ?? 0),
  };
}

function reviewSummaryText(review) {
  if (!review) return "";
  if (typeof review.summary === "string") return review.summary;
  const nested = review.summary && typeof review.summary === "object" ? review.summary : {};
  const counts = reviewMetrics(review);
  return [
    review.decision,
    `${counts.critical} critical`,
    `${counts.suggestions} suggestion${counts.suggestions === 1 ? "" : "s"}`,
    nested.review_focus_met ? `review focus ${nested.review_focus_met}` : null,
    nested.schema_validation,
  ].filter(Boolean).join(" · ");
}

function proposalSelectionRecorded(value) {
  return typeof value === "string" && value.length > 0
    && !/pending|unselected|not_locked|not_selected|recommendation|required_during/i.test(value);
}

function proposalConceptSelection(artifact) {
  const status = String(artifact.approval?.status || "").toLowerCase();
  return ["approved", "approved_with_changes"].includes(status)
    || proposalSelectionRecorded(artifact.metadata?.selection_state?.concept);
}

function proposalRuntimeSelection(artifact) {
  return Boolean(artifact.production_plan?.render_runtime || artifact.metadata?.runtime_review?.approved_runtime)
    || proposalSelectionRecorded(artifact.metadata?.selection_state?.render_runtime);
}

function verifiedStageApproval(stage, pipelineType = "openmontage-studio") {
  if (pipelineType !== "openmontage-studio") {
    return stage?.status === "completed" && stage?.human_approved === true;
  }
  const receipt = stage?.approval_receipt || stage?.receipt;
  const receiptApproved = typeof receipt?.receipt_id === "string" && receipt.receipt_id.length > 0
    && (!("action" in receipt) || receipt.action === "approve");
  return stage?.status === "completed" && stage?.approved === true && stage?.human_approved !== false
    && String(stage?.approval_status || "").toLowerCase() === "approved" && receiptApproved;
}

function proposalApprovalState(artifact, stage, pipelineType = "openmontage-studio") {
  if (pipelineType === "openmontage-studio") {
    const status = String(artifact.approval?.status || "").toLowerCase();
    const historicalApproval = ["approved", "approved_with_changes", "rejected"].includes(status)
      || Boolean(stage?.approval_receipt || stage?.receipt);
    return {
      approved: false,
      currency: stage?.status === "completed" ? "complete" : "editable",
      historicalApproval,
      label: stage?.status === "completed" ? "Proposal complete · ungated" : "Editable proposal · ungated",
    };
  }
  const status = String(artifact.approval?.status || "pending").toLowerCase();
  const approvedStatus = status === "approved" || status === "approved_with_changes";
  if (approvedStatus && verifiedStageApproval(stage, pipelineType)) {
    return { approved: true, currency: "verified", label: status === "approved_with_changes" ? "Approved with changes" : "Approved" };
  }
  if (status === "rejected") return { approved: false, currency: "rejected", label: "Changes requested" };
  if (stage?.status === "completed" || approvedStatus) {
    return { approved: false, currency: "unknown", label: stage?.status === "completed" ? "Proposal complete" : "Check approval in Studio" };
  }
  return { approved: false, currency: "pending", label: "Pending approval" };
}

function proposalSelectionState(approval, recordedSelection, pendingLabel, selectedLabel, subjectLabel = "") {
  if (approval.approved) return selectedLabel;
  if (["editable", "complete"].includes(approval.currency)) {
    if (recordedSelection) {
      const selectedText = selectedLabel.replace(/^Approved\b/i, "Selected");
      return subjectLabel && !selectedText.toLowerCase().includes(subjectLabel.toLowerCase())
        ? `Selected · ${subjectLabel}` : selectedText;
    }
    return pendingLabel.replace(/[ ·,]pending$/i, "");
  }
  if (approval.currency === "pending") return pendingLabel;
  return `${recordedSelection ? "Selected" : "Recommended"}${subjectLabel ? ` · ${subjectLabel}` : ""} · currency unknown`;
}

function proposalApprovalMessage(approval) {
  if (approval.approved) return "The recorded proposal approval applies to this revision.";
  if (approval.currency === "editable") return "Edit this proposal in Documents and apply canonical JSON explicitly. It has no workflow approval gate or receipt.";
  if (approval.currency === "complete") return "This proposal is complete and ungated. Continue in the same conversation at Script; later edits require canonical apply and downstream revalidation.";
  if (approval.currency === "pending") return "Recommendations and selected values below are not human approval. Review and decide in Studio.";
  if (approval.currency === "rejected") return "Changes were requested. Review the feedback and decide again in Studio.";
  return "Approval currency is unknown. Check approval in Studio; saved recommendations and selections are not verified as current.";
}

function decisionState(decision) {
  const selected = String(decision.selected || "pending").toLowerCase();
  if (decision.user_approved === true || ["approved", "approved_with_changes"].includes(selected)) {
    return { key: "approved", label: "Approved" };
  }
  if (["pending", "unselected", ""].includes(selected)) return { key: "pending", label: "Pending" };
  return { key: "selected", label: "Selected · not approved" };
}

function decisionSelectedLabel(decision) {
  const selected = String(decision.selected || "");
  if (["pending", "unselected", ""].includes(selected.toLowerCase())) return "No selection yet";
  const option = (decision.options_considered || []).find((item) => String(item.option_id ?? item.label) === selected);
  return option?.label || option?.option_id || selected;
}

function detailGroup(title, rows) {
  const content = rows.filter((row) => {
    if (row == null) return false;
    if (typeof row !== "object" || !row.nodeType) return true;
    if (["UL", "OL"].includes(row.tagName)) return row.childNodes.length > 0;
    return row.textContent.trim().length > 0;
  });
  if (!content.length) return null;
  return el("details", { class: "artifact-disclosure" },
    el("summary", {}, title),
    el("div", { class: "artifact-disclosure-body" }, content),
  );
}

function labeledText(label, value) {
  if (value == null || value === "") return null;
  return el("div", { class: "artifact-detail" },
    el("h5", {}, label),
    el("p", {}, String(value)),
  );
}

function textList(label, values) {
  const items = (Array.isArray(values) ? values : []).filter((value) => value != null && String(value).trim());
  if (!items.length) return null;
  return el("div", { class: "artifact-detail" },
    el("h5", {}, label),
    el("ul", {}, items.map((value) => el("li", {}, String(value)))),
  );
}

function proposalConcepts(artifact, approval) {
  const selectedId = artifact.selected_concept?.concept_id;
  const recordedSelection = proposalConceptSelection(artifact);
  const concepts = Array.isArray(artifact.concept_options) ? artifact.concept_options : [];
  const rows = concepts.map((concept) => {
    if (!concept || typeof concept !== "object") return null;
    const selected = String(concept.id) === String(selectedId);
    const stateLabel = selected ? proposalSelectionState(approval, recordedSelection, "Recommended · pending", "Approved concept") : null;
    return el("li", { class: `approval-concept${stateLabel ? " selected" : ""}` },
      el("div", { class: "approval-item-title" },
        el("h5", {}, String(concept.title || concept.name || concept.id || "Concept")),
        stateLabel ? el("span", { class: `approval-state ${approval.approved ? "approved" : "pending"}` }, stateLabel) : null,
      ),
      labeledText("Hook", concept.hook),
      labeledText("Visual approach", concept.visual_approach),
      labeledText("Why this works", concept.why_this_works),
      detailGroup("Concept details", [
        reviewFacts([
          reviewFact("duration", concept.target_duration_seconds != null ? fmtDuration(concept.target_duration_seconds) : null),
          reviewFact("structure", concept.narrative_structure ? humanize(concept.narrative_structure) : null),
          reviewFact("platform", concept.target_platform ? humanize(concept.target_platform) : null),
          reviewFact("playbook", concept.suggested_playbook ? humanize(concept.suggested_playbook) : null),
          reviewFact("tone", concept.tone),
        ]),
        labeledText("Audience", concept.target_audience),
        labeledText("Core message", concept.core_message),
        textList("Key points", concept.key_points),
        labeledText("Call to action", concept.cta),
        textList("Research basis", concept.grounded_in),
      ]),
    );
  }).filter(Boolean);
  if (!rows.length) return null;
  return el("section", { class: "artifact-section" },
    el("h4", {}, `Concept options (${rows.length})`),
    el("ul", { class: "approval-concepts" }, rows),
  );
}

function runtimeDetails(artifact, approval) {
  const plan = artifact.production_plan || {};
  const recordedSelection = proposalRuntimeSelection(artifact);
  const review = artifact.metadata?.runtime_review || {};
  const presentation = review.presentation && typeof review.presentation === "object" ? review.presentation : {};
  const selected = plan.render_runtime || review.approved_runtime;
  const candidate = review.candidate_runtime;
  if (!selected && !candidate && !Object.keys(presentation).length) return null;
  const stateLabel = selected
    ? proposalSelectionState(approval, recordedSelection, `Recommended · ${humanize(selected)} · pending`, `Selected · ${humanize(selected)}`, humanize(selected))
    : candidate ? proposalSelectionState(approval, recordedSelection, `Recommended · ${humanize(candidate)} · pending`, `Selected · ${humanize(candidate)}`, humanize(candidate)) : "Pending selection";
  const rows = Object.entries(presentation).map(([runtime, detail]) => {
    if (!detail || typeof detail !== "object") return null;
    const isSelected = String(selected || "").toLowerCase() === runtime.toLowerCase();
    const isCandidate = !selected && String(candidate || "").toLowerCase() === runtime.toLowerCase();
    const label = isSelected
      ? proposalSelectionState(approval, recordedSelection, "Recommended · pending", "Approved runtime")
      : isCandidate ? proposalSelectionState(approval, recordedSelection, "Recommended · pending", "Selected runtime") : detail.available === false ? "Unavailable" : "Option";
    return el("li", { class: isSelected || isCandidate ? "selected" : "" },
      el("div", { class: "approval-item-title" },
        el("h5", {}, humanize(runtime)),
        el("span", { class: `approval-state ${isSelected && approval.approved ? "approved" : "pending"}` }, label),
      ),
      labeledText("Best for", detail.best_for),
      labeledText("Tradeoff", detail.tradeoff),
      labeledText("Recommendation", detail.recommendation),
      labeledText("Why not selected", detail.rejected_because),
    );
  }).filter(Boolean);
  return el("section", { class: "artifact-section" },
    el("div", { class: "artifact-section-head" },
      el("h4", {}, "Render runtime"),
      el("span", { class: `approval-state ${selected && approval.approved ? "approved" : "pending"}` }, stateLabel),
    ),
    rows.length ? el("ul", { class: "artifact-options" }, rows) : null,
  );
}

function proposalSupportingDetails(artifact, approval) {
  const plan = artifact.production_plan || {};
  const cost = artifact.cost_estimate || {};
  const metadata = artifact.metadata || {};
  const warnings = (metadata.preflight?.runtime_warnings || []).filter((warning) => {
    const text = String(warning);
    return /hyperframes|remotion|ffmpeg|runtime|render|memory|chrome/i.test(text)
      && !/provider_menu_summary|torch|shm\.dll|transcriber|whisper|kokoro/i.test(text);
  });
  const revision = metadata.proposal_revision ?? artifact.revision;
  const tradeoffs = (plan.quality_tradeoffs || []).map((item) => el("li", {},
    labeledText("Tradeoff", item.tradeoff),
    labeledText("Recommendation", item.recommendation),
    labeledText("Quality impact", item.quality_impact),
  ));
  const alternatives = (plan.alternative_paths || []).map((item) => el("li", {},
    labeledText("Path", item.description),
    reviewFacts([
      reviewFact("estimated cost", item.total_cost_usd != null ? fmtMoney(item.total_cost_usd) : null),
      reviewFact("quality", item.quality_level ? humanize(item.quality_level) : null),
    ]),
    labeledText("What changes", item.what_changes),
  ));
  const costs = (cost.line_items || []).filter((item) => Number(item.quantity ?? 1) !== 0 || Number(item.estimated_usd) !== 0).map((item) => el("li", {},
    el("div", { class: "approval-item-title" },
      el("h5", {}, String(item.operation || humanize(item.tool || "Cost item"))),
      el("span", { class: "artifact-cost" }, fmtMoney(item.estimated_usd)),
    ),
    labeledText("Notes", item.notes),
  ));
  return [
    el("section", { class: "artifact-section" },
      el("h4", {}, "Plan and cost"),
      reviewFacts([
        reviewFact("pipeline", plan.pipeline ? humanize(plan.pipeline) : null),
        reviewFact("composition", plan.composition_mode ? humanize(plan.composition_mode) : null),
        reviewFact("creative renderer", plan.renderer_family ? humanize(plan.renderer_family) : null),
        reviewFact("playbook", plan.playbook ? humanize(plan.playbook) : null),
        reviewFact("estimated cost", cost.total_estimated_usd != null ? fmtMoney(cost.total_estimated_usd) : null),
        reviewFact("budget", cost.budget_cap_usd != null ? fmtMoney(cost.budget_cap_usd) : null),
        reviewFact("revision", revision != null ? `Revision ${revision}` : null),
        reviewFact("approval", approval.label),
      ]),
      detailGroup(`Quality tradeoffs (${tradeoffs.length})`, [el("ul", { class: "artifact-options" }, tradeoffs)]),
      detailGroup(`Alternative paths (${alternatives.length})`, [el("ul", { class: "artifact-options" }, alternatives)]),
      detailGroup(`Cost items (${costs.length})`, [el("ul", { class: "artifact-options" }, costs)]),
      plan.art_direction ? detailGroup("Art direction", [labeledText("Proposal direction", plan.art_direction)]) : null,
    ),
    warnings.length ? el("section", { class: "artifact-section artifact-warnings", role: "note" },
      el("h4", {}, "Runtime warnings"),
      el("ul", {}, warnings.map((warning) => el("li", {}, String(warning)))),
    ) : null,
    artifact.approval?.user_notes ? detailGroup("Approval notes", [el("p", {}, String(artifact.approval.user_notes))]) : null,
  ].filter(Boolean);
}

function fullProposalContent(artifact, stage, pipelineType) {
  const approval = proposalApprovalState(artifact, stage, pipelineType);
  const recordedSelection = proposalConceptSelection(artifact);
  return [
    el("div", { class: `artifact-approval-state ${approval.approved ? "approved" : "pending"}`, role: "status" },
      el("strong", {}, approval.label),
      el("span", {}, proposalApprovalMessage(approval)),
    ),
    proposalConcepts(artifact, approval),
    artifact.selected_concept?.rationale ? el("section", { class: "artifact-section" },
      el("h4", {}, proposalSelectionState(approval, recordedSelection, "Recommendation rationale · pending", "Approved concept rationale", "concept rationale")),
      el("p", { class: "artifact-full-text" }, String(artifact.selected_concept.rationale)),
      textList("Requested modifications", artifact.selected_concept.modifications),
    ) : null,
    runtimeDetails(artifact, approval),
    ...proposalSupportingDetails(artifact, approval),
  ].filter(Boolean);
}

function decisionRevisionGroups(decisions) {
  const latest = new Map();
  decisions.forEach((decision, index) => {
    if (!decision || typeof decision !== "object") return;
    const key = `${decision.category || "decision"}::${decision.subject || ""}`;
    latest.set(key, index);
  });
  const current = [];
  const history = [];
  decisions.forEach((decision, index) => {
    if (!decision || typeof decision !== "object") return;
    const key = `${decision.category || "decision"}::${decision.subject || ""}`;
    const entry = { decision, index };
    if (latest.get(key) === index) current.push(entry);
    else history.push(entry);
  });
  return { current, history };
}

function fullDecisionLogContent(artifact) {
  const decisions = Array.isArray(artifact.decisions) ? artifact.decisions : [];
  const groups = decisionRevisionGroups(decisions);
  const renderDecision = ({ decision, index }, superseded) => {
    const state = decisionState(decision);
    const options = (decision.options_considered || []).map((option) => {
      if (!option || typeof option !== "object") return null;
      const selected = String(option.option_id ?? option.label) === String(decision.selected);
      return el("li", { class: selected ? "selected" : "" },
        el("div", { class: "approval-item-title" },
          el("h5", {}, String(option.label || option.option_id || "Option")),
          selected ? el("span", { class: `approval-state ${state.key}` }, state.label) : null,
        ),
        labeledText("Rationale", option.reason),
        labeledText("Rejected because", option.rejected_because),
        option.score != null ? reviewFacts([reviewFact("score", String(option.score))]) : null,
      );
    }).filter(Boolean);
    const details = el("div", { class: "decision-card-details" },
      labeledText("Full decision reason", decision.reason),
      reviewFacts([
        reviewFact("stage", decision.stage ? humanize(decision.stage) : null),
        reviewFact("confidence", decision.confidence != null ? String(decision.confidence) : null),
        reviewFact("history", superseded ? "Superseded by a later entry" : null),
      ]),
    );
    return el("li", { class: "approval-decision", "data-decision-id": decision.decision_id || null, "data-decision-index": index },
      el("div", { class: "approval-item-title" },
        el("div", {},
          el("span", { class: "artifact-decision-category" }, humanize(decision.category || "decision")),
          el("h4", {}, String(decision.subject || "Decision")),
        ),
        el("span", { class: `approval-state approval-decision-state ${state.key}` }, state.label),
      ),
      el("p", { class: "artifact-decision-selection" },
        el("span", {}, state.key === "pending" ? "Selection" : "Selected label"),
        el("strong", {}, decisionSelectedLabel(decision)),
      ),
      el("p", { class: "artifact-decision-reason" }, shortText(decision.reason, 180)),
      detailGroup(`Options and rationale (${options.length})`, [el("ul", { class: "artifact-options" }, options)]),
      detailGroup("Decision details", [details]),
    );
  };
  const currentRows = groups.current.map((entry) => renderDecision(entry, false));
  const historyRows = groups.history.map((entry) => renderDecision(entry, true));
  const total = currentRows.length + historyRows.length;
  if (!total) return [el("p", { class: "hint" }, "No saved decisions are present in this decision log.")];
  return [el("section", { class: "artifact-section decision-log-section" },
    el("h4", {}, `Saved decisions (${total})`),
    el("p", { class: "artifact-section-intro" }, "Current decisions are shown first. Pending means no selection is recorded; Selected records the current choice without creating a stage approval gate. Open a card for options and details."),
    el("ol", { class: "approval-decisions current-decisions" }, currentRows),
    historyRows.length ? el("details", { class: "artifact-disclosure decision-history" },
      el("summary", {}, `Earlier decision revisions (${historyRows.length})`),
      el("ol", { class: "approval-decisions decision-history-list" }, historyRows),
    ) : null,
  )];
}

function renderDrawer(s) {
  if (!selectedStage) return null;
  const st = s.stages.find((x) => x.name === selectedStage);
  if (!st) return null;

  const body = el("div", { class: "drawer-body" });

  if (automaticRecovery(st, s)) {
    body.append(el("p", { class: "board-guidance", role: "status" },
      "This OpenMontage Studio stage is automatic. Its checkpoint is awaiting review after an advanced Apply, but there is no human approval route. Ask the agent to verify the artifact and restore the automatic checkpoint before continuing."));
  } else if (sourceOnlyNarration(st, s)) {
    body.append(el("p", { class: "board-guidance" }, "Source-only film: narration was explicitly not selected. Continue at the next applicable production stage."));
  }

  if (st.review) {
    const metrics = reviewMetrics(st.review);
    const summary = reviewSummaryText(st.review);
    body.append(el("div", { class: "findings", style: "margin-bottom:12px" },
      el("span", { class: `f ${metrics.critical ? "crit" : ""}` }, `${metrics.critical} critical`),
      el("span", { class: `f ${metrics.suggestions ? "sugg" : ""}` }, `${metrics.suggestions} suggestions`),
      el("span", { class: "f" }, `${metrics.nitpicks} nitpicks`),
      summary ? el("span", { style: "font-size:calc(11.5px * var(--fs-scale));color:var(--text-2);margin-left:8px" }, summary) : null,
    ));
  }

  const names = artifactNamesForStage(st);
  const hasDecisionLog = Boolean(s.artifacts.decision_log && names.includes("decision_log"));
  if (hasDecisionLog) body.classList.add("drawer-scroll-region");
  let shown = false;
  for (const name of names) {
    const artifact = s.artifacts[name];
    if (!artifact) continue;
    shown = true;
    const fullReview = name === "proposal_packet" || name === "decision_log";
    const summary = fullReview
      ? name === "proposal_packet" ? fullProposalContent(artifact, st, s.pipeline?.pipeline_type) : fullDecisionLogContent(artifact)
      : artifactReviewContent(name, artifact, st, s.pipeline?.pipeline_type);
    body.append(
      el("section", { class: "drawer-artifact", "data-artifact": name },
        el("div", { class: "d-cat artifact-kicker" }, humanize(name)),
        el("div", { class: "drawer-artifact-summary" },
          el("h3", {}, artifactReviewTitle(name, artifact, s)),
          ...summary)),
    );
  }
  if (!shown) {
    body.append(el("div", { class: "hint" },
      st.status === "pending" ? "This stage hasn't run yet." : "No canonical artifact found on disk for this stage."));
  }
  const studioLink = shown && s.pipeline?.pipeline_type === "openmontage-studio"
    ? el("a", { class: "chip drawer-studio-link", href: `/studio/${encodedProjectId}` }, needsHumanReview(st, s) ? "Review in Studio" : "Open in Studio")
    : null;
  if (studioLink && !hasDecisionLog) body.append(studioLink);

  const drawerId = `stage-drawer-${st.name.replace(/[^a-zA-Z0-9_-]/g, "-")}`;
  return el("section", { class: `drawer${hasDecisionLog ? " drawer-wide" : ""}`, id: drawerId, role: "region", "aria-labelledby": `${drawerId}-title`, tabindex: "-1" },
    el("div", { class: "drawer-head" },
      el("h2", { id: `${drawerId}-title` }, `${humanize(st.name)} — ${humanize(st.status)}`),
      st.gate_skipped ? el("span", { class: "gate-chip" }, "⚑ GATE SKIPPED") : null,
      st.versions > 1 ? el("span", { class: "ver-chip" }, `v${st.versions}`) : null,
      st.timestamp ? el("span", { class: "meta drawer-timestamp" }, st.timestamp) : null,
      el("button", { class: "drawer-close", type: "button", onclick: () => toggleDrawer(st.name), "aria-label": `Close ${humanize(st.name)} drawer` }, "Close"),
    ),
    body,
    studioLink && hasDecisionLog ? el("div", { class: "drawer-actions" }, studioLink) : null,
  );
}

// ---------------------------------------------------------------------------
// script card
// ---------------------------------------------------------------------------

function scriptSections(script, limit) {
  const sections = script.sections || [];
  const shown = limit ? sections.slice(0, limit) : sections;
  const nodes = [];
  for (const sec of shown) {
    nodes.push(el("div", { class: "sp-slug" },
      `${(sec.id || "").toUpperCase()} — ${sec.label || "Section"} `,
      el("span", { class: "tc" }, `${fmtDuration(sec.start_seconds)} – ${fmtDuration(sec.end_seconds)}`)));
    if (sec.text) nodes.push(el("div", { class: "sp-action" }, sec.text));
    if (sec.speaker_directions) nodes.push(el("div", { class: "sp-paren" }, `(${sec.speaker_directions})`));
    const cues = sec.enhancement_cues || [];
    if (cues.length) {
      nodes.push(el("div", { style: "margin-left:42px" },
        cues.map((c) => el("span", { class: "sp-cue" }, `▸ ${c.type} · ${String(c.description || "").slice(0, 60)}`))));
    }
  }
  if (limit && sections.length > limit) {
    nodes.push(el("div", { class: "sp-fade" }, `… ${sections.length - limit} more sections`));
  }
  return nodes;
}

function renderNarrationStudioEntry(s, scriptStage) {
  if (s.pipeline?.pipeline_type !== "openmontage-studio" || !scriptStage
    || !verifiedStageApproval(scriptStage, s.pipeline.pipeline_type)
    || s.stages.some((stage) => sourceOnlyNarration(stage, s))) return null;
  const narrationStage = s.stages.find((stage) => stage.name === "narration_lines");
  const workbenchReady = Boolean(s.artifacts.narration_lines || narrationStage?.status === "in_progress"
    || needsHumanReview(narrationStage, s));
  return el("section", {
    class: "narration-studio-entry",
    "data-narration-studio-entry": "true",
    "aria-labelledby": "narration-studio-entry-title",
  },
    el("div", {},
      el("div", { class: "approval-eyebrow" }, "SCRIPT APPROVED · NEXT STEP"),
      el("h2", { id: "narration-studio-entry-title" }, "Set up production narration"),
      el("p", {}, workbenchReady
        ? "Continue in the project Studio at Narration to prepare, review, and produce narration lines."
        : "Open the project Studio at Narration to choose production narration or continue source-only. The script approval remains unchanged."),
    ),
    el("a", {
      class: "narration-studio-entry-action",
      href: `/studio/${encodedProjectId}#narration`,
    }, workbenchReady ? "OPEN NARRATION STUDIO →" : "OPEN NARRATION SETUP →"),
  );
}

function renderScriptCard(s) {
  const script = s.artifacts.script;
  if (!script) return null;
  const scriptStage = s.stages.find((x) => x.name === "script");
  const status = scriptStage ? scriptStage.status : "unknown";
  const stamp = status === "completed" && scriptStage
    ? verifiedStageApproval(scriptStage, s.pipeline?.pipeline_type)
      ? el("span", { class: "script-status script-approved" }, "APPROVED")
      : el("span", { class: "script-status script-pending" }, "COMPLETE · RECEIPT REQUIRED")
    : status === "completed"
      ? el("span", { class: "script-status script-approved" }, "COMPLETE")
    : status === "awaiting_human"
      ? el("span", { class: "script-status script-pending" }, "PENDING APPROVAL")
      : status === "in_progress"
        ? el("span", { class: "script-status script-draft" }, "DRAFTING")
        : null;

  const card = el("div", { class: "script-card script-preview", title: "Click to expand full script", onclick: openScriptModal },
    stamp,
    el("div", { class: "sp-title" }, script.title || s.title),
    el("div", { class: "sp-meta" },
      `script · ${fmtDuration(script.total_duration_seconds)} · ${(script.sections || []).length} sections`),
    ...scriptSections(script, 4),
    el("span", { class: "sp-expand" }, "⤢ EXPAND SCRIPT"),
  );
  return card;
}

function humanize(value) {
  return String(value || "artifact").replaceAll("_", " ");
}

function shortText(value, limit = 180) {
  const text = String(value || "").trim();
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}

function reviewFact(label, value) {
  if (value == null || value === "") return null;
  return el("div", { class: "approval-fact" },
    el("span", {}, label),
    el("b", {}, value),
  );
}

function reviewFacts(items) {
  const facts = items.filter(Boolean);
  return facts.length ? el("div", { class: "approval-facts" }, facts) : null;
}

function titledItems(items, selectedId = null) {
  const rows = (items || []).slice(0, 4).map((item, index) => {
    if (item == null) return null;
    if (typeof item !== "object") {
      return el("li", {}, shortText(item));
    }
    const id = item.id || item.concept_id || item.option_id;
    const title = item.title || item.name || item.display_name || item.label || id || item.path || item.platform || item.description || `Item ${index + 1}`;
    const detail = item.hook || item.why_this_works || item.summary || item.description || item.silhouette_notes;
    return el("li", { class: id && id === selectedId ? "selected" : "" },
      el("div", { class: "approval-item-title" }, shortText(title, 100),
        id && id === selectedId ? el("span", { class: "approval-selected" }, "SELECTED") : null),
      detail && detail !== title ? el("p", {}, shortText(detail)) : null,
    );
  }).filter(Boolean);
  return rows.length ? el("ul", { class: "approval-items" }, rows) : null;
}

function genericArtifactSummary(artifact) {
  const facts = [];
  const items = [];
  for (const [key, value] of Object.entries(artifact || {})) {
    if (["version", "decision_log_ref"].includes(key)) continue;
    if (["string", "number", "boolean"].includes(typeof value)) {
      facts.push(reviewFact(humanize(key), shortText(value, 90)));
    } else if (Array.isArray(value)) {
      facts.push(reviewFact(humanize(key), `${value.length} item${value.length === 1 ? "" : "s"}`));
      if (!items.length && value.length) items.push(titledItems(value));
    }
    if (facts.length >= 6) break;
  }
  return [reviewFacts(facts), ...items].filter(Boolean);
}

function artifactReviewContent(name, artifact, stage = null, pipelineType = "openmontage-studio") {
  if (name === "brief") {
    return [
      artifact.hook ? el("p", { class: "approval-lead" }, artifact.hook) : null,
      reviewFacts([
        reviewFact("platform", artifact.target_platform),
        reviewFact("duration", artifact.target_duration_seconds != null ? fmtDuration(artifact.target_duration_seconds) : null),
        reviewFact("tone", artifact.tone),
        reviewFact("style", artifact.style),
      ]),
      titledItems(artifact.key_points),
    ].filter(Boolean);
  }
  if (name === "proposal_packet") {
    const selected = artifact.selected_concept?.concept_id;
    const selectedConcept = (artifact.concept_options || []).find((concept) => String(concept.id) === String(selected));
    const plan = artifact.production_plan || {};
    const cost = artifact.cost_estimate || {};
    const runtimeReview = artifact.metadata?.runtime_review || {};
    const runtime = plan.render_runtime || runtimeReview.approved_runtime;
    const candidate = runtimeReview.candidate_runtime;
    const approval = proposalApprovalState(artifact, stage, pipelineType);
    const recordedConceptSelection = proposalConceptSelection(artifact);
    const recordedRuntimeSelection = proposalRuntimeSelection(artifact);
    return [
      el("div", { class: `approval-proposal-state ${approval.approved ? "approved" : "pending"}`, role: "status" },
        el("strong", {}, approval.label),
        el("span", {}, proposalApprovalMessage(approval)),
      ),
      reviewFacts([
        reviewFact("runtime", runtime
          ? proposalSelectionState(approval, recordedRuntimeSelection, `${humanize(runtime)} · recommended, pending`, humanize(runtime), humanize(runtime))
          : candidate ? proposalSelectionState(approval, recordedRuntimeSelection, `${humanize(candidate)} · recommended, pending`, humanize(candidate), humanize(candidate)) : "Pending selection"),
        reviewFact("composition", plan.composition_mode ? humanize(plan.composition_mode) : null),
        reviewFact("pipeline", plan.pipeline ? humanize(plan.pipeline) : null),
        reviewFact("estimated cost", cost.total_estimated_usd != null ? fmtMoney(cost.total_estimated_usd) : null),
        reviewFact("concepts", Array.isArray(artifact.concept_options) ? artifact.concept_options.length : null),
      ]),
      selectedConcept ? el("div", { class: "approval-recommended-concept" },
        el("span", { class: `approval-state ${approval.approved ? "approved" : "pending"}` }, proposalSelectionState(approval, recordedConceptSelection, "Recommended · pending", "Approved concept")),
        el("h3", {}, String(selectedConcept.title || selectedConcept.name || selected)),
        selectedConcept.hook ? el("p", {}, String(selectedConcept.hook)) : null,
      ) : null,
      artifact.selected_concept?.rationale
        ? el("p", { class: "approval-rationale approval-full-rationale" },
          el("b", {}, proposalSelectionState(approval, recordedConceptSelection, "RECOMMENDATION RATIONALE · PENDING  ", "APPROVED CONCEPT RATIONALE  ", "CONCEPT RATIONALE")), String(artifact.selected_concept.rationale))
        : null,
    ].filter(Boolean);
  }
  if (name === "research_brief") {
    return [
      artifact.topic ? el("p", { class: "approval-lead" }, artifact.topic) : null,
      reviewFacts([
        reviewFact("sources", Array.isArray(artifact.sources) ? artifact.sources.length : null),
        reviewFact("data points", Array.isArray(artifact.data_points) ? artifact.data_points.length : null),
        reviewFact("angles", Array.isArray(artifact.angles_discovered) ? artifact.angles_discovered.length : null),
      ]),
      titledItems(artifact.angles_discovered),
    ].filter(Boolean);
  }
  if (name === "script") {
    const first = (artifact.sections || [])[0];
    return [
      reviewFacts([
        reviewFact("duration", fmtDuration(artifact.total_duration_seconds)),
        reviewFact("sections", (artifact.sections || []).length),
      ]),
      first && first.text ? el("p", { class: "approval-lead" }, shortText(first.text, 220)) : null,
      el("p", { class: "approval-guidance" }, "The complete script preview is shown directly below."),
    ].filter(Boolean);
  }
  if (name === "scene_plan") {
    const scenes = artifact.scenes || [];
    const end = scenes.reduce((max, scene) => Math.max(max, Number(scene.end_seconds) || 0), 0);
    return [
      reviewFacts([
        reviewFact("scenes", scenes.length),
        reviewFact("duration", end ? fmtDuration(end) : null),
      ]),
      titledItems(scenes),
      el("p", { class: "approval-guidance" }, "Review timing and shot coverage in the storyboard below."),
    ].filter(Boolean);
  }
  if (name === "asset_manifest") {
    const assets = artifact.assets || [];
    const types = [...new Set(assets.map((asset) => asset.type).filter(Boolean))];
    return [
      reviewFacts([
        reviewFact("assets", assets.length),
        reviewFact("types", types.join(", ")),
        reviewFact("generation cost", artifact.total_cost_usd != null ? fmtMoney(artifact.total_cost_usd) : null),
      ]),
      titledItems(assets),
      el("p", { class: "approval-guidance" }, "Inspect every generated take in the filmstrip below before approving compose."),
    ].filter(Boolean);
  }
  if (name === "edit_decisions") {
    return [
      reviewFacts([
        reviewFact("cuts", Array.isArray(artifact.cuts) ? artifact.cuts.length : null),
        reviewFact("runtime", artifact.render_runtime || (artifact.metadata || {}).render_runtime),
      ]),
      titledItems(artifact.cuts),
    ].filter(Boolean);
  }
  if (name === "render_report") {
    return [
      reviewFacts([
        reviewFact("outputs", Array.isArray(artifact.outputs) ? artifact.outputs.length : null),
        reviewFact("duration", artifact.duration_seconds != null ? fmtDuration(artifact.duration_seconds) : null),
      ]),
      titledItems(artifact.outputs),
    ].filter(Boolean);
  }
  if (name === "publish_log") {
    return [
      reviewFacts([reviewFact("destinations", Array.isArray(artifact.entries) ? artifact.entries.length : null)]),
      titledItems((artifact.entries || []).map((entry) => ({
        title: entry.platform || entry.destination || "Publish destination",
        description: [entry.status, entry.url].filter(Boolean).join(" · "),
      }))),
    ].filter(Boolean);
  }
  return genericArtifactSummary(artifact);
}

function artifactReviewTitle(name, artifact, s) {
  if (name === "proposal_packet") {
    const selected = (artifact.selected_concept || {}).concept_id;
    const concept = (artifact.concept_options || []).find((item) => item.id === selected);
    return (concept && concept.title) || "Production proposal";
  }
  if (name === "research_brief") return artifact.topic || "Research brief";
  if (name === "scene_plan") return "Scene plan";
  if (name === "asset_manifest") return "Generated assets";
  if (name === "edit_decisions") return "Edit decisions";
  if (name === "render_report") return "Render report";
  if (name === "publish_log") return "Publish plan";
  return artifact.title || artifact.name || s.title;
}

function proposalPrompt(s) {
  const id = String(s.project_id || projectId).replace(/[^a-zA-Z0-9._-]/g, "-") || "project";
  const step = s.stages.find((stage) => stage.name === "research")?.partial_progress?.step;
  const runtimeNote = step && /render[- ]runtime/i.test(step)
    ? " Project notes say the proposal is waiting for a render runtime choice; check the current project state and available runtimes before recommending one."
    : " Check which render runtimes are available before making a recommendation.";
  return `/openmontage-video Resume project ${id} at the proposal stage, using the existing research brief and research. Do not repeat completed research. Prepare the editable proposal and present both Remotion and HyperFrames when available, with tradeoffs and a recommendation when no runtime is decided; record the person's explicit runtime choice in the canonical proposal.${runtimeNote} Proposal is ungated: complete its quality checks without an approval receipt, then continue at Script. Do not run paid actions before their exact plans are validated.`;
}

async function copyProposalPrompt(button, status, prompt, disclosure) {
  const text = prompt.value;
  try {
    if (!navigator.clipboard?.writeText) throw new Error("Clipboard unavailable");
    await navigator.clipboard.writeText(text);
    button.textContent = "Copied";
    status.textContent = "Proposal prompt copied. Paste it into Kilo chat.";
    status.dataset.state = "success";
  } catch {
    button.textContent = "Copy proposal prompt";
    disclosure.open = true;
    status.textContent = "Copy failed. The prompt is open below. Select the text and copy it manually.";
    status.dataset.state = "error";
    prompt.focus();
    prompt.select();
  }
}

function researchCount(label, value) {
  return el("div", { class: "research-count" },
    el("strong", {}, String(value)),
    el("span", {}, `${value === 1 ? label.replace(/s$/, "") : label}`),
  );
}

function researchItems(title, items, detailKey) {
  const rows = (Array.isArray(items) ? items : []).map((item, index) => {
    const value = item && typeof item === "object" ? item : { title: String(item || "") };
    const heading = value.name || value.title || value.claim || value.angle || `Item ${index + 1}`;
    const detail = value[detailKey] || value.hook || value.description || value.summary || value.used_for || value.source_name || "";
    return el("li", {},
      el("h3", {}, String(heading)),
      detail && detail !== heading ? el("p", {}, String(detail)) : null,
    );
  });
  if (!rows.length) return null;
  return el("details", { class: "research-disclosure" },
    el("summary", {}, `${title} (${rows.length})`),
    el("ul", { class: "research-detail-list" }, rows),
  );
}

function proposalState(s, stage) {
  if (!stage) return null;
  const label = humanize(stage.name);
  const title = `${label.charAt(0).toUpperCase()}${label.slice(1)} ${stage.status === "failed" ? "needs attention" : "in progress"}`;
  const description = stage.status === "failed"
    ? `The ${humanize(stage.name)} stage did not complete. Ask the agent to review the recorded error and resume this project without repeating completed work.`
    : `The agent is working on ${humanize(stage.name)}. No handoff is needed while this stage is active.`;
  return el("section", { class: `proposal-state${stage.status === "failed" ? " failed" : ""}`, role: "status" },
    el("h2", {}, title),
    el("p", {}, description),
    stage.status === "failed" && stage.error ? el("p", { class: "proposal-state-detail" }, String(stage.error)) : null,
    el("a", { class: "research-secondary-action", href: `/studio/${encodedProjectId}` }, "Open Studio"),
  );
}

function renderResearchLanding(s) {
  if (selectedStage || replay || s.pipeline?.pipeline_type !== "openmontage-studio") return null;
  const research = s.stages.find((stage) => stage.name === "research");
  const proposal = s.stages.find((stage) => stage.name === "proposal");
  const brief = s.artifacts.research_brief;
  if (!research || research.status !== "completed" || !proposal || !brief) return null;

  const proposalIndex = s.stages.indexOf(proposal);
  const laterStages = s.stages.slice(proposalIndex + 1).filter((stage) => !sourceOnlyNarration(stage, s));
  if (s.stages.some((stage) => needsHumanReview(stage, s) || automaticRecovery(stage, s))) return null;
  const laterStage = laterStages.find((stage) => ["in_progress", "failed"].includes(stage.status));
  if (laterStage) return proposalState(s, laterStage);
  if (proposal.status === "in_progress" || proposal.status === "failed") return proposalState(s, proposal);
  if (needsHumanReview(proposal, s) || automaticRecovery(proposal, s)) return null;
  if (proposal.status === "completed") {
    if (laterStages.some((stage) => stage.status !== "pending")) return null;
    return el("section", { class: "proposal-state", role: "status" },
      el("h2", {}, "Proposal complete"),
      el("p", {}, "The proposal checkpoint is complete and ungated. Continue in the same Kilo conversation when you are ready to prepare the Script; no approval receipt or earlier handoff is needed."),
      el("a", { class: "research-secondary-action", href: `/studio/${encodedProjectId}` }, "Open Studio"),
    );
  }
  if (proposal.status !== "pending" || needsHumanReview(proposal, s) || automaticRecovery(proposal, s)
    || laterStages.some((stage) => stage.status !== "pending" || needsHumanReview(stage, s) || automaticRecovery(stage, s))) return null;

  const angles = Array.isArray(brief.angles_discovered) ? brief.angles_discovered : [];
  const facts = Array.isArray(brief.data_points) ? brief.data_points : [];
  const sources = Array.isArray(brief.sources) ? brief.sources : [];
  const promptText = proposalPrompt(s);
  const copyStatus = el("p", { class: "research-copy-status", role: "status", "aria-live": "polite" });
  const prompt = el("textarea", {
    id: "research-proposal-prompt",
    class: "research-prompt", readonly: "", rows: "7",
    "aria-label": "Proposal prompt for Kilo chat", spellcheck: "false",
  });
  prompt.value = promptText;
  const copyButton = el("button", {
    class: "research-primary-action", type: "button",
  }, "Copy proposal prompt");
  const promptDisclosure = el("details", { class: "research-prompt-disclosure" },
    el("summary", {}, "Show prompt"),
    el("label", { class: "research-prompt-label", for: "research-proposal-prompt" }, "Proposal prompt"),
    prompt,
  );
  copyButton.addEventListener("click", () => copyProposalPrompt(copyButton, copyStatus, prompt, promptDisclosure));
  const summary = typeof brief.research_summary === "string" ? brief.research_summary.trim() : "";

  return el("section", { class: "research-landing", "aria-labelledby": "research-complete-title" },
    el("div", { class: "research-heading" },
      el("h2", { id: "research-complete-title" }, "Research complete"),
      el("div", { class: "research-counts", "aria-label": "Research contents" },
        researchCount("data points", facts.length),
        researchCount("story angles", angles.length),
        researchCount("sources", sources.length),
      ),
    ),
    el("div", { class: "research-layout" },
      el("div", { class: "research-next" },
        el("h2", {}, "Next: prepare the proposal"),
        copyButton,
        copyStatus,
        el("p", {}, "Paste it into the same Kilo conversation to prepare the editable proposal from existing research, complete it without an approval gate, then continue at Script."),
        promptDisclosure,
        el("a", { class: "research-secondary-action", href: `/studio/${encodedProjectId}` }, "Open Studio"),
      ),
      el("div", { class: "research-evidence" },
        el("details", { class: "research-disclosure research-summary-disclosure" },
          el("summary", {}, "Read research summary"),
          el("p", { class: "research-summary" }, summary || "The research brief is ready. Open the supporting detail to review the collected evidence before preparing the proposal."),
        ),
        angles.length ? el("div", { class: "research-angles" },
          el("h3", {}, "Story angles"),
          el("ul", {}, angles.slice(0, 4).map((angle, index) => {
            const item = angle && typeof angle === "object" ? angle : { name: String(angle) };
            return el("li", {},
              el("h4", {}, item.name || item.title || `Story angle ${index + 1}`),
              item.hook || item.description ? el("p", {}, item.hook || item.description) : null,
            );
          })),
        ) : null,
        researchItems("Supporting facts", facts, "claim"),
        researchItems("Sources", sources, "used_for"),
        research.partial_progress?.step ? el("details", { class: "research-disclosure" },
          el("summary", {}, "Project notes"),
          el("p", {}, String(research.partial_progress.step)),
        ) : null,
        research.review ? el("details", { class: "research-disclosure" },
          el("summary", {}, "Research review"),
          el("p", {}, reviewSummaryText(research.review) || "Research review recorded."),
        ) : null,
      ),
    ),
  );
}

function renderApprovalReview(s) {
  const recovery = s.stages.find((stage) => automaticRecovery(stage, s));
  if (recovery) {
    return el("section", { class: "approval-review board-recovery", "data-stage": recovery.name },
      el("div", { class: "approval-review-head" },
        el("div", {},
          el("h2", {}, `${humanize(recovery.name)} needs agent recovery`),
          el("p", {}, "This stage is automatic. Its checkpoint is awaiting review, but Studio has no approval route for it.")),
        el("a", { class: "chip", href: `/studio/${encodedProjectId}` }, "OPEN STUDIO →")),
      el("div", { class: "approval-review-foot" },
        el("span", {}, "Next step: ask the agent to verify the exact artifact and restore the automatic checkpoint, then continue production."),
        el("button", { type: "button", "data-drawer-open": recovery.name, onclick: () => toggleDrawer(recovery.name) }, "OPEN FULL ARTIFACT")));
  }
  const awaiting = s.stages.find((item) => needsHumanReview(item, s));
  if (!awaiting) return null;

  const names = artifactNamesForStage(awaiting);
  const entries = names
    .filter((name) => name !== "decision_log")
    .map((name) => [name, s.artifacts[name]])
    .filter(([, artifact]) => artifact && typeof artifact === "object");
  const nextStage = nextApplicableStage(s, awaiting.name);
  const review = awaiting.review || {};
  const reviewSummary = reviewSummaryText(review);
  const studioPipeline = s.pipeline?.pipeline_type === "openmontage-studio";

  const artifacts = entries.map(([name, artifact]) => el("article", {
    class: "approval-artifact",
    "data-artifact": name,
  },
    el("div", { class: "approval-artifact-kicker" }, humanize(name)),
    el("h2", {}, artifactReviewTitle(name, artifact, s)),
    ...artifactReviewContent(name, artifact, awaiting, s.pipeline?.pipeline_type),
  ));

  if (!artifacts.length) {
    artifacts.push(el("div", { class: "approval-missing", role: "alert" },
      el("b", {}, "Nothing reviewable was found. "),
      names.length
        ? `The ${awaiting.name} checkpoint declares ${names.map(humanize).join(", ")}, but Backlot could not load it.`
        : `The ${awaiting.name} checkpoint does not declare an artifact.`,
    ));
  }

  return el("section", { class: "approval-review", "data-stage": awaiting.name },
    el("div", { class: "approval-review-head" },
      el("div", {},
        el("div", { class: "approval-eyebrow" }, "REVIEW GATE"),
        el("h2", {}, `${humanize(awaiting.name)} is ready for your review`),
        el("p", {}, studioPipeline
          ? "Review the artifact here, then open Studio to record your Script or Compose decision."
          : "Review the artifact here, then reply in chat or open Studio to record the decision."),
      ),
      el("div", { class: "approval-review-actions" },
        el("span", { class: "approval-status" }, "PENDING APPROVAL"),
        el("a", { class: "chip", href: `/studio/${encodedProjectId}` }, "OPEN STUDIO →")),
    ),
    reviewSummary ? el("div", { class: "approval-review-note" },
      el("b", {}, "SELF-REVIEW  "), shortText(reviewSummary, 260)) : null,
    el("div", { class: "approval-artifacts" }, artifacts),
    el("div", { class: "approval-review-foot" },
      el("span", {}, nextStage
        ? `After approval, continue at ${humanize(nextStage.name)}.${s.stages.some((stage) => sourceOnlyNarration(stage, s)) ? " Source-only narration is skipped." : ""}`
        : "This is the final approval gate."),
      el("button", { type: "button", "data-drawer-open": awaiting.name, onclick: () => toggleDrawer(awaiting.name) }, "OPEN FULL ARTIFACT"),
    ),
  );
}

function openScriptModal() {
  const script = state && state.artifacts.script;
  if (!script) return;
  modal.innerHTML = "";
  modal.append(
    el("span", { class: "modal-close", onclick: closeModal }, "ESC · CLOSE"),
    el("div", { class: "modal-page" },
      el("div", { class: "script-card", style: "cursor:default" },
        el("div", { class: "sp-title" }, script.title || state.title),
        el("div", { class: "sp-meta" },
          `script · ${fmtDuration(script.total_duration_seconds)} · ${(script.sections || []).length} sections`),
        ...scriptSections(script, 0),
        el("div", { class: "sp-fade" }, "END"),
      )),
  );
  modal.classList.add("open");
}

function openNarrModal(card) {
  modal.innerHTML = "";
  const meta = [sceneLabel(card.id), card.section_label, fmtDuration(card.duration_seconds)]
    .filter(Boolean).join(" · ");
  modal.append(
    el("span", { class: "modal-close", onclick: closeModal }, "ESC · CLOSE"),
    el("div", { class: "modal-page" },
      el("div", { class: "script-card", style: "cursor:default" },
        el("div", { class: "sp-meta" }, meta),
        card.narration ? el("div", { class: "sp-action", style: "margin-left:0" }, card.narration) : null,
        card.shot_intent ? el("div", { class: "sp-paren", style: "margin-left:0" }, `Intent — ${card.shot_intent}`) : null,
        card.description ? el("div", { class: "sp-paren", style: "margin-left:0" }, card.description) : null,
      )),
  );
  modal.classList.add("open");
}

function closeModal() { modal.classList.remove("open"); }
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  const modalOpen = modal.classList.contains("open");
  closeModal();
  if (!modalOpen && selectedStage) {
    e.preventDefault();
    toggleDrawer(selectedStage);
  }
});
modal.addEventListener("click", (e) => { if (e.target === modal) closeModal(); });

// ---------------------------------------------------------------------------
// right rail: decisions, activity
// ---------------------------------------------------------------------------

function renderDecisions(s) {
  const log = s.artifacts.decision_log;
  const decisions = (log && log.decisions) || [];
  if (!decisions.length) return null;
  const groups = decisionRevisionGroups(decisions);
  const body = el("div", { class: "panel-body decision-rail-body" });
  const renderDecision = ({ decision, index }, superseded) => {
    const state = decisionState(decision);
    const revised = groups.history.some((entry) => entry.decision.category === decision.category && entry.decision.subject === decision.subject);
    const options = (decision.options_considered || []).filter((option) => option && typeof option === "object");
    return el("details", { class: "decision decision-rail-card", "data-decision-id": decision.decision_id || null, "data-decision-index": index },
      el("summary", { class: "decision-rail-summary" },
        el("span", { class: "d-cat" }, humanize(decision.category || "decision"),
          revised && !superseded ? el("span", { class: "d-revised" }, " · revised") : null),
        el("span", { class: "d-pick" }, `${decision.subject || "Decision"} `, el("span", { class: "arrow" }, "→"), ` ${decisionSelectedLabel(decision)}`),
        el("span", { class: `approval-state ${state.key}` }, state.label),
        decision.reason ? el("span", { class: "d-why" }, shortText(decision.reason, 140)) : null,
      ),
      el("div", { class: "decision-rail-details" },
        decision.reason ? el("p", { class: "d-why" }, String(decision.reason)) : null,
        options.length ? el("ul", { class: "decision-rail-options" }, options.map((option) => {
          const selected = String(option.option_id ?? option.label) === String(decision.selected);
          return el("li", { class: selected ? "selected" : "" },
            el("strong", {}, String(option.label || option.option_id || "Option")),
            option.reason ? el("span", {}, String(option.reason)) : null,
            option.rejected_because ? el("span", {}, `Not selected: ${String(option.rejected_because)}`) : null,
          );
        })) : null,
        superseded ? el("p", { class: "d-alt" }, "Superseded by a later entry.") : null,
      ),
    );
  };
  const currentRows = groups.current.slice().sort((a, b) => b.index - a.index).map((entry) => renderDecision(entry, false));
  const historyRows = groups.history.slice().sort((a, b) => b.index - a.index).map((entry) => renderDecision(entry, true));
  body.append(...currentRows);
  if (historyRows.length) {
    body.append(el("details", { class: "decision-rail-history" },
      el("summary", {}, `Earlier revisions (${historyRows.length})`),
      el("div", { class: "decision-rail-history-list" }, historyRows),
    ));
  }
  return el("div", { class: "panel decision-rail-panel" },
    el("div", { class: "panel-head" },
      el("h2", {}, "Decisions"),
      el("span", { class: "meta" }, `${groups.current.length} current${groups.history.length ? ` · ${groups.history.length} earlier` : ""}`),
    ),
    body);
}

function renderActivity(s) {
  const events = s.events || [];
  if (!events.length) return null;
  const body = el("div", { class: "panel-body" });
  // A start is "running" only until a later finish/error for the same
  // tool+scene closes it — closed starts are dropped (the finish row tells
  // the story), unmatched starts render as live. Counted (not keyed-single)
  // so parallel runs of the same tool on the same scene stay visible.
  const open = new Map(); // key -> {count, ev}
  const rows = [];
  for (const ev of events) {
    const key = `${ev.tool}:${ev.scene_id || ""}`;
    if (ev.event === "start") {
      const slot = open.get(key) || { count: 0, ev };
      slot.count += 1;
      slot.ev = ev;
      open.set(key, slot);
    } else {
      const slot = open.get(key);
      if (slot) {
        slot.count -= 1;
        if (slot.count <= 0) open.delete(key);
      }
      rows.push(ev);
    }
  }
  for (const slot of open.values()) rows.push(slot.ev);
  rows.sort((a, b) => String(a.ts).localeCompare(String(b.ts)));
  for (const ev of rows.slice(-10).reverse()) {
    let statusEl;
    if (ev.event === "finish") {
      statusEl = el("span", { class: `status ${ev.success === false ? "err" : "ok"}` },
        `${ev.success === false ? "✕" : "✓"}${ev.duration_s != null ? ` ${ev.duration_s.toFixed ? ev.duration_s.toFixed(1) : ev.duration_s}s` : ""}${ev.cost_usd ? ` ${fmtMoney(ev.cost_usd)}` : ""}`);
    } else if (ev.event === "error") {
      statusEl = el("span", { class: "status err" }, "✕");
    } else {
      statusEl = el("span", { class: "status run" }, "● running");
    }
    body.append(el("div", { class: "act-row" },
      el("span", { class: "t" }, fmtClock(ev.ts)),
      el("span", { class: "tool" }, ev.tool || ""),
      el("span", { class: "target" }, ev.scene_id || ""),
      statusEl,
    ));
  }
  return el("div", { class: "panel" },
    el("div", { class: "panel-head" }, el("h2", {}, "Activity"), el("span", { class: "meta" }, "events.jsonl")),
    body);
}

// ---------------------------------------------------------------------------
// storyboard filmstrip
// ---------------------------------------------------------------------------

function sceneLabel(id) {
  // "sc4" → "SC 04", "scene-11" → "SC 11", anything else → uppercased id
  const m = String(id).match(/(\d+)\s*$/);
  if (m) return `SC ${m[1].padStart(2, "0")}`;
  return String(id).toUpperCase().slice(0, 10);
}

function sceneCard(s, card) {
  const dur = card.duration_seconds;
  const width = Math.max(132, Math.min(300, 70 + (dur || 3) * 26));
  const wrap = el("div", { class: "scene-card", style: `width:${width}px` });

  const slate = el("div", { class: "sc-slate" },
    el("span", { class: "num" }, sceneLabel(card.id)),
    card.takes.length > 1 ? el("span", { class: "take" }, `T${card.takes.length}`) : null,
    card.hero_moment ? el("span", { class: "hero" }, "★ HERO") : null,
    el("span", { class: "dur" }, fmtDuration(dur)),
  );
  wrap.append(slate);

  // visual slot
  let thumb;
  if (card.generating) {
    thumb = el("div", { class: "thumb generating" },
      el("div", { class: "shimmer" }),
      el("div", { class: "gen-label" },
        el("span", {}, "◉ GENERATING"),
        el("span", { class: "sub" }, card.generating_tool || "")));
  } else if (card.visual && card.visual.exists) {
    const v = card.visual;
    const badge = [v.model || v.source_tool, v.cost_usd != null ? fmtMoney(v.cost_usd) : null,
      v.quality_score != null ? `q ${v.quality_score}` : null].filter(Boolean).join(" · ");
    if (v.type === "video") {
      thumb = el("div", { class: "thumb approved" },
        el("video", { src: mediaURL(s.project_id, v.path), muted: "", preload: "metadata", playsinline: "" }),
        el("span", { class: "play" }, "▶"),
        badge ? el("span", { class: "badge" }, badge) : null);
      thumb.onclick = () => {
        const vid = thumb.querySelector("video");
        if (vid.paused) vid.play(); else vid.pause();
      };
    } else {
      const img = el("img", { src: thumbURL(s.project_id, v.path, 640), loading: "lazy", alt: "" });
      // A thumbnail that fails to load must never show a broken-image icon —
      // fall back to the shot spec in place (F: broken links).
      img.onerror = () => {
        const t = img.closest(".thumb");
        if (!t) return;
        t.className = "thumb spec";
        t.innerHTML = "";
        t.append(el("div", { class: "spec-in" },
          el("div", { class: "spec-desc" }, card.description || "asset unavailable"),
          el("div", { class: "spec-shot" }, [card.framing, card.movement].filter(Boolean).join(" · ").slice(0, 70))));
      };
      thumb = el("div", { class: "thumb approved" }, img,
        v.snapshot ? el("span", { class: "badge" }, "snapshot") : (badge ? el("span", { class: "badge" }, badge) : null));
    }
  } else if (card.type === "animation") {
    // Bespoke/atelier scene with no snapshot yet — name it as such rather
    // than "no asset yet" (the composition IS the asset).
    thumb = el("div", { class: "thumb spec bespoke" },
      el("div", { class: "spec-in" },
        el("span", { class: "bespoke-tag" }, "◆ BESPOKE"),
        el("div", { class: "spec-desc" }, card.description || ""),
        el("div", { class: "spec-shot" }, "hand-authored composition")));
  } else if (card.visual && !card.visual.exists) {
    thumb = el("div", { class: "thumb missing" },
      el("div", { class: "spec-in" },
        el("span", { class: "warn-ic" }, "⚑"),
        el("div", { class: "spec-desc" }, "asset in manifest, file missing"),
        el("div", { class: "spec-shot" }, card.visual.path || "")));
  } else if (card.type === "text_card") {
    thumb = el("div", { class: "thumb textcard" },
      el("div", { class: "tc-copy" }, (card.narration || card.description || "").slice(0, 48)));
  } else if (card.required_assets.length) {
    thumb = el("div", { class: "thumb missing" },
      el("div", { class: "spec-in" },
        el("span", { class: "warn-ic" }, "⚑"),
        el("div", { class: "spec-desc" }, "no asset yet"),
        el("div", { class: "spec-shot" }, (card.required_assets[0].description || "").slice(0, 60))));
  } else {
    thumb = el("div", { class: "thumb spec" },
      el("div", { class: "spec-in" },
        el("div", { class: "spec-desc" }, card.description || ""),
        el("div", { class: "spec-shot" }, [card.framing, card.movement].filter(Boolean).join(" · ").slice(0, 70))));
  }
  wrap.append(thumb);

  // shot language chips
  const sl = card.shot_language;
  if (sl) {
    wrap.append(el("div", { class: "shotchips", style: "display:flex;flex-wrap:wrap;gap:4px;padding:7px 2px 0" },
      [sl.shot_size, sl.camera_movement, sl.lens_mm ? `${sl.lens_mm}mm` : null, sl.lighting_key]
        .filter(Boolean)
        .map((t) => el("span", { style: "font-family:var(--mono);font-size:calc(8.5px * var(--fs-scale));letter-spacing:.04em;color:#62626c;border:1px solid #212129;border-radius:3px;padding:1px 5px" }, String(t).replaceAll("_", " ")))));
  }

  // takes drawer
  if (card.takes.length > 1) {
    const takes = el("div", { class: "takes" });
    card.takes.forEach((t, i) => {
      const isActive = card.visual && (
        t === card.visual
        || (t.path && t.path === card.visual.path)
        || (t.id && t.id === card.visual.id)
      );
      const tk = el("span", { class: `tk${isActive ? " active" : ""}`, title: `take ${i + 1}` });
      if (t.exists && t.type === "image") tk.append(el("img", { src: thumbURL(s.project_id, t.path, 320), loading: "lazy", alt: "" }));
      takes.append(tk);
    });
    takes.append(el("span", { class: "tk-label" }, `${card.takes.length} TAKES`));
    wrap.append(takes);
  }

  // narration + audio — clickable to read in full (F: narration text cut off)
  if (card.narration) {
    const long = card.narration.length > 90;
    wrap.append(el("div", {
      class: `narr${long ? " clip" : ""}`,
      title: "Click to read the full narration",
      onclick: () => openNarrModal(card),
    }, card.narration, long ? el("span", { class: "narr-more" }, "⤢") : null));
  } else if (card.shot_intent || card.description) {
    wrap.append(el("div", { class: "narr tc-note" }, (card.shot_intent || card.description || "").slice(0, 110)));
  }
  const narrAudio = card.audio.find((a) => a.exists && (a.type === "narration" || a.type === "audio"));
  if (narrAudio) {
    const wave = el("div", { class: "wave", style: "cursor:pointer", title: "Play narration" });
    waveBars(wave, card.id + narrAudio.path);
    wave.append(el("span", { class: "wv-time" }, narrAudio.duration_seconds ? fmtDuration(narrAudio.duration_seconds) : "♪"));
    wave.onclick = () => {
      player.src = mediaURL(s.project_id, narrAudio.path);
      player.play();
    };
    wrap.append(wave);
  }
  return wrap;
}

function renderStoryboard(s) {
  const board = s.storyboard;
  if (!board) return null;
  const strip = el("div", { class: "filmstrip" });
  for (const card of board.scenes) strip.append(sceneCard(s, card));
  return el("div", {},
    el("div", { class: "section-title" }, "Storyboard",
      el("span", { class: "meta" },
        `${board.scenes.length} scenes${board.total_duration_seconds ? ` · ${fmtDuration(board.total_duration_seconds)}` : ""} · card width ∝ duration`)),
    el("div", { class: "strip-outer" }, strip));
}

// ---------------------------------------------------------------------------
// renders + degraded media
// ---------------------------------------------------------------------------

function renderRenders(s) {
  const renders = s.media.renders;
  if (!renders.length) return null;
  if (activeRender >= renders.length) activeRender = 0;
  const current = renders[activeRender];
  // Full re-renders (every SSE refresh) must not reset an in-progress
  // watch: carry playback position/state over to the recreated element.
  const prev = document.querySelector(".render-hero video");
  const src = mediaURL(s.project_id, current.path);
  // preload="metadata" gives the element its intrinsic aspect ratio (and a
  // poster frame) before playback — without it a portrait 9:16 render sits
  // in a letterboxed 100%-wide black box that reads as landscape.
  const video = el("video", { src, controls: "", preload: "metadata" });
  // Click the frame to start playback (controls handle pause/scrub) — the
  // big player was inert to a click on the picture itself.
  video.addEventListener("click", () => { if (video.paused) video.play().catch(() => {}); });
  if (prev && prev.getAttribute("src") === src && (prev.currentTime > 0 || !prev.paused)) {
    const t = prev.currentTime;
    const wasPlaying = !prev.paused && !prev.ended;
    video.addEventListener("loadedmetadata", () => { video.currentTime = t; }, { once: true });
    video.setAttribute("preload", "metadata");
    if (wasPlaying) video.autoplay = true;
  }
  const versions = el("div", { class: "render-meta" },
    renders.map((r, i) => el("span", {
      class: `v${i === activeRender ? " active" : ""}`,
      onclick: () => { activeRender = i; render(); },
    }, `${r.path.split("/").pop()}${r.at_root ? " · root" : ""}`)),
    el("span", { style: "margin-left:auto" }, `${(current.size / 1048576).toFixed(1)} MB`),
  );
  return el("div", {},
    el("div", { class: "section-title" }, "Renders",
      el("span", { class: "meta" }, `${renders.length} version${renders.length === 1 ? "" : "s"}`)),
    el("div", { class: "render-hero" }, video),
    versions);
}

function renderFoundMedia(s) {
  // Degraded view: show discovered snapshots when there's no storyboard.
  if (s.storyboard || !s.media.snapshots.length) return null;
  const grid = el("div", { class: "found-grid" });
  for (const snap of s.media.snapshots.slice(0, 12)) {
    grid.append(el("div", { class: "thumb" },
      el("img", { src: thumbURL(s.project_id, snap.path, 640), loading: "lazy", alt: "" })));
  }
  return el("div", {},
    el("div", { class: "section-title" }, "What the watcher found",
      el("span", { class: "meta" }, "snapshots / verification frames")),
    grid);
}

function renderNoState(s) {
  if (s.has_pipeline_state) return null;
  return el("div", { class: "notice", style: "border-color:#2b2b33;background:var(--surface-2);color:var(--text-3)" },
    el("span", { style: "font-size:calc(15px * var(--fs-scale))" }, "◌"),
    el("span", {},
      el("b", { style: "color:var(--text-2)" }, "No pipeline state. "),
      "This project has no checkpoints — Backlot is showing what it found on disk. ",
      "Runs that follow the checkpoint protocol get the full board."));
}

function renderAwaitingNotice(s) {
  const awaiting = s.stages.find((x) => needsHumanReview(x, s));
  if (!awaiting) return null;
  if (s.pipeline?.pipeline_type === "openmontage-studio") return null;
  return el("div", { class: "notice" },
    el("span", { style: "font-size:calc(16px * var(--fs-scale))" }, "◈"),
    el("span", {},
      el("b", {}, `The ${humanize(awaiting.name)} stage is waiting for your review. `),
      "The agent is paused at this gate — approve or request changes ",
      el("a", { href: `/studio/${encodedProjectId}` }, "in Studio"), ", or reply ",
      el("b", {}, "in chat"), "."));
}

// ---------------------------------------------------------------------------
// replay — scrub a completed run from its timestamps
// ---------------------------------------------------------------------------

// Python writers emit tz-aware UTC isoformat, but treat tz-naive strings as
// UTC too — mixing local-parsed and UTC-parsed timestamps would skew replay
// ordering by the user's UTC offset.
const ts = (iso) => {
  if (!iso) return null;
  let s = String(iso);
  if (!/(Z|[+-]\d{2}:?\d{2})$/.test(s)) s += "Z";
  const t = Date.parse(s);
  return Number.isFinite(t) ? t : null;
};

function replayBounds(s) {
  const moments = [];
  for (const st of s.stages) {
    for (const h of st.history_entries || []) {
      const t = ts(h.timestamp);
      if (t) moments.push(t);
    }
  }
  for (const ev of s.events || []) {
    const t = ts(ev.ts);
    if (t) moments.push(t);
  }
  if (moments.length < 2) return null;
  return { t0: Math.min(...moments), t1: Math.max(...moments) };
}

function stateAt(s, T) {
  const view = structuredClone(s);
  for (const st of view.stages) {
    const past = (st.history_entries || []).filter((h) => ts(h.timestamp) != null && ts(h.timestamp) <= T);
    if (!past.length) {
      st.status = "pending"; st.review = null; st.timestamp = null;
      st.gate_skipped = false; st.partial_progress = null;
    } else {
      const cur = past[past.length - 1];
      st.status = cur.status || "pending";
      st.timestamp = cur.timestamp;
    }
  }
  view.events = (view.events || []).filter((ev) => ts(ev.ts) != null && ts(ev.ts) <= T);

  // Storyboard: visuals appear as their scene finishes (events) or when the
  // assets stage has completed as of T (legacy runs without events).
  if (view.storyboard) {
    const assetsStage = view.stages.find((x) => x.name === "assets");
    const assetsDone = assetsStage && assetsStage.status === "completed";
    const finished = new Set();
    const startedNow = new Map();
    for (const ev of view.events) {
      if (!ev.scene_id) continue;
      if (ev.event === "finish") { finished.add(ev.scene_id); startedNow.delete(ev.scene_id); }
      else if (ev.event === "start") startedNow.set(ev.scene_id, ev);
      else if (ev.event === "error") startedNow.delete(ev.scene_id);
    }
    const scenePlanStage = view.stages.find((x) => x.name === "scene_plan");
    const scenePlanDone = scenePlanStage && ["completed", "awaiting_human"].includes(scenePlanStage.status);
    if (!scenePlanDone) {
      view.storyboard = null;
    } else {
      for (const card of view.storyboard.scenes) {
        const visible = assetsDone || finished.has(card.id);
        if (!visible) { card.visual = null; card.takes = []; card.audio = []; }
        card.generating = startedNow.has(card.id);
        card.generating_tool = (startedNow.get(card.id) || {}).tool;
      }
    }
  }
  // Final artifacts hide until their stage happened — for every project
  // shape, storyboard or not (a degraded run must not show the finished
  // movie before its stages ran).
  const scriptStage = view.stages.find((x) => x.name === "script");
  if (!(scriptStage && ["completed", "awaiting_human"].includes(scriptStage.status))) {
    delete view.artifacts.script;
  }
  const composeStage = view.stages.find((x) => x.name === "compose");
  if (!(composeStage && composeStage.status === "completed")) {
    view.media.renders = [];
  }
  return view;
}

function renderReplayBar(s) {
  const bounds = replayBounds(s);
  if (!bounds) return null;
  if (!replay) {
    // collapsed: just the entry button
    return el("div", { class: "replay-bar", style: "justify-content:flex-end" },
      el("span", { class: "rp-time" }, "scrub the whole run"),
      el("button", { type: "button", class: "rp-btn", onclick: startReplay, "aria-label": "Replay run" }, "▶ REPLAY RUN"));
  }
  const pos = (replay.t - replay.t0) / Math.max(1, replay.t1 - replay.t0);
  const timeLabel = el("span", { class: "rp-time" },
    new Date(replay.t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }));
  const setT = (value) => {
    replay.t = replay.t0 + (Number(value) / 1000) * (replay.t1 - replay.t0);
    timeLabel.textContent = new Date(replay.t)
      .toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  };
  return el("div", { class: "replay-bar" },
    el("button", {
      type: "button", class: "rp-btn", onclick: toggleReplayPlay,
      "aria-label": replay.playing ? "Pause replay" : "Resume replay",
    }, replay.playing ? "❚❚" : "▶"),
    el("input", {
      type: "range", min: "0", max: "1000", value: String(Math.round(pos * 1000)),
      "aria-label": "Replay position",
      // A full render() would destroy this slider mid-drag: while dragging,
      // only pause + track the time label; re-render the board on release.
      onpointerdown: () => { replay.playing = false; },
      oninput: (e) => setT(e.target.value),
      onchange: (e) => { setT(e.target.value); render(); },
    }),
    timeLabel,
    el("button", { type: "button", class: "rp-btn", onclick: stopReplay, "aria-label": "Exit replay and return to live" }, "✕ LIVE"),
  );
}

let replayTimer = null;

function startReplay() {
  const bounds = replayBounds(state);
  if (!bounds) return;
  replay = { ...bounds, t: bounds.t0, playing: true };
  document.body.classList.add("replaying");
  scheduleTick();
  render();
}

function stopReplay() {
  replay = null;
  clearTimeout(replayTimer);
  document.body.classList.remove("replaying");
  render();
}

function toggleReplayPlay() {
  if (!replay) return;
  replay.playing = !replay.playing;
  if (replay.playing) scheduleTick();
  render();
}

function scheduleTick() {
  // Single pending tick, ever — rapid pause/play must not stack chains.
  clearTimeout(replayTimer);
  replayTimer = setTimeout(tickReplay, 100);
}

function tickReplay() {
  if (!replay || !replay.playing) return;
  // A full run replays in ~20 seconds regardless of real duration
  // (10 renders/second — full re-render per tick, keep it modest).
  const step = (replay.t1 - replay.t0) / 200;
  replay.t = Math.min(replay.t1, replay.t + step);
  if (replay.t >= replay.t1) replay.playing = false;
  render();
  if (replay.playing) scheduleTick();
}

// ---------------------------------------------------------------------------
// page assembly
// ---------------------------------------------------------------------------

function render() {
  if (!state) return;
  const s = replay ? stateAt(state, replay.t) : state;
  document.title = `Backlot — ${s.title}`;
  document.body.classList.toggle("first", firstPaint);
  firstPaint = false;
  app.innerHTML = "";
  app.append(renderSlate(s));
  app.append(renderProjectNav(s));
  app.append(renderRail(s));
  const replayBar = renderReplayBar(state);
  if (replayBar) app.append(replayBar);
  const drawer = renderDrawer(s);
  if (drawer) app.append(drawer);
  const awaitingNotice = renderAwaitingNotice(s);
  if (awaitingNotice) app.append(awaitingNotice);
  const noState = renderNoState(s);
  if (noState) app.append(noState);

  const main = el("div", { class: "main-col" });
  const approvalReview = renderApprovalReview(s);
  if (approvalReview) main.append(approvalReview);
  const researchLanding = renderResearchLanding(s);
  if (researchLanding) main.append(researchLanding);
  const script = renderScriptCard(s);
  if (script) main.append(script);
  const narrationEntry = renderNarrationStudioEntry(s, s.stages.find((stage) => stage.name === "script"));
  if (narrationEntry) main.append(narrationEntry);
  const aside = el("aside", {});
  const decisions = renderDecisions(s);
  const activity = renderActivity(s);
  if (decisions) aside.append(decisions);
  if (activity) aside.append(activity);

  // Media sections live INSIDE the main column so a tall decisions rail
  // never pushes them below the fold — the column flows beside the rail.
  const storyboard = renderStoryboard(s);
  const found = renderFoundMedia(s);
  const renders = renderRenders(s);

  if (approvalReview || researchLanding || script || narrationEntry || decisions || activity) {
    for (const section of [storyboard, found, renders]) {
      if (section) main.append(section);
    }
    const hasAside = Boolean(decisions || activity);
    app.append(el("div", { class: `board${hasAside ? "" : " solo"}` }, main, hasAside ? aside : null));
  } else {
    for (const section of [storyboard, found, renders]) {
      if (section) app.append(section);
    }
  }
}

// Defensive normalization (F-02): the server contract guarantees these
// fields, but a sparse/legacy payload must degrade, never crash the board.
function normalize(s) {
  s.pipeline = s.pipeline || { pipeline_type: "unknown", stages: [], known: false };
  s.stages = Array.isArray(s.stages) ? s.stages : [];
  for (const stage of s.stages) {
    stage.produces = Array.isArray(stage.produces) ? stage.produces : [];
  }
  s.artifacts = s.artifacts || {};
  s.media = s.media || {};
  s.media.renders = Array.isArray(s.media.renders) ? s.media.renders : [];
  s.media.snapshots = Array.isArray(s.media.snapshots) ? s.media.snapshots : [];
  s.media.music = Array.isArray(s.media.music) ? s.media.music : [];
  s.events = Array.isArray(s.events) ? s.events : [];
  if (s.storyboard && Array.isArray(s.storyboard.scenes)) {
    for (const c of s.storyboard.scenes) {
      c.takes = Array.isArray(c.takes) ? c.takes : [];
      c.audio = Array.isArray(c.audio) ? c.audio : [];
      c.required_assets = Array.isArray(c.required_assets) ? c.required_assets : [];
    }
  } else {
    s.storyboard = null;
  }
  return s;
}

async function refresh() {
  state = normalize(await getJSON(`/api/project/${encodeURIComponent(projectId)}/state`));
  render();
}

refresh().catch((err) => {
  app.innerHTML = "";
  app.append(el("div", { class: "empty", style: "margin-top:80px" },
    el("div", { class: "big" }, "PROJECT NOT FOUND"),
    el("div", {}, String(err))));
});
// ?static=1 disables the live feed (screenshots, static exports).
if (!new URLSearchParams(location.search).has("static")) {
  subscribe(`/api/project/${encodeURIComponent(projectId)}/events`, () => refresh().catch(console.error));
}
