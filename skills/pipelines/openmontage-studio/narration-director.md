# Narration Director — OpenMontage Studio Pipeline

## When to Use

You are the narration lines stage of an `openmontage-studio` film. You have an
approved `script`; scene planning follows this stage. Backlot may already contain
a candidate line artifact prepared from the approved script. Your job is to
produce or validate the canonical `narration_lines` artifact and complete
narration before the scene plan: one stable entry per spoken line per delivered
language, English source and Sinhala editable translation, per-line AI33
clone-voice audio, automatic local ASR word timings, and a reviewed full-track
playback.

This is a human gate and the pivot of the Studio workflow: revisions after this
gate should touch the smallest number of lines, not the whole track. Narration
is completed here, before scene planning.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/narration_lines.schema.json` | Artifact validation |
| Prior artifact | `script` | Source-language text, sections, delivery cues |
| Backlot | `GET /api/studio/<project-id>/narration` | Rendered line view |
| Backlot | Narration Studio | Editable translation, per-line AI33 generation, full-track playback, word highlight |
| Provider routes | `openmontage-provider-routes`, `ai33-tts` | AI33 clone voice IDs, sample-first, consent, failure handling |
| Meta | `skills/meta/voice-performance-director.md` | Per-line delivery |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Reconcile early Backlot preparation

If Backlot has `metadata.prepared_in_backlot: true`, verify its `script_revision`
against the approved `script` checkpoint artifact. Preserve each existing line
id and take folder when the source section text is unchanged. If the line source
changed, retire that line, record the change in notes, and create a new line id;
never bind an old take to new text. Use the script section id as the stable
provisional `scene_id` join; scene planning follows narration and adopts the
approved line scene ids and timings. If a later scene plan changes a line's
`scene_id`, update `narration_lines` and re-gate. The stage agent owns that
reconciliation and gate; Backlot preparation does not approve pipeline work.

### Step 2: Slice the script into lines

Break each script section into spoken lines: one breath group or sentence that a
single take can carry. Keep the script's section id on every line. A line that
spans two script sections is split, not stretched.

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

For each target language (English source and Sinhala translation in the intended
workflow), produce `translated_text` from the approved source text. The script
artifact stays monolingual; translation lives only here. Keep numbers, names, and
units correct; if a translation needs more words than its slot, flag it in notes
so the scene plan can absorb it before assets. In Backlot's Narration Studio the
translation is editable per line; A6 translation through `llm_selector` is a
preview until the user reviews and saves it. If Backlot already contains
translations for this exact source artifact, review and reuse them instead of
repeating the translation. Check the target language and every line against the
script; incomplete or stale drafts must be corrected before the gate.

### Step 5: Add per-line direction

Carry the script's delivery cues into `direction` in plain language (`warm and
slow, lift on "two hundred"`). Add `pronunciation_guides` for names and terms.
Set `caption_direction` (`ltr`, `rtl`, `auto`) where the language needs it.

### Step 6: Generate AI33 narration and attach local ASR word timings

Narration uses AI33 clone voice IDs only; there is no microphone recording.
Resolve the exact clone voice ID from the live AI33 clone catalog and keep the
exact returned `voice_id` and name; the default `Aaron Ralby` is used only when
the live catalog confirms `clone_2698781`. A missing or ambiguous match fails
closed; never substitute another provider or clone, and never create a clone to
satisfy a narration request.

Generate one request per line with its stable `line_id` and the exact approved
clone voice ID through `tts_selector` (AI33 route). Keep the selected AI33 take
and its automatic post-generation local ASR word timings from `transcriber` in
the line's Backlot take ledger. The local ASR transcript is review evidence for
follow-along and captions; it never replaces `source_text` or `translated_text`.

Paid AI33 narration is sample-first and consented per batch: bind each batch's
consent to the exact script/narration revision, exact clone voice ID and name,
exact line IDs and count, output paths, and unquoted spend. Each batch needs its
own consent in this run; a changed voice or revision is a new decision and a new
consent. There is no silent substitution, and an ambiguous paid request stops the
batch with no automatic retry. Follow `openmontage-provider-routes` and
`ai33-tts`.

### Step 7: Set timings from the narration track

Give each line a `start_seconds` and `end_seconds` from its approved narration
audio and local word-timed transcript. Lines play in order without overlap unless
deliberately layered and stated in notes. The scene plan follows these timings
and covers the full track.

### Step 8: Review full-track playback in Backlot

The intended Backlot Narration Studio contract is the compose-style voice
workbench: full-track playback across lines, per-line controls, seek,
auto-advance, and synchronized word-level highlight of the English script and
Sinhala translation using the local ASR word timings. Confirm every line has a
selected AI33 take and timed transcript, and that the highlighted words follow
the audio.

### Step 9: Write the artifact

Write `projects/<project-id>/artifacts/narration_lines.json`, validate it against
the schema, and confirm the artifact name is registered in
`schemas/artifacts/__init__.py`. An unregistered name is stored without
validation — report that instead of claiming a validated artifact.

### Step 10: Verify Backlot renders it

Save the readable copy with
`PUT /api/studio/<project-id>/documents/narration-lines`
(`kind: "narration_lines"`), then load the Studio Narration tab and confirm line
count, languages, text, selected AI33 takes, and timed transcripts. Backlot reads
`projects/<project-id>/artifacts/narration_lines.json` or the
`narration_lines` checkpoint artifact; if the tab is empty, fix the path or the
checkpoint inline shape — never create a parallel format.

### Step 11: Gate

Write `checkpoint_narration_lines.json` with `status: "awaiting_human"` and the
artifact. Present the line count per language, the artifact's sha256 digest,
selected AI33 take and timed transcript coverage, any translation overflow, and
paid consent/spend, then end the turn. The assets handoff ledger binds to this
digest, so a later edit here reopens the narration gate and invalidates the
handoff.

## Paid Voice Boundary

Paid AI33 narration is a separate batch decision from the narration gate: each
batch needs its own exact consent (Step 6), a broad "go ahead" or earlier gate
never covers it, and a paid voice call is never a free take or a reason to
substitute another provider or clone.

## Take Ledger Boundary

Backlot's Narration Studio may prepare material before this stage. Treat that
work as candidate input: validate source text, line ids, target language, and
script revision, then preserve the normal human gate for the canonical
`narration_lines` artifact. AI33 takes live under
`projects/<project-id>/narration_takes/<line-folder>/`; each line has an
`index.json` holding its `line_id`, `selected_take_id`, and every take's
`take_id`, file, sha256, mime, bytes, duration, synthetic provenance, and local
ASR transcript with word timings. That ledger is Backlot-owned: write it only
through the take routes, never by hand.

A selected AI33 take is a candidate source, not a production asset. The asset
stage copies each selected take under `assets/audio/` and records the line/take
join in its handoff ledger. Until that handoff exists, a narrated line is not
satisfied for the assets gate.

Keep `narration_lines` inside its strict schema. A line carries no `take_id`,
`asset_id`, or `status` field — the schema rejects unknown fields. The artifact's
top-level `metadata` object is open, but take provenance written there after the
gate changes the artifact digest and reopens the gate; the assets handoff ledger
is the source of truth for the join, bound to this artifact's sha256 digest.

## Quality Checklist

- [ ] One entry per spoken line per delivered language
- [ ] Every line has a stable `line_id` and a `scene_id` join
- [ ] Source text matches the approved script revision exactly
- [ ] English source and Sinhala translation are complete and editable
- [ ] Per-line direction and pronunciation guides present where needed
- [ ] Timings follow the approved narration track and word timings
- [ ] No duplicate `line_id`
- [ ] `line_id` uses lowercase letters, digits, and hyphens only
- [ ] Every line has a selected AI33 take with automatic local ASR word timings
- [ ] Full-track playback, line controls, seek, auto-advance, and synchronized script and Sinhala word highlight verified
- [ ] Paid batches have exact revision, clone voice ID, line IDs, and consent
- [ ] No take, asset, or status field added to any line
- [ ] `narration_lines` validates against its schema and is registered
- [ ] Backlot Narration tab shows the same line count, languages, text, takes, and transcripts
- [ ] Checkpoint is `awaiting_human` with the artifact digest presented; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Artifact name unregistered | Register schema + `ARTIFACT_NAMES`, or report unvalidated storage |
| Narration tab shows nothing | Fix artifact path or checkpoint inline shape; no parallel format |
| Translation overflows its slot | Flag in notes and adjust the scene plan before assets |
| User edits one line | New line id or revised text, new artifact version, re-gate |
| AI33 voice ID missing or ambiguous | Stop; do not pick another clone or provider |
| Paid request ambiguous | Stop the batch and report; no automatic retry |
| Selected take lacks timed transcript | Re-run local ASR for the selected take before the gate |
| Scene plan changes a line's scene id | Update `narration_lines` and re-gate before assets |
