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

| Stage | Director | Produces | Gate |
|-------|----------|----------|------|
| `research` | `research-director.md` | `research_brief` | no |
| `proposal` | `proposal-director.md` | `proposal_packet`, `decision_log` | yes |
| `script` | `script-director.md` | `script` | yes |
| `scene_plan` | `scene-director.md` | `scene_plan` | yes |
| `narration_lines` | `narration-director.md` | `narration_lines` | yes |
| `assets` | `asset-director.md` | `asset_manifest` | yes |
| `edit` | `edit-director.md` | `edit_decisions` | no |
| `compose` | `compose-director.md` | `render_report`, `final_review` | no |
| `publish` | `publish-director.md` | `publish_log` | yes |

The manifest at `modules/openmontage/pipeline_defs/openmontage-studio.yaml` is
the only authority for stage order, `produces`, and `human_approval_default`.
If this table and the manifest disagree, the manifest wins and the disagreement
is a defect to report.

## State

- Project workspace: `projects/<project-id>/` with `project.json`,
  `checkpoint_<stage>.json`, `artifacts/`, `assets/`, and `renders/`.
- Initialize with
  `python -c "from lib.checkpoint import init_project; init_project('<id>', title='<Title>', pipeline_type='openmontage-studio')"`.
- Resume with `lib.checkpoint.get_next_stage()`; never rewrite a completed
  checkpoint.
- The Backlot Studio surface reads documents, channel profile, competitors,
  narration lines, takes, and the aggregate `pending_review`. It is an observer
  and a review surface, never the gate authority — `lib.checkpoint` is.

## Orchestration Rules

1. Read the stage director before starting the stage.
2. Run preflight once with `registry.provider_menu_summary()` and record the
   real capability envelope in the proposal.
3. Present both composition runtimes before `render_runtime` is locked.
4. Checkpoint `in_progress` on entering a stage; refresh
   `metadata.partial_progress` during `assets` and `compose`.
5. Self-review with `skills/meta/reviewer.md` before checkpointing.
6. For a gated stage, write `awaiting_human`, present the artifact summary,
   review findings, and cost snapshot, then end the turn.
7. Revision requests re-run the stage; the previous checkpoint is archived to
   `history/` automatically.

## Cross-Stage Rules

- **Approval is per gate.** A broad "go ahead" never covers a later gate
  unless it was recorded as a `decision_log` entry with
  `category: "approval_policy"` at the moment it was given.
- **Approval binds to artifact versions.** A later document or artifact version
  changes the review fingerprint and reopens the gate.
- **No silent substitutions.** A provider, model, runtime, or voice change is a
  logged decision and, when material, a new gate.
- **Script stays monolingual.** Translation and per-line performance direction
  live in `narration_lines`.
- **Paid narration is consented per batch.** Exact script revision, exact clone
  voice, exact line count, and spend stated before the first paid call.
- **Backlot narration may start early.** The approved-script preparation action
  creates a candidate line artifact before the narration stage; the agent
  reconciles it against the approved scene plan and script, then writes the
  canonical `narration_lines` artifact through the normal gate. Local recordings
  and their ASR evidence remain in Backlot's take ledger until the assets stage
  materializes the selected audio.
- **Delivery is local.** The workflow ends at a verified local export; external
  publishing is out of scope.

## Common Pitfalls

- Planning the scene plan before the script gate, so a revision invalidates it.
- Generating paid narration from a draft that is not bound to the current
  `narration_lines` digest and batch consent.
- Treating a Backlot document version as the gate. The checkpoint is the gate.
- Letting the assets gate pass on paths that do not resolve on disk.
- Re-rendering at publish instead of exporting the reviewed render.

## Completion

Every manifest stage has a checkpoint; every gated stage holds an approval for
its current artifacts; every narration line and language has a selected take or
a consented synthetic source; the export is verified and reported.
