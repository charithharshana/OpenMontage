# Compose Director — OpenMontage Studio Pipeline

## When to Use

You are the compose stage of an `openmontage-studio` film. You have validated
`edit_decisions` and `asset_manifest` derived from current Backlot Studio
approvals. Your job is to render the video, inspect the actual output, and produce
`render_report` and a `final_review` that identifies the exact final picture.

Compose is not gated. It renders from the current approved edit and hands to
publish, where Backlot Studio gates the exact local export package. Any changed
upstream revision marks compose and export stale until re-derived and reviewed.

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

Before rendering, when narration was selected, confirm the validated narration
handoff survives into this stage:
`asset_manifest.metadata.narration_handoff` names the current Studio-approved
narration digest, and every `narration-<line_id>` asset referenced in
`audio.narration.segments` resolves on disk with a matching digest. A missing,
stale, or unresolvable handoff or narration asset is a blocker — send it back to
assets rather than rendering a silent or empty track. A source-only film skips
these narration-handoff checks.

Never silently substitute a runtime. If HyperFrames was locked and is
unavailable, stop and escalate — do not route to Remotion or ffmpeg without user
approval and a logged `render_runtime_selection` decision.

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
unchanged result. The current Studio Apply route writes `awaiting_human` even though
compose is automatic and can route a final-review document to `render_report`.
Treat both as implementation limitations: do not request Compose approval or apply
the final review to the wrong artifact. Verify both exact artifacts, record compose's
`completed` result through the normal checkpoint API, and report the routing and
automatic-stage Apply limitations.

### Step 6: Checkpoint

Write `checkpoint_compose.json` with `status: "completed"` and both artifacts.
Compose does not gate, but the exact final-picture digest travels to publish.

## Quality Checklist

- [ ] Rendered with the locked `render_runtime`, unchanged
- [ ] Selected `narration_handoff` digest matches the current Studio approval; every narration segment resolves; source-only branch skips this check
- [ ] Output file exists, plays, and matches the approved target
- [ ] Duration within 5%
- [ ] Selected narration audible and aligned; music balanced under speech
- [ ] At least 4 frames inspected; no black frames or broken overlays
- [ ] `final_review.status` is `pass`
- [ ] `render_report` and `final_review` validate against their schemas
- [ ] Final-picture record binds exact path, sha256 digest, runtime, probe, audio, and optional narration-alignment evidence
- [ ] Checkpoint `completed`; no gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Locked runtime unavailable | Structured blocker; escalate; no silent fallback |
| Render fails | Fix, re-render, re-probe; do not gate a broken file |
| Audio imbalance | Re-mix and re-render |
| Selected narration drift from stable lines | Send back to the affected stable line and its required upstream gate, then re-derive downstream work |
| Rendered file replaced or re-rendered | Treat as a new final picture; repeat probe/review and reopen export approval |
