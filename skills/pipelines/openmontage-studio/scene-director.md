# Scene Director — OpenMontage Studio Pipeline

## When to Use

You are the scene plan stage of an `openmontage-studio` film. You have an
approved `script` and an approved `narration_lines` artifact; narration is
complete before scene planning. Your job is to turn the script and the approved
narration track into an ordered, timed shot plan with explicit asset
requirements.

This is a human gate: the scene plan is where words become visuals, and a weak
plan makes every downstream stage worse.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/scene_plan.schema.json` | Artifact validation |
| Prior artifact | `script` | Sections, timings, enhancement cues |
| Prior artifact | `narration_lines` | Approved line ids, scene ids, timings, word-timed transcripts |
| Prior artifact | `proposal_packet` | Runtime, playbook, taste profile, budget |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Read the script and narration against the clock

For each section, note the concept, the enhancement cues, the emotional beat,
and the available seconds. Use the approved narration lines and their word-timed
transcripts as the timing truth: the scene plan must cover the full approved
narration track with no gaps and no overlaps. Narration is already complete; do
not plan scenes that assume lines will be regenerated.

### Step 2: Choose visual treatments

Pick from the canonical scene types: `talking_head`, `broll`, `animation`,
`character_scene`, `diagram`, `text_card`, `transition`, `generated`, and
`screen_recording`. Names such as `stat_card` or `hero_title` are downstream
Remotion `cut.type` templates, not scene-plan types — use `text_card` or
`animation` and state the intended template in the description, which the edit
stage converts.

### Step 3: Decompose into scenes

Each scene gets an id, type, description, start and end seconds, the script
section it carries, framing, movement, transitions, overlay notes, and its
`required_assets`. Scene ids are stable and match the approved narration line
`scene_id` values: narration lines and asset entries refer to them by id, so
renaming a scene mid-run breaks both. If the plan must split or rename a scene,
update `narration_lines` and re-gate before assets.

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
`PUT /api/studio/<project-id>/documents/scene-plan` (`kind: "scene_plan"`) with a
note naming the script revision and narration_lines digest it follows.

### Step 7: Review and gate

Run the reviewer against this stage's `review_focus`, fix critical findings,
write `checkpoint_scene_plan.json` with `status: "awaiting_human"`, present the
plan, and end the turn.

## Quality Checklist

- [ ] Approved `narration_lines` is complete before scene planning
- [ ] Full approved narration duration covered, no gaps or overlaps
- [ ] No three consecutive scenes share a treatment
- [ ] Every `required_asset` is feasible with the approved tools
- [ ] Scenes reference the approved `render_runtime` and playbook
- [ ] Scene ids stable and match approved narration line scene ids
- [ ] Hero moments named
- [ ] `scene_plan` validates against its schema
- [ ] Backlot scene plan document names the script revision and narration_lines digest
- [ ] Checkpoint is `awaiting_human`; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| A script section needs an unapproved capability | Escalate with options before the gate |
| Runtime becomes unavailable | Structured blocker; do not replan around a silent swap |
| Duration mismatched to narration | Fix the scene plan, not the approved narration |
| Narration incomplete or unapproved | Stop; finish `narration_lines` before scene planning |
| User reorders scenes | Re-derive, new document version, re-gate; if scene ids change, revise `narration_lines` and re-gate |
