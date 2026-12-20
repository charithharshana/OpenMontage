# Scene Director — OpenMontage Studio Pipeline

## When to Use

You are the scene plan stage of an `openmontage-studio` film. You have a
current canonical source `script` and, only when selected, a completed
`narration_lines` artifact. Your job is to turn the selected spoken content into
an ordered visual plan with explicit asset requirements.

Selected narration lines own the spoken text and timeline. You own visual grouping
and treatment only: reference stable line IDs and preserve their text and timing.
For a source-only film, use the source-script sections and timing; do not require
AI33 takes, ASR evidence, or a narration receipt.

Scene Plan is ungated. Review the plan editorially, complete its canonical
checkpoint, and invalidate dependent work when the revision changes.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/scene_plan.schema.json` | Artifact validation |
| Prior artifact | `script` | Sections, timings, enhancement cues |
| Optional prior artifact | `narration_lines` | Current stable line ids, visual joins, timings, word-timed transcripts when narration is selected |
| Prior artifact | `proposal_packet` | Runtime, playbook, taste profile, budget |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Read the script and narration against the clock

For each section, note the concept, enhancement cues, emotional beat, and
available seconds. When narration is selected, use the current stable narration
lines and their word-timed transcripts as the spoken-timing truth. For a
source-only film, use the source-script timing. Cover the full selected spoken
track with no gaps and no overlaps. Selected narration is already complete;
do not plan scenes that assume lines will be regenerated.

### Step 2: Choose visual treatments

Pick from the canonical scene types: `talking_head`, `broll`, `animation`,
`character_scene`, `diagram`, `text_card`, `transition`, `generated`, and
`screen_recording`. Names such as `stat_card` or `hero_title` are downstream
Remotion `cut.type` templates, not scene-plan types — use `text_card` or
`animation` and state the intended template in the description, which the edit
stage converts.

### Step 3: Decompose into scenes

Each scene gets a stable id, type, description, start and end seconds, the script
section and stable narration line IDs it carries, framing, movement, transitions,
overlay notes, and its `required_assets`. Scene planning owns visual grouping and
treatment; it does not rename narration lines, rewrite their text, or silently
change spoken timing. Asset entries reference both scene and stable line IDs.

A visual-only split, merge, or remapping re-derives the scene plan and invalidates
assets/edit/compose/export without reopening narration. If spoken content or timing
must change, return to narration, explicitly apply a new canonical revision, and
re-derive every affected downstream stage.

### Step 4: Vary the treatment

No three consecutive scenes share the same visual treatment. Mix scale, motion,
and information density. Name hero moments explicitly so the edit and compose
stages protect them.

### Step 5: Check feasibility

Every `required_asset` must be producible with the selected tool path. If a scene
needs a capability the preflight did not confirm, either change the scene or
escalate before asset production — do not plan work the pipeline cannot execute.

### Step 6: Write artifact and document

Write `projects/<project-id>/artifacts/scene_plan.json`, validate it, then save
the readable, editable, versioned projection with
`PUT /api/studio/<project-id>/documents/scene-plan` (`kind: "scene_plan"`) and a
note naming the script revision and optional narration_lines digest it follows.
Show synchronized/draft/stale state and both digests. Projection edits
require explicit canonical apply, validation, and re-derivation; never synchronize
silently.

### Step 7: Review and complete without a Scene gate

Run the reviewer against this stage's `review_focus` and fix critical findings.
Write `checkpoint_scene_plan.json` with `status: "completed"`,
`human_approval_required: false`, and the canonical artifact. Present the plan and
current digests in Documents. No Scene Plan approval receipt is created. Continue
at `assets`; do not reopen scene planning or apply an unchanged projection.

## Quality Checklist

- [ ] Current source script is present; selected `narration_lines` is complete before scene planning
- [ ] Full selected spoken duration covered, no gaps or overlaps
- [ ] No three consecutive scenes share a treatment
- [ ] Every `required_asset` is feasible with the selected tools
- [ ] Scenes reference the selected `render_runtime` and playbook
- [ ] Scene ids stable; scenes reference stable narration line ids without changing spoken text or timing
- [ ] Hero moments named
- [ ] `scene_plan` validates against its schema
- [ ] Backlot scene plan projection names the script revision and optional narration_lines digest with synchronized canonical state
- [ ] Checkpoint is `completed` without a Scene Plan approval receipt

## Failure Handling

| Situation | Action |
|-----------|--------|
| A script section needs an unavailable capability | Escalate with options before asset production |
| Runtime becomes unavailable | Structured blocker; do not replan around a silent swap |
| Duration mismatched to selected narration | Fix the visual scene plan, not the selected spoken track |
| Selected narration incomplete | Stop; finish and validate `narration_lines` before scene planning |
| Narration not selected | Use source-script timing; do not invent narration requirements |
| User reorders or remaps visuals | Explicitly apply a new scene-plan revision and re-derive downstream work; preserve narration IDs, text, and timing |
| Spoken content or timing must change | Return to narration, explicitly apply the revision, then re-derive all affected downstream stages |
