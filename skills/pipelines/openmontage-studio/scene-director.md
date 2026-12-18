# Scene Director — OpenMontage Studio Pipeline

## When to Use

You are the scene plan stage of an `openmontage-studio` film. You have a
Backlot-Studio-approved source `script` and, only when selected, an approved
`narration_lines` artifact. Your job is to turn the approved spoken content into
an ordered visual plan with explicit asset requirements.

Approved narration lines own the spoken text and timeline. You own visual grouping
and treatment only: reference stable line IDs and preserve their text and timing.
For a source-only film, use the approved source-script sections and timing; do not
require a target-language answer, production translation, AI33 takes, ASR evidence,
or a narration receipt. Script reading translation is ephemeral UI only and never an
input to scene planning.

This is a Backlot Studio human gate: the scene plan is where words become visuals,
and a weak plan makes every downstream stage worse.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/scene_plan.schema.json` | Artifact validation |
| Prior artifact | `script` | Sections, timings, enhancement cues |
| Optional prior artifact | `narration_lines` | Approved stable line ids, visual joins, timings, word-timed transcripts when narration is selected |
| Prior artifact | `proposal_packet` | Runtime, playbook, taste profile, budget |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Read the script and narration against the clock

For each section, note the concept, enhancement cues, emotional beat, and
available seconds. When narration is selected, use the approved stable narration
lines and their word-timed transcripts as the spoken-timing truth. For a
source-only film, use the approved source-script timing. Cover the full approved
spoken track with no gaps and no overlaps. Selected narration is already complete;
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
re-gate narration and every affected downstream stage in Backlot Studio.

### Step 4: Vary the treatment

No three consecutive scenes share the same visual treatment. Mix scale, motion,
and information density. Name hero moments explicitly so the edit and compose
stages protect them.

### Step 5: Check feasibility

Every `required_asset` must be producible with the approved tool path. If a scene
needs a capability the preflight did not confirm, either change the scene or
escalate before the gate — do not plan work the pipeline cannot execute.

### Step 6: Write artifact and document

Write `projects/<project-id>/artifacts/scene_plan.json`, validate it, then save
the readable, editable, versioned projection with
`PUT /api/studio/<project-id>/documents/scene-plan` (`kind: "scene_plan"`) and a
note naming the script revision and optional narration_lines digest it follows.
Show synchronized/draft/stale/approved state and both digests. Projection edits
require explicit canonical apply, validation, and re-derivation; never synchronize
silently.

### Step 7: Review and Studio gate

Run the reviewer against this stage's `review_focus`, fix critical findings,
write `checkpoint_scene_plan.json` with `status: "awaiting_human"`, present the
plan and current digests in Backlot Studio, provide the review link, and end the
turn. Only Studio approval creates the immutable receipt; chat does not approve.

## Quality Checklist

- [ ] Approved source script is present; selected `narration_lines` is complete before scene planning
- [ ] Full approved spoken duration covered, no gaps or overlaps
- [ ] No three consecutive scenes share a treatment
- [ ] Every `required_asset` is feasible with the approved tools
- [ ] Scenes reference the approved `render_runtime` and playbook
- [ ] Scene ids stable; scenes reference stable narration line ids without changing spoken text or timing
- [ ] Hero moments named
- [ ] `scene_plan` validates against its schema
- [ ] Backlot scene plan projection names the script revision and optional narration_lines digest with synchronized canonical state
- [ ] Checkpoint is `awaiting_human`; Studio review link is provided; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| A script section needs an unapproved capability | Escalate with options before the gate |
| Runtime becomes unavailable | Structured blocker; do not replan around a silent swap |
| Duration mismatched to selected narration | Fix the visual scene plan, not the approved spoken track |
| Selected narration incomplete or unapproved | Stop; finish `narration_lines` and obtain its Studio receipt before scene planning |
| Narration not selected | Use approved source-script timing; do not invent narration requirements |
| User reorders or remaps visuals | Explicitly apply a new scene-plan revision and re-gate scene plan/downstream work; preserve narration IDs, text, and timing |
| Spoken content or timing must change | Return to narration, explicitly apply and re-gate it in Studio, then re-derive all affected downstream stages |
