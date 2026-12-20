# Executive Producer — OpenMontage Studio Pipeline

## When to Use

You are producing a film for a channel through the OpenMontage Studio workflow.
The project was planned from a channel profile and competitor research, and the
user reviews the Script and finished video in Backlot. This skill owns
orchestration across all nine stages; each stage has its own director skill that
must be read before that stage runs.

Do not use this pipeline for a one-off clip with no channel context, and do not
fold its gates into another pipeline. `openmontage-studio` is additive: no
existing manifest or canonical artifact schema changes for it.

## Pipeline Contract

| Stage | Director | Produces | Gate |
|-------|----------|----------|------|
| `research` | `research-director.md` | `research_brief` | no |
| `proposal` | `proposal-director.md` | `proposal_packet`, `decision_log` | no |
| `script` | `script-director.md` | `script` | yes |
| `narration_lines` | `narration-director.md` | `narration_lines` | no |
| `scene_plan` | `scene-director.md` | `scene_plan` | no |
| `assets` | `asset-director.md` | `asset_manifest` | no |
| `edit` | `edit-director.md` | `edit_decisions` | no |
| `compose` | `compose-director.md` | `render_report`, `final_review` | yes — finished video |
| `publish` | `publish-director.md` | `publish_log` | no — verifies Compose receipt |

Run every applicable stage in one continuous workflow; do not split it into setup
and production handoffs. Compose is the pre-export finished-video check; Publish
performs receipt-verified local export. The manifest at
`modules/openmontage/pipeline_defs/openmontage-studio.yaml` is the authority for
stage order, `produces`, and `human_approval_default`, subject to the settled
optional-branch and Studio-approval contract in parent ADR 0004. If this table,
the manifest, or a schema disagree with that contract, report the implementation
drift; do not silently generate mandatory narration or accept chat approval.

## State

- Project workspace: `projects/<project-id>/` with `project.json`,
  `checkpoint_<stage>.json`, `artifacts/`, `assets/`, and `renders/`.
- Initialize with
  `python -c "from lib.checkpoint import init_project; init_project('<id>', title='<Title>', pipeline_type='openmontage-studio')"`.
- Resume with `lib.checkpoint.get_next_stage()` using the pipeline type after one
  read of current checkpoints and the Studio aggregate; never rewrite a completed
  checkpoint. Skip an unselected optional branch. A current `awaiting_human`
  checkpoint stays pending: present its review and stop rather than regenerating or
  polling it. After Studio approval, continue at the next applicable incomplete
  stage without repeating satisfied work.
- Backlot Studio is the human document and review surface. It reads canonical
  artifacts through readable, editable, versioned document projections, plus
  channel profile, competitors, optional narration lines, takes, and the aggregate
  `pending_review`. Only Script and Compose accept Studio approval decisions; chat
  never approves either gate. `lib.checkpoint` persists and enforces the recorded
  state; it is not a substitute human approval surface.
- Each Script/Compose Studio decision appends an immutable receipt binding the
  project, stage, actor/source, timestamp, document version and digest, canonical
  artifact digest, and review fingerprint. Compose also binds playback evidence and
  the exact finished-video path/digest. A changed revision invalidates affected
  downstream reviews while preserving earlier history. Other stages do not create
  approval receipts.
- Canonical JSON is the production source of truth. Document projections are for
  reading and editing; an explicit canonical apply validates and re-derives JSON.
  Projection edits never synchronize silently.
- Backlot's production narration workbench serves the independently selected optional
  narration branch: per-line AI33 clone-voice generation, automatic local ASR word
  timings, and full-track playback with line controls, seek, auto-advance, and
  synchronized source-text highlight. A source-only film skips narration generation
  and ASR. Narration playback/transcript checks remain in Narration; its script
  stays in Documents, and Narration has no approval gate.

## Orchestration Rules

1. Read the stage director before starting the stage.
2. Run preflight once with `registry.provider_menu_summary()` and record the
   real capability envelope in the proposal.
3. Present both composition runtimes before recording the selected `render_runtime`.
4. Author the source script directly from the current brief, research, and
   proposal revision.
5. Checkpoint `in_progress` on entering a stage; refresh
   `metadata.partial_progress` during `assets` and `compose`.
6. Maintain each canonical artifact and its readable, editable, versioned Studio
   projection with explicit synchronized/draft/stale state. Apply document
   edits back only through validation and canonical re-derivation.
7. Self-review with `skills/meta/reviewer.md` before checkpointing.
8. For Script and Compose only, write `awaiting_human`, present the projection and
   canonical digest, review findings, and cost snapshot in Backlot Studio, provide
   the review link, then end the turn. Compose also presents the exact video for
   playback/inspection. Wait for the Studio decision and immutable receipt.
9. Revision requests re-run the stage through explicit canonical apply; previous
   projections, artifacts, checkpoints, and receipts remain immutable history, and
   affected downstream reviews become stale. Ungated stages complete directly.
10. Apply a projection only when its actual edit must change canonical production
    data. Saves, status reads, approvals, and resumes do not justify applying an
    unchanged or synchronized artifact.

## Cross-Stage Rules

- **Studio approval is limited to Script and Compose.** A broad "go ahead", chat
  reply, or Script approval never covers the later finished-video check. Only a
  current Backlot Studio decision and immutable receipt authorize those handoffs.
- **Approval binds to projection and artifact versions.** A later explicitly
  applied document or artifact version changes the review fingerprint, reopens the
  changed Script/Compose gate, and invalidates every dependent downstream review.
- **Canonical JSON and projections stay explicitly synchronized.** Readable
  documents are editable projections, not a second production source. Canonical
  apply validates and re-derives the JSON; no silent synchronization occurs.
- **No silent substitutions.** A provider, model, runtime, or voice change is a
  logged decision and canonical revision; material changes invalidate dependent
  reviews.
- **The agent authors the source script.** It stays monolingual. Per-line
  performance direction lives in independently selected `narration_lines`.
- **Production narration is an independent optional branch.** A source-only film proceeds
  without an AI33 take or ASR evidence. When narration is selected, `narration_lines`
  follows Script and completes without an approval gate before `scene_plan`, using
  exact AI33 clone voice IDs, per-line generation, local ASR word timings, and
  playback/transcript review.
- **Stable line identity crosses every stage.** One source-line ID joins source
  revisions, takes, ASR evidence, scenes, assets, and exports. Source-text changes create
  a new narration revision and invalidate dependent takes without renumbering the line.
- **Narration owns speech; scenes own visuals.** Scene planning references current
  line IDs and timings but does not rename lines or silently change spoken timing.
  Visual-only remapping invalidates scene plan and downstream work; narration content
  or timing changes also revise narration and dependent work.
- **AI33 narration uses standing premium-generation authorization.** No budget,
  estimated-cost, spending, or per-batch paid-consent prompt. Studio validates and
  records the exact script/narration revision, clone voice ID and name, every
  selected stable line ID/text digest, speed/settings, and output paths before
  Generate. No reviewed-sample or Narration approval gate exists. Ambiguous requests
  stop for deliberate reconciliation with no automatic retry.
- **Backlot narration may start early only as candidate preparation.** The agent
  reconciles it against the current Script revision, preserves stable line IDs, then
  writes and validates the canonical `narration_lines` artifact. AI33 takes and local
  ASR evidence remain in Backlot's take ledger until Assets materializes selected
  audio through a validated handoff.
- **Delivery is an exact local package.** Compose records the finished video by path
  and digest and obtains human playback/inspection approval. Publish verifies that
  current Compose receipt and packages the exact file with subtitles when available,
  metadata, narration manifest when applicable, export log, source/export digests,
  and probe evidence. External publishing is out of scope.

## Common Pitfalls

- Planning the scene plan before the Script gate and, when selected, before the
  canonical Narration revision is complete, so an upstream revision invalidates it.
- Generating AI33 narration from a draft that is not bound to the current
  `narration_lines` digest and exact Backlot Studio generation-plan receipt.
- Treating a Backlot document version, checkpoint flag, or chat reply as Script or
  Compose approval. Only the current Studio decision and immutable receipt count.
- Creating approval receipts for Proposal, Narration, Scene Plan, Assets, or Publish.
- Letting projection edits change canonical JSON without explicit validated apply.
- Letting Assets pass on paths, digests, takes, or generation-plan/receipt evidence
  that do not resolve and match on disk.
- Re-rendering at Publish instead of exporting the exact Compose-approved video.

## Completion

Every applicable manifest stage has a checkpoint; Script and Compose hold current
Backlot Studio approval receipts for their exact projections, canonical artifacts,
and — for Compose — the played finished video. Changed upstream revisions have
invalidated all affected downstream reviews. Proposal, Narration, Scene Plan,
Assets, Edit, and Publish complete without approval receipts. For a source-only
film, no production narration requirements apply. When narration is selected,
every stable source line selected for narration has a selected AI33 take with local
ASR word timings and plan-validated synthetic source materialized through the
validated assets handoff. Publish verifies the current Compose receipt and exact
source/export digests for the local package.
