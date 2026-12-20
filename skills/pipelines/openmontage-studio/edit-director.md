# Edit Director — OpenMontage Studio Pipeline

## When to Use

You are the edit stage of an `openmontage-studio` film. You have
current canonical `asset_manifest` and `scene_plan` revisions and, only when
narration was selected, narration materialized under `assets/audio/` with a
verified handoff ledger. Your job is to produce `edit_decisions`: the concrete
timeline the compose stage renders.

Edit is ungated. It advances from current canonical work and hands to Compose,
where the finished video is checked before local export. Carry the selected
`render_runtime` through unchanged unless a new revision is logged. Any explicitly
applied upstream revision marks this edit and downstream work stale until
re-derived.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/edit_decisions.schema.json` | Artifact validation |
| Prior artifact | `asset_manifest` | Available assets, paths, and optional validated narration handoff ledger |
| Optional prior artifact | `narration_lines` | Stable line ids and timings when narration is selected |
| Prior artifact | `scene_plan` | Scene order, timings, transitions |
| Prior artifact | `proposal_packet` | Selected `render_runtime`, playbook |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Confirm the selected runtime

Read `render_runtime` from the current proposal revision. Write the same value
into `edit_decisions.render_runtime`. A runtime change requires a new logged
decision and canonical revision; if the runtime is unavailable, escalate as
a structured blocker.

### Step 2: Assemble the timeline

Order cuts by scene. Each cut references an asset-manifest id or path, with in
and out points. Keep scene transitions and timing from the current plan; if a
clip's real duration forces a change, note it per cut.

### Step 3: Place optional narration

When narration was selected, narration audio reaches the timeline only through the
validated asset handoff and asset manifest. Take the `narration-<line_id>` asset id
from Step 7 of the assets stage, not the take folder, and place it in
`audio.narration.segments` by the stable `line_id`'s `start_seconds`. Narration
assets are the only narration sources: a take path under `narration_takes/` is
never referenced from `edit_decisions`. If a selected line has no manifest entry,
the assets handoff was incomplete — send it back, do not wire the take folder
directly. Subtitles follow the same stable line IDs and carry their caption
direction. For a source-only film, skip narration-segment requirements and use the
source-script timing.

### Step 4: Configure audio and overlays

Set music with ducking parameters, subtitle burn or sidecar settings, and any
overlays. Keep narration intelligible: music under speech, no clipping.

### Step 5: Check integrity

No timeline gaps or overlaps, every source resolves, total duration matches the
selected target. Hero moments from the scene plan are protected, not trimmed
away.

### Step 6: Write and checkpoint

Write `projects/<project-id>/artifacts/edit_decisions.json` and validate it, with
a readable, editable, versioned Studio projection showing synchronized canonical
state. Run the reviewer, then write `checkpoint_edit.json` with `status:
"completed"` and the artifact. Edit does not gate, so no `awaiting_human` here.
Any projection edit requires explicit canonical apply and re-validation; changed
upstream revisions invalidate this edit and compose/export rather than allowing a
silent update. Ungated canonical apply completes Edit without an approval gate.
Do not apply an unchanged projection.

## Quality Checklist

- [ ] Every cut references a valid asset
- [ ] `render_runtime` carried from the current proposal revision, unchanged
- [ ] Selected narration placed by stable `line_id` via its `narration-<line_id>` manifest asset; source-only branch skips this requirement
- [ ] Subtitle and ducking settings present
- [ ] No gaps or overlaps; duration matches target
- [ ] Hero moments preserved
- [ ] `edit_decisions` validates against its schema
- [ ] Checkpoint `completed`; no gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Runtime unavailable at edit | Structured blocker; no silent swap |
| Asset missing or unreadable | Send back to assets; do not paper over |
| Selected narration line has no manifest entry | Send back to assets; re-run the validated handoff, not the take |
| AI33 take mismatched to stable line | Fix selection in Backlot Studio, then re-run and re-verify the assets handoff for that line and invalidate downstream work |
| Duration overruns | Trim by plan, note the cuts, keep the promise |
