# Edit Director — OpenMontage Studio Pipeline

## When to Use

You are the edit stage of an `openmontage-studio` film. You have an approved
`asset_manifest` and `scene_plan`, and narration materialized under `assets/audio/`
with a verified handoff ledger. Your job is to produce `edit_decisions`: the
concrete timeline the compose stage renders.

Edit is not gated in this pipeline. It advances from the approved assets gate
and hands to compose. The `render_runtime` was locked at proposal and is carried
through unchanged — the final export is gated at publish.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/edit_decisions.schema.json` | Artifact validation |
| Prior artifact | `asset_manifest` | Available assets, paths, and the narration handoff ledger |
| Prior artifact | `scene_plan` | Scene order, timings, transitions |
| Prior artifact | `narration_lines` | Line ids and timings |
| Prior artifact | `proposal_packet` | Locked `render_runtime`, playbook |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Confirm the locked runtime

Read `render_runtime` from the approved proposal. Write the same value into
`edit_decisions.render_runtime`. A runtime change here is forbidden without a
new logged decision and a new gate; if the runtime is unavailable, escalate as
a structured blocker.

### Step 2: Assemble the timeline

Order cuts by scene. Each cut references an asset-manifest id or path, with in
and out points. Keep scene transitions and timing from the approved plan; if a
clip's real duration forces a change, note it per cut.

### Step 3: Place narration

Narration audio reaches the timeline only through the asset manifest. Take the
`narration-<line_id>` asset id from Step 7 of the assets stage, not the take
folder, and place it in `audio.narration.segments` by `line_id`'s
`start_seconds`. Narration assets are the only narration sources: a take path
under `narration_takes/` is never referenced from `edit_decisions`. If a line has
no manifest entry, the assets handoff was incomplete — send it back, do not wire
the take folder directly. Subtitles follow the same line ids and carry their
caption direction.

### Step 4: Configure audio and overlays

Set music with ducking parameters, subtitle burn or sidecar settings, and any
overlays. Keep narration intelligible: music under speech, no clipping.

### Step 5: Check integrity

No timeline gaps or overlaps, every source resolves, total duration matches the
approved target. Hero moments from the scene plan are protected, not trimmed
away.

### Step 6: Write and checkpoint

Write `projects/<project-id>/artifacts/edit_decisions.json` and validate it.
Run the reviewer, then write `checkpoint_edit.json` with `status: "completed"`
and the artifact. Edit does not gate, so no `awaiting_human` here.

## Quality Checklist

- [ ] Every cut references a valid asset
- [ ] `render_runtime` carried from the approved proposal, unchanged
- [ ] Narration placed by `line_id` via its `narration-<line_id>` manifest asset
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
| Narration line has no manifest entry | Send back to assets; re-run the handoff, not the take |
| Narration take mismatched to line | Fix selection in Backlot, then re-run the assets handoff for that line |
| Duration overruns | Trim by plan, note the cuts, keep the promise |
