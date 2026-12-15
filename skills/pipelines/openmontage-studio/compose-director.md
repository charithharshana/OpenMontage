# Compose Director — OpenMontage Studio Pipeline

## When to Use

You are the compose stage of an `openmontage-studio` film. You have validated
`edit_decisions` and `asset_manifest`. Your job is to render the video, inspect
the actual output, and produce `render_report` and `final_review`.

Compose is not gated. It renders from the approved edit and hands to publish,
where the final export is gated.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/render_report.schema.json` | Artifact validation |
| Schema | `schemas/artifacts/final_review.schema.json` | Artifact validation |
| Prior artifact | `edit_decisions` | Timeline, locked `render_runtime` |
| Prior artifact | `asset_manifest` | Rendered sources |
| Tools | `video_compose`, `audio_mixer`, `video_stitch`, `subtitle_gen` | Render and mix |

## Process

### Step 1: Route by the locked runtime

Read `edit_decisions.render_runtime` and confirm it matches the approved
proposal. `video_compose` dispatches on this field: Remotion renders React
compositions, HyperFrames renders HTML/CSS/GSAP (run `hyperframes lint` and
`hyperframes validate` first), and ffmpeg handles simple cuts, concat, trim, and
subtitle burn.

Before rendering, confirm the narration handoff survives into this stage:
`asset_manifest.metadata.narration_handoff` names the approved narration digest,
and every `narration-<line_id>` asset referenced in `audio.narration.segments`
resolves on disk. A missing handoff or an unresolvable narration asset is a
blocker — send it back to assets rather than rendering a silent or empty track.

Never silently substitute a runtime. If HyperFrames was locked and is
unavailable, stop and escalate — do not route to Remotion or ffmpeg without user
approval and a logged `render_runtime_selection` decision.

### Step 2: Render

Render to `projects/<project-id>/renders/final.mp4` with an explicit output
path. Mix narration, music, and effects with `audio_mixer` before or during
render as the runtime expects. Burn or mux subtitles per the edit decisions.

### Step 3: Probe the output

Run ffprobe on the actual file: container, duration, resolution, fps, audio
channels, codec, and size. Confirm duration within 5% of the approved target and
that audio is present and balanced.

### Step 4: Inspect frames and audio

Sample at least four frames across opening, middle, climax, and ending. Check
for black frames, broken overlays, missing assets, and unreadable text. Spot-check
that narration is audible and music does not mask it.

### Step 5: Write the artifacts

Write `render_report` with output paths and encoding profile, and `final_review`
with `status: "pass"` only when the checks pass. A `revise` or `fail` status
means the output is not presented as complete — fix and re-render.

### Step 6: Checkpoint

Write `checkpoint_compose.json` with `status: "completed"` and both artifacts.
Compose does not gate.

## Quality Checklist

- [ ] Rendered with the locked `render_runtime`, unchanged
- [ ] `narration_handoff` digest matches; every narration segment resolves
- [ ] Output file exists, plays, and matches the approved target
- [ ] Duration within 5%
- [ ] Narration audible; music balanced under speech
- [ ] At least 4 frames inspected; no black frames or broken overlays
- [ ] `final_review.status` is `pass`
- [ ] `render_report` and `final_review` validate against their schemas
- [ ] Checkpoint `completed`; no gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Locked runtime unavailable | Structured blocker; escalate; no silent fallback |
| Render fails | Fix, re-render, re-probe; do not gate a broken file |
| Audio imbalance | Re-mix and re-render |
| Narration drift from lines | Send back to the affected line, not the whole track |
