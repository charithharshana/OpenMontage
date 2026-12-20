# Publish Director — OpenMontage Studio Pipeline

## When to Use

You are the publish stage of an `openmontage-studio` film. You have a current
Compose receipt for the exact finished video that a person played and inspected in
Backlot Studio. Your job is to create the local export package and `publish_log`.

Publish is ungated. Compose is the pre-export finished-video human check. This
workflow ends at local delivery. External publishing — YouTube, TikTok, any
platform upload — is out of scope. `publish` here means verified local export.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/publish_log.schema.json` | Artifact validation |
| Schema | `schemas/artifacts/render_report.schema.json` | Rendered output paths and digest |
| Prior artifact | `final_review` | Passing inspection and exact finished-video identity |
| Prior receipt | Current Compose approval receipt | Authorization for this exact source file |
| Prior artifact | `proposal_packet` | Delivery promise and platform target |
| Tools | `export_bundle`, `subtitle_gen` | Package the delivery |

## Process

### Step 1: Verify the Compose receipt and exact finished video

Read `render_report.outputs`, `final_review.output_path`, and the final-picture
sha256 digest. Confirm the current Compose receipt binds that exact path/digest and
the reviewed render-report/final-review documents. The export must contain that
same file, not a fresh render or replacement with the same name. If the receipt is
missing, stale, or the file changed, stop and return to Compose review.

For Studio local export, call `export_bundle` with `studio_project_dir` and the
current `compose_approval_receipt_id`. The tool verifies the receipt and source
before creating the package. Do not bypass this with an ad-hoc copy or a fresh
render.

### Step 2: Package the exact local delivery

Run `export_bundle` to assemble the local export package: the approved MP4,
subtitles when available, metadata, narration manifest when narration was
selected, and export log. Write the package under the project’s export directory.
Confirm subtitles match the selected stable narration lines and caption direction
when present; a source-only package has no narration-manifest requirement.

### Step 3: Verify the export

The Studio export path verifies the copied video’s digest against the approved
source and probes the actual output: container, video codec, duration, resolution,
audio presence, and size. A mismatch or failed probe fails the export; do not
record it as complete. Record source/export digests and media-probe evidence in
`publish_log`.

### Step 4: Write the publish log and checkpoint

Write `publish_log` with one local entry: `status: "exported"`, `export_path`, a
timestamp, exact source/export digests, probe evidence, and metadata used. Do not
write a platform `published` status — nothing left the machine.

Save a readable, editable, versioned Studio projection beside the canonical log.
Write `checkpoint_publish.json` with `status: "completed"`,
`human_approval_required: false`, the publish log, and metadata naming the Compose
receipt used for verification. Publish does not create a second approval receipt.
A later re-export must revalidate the current Compose receipt and exact source.

## Quality Checklist

- [ ] Current Compose receipt matches the exact source path and digest
- [ ] Export contains the approved file, subtitles when available, metadata, and optional narration manifest
- [ ] Subtitles match selected stable narration lines and direction when present
- [ ] Source/export digests match and media-probe evidence is recorded
- [ ] Delivery is local; no external upload occurred
- [ ] `publish_log` records a local `exported` entry with path and final-picture identity
- [ ] Publish checkpoint is `completed` without a second human gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Compose receipt missing or stale | Stop; return to the finished-video check in Studio |
| Source file or digest differs from the receipt | Stop; render/review a new finished video in Compose |
| Export digest differs or probe fails | Do not record export; correct the package and verify again |
| Subtitle mismatch | Regenerate from selected stable narration lines and re-verify |
| User wants external publishing | Out of scope; end at local delivery |
| User re-exports | Revalidate the current Compose receipt and exact source before packaging |
