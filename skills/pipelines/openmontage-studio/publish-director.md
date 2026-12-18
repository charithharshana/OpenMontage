# Publish Director — OpenMontage Studio Pipeline

## When to Use

You are the publish stage of an `openmontage-studio` film. You have a validated
`render_report` and a passing `final_review` that identifies the exact reviewed
final picture. Your job is to produce the local export package and `publish_log`,
and to gate that exact package in Backlot Studio.

This workflow ends at local delivery. External publishing — YouTube, TikTok,
any platform upload — is out of scope. `publish` here means export and handoff.

This is a Backlot Studio human gate: the user approves the exact reviewed file and
package, with an immutable receipt. Chat presents status and never approves.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/publish_log.schema.json` | Artifact validation |
| Schema | `schemas/artifacts/render_report.schema.json` | Rendered output paths and digest |
| Prior artifact | `final_review` | Passing inspection and exact final-picture identity |
| Prior artifact | `proposal_packet` | Delivery promise and platform target |
| Tools | `export_bundle`, `subtitle_gen` | Package the delivery |

## Process

### Step 1: Confirm the exact reviewed final picture

Read `render_report.outputs`, `final_review.output_path`, and the final-picture
sha256 digest. The export must contain the exact reviewed render, not a fresh
render or a replacement file with the same name. Verify the source file digest
still matches the review record. If paths or digests disagree, stop and report it —
re-rendering at publish bypasses compose review and reopens the final-picture
review.

### Step 2: Package the exact local delivery

Run `export_bundle` to assemble the local export package: the exact reviewed MP4,
subtitles when available, metadata, narration manifest when narration was
selected, and export log. Write the package under `projects/<project-id>/renders/`
or a named export directory inside the project. Record every package file's sha256
digest. Confirm subtitles match the approved stable narration lines and caption
direction when present; a source-only package has no narration-manifest
requirement.

### Step 3: Verify the export

Probe the exported video: it exists, plays, matches the reviewed duration,
resolution, audio channels, and final-picture digest, and has a plausible size.
Record media-probe evidence for the package. Report the path, duration, resolution,
audio channels, size, and package digests.

### Step 4: Write the publish log

Write `publish_log` with one entry: the local export, `status: "exported"`, the
`export_path`, a timestamp, the exact reviewed final-picture digest, package file
digests and probe evidence, and the metadata used. Do not write a platform
`published` status — nothing left the machine. Save a readable, editable,
versioned Studio projection beside the canonical log; projection edits require
explicit canonical apply and reopen export review.

### Step 5: Backlot Studio gate

Write `checkpoint_publish.json` with `status: "awaiting_human"`,
`artifacts.publish_log`, and the export summary. In Backlot Studio present the
file, its properties, exact final-picture and package digests, probe evidence, and
package contents; provide the review link, then end the turn.

Only Studio approval completes the gate and appends an immutable receipt binding
the project, stage, actor, timestamp, projection version/digest, canonical artifact
digest, final-picture digest, and review fingerprint. Approval binds to this exact
package; a re-export, replacement file, or explicitly applied revision is a new
version, invalidates affected downstream review, and reopens the gate. Once the
current receipt exists, the local pipeline is complete: do not reopen publish or
apply the approved log again.

## Quality Checklist

- [ ] Export contains the exact file and digest `final_review` inspected
- [ ] Package holds the reviewed video, subtitles when available, metadata, optional narration manifest, and export log
- [ ] Subtitles match approved stable narration lines and direction when present
- [ ] Every package file has a recorded digest and media-probe evidence
- [ ] Export probes clean: duration, resolution, channels, size, and reviewed digest
- [ ] Delivery is local; no external upload occurred
- [ ] `publish_log` records a local `exported` entry with path and final-picture identity
- [ ] `publish_log` and readable projection validate with synchronized canonical state
- [ ] Checkpoint is `awaiting_human`; Studio review link is provided; turn ends at the gate
- [ ] Completion requires a current Backlot Studio approval receipt, not a chat reply

## Failure Handling

| Situation | Action |
|-----------|--------|
| Export file or digest differs from reviewed final picture | Stop; report the mismatch; repeat final-picture review and do not approve |
| Subtitle mismatch | Regenerate from the approved stable narration lines; re-verify and reopen affected review |
| Package file digest or probe evidence missing | Complete the package evidence before presenting the Studio gate |
| User wants external publishing | Out of scope; say so and end at local delivery |
| User re-exports or replaces a file | New final-picture/package identity, new projection and canonical versions, stale downstream review, and a fresh Studio gate |
