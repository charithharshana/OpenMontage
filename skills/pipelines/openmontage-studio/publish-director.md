# Publish Director — OpenMontage Studio Pipeline

## When to Use

You are the publish stage of an `openmontage-studio` film. You have a validated
`render_report` and a passing `final_review`. Your job is to produce the local
delivery package and `publish_log`, and to gate the final export.

This workflow ends at local delivery. External publishing — YouTube, TikTok,
any platform upload — is out of scope. `publish` here means export and handoff.

This is a human gate: the user approves the exact file that leaves the machine.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/publish_log.schema.json` | Artifact validation |
| Schema | `schemas/artifacts/render_report.schema.json` | Rendered output paths |
| Prior artifact | `final_review` | Passing inspection of the actual render |
| Prior artifact | `proposal_packet` | Delivery promise and platform target |
| Tools | `export_bundle`, `subtitle_gen` | Package the delivery |

## Process

### Step 1: Confirm the reviewed render

Read `render_report.outputs` and `final_review.output_path`. The export must be
the exact reviewed render, not a fresh render. If the files disagree, stop and
report it — re-rendering at publish silently bypasses the compose review.

### Step 2: Package the delivery

Run `export_bundle` to assemble the delivery: video, narration audio, subtitle
file, and metadata. Write the package under
`projects/<project-id>/renders/` or a named export directory inside the project.
Confirm the subtitle file matches the approved narration lines and caption
direction.

### Step 3: Verify the export

Probe the exported video: it exists, plays, matches the reviewed duration and
resolution, has the expected audio channels, and has a plausible size. Report
the path, duration, resolution, audio channels, and size.

### Step 4: Write the publish log

Write `publish_log` with one entry: the local export, `status: "exported"`, the
`export_path`, a timestamp, and the metadata used. Do not write a platform
`published` status — nothing left the machine.

### Step 5: Gate

Write `checkpoint_publish.json` with `status: "awaiting_human"`,
`artifacts.publish_log`, and the export summary. Present the file, its
properties, and the package contents, then end the turn. Approval binds to this
exact file; a re-export is a new version and reopens the gate.

## Quality Checklist

- [ ] Export is the exact file `final_review` inspected
- [ ] Package holds video, narration audio, subtitles, and metadata
- [ ] Subtitles match approved narration lines and direction
- [ ] Export probes clean: duration, resolution, channels, size
- [ ] Delivery is local; no external upload occurred
- [ ] `publish_log` records a local `exported` entry with its path
- [ ] `publish_log` validates against its schema
- [ ] Checkpoint is `awaiting_human`; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Export file differs from reviewed render | Stop; report the mismatch; do not approve |
| Subtitle mismatch | Regenerate from narration lines; re-verify |
| User wants external publishing | Out of scope; say so and end at local delivery |
| User re-exports | New file, new version, re-gate |
