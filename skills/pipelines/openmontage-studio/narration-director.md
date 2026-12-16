# Narration Director — OpenMontage Studio Pipeline

## When to Use

You are the narration lines stage of an `openmontage-studio` film. You have an
approved `script` and an approved `scene_plan`. Backlot may already contain
human-prepared translations and local takes created before this stage. Your job is to produce or validate the
`narration_lines` artifact: one entry per spoken line per delivered language,
with stable ids so recorded takes, paid voice calls, captions, and edits all
point at the same unit.

This is a human gate and the pivot of the Studio workflow: revisions after this
gate should touch the smallest number of lines, not the whole track.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/narration_lines.schema.json` | Artifact validation |
| Prior artifact | `script` | Source-language text, sections, delivery cues |
| Prior artifact | `scene_plan` | Scene ids and timings |
| Backlot | `GET /api/studio/<project-id>/narration` | Rendered line view |
| Meta | `skills/meta/voice-performance-director.md` | Per-line delivery |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Reconcile early Backlot preparation

If Backlot has `metadata.prepared_in_backlot: true`, verify its `script_revision`
against the approved `script` checkpoint artifact. Preserve each existing line
id and take folder when the source section text is unchanged. If the line source
changed, retire that line, record the change in notes, and create a new line id;
never bind an old take to new text. When scene planning is approved, resolve
provisional `scene_id` values from `script_section_id` against the approved
`scene_plan` and update the candidate artifact before this stage's review gate.
The stage agent owns that reconciliation and gate; Backlot preparation does not
approve pipeline work.

### Step 2: Slice the script into lines

Break each script section into spoken lines: one breath group or sentence that a
single take can carry. Keep the script's section id on every line. A line that
spans two scenes is split, not stretched.

### Step 3: Assign stable line ids

Use a deterministic scheme, e.g. `<section>-l<nnn>-<language>` (`s02-l003-en`,
`s02-l003-si`), with lowercase letters, digits, and hyphens only, at most 80
characters. A line id is the key Backlot takes, consent records, and asset
entries use. Never reuse an id for different text, and never silently renumber:
add a new id and mark the old line retired in notes. The take folder is the id
with other characters collapsed to `-` and truncated at 80, so ids differing only
in those characters share one take folder — treat the charset and length as part
of the contract.

### Step 4: Translate and adapt

For each target language, produce `translated_text` from the approved source
text. The script artifact stays monolingual; translation lives only here. Keep
numbers, names, and units correct; if a translation needs more words than the
scene's slot, flag it in notes so the scene plan can absorb it before assets.
If Backlot already contains translations for this exact source artifact,
review and reuse them instead of repeating the translation. Check the target
language and every line against the script; incomplete or stale drafts must be
corrected before the gate.

### Step 5: Add per-line direction

Carry the script's delivery cues into `direction` in plain language (`warm and
slow, lift on "two hundred"`). Add `pronunciation_guides` for names and terms.
Set `caption_direction` (`ltr`, `rtl`, `auto`) where the language needs it.

### Step 6: Set timings against the scene plan

Give each line a `start_seconds` and `end_seconds` inside its scene's window.
Lines within a scene must not overlap unless deliberately layered, and that
must be stated in notes.

### Step 7: Write the artifact

Write `projects/<project-id>/artifacts/narration_lines.json`, validate it against
the schema, and confirm the artifact name is registered in
`schemas/artifacts/__init__.py`. An unregistered name is stored without
validation — report that instead of claiming a validated artifact.

### Step 8: Verify Backlot renders it

Save the readable copy with
`PUT /api/studio/<project-id>/documents/narration-lines`
(`kind: "narration_lines"`), then load the Studio Narration tab and confirm line
count, languages, and text. Backlot reads
`projects/<project-id>/artifacts/narration_lines.json` or the
`narration_lines` checkpoint artifact; if the tab is empty, fix the path or the
checkpoint inline shape — never create a parallel format.

### Step 9: Gate

Write `checkpoint_narration_lines.json` with `status: "awaiting_human"` and the
artifact. Present the line count per language, the artifact's sha256 digest, and
any translation overflow, then end the turn. The assets handoff ledger binds to
this digest, so a later edit here reopens the narration gate and invalidates the
handoff.

## Paid Voice Boundary

Paid AI narration is a separate, later decision. It needs its own explicit
consent bound to the exact script revision, the exact clone voice name, the
exact line ids and count, and the spend. Recording takes in Backlot is local and
needs no consent. Never treat a paid voice call as a "recorded take".

## Take Ledger Boundary

Backlot's local Narration Studio may prepare material before this stage. Treat
that work as candidate input: validate source text, line ids, target language,
and script revision, then preserve the normal human gate for the canonical
`narration_lines` artifact. A local faster-whisper transcript is evidence
attached to its take; compare it with the approved line and flag discrepancies
for human review. It never overwrites source or translated narration text.

Takes are recorded after this gate in Backlot and live under
`projects/<project-id>/narration_takes/<line-folder>/`; each line has an
`index.json` holding its `line_id`, `selected_take_id`, and every take's
`take_id`, file, sha256, mime, bytes, and duration. That ledger is Backlot-owned:
write it only through the take routes, never by hand.

A selected take is a candidate source, not a production asset. The asset stage
copies each selected take under `assets/audio/` and records the line/take join in
its handoff ledger. Until that handoff exists, a narrated line is not satisfied
for the assets gate.

Keep `narration_lines` inside its strict schema. A line carries no `take_id`,
`asset_id`, or `status` field — the schema rejects unknown fields. The artifact's
top-level `metadata` object is open, but take provenance written there after the
gate changes the artifact digest and reopens the gate; the assets handoff ledger
is the source of truth for the join, bound to this artifact's sha256 digest.

## Quality Checklist

- [ ] One entry per spoken line per delivered language
- [ ] Every line has a stable `line_id` and a `scene_id` from the scene plan
- [ ] Source text matches the approved script revision exactly
- [ ] Translations complete for every target language
- [ ] Per-line direction and pronunciation guides present where needed
- [ ] Timings sit inside their scene windows
- [ ] No duplicate `line_id`
- [ ] `line_id` uses lowercase letters, digits, and hyphens only
- [ ] No take, asset, or status field added to any line
- [ ] `narration_lines` validates against its schema and is registered
- [ ] Backlot Narration tab shows the same line count and languages
- [ ] Checkpoint is `awaiting_human` with the artifact digest presented; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Artifact name unregistered | Register schema + `ARTIFACT_NAMES`, or report unvalidated storage |
| Narration tab shows nothing | Fix artifact path or checkpoint inline shape; no parallel format |
| Translation overflows its slot | Flag in notes and adjust the scene plan before assets |
| User edits one line | New line id or revised text, new artifact version, re-gate |
