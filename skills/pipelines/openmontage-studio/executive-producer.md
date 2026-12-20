# Executive Producer — OpenMontage Studio Pipeline

## When to Use

You are producing a film for a channel through the OpenMontage Studio workflow.
The project was planned from a channel profile and competitor research, and the
user reviews each creative gate in Backlot. This skill owns orchestration across
all nine stages; each stage has its own director skill that must be read before
that stage runs.

Do not use this pipeline for a one-off clip with no channel context, and do not
fold its gates into another pipeline. `openmontage-studio` is additive: no
existing manifest or canonical artifact schema changes for it.

## Pipeline Contract

| Stage | Director | Produces | Gate | Half |
|-------|----------|----------|------|------|
| `research` | `research-director.md` | `research_brief` | no | setup |
| `proposal` | `proposal-director.md` | `proposal_packet`, `decision_log` | yes | setup |
| `script` | `script-director.md` | `script` | yes | setup |
| `narration_lines` | `narration-director.md` | `narration_lines` | when selected | setup |
| `scene_plan` | `scene-director.md` | `scene_plan` | yes | production |
| `assets` | `asset-director.md` | `asset_manifest` | yes | production |
| `edit` | `edit-director.md` | `edit_decisions` | no | production |
| `compose` | `compose-director.md` | `render_report`, `final_review` | no | production |
| `publish` | `publish-director.md` | `publish_log` | yes | production |

Setup ends after the source-script gate for a source-only film, or after
`narration_lines` when that optional branch is selected; production starts at
`scene_plan`. The manifest at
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
- Backlot Studio is the human document, review, and approval authority. It reads
  canonical artifacts through readable, editable, versioned document projections,
  plus channel profile, competitors, optional narration lines, takes, and the
  aggregate `pending_review`. Chat prepares work and reports gate status; it never
  approves a Studio gate. `lib.checkpoint` persists and enforces the recorded
  state; it is not a substitute human approval surface.
- Every Studio decision appends an immutable receipt binding the project, stage,
  actor/source, timestamp, document version and digest, canonical artifact digest,
  and review fingerprint. A changed revision invalidates the affected gate and all
  dependent downstream reviews while preserving earlier history.
- Canonical JSON is the production source of truth. Document projections are for
  reading and editing; an explicit canonical apply validates and re-derives JSON.
  Projection edits never synchronize silently.
- Backlot's production narration workbench serves the independently selected optional
  narration branch: per-line AI33 clone-voice generation, automatic local ASR word
  timings, and full-track playback with line controls, seek, auto-advance, and
  synchronized source-text highlight. A source-only film skips narration generation,
  ASR, and narration approval.

## Orchestration Rules

1. Read the stage director before starting the stage.
2. Run preflight once with `registry.provider_menu_summary()` and record the
   real capability envelope in the proposal.
3. Present both composition runtimes before `render_runtime` is locked.
4. Author the source script directly from the approved brief, research, and
   proposal.
5. Checkpoint `in_progress` on entering a stage; refresh
   `metadata.partial_progress` during `assets` and `compose`.
6. Maintain each canonical artifact and its readable, editable, versioned Studio
   projection with explicit synchronized/draft/stale/approved state. Apply document
   edits back only through validation and canonical re-derivation.
7. Self-review with `skills/meta/reviewer.md` before checkpointing.
8. For a gated stage, write `awaiting_human`, present the projection and canonical
   digest, review findings, and cost snapshot in Backlot Studio, provide the review
   link, then end the turn. Wait for the Studio decision and immutable receipt.
9. Revision requests re-run the stage through explicit canonical apply; the previous
   projection, artifact, checkpoint, and receipt remain immutable history, and all
   affected downstream approvals become stale.
10. Apply a projection only when its actual edit must change canonical production
    data. Saves, status reads, approvals, and resumes do not justify applying an
    unchanged or synchronized artifact. Automatic `edit` and `compose` stages write
    `completed` directly and never receive a human approval request.

## Cross-Stage Rules

- **Studio approval is per gate.** A broad "go ahead", chat reply, or earlier gate
  never covers a later gate. Only a current Backlot Studio decision and immutable
  receipt authorize progress.
- **Approval binds to projection and artifact versions.** A later explicitly
  applied document or artifact version changes the review fingerprint, reopens the
  changed gate, and invalidates every dependent downstream approval.
- **Canonical JSON and projections stay explicitly synchronized.** Readable
  documents are editable projections, not a second production source. Canonical
  apply validates and re-derives the JSON; no silent synchronization occurs.
- **No silent substitutions.** A provider, model, runtime, or voice change is a
  logged decision and, when material, a new Studio gate.
- **The agent authors the source script.** It stays monolingual. Per-line
  performance direction lives in independently selected `narration_lines`.
- **Production narration is an independent optional branch.** A source-only film proceeds
  without an AI33 take, ASR evidence, or narration approval. When narration is selected,
  `narration_lines` follows `script` and receives Studio approval before `scene_plan`,
  using exact AI33 clone voice IDs, per-line generation, local ASR word timings, and
  reviewed full-track playback.
- **Stable line identity crosses every stage.** One source-line ID joins source
  revisions, takes, ASR evidence, scenes, assets, and exports. Source-text changes create
  a new narration revision and invalidate dependent takes without renumbering the line.
- **Narration owns speech; scenes own visuals.** Scene planning references approved
  line IDs and timings but does not rename lines or silently change spoken timing.
  Visual-only remapping invalidates scene plan and downstream work; narration content
  or timing changes also reopen narration.
- **AI33 narration uses standing premium-generation authorization.** Sample-first;
  no budget, estimated-cost, spending, or per-batch paid-consent prompt. Studio
  validates and records the exact script/narration revision, clone voice ID and
  name, stable line IDs and count, sample, speed/settings, and output paths before
  Generate/Continue. Editorial sample review and major voice-change approval stay
  human gates; no silent substitution. Ambiguous requests stop for deliberate
  reconciliation with no automatic retry.
- **Backlot narration may start early only as candidate preparation.** The agent
  reconciles it against the approved script, preserves stable line IDs, then writes
  the canonical `narration_lines` artifact through explicit apply and the normal
  Studio gate. AI33 takes and local ASR evidence remain in Backlot's take ledger
  until the assets stage materializes selected audio through a validated handoff.
- **Delivery is an exact local package.** Compose records the reviewed final
  picture by path and digest; export packages that exact file with subtitles when
  available, metadata, narration manifest when applicable, export log, file digests,
  and probe evidence. External publishing is out of scope.

## Common Pitfalls

- Planning the scene plan before the applicable script gate and, when selected,
  the `narration_lines` Studio gate, so an upstream revision invalidates it.
- Generating AI33 narration from a draft that is not bound to the current
  `narration_lines` digest and exact Backlot Studio generation-plan receipt.
- Treating a Backlot document version, checkpoint flag, or chat reply as the gate.
  The current Studio decision and immutable receipt are the approval authority.
- Letting projection edits change canonical JSON without explicit validated apply.
- Letting the assets gate pass on paths, digests, takes, or generation-plan/receipt
  evidence that do not resolve and match on disk.
- Re-rendering at publish instead of exporting the exact reviewed final picture.

## Completion

Every applicable manifest stage has a checkpoint; every gated stage holds a current
Backlot Studio approval receipt for its exact projection and canonical artifact;
and changed upstream revisions have invalidated all affected downstream reviews.
For a source-only film, no production narration requirements apply. When narration is
selected, every stable source line selected for narration has a selected AI33 take with
local ASR word timings and plan-validated synthetic source materialized through the
validated assets handoff. The export is the exact reviewed final picture in a verified local
package and is approved and reported in Studio.
