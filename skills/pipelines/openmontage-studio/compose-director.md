# Compose Director — OpenMontage Studio Pipeline

## When to Use

You are the compose stage of an `openmontage-studio` film. You have validated
`edit_decisions` and `asset_manifest` derived from current canonical work. Your job
is to render the video, inspect the actual output, and produce `render_report` and
a `final_review` that identifies the exact finished video.

Compose is the pre-export finished-video human gate. Backlot Studio provides
playback of the exact rendered file and links to the readable render report and
final review. Playback/inspection is acknowledged before approval; the durable
Compose receipt binds the documents, artifacts, and exact file digest. Publish is
ungated local export and verifies that current receipt plus source/export digests.
Any changed upstream revision marks Compose and export stale until re-derived and
reviewed.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/render_report.schema.json` | Artifact validation |
| Schema | `schemas/artifacts/final_review.schema.json` | Artifact validation |
| Prior artifact | `edit_decisions` | Timeline and selected `render_runtime` |
| Prior artifact | `asset_manifest` | Rendered sources |
| Tools | `video_compose`, `audio_mixer`, `video_stitch`, `subtitle_gen` | Render and mix |

## Process

### Step 1: Route by the selected runtime

Read `edit_decisions.render_runtime` and confirm it matches the current proposal
revision. `video_compose` dispatches on this field: Remotion renders React
compositions, HyperFrames renders HTML/CSS/GSAP (run `hyperframes lint` and
`hyperframes validate` first), and ffmpeg handles simple cuts, concat, trim, and
subtitle burn.

Before rendering, when narration was selected, confirm the validated narration
handoff survives into this stage:
`asset_manifest.metadata.narration_handoff` names the current canonical
narration digest, and every `narration-<line_id>` asset referenced in
`audio.narration.segments` resolves on disk with a matching digest. A missing,
stale, or unresolvable handoff or narration asset is a blocker — send it back to
assets rather than rendering a silent or empty track. A source-only film skips
these narration-handoff checks.

Never silently substitute a runtime. If the selected runtime is unavailable,
stop and escalate — do not route to another runtime without a logged
`render_runtime_selection` decision and revision.

### Step 2: Render

Render to `projects/<project-id>/renders/final.mp4` with an explicit output
path. Mix optional narration, music, and effects with `audio_mixer` before or
during render as the runtime expects. Burn or mux subtitles per the edit
decisions. Compute and record the rendered file's sha256 digest; replacing or
re-rendering the file creates a new final picture and invalidates export review.

### Step 3: Probe the output

Run ffprobe on the actual file: container, duration, resolution, fps, audio
channels, codec, and size. Confirm duration within 5% of the approved target and
that audio is present and balanced.

### Step 4: Inspect frames and audio

Sample at least four frames across opening, middle, climax, and ending. Check
for black frames, broken overlays, missing assets, and unreadable text. When
narration is selected, spot-check that narration is audible, aligned to the stable
lines, and not masked by music.

### Step 5: Write the artifacts and final-picture identity

Write `render_report` with output paths, encoding profile, and the exact file
sha256 digest. Write `final_review` with `status: "pass"` only when the checks
pass; its review record binds the exact file path and digest, runtime, media-probe
results, audio presence, narration alignment when applicable, and inspection
evidence. A `revise` or `fail` status means the output is not presented as
complete — fix and re-render, which creates a new final-picture identity.

Maintain readable, editable, versioned Studio projections for the render report
and final review. Explicit canonical apply is required for actual projection edits;
compose does not silently absorb changed upstream artifacts or need an apply for an
unchanged result. Verify that each projection is derived from its matching artifact.

### Step 6: Finished-video checkpoint and review

Write `checkpoint_compose.json` with `status: "awaiting_human"`, both artifacts,
and `human_approval_required: true`. In Backlot Studio, open both documents and play
the exact finished video. Do not approve in chat or infer inspection from a render.
Studio requires playback acknowledgement, validates the current review fingerprint
and both document projections, then completes Compose and appends the durable
receipt. Publish must verify that receipt before local export.

## Quality Checklist

- [ ] Rendered with the selected `render_runtime`, unchanged since its logged choice
- [ ] Selected `narration_handoff` digest matches the current canonical narration; every narration segment resolves; source-only branch skips this check
- [ ] Output file exists, plays, and matches the approved target
- [ ] Duration within 5%
- [ ] Selected narration audible and aligned; music balanced under speech
- [ ] At least 4 frames inspected; no black frames or broken overlays
- [ ] `final_review.status` is `pass`
- [ ] `render_report` and `final_review` validate against their schemas
- [ ] Final-picture record binds exact path, sha256 digest, runtime, probe, audio, and optional narration-alignment evidence
- [ ] Checkpoint `awaiting_human`; both review documents and exact video are available in Studio
- [ ] Human playback/inspection produces the current Compose receipt before Publish export

## Failure Handling

| Situation | Action |
|-----------|--------|
| Selected runtime unavailable | Structured blocker; escalate; no silent fallback |
| Render fails | Fix, re-render, re-probe; do not gate a broken file |
| Audio imbalance | Re-mix and re-render |
| Selected narration drift from stable lines | Send back to the affected stable line, revise the canonical narration, then re-derive downstream work |
| Rendered file replaced or re-rendered | Treat as a new finished video; repeat probe/review and reopen Compose approval |
