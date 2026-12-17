# Narration Director — OpenMontage Studio Pipeline

## When to Use

Use this director only when the user explicitly selects optional translation
and/or AI33 narration for an `openmontage-studio` film. You have a
Backlot-Studio-approved source `script`; scene planning follows the applicable
setup gates. A source-only film skips this stage's translation, paid generation,
ASR, and narration approval requirements.

Your job is to produce or validate the canonical `narration_lines` artifact and
its readable, editable, versioned Studio projection: stable source-line identity,
optional reviewed translation, optional per-line AI33 clone-voice audio, automatic
local ASR word timings, and reviewed full-track playback. Backlot Studio is the
approval authority; chat prepares candidates and never approves this gate.

This is a human gate when narration is selected. Revisions after this gate touch
the smallest affected lines and invalidate every dependent downstream review.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/narration_lines.schema.json` | Artifact validation; report drift if it requires per-language identities |
| Prior artifact | `script` | Agent-authored source-language text, sections, optional delivery cues |
| Backlot | `GET /api/studio/<project-id>/narration` | Rendered line view |
| Backlot | Narration Studio | Optional editable translation, per-line AI33 generation, full-track playback, word highlight, approvals and receipts |
| Provider routes | `openmontage-provider-routes`, `ai33-tts` | Optional A6 translation previews, exact AI33 clone voice IDs, sample-first consent, failure handling |
| Meta | `skills/meta/voice-performance-director.md` | Optional per-line delivery |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Confirm the optional branch

Record whether the user selected translation, narration, both, or neither. For a
source-only film, stop here and hand the approved source script to scene planning;
do not require a target language, A6 call, AI33 take, ASR evidence, or narration
receipt. If the current manifest or schema makes these mandatory, report the
implementation drift rather than generating paid media to satisfy it.

### Step 2: Reconcile early Backlot preparation

If Backlot has `metadata.prepared_in_backlot: true`, verify its `script_revision`
against the Studio-approved `script` checkpoint artifact and receipt. Treat the
prepared material as a candidate projection, not an approved production artifact.
Preserve each stable source-line ID and take folder when the source text is
unchanged. If source text changed, create a new narration revision, preserve the
line ID, and invalidate dependent takes; never bind an old take to new text or
silently renumber the line.

Before scene planning, a line may carry a stable script-section join as its
provisional `scene_id`. Scene planning owns visual grouping and references the
line IDs without changing spoken text or timing. A visual-only remapping
invalidates the scene plan and downstream work; a narration content or timing
change also reopens narration. The stage agent owns reconciliation and the Studio
gate; Backlot preparation does not approve pipeline work.

### Step 3: Slice the source script into stable lines

Break each script section into spoken lines: one breath group or sentence that a
single take can carry. Keep the script's section id on every line. A line that
spans two script sections is split, not stretched.

Assign one stable source-line ID per spoken line, using a deterministic scheme
such as `s02-l003`, with lowercase letters, digits, and hyphens only and at most
80 characters. Optional translations, takes, ASR evidence, scenes, assets, and
exports attach to this same ID; do not create a separate identity merely because
a language is added. Never reuse an ID for different text and never silently
renumber: a source-text change creates a new narration revision under the same ID
and invalidates dependent takes and downstream reviews. If the current schema
requires language-suffixed rows or duplicate identities, report that contract
drift instead of silently following it.

The take folder is derived from the ID with other characters collapsed to `-` and
truncated at 80, so treat the charset and length as part of the contract.

### Step 4: Optionally preview, review, and apply translation

Only after an explicit user action, produce optional target-language text from
the approved source. A6 through `llm_selector` returns an unsaved translation
preview; it never authors or edits the source script and never writes directly to
canonical production JSON. The user reviews and edits every previewed line, saves
the reviewed translation, then explicitly applies the canonical revision through
validation and re-derivation.

Saving reviewed translation is separate from narration approval. It does not imply
that audio exists, that ASR ran, or that narration is approved. Applying a saved
translation invalidates dependent takes, ASR review, scene plan, assets, compose,
and export. Keep numbers, names, and units correct; flag overflow in notes so scene
planning can absorb it. Reuse an existing reviewed translation only when it binds
to the exact current source revision.

### Step 5: Add optional per-line direction

When narration is selected, carry any script delivery cues into `direction` in
plain language (`warm and slow, lift on "two hundred"`). Add
`pronunciation_guides` for names and terms and `caption_direction` (`ltr`, `rtl`,
`auto`) where the language needs it.

### Step 6: Generate optional AI33 narration and attach local ASR timings

Use AI33 clone voice IDs only; there is no microphone recording. Resolve the exact
clone voice ID from the live AI33 clone catalog and keep the exact returned
`voice_id` and name. A missing or ambiguous match fails closed; never substitute
another provider or clone, and never create a clone to satisfy a narration request.

Paid AI33 narration is sample-first and consented per batch in Backlot Studio.
Before any paid call, bind the batch's immutable consent to the exact
script/narration revision, exact clone voice ID and name, exact stable line IDs
and count, reviewed sample, speed/settings, output paths, and unquoted spend. A
broad "go ahead", chat reply, translation save, or earlier gate never covers it.
Generate one request per selected line with its stable source-line ID through
`tts_selector`. Keep the selected AI33 take and automatic post-generation local
ASR word timings from `transcriber` in the line's Backlot take ledger. The local
ASR transcript is review evidence for follow-along and captions; it never replaces
source or translated text.

There is no silent substitution. An ambiguous or timed-out paid request stops the
batch for deliberate reconciliation and has no automatic retry. Follow
`openmontage-provider-routes` and `ai33-tts`.

### Step 7: Set timings from the selected narration track

When narration is selected, give each line `start_seconds` and `end_seconds` from
its approved narration audio and local word-timed transcript. Lines play in order
without overlap unless deliberately layered and stated in notes. These approved
lines own the spoken timeline; scene planning references but does not silently
alter it.

### Step 8: Review full-track playback in Backlot Studio

The intended Backlot Narration Studio contract is the compose-style voice
workbench: full-track playback across selected lines, per-line controls, seek,
auto-advance, and synchronized word-level highlight of source and optional target
text using local ASR word timings. Confirm every selected line has a selected AI33
take and timed transcript, and that highlighted words follow the audio.

### Step 9: Write the canonical artifact and readable projection

Write `projects/<project-id>/artifacts/narration_lines.json`, validate it against
the registered schema, and save the readable, editable, versioned projection with
`PUT /api/studio/<project-id>/documents/narration-lines`
(`kind: "narration_lines"`). Show synchronized/draft/stale/approved state and the
revision and digest for both. Projection edits require explicit canonical apply,
validation, and re-derivation; never create a parallel format or synchronize
silently.

Keep `narration_lines` inside its strict schema. A line carries no `take_id`,
`asset_id`, or approval `status` field. Take provenance written into artifact
metadata after approval changes the digest and reopens the gate; the asset handoff
ledger is the source of truth for the take/asset join.

### Step 10: Verify Backlot Studio renders it

Load the Studio Narration tab and confirm line count, stable IDs, languages, text,
selected AI33 takes, and timed transcripts match the canonical artifact. Backlot
reads `projects/<project-id>/artifacts/narration_lines.json` or the
`narration_lines` checkpoint artifact; if the tab is empty, fix the path or
checkpoint inline shape and report any missing projection behavior. Never create a
parallel format.

### Step 11: Studio gate

Write `checkpoint_narration_lines.json` with `status: "awaiting_human"` and the
canonical artifact. In Backlot Studio present the stable line count, optional
language coverage, selected AI33 take and timed transcript coverage, projection and
artifact digests, translation overflow, and exact paid consent/spend. Provide the
review link and end the turn. Chat never marks the gate approved.

Studio approval appends an immutable receipt binding the project, stage, actor,
timestamp, projection version/digest, canonical artifact digest, and review
fingerprint. The assets handoff ledger binds to this digest, so a later explicitly
applied edit reopens the narration gate and invalidates the handoff and every
affected downstream stage.

## Paid Voice Boundary

Paid AI33 narration is a separate optional batch decision from translation review
and the narration gate. Each batch needs exact Backlot Studio consent, a broad
"go ahead" or earlier gate never covers it, and a paid voice call is never a free
take or a reason to substitute another provider or clone. Production audio enters
only through the validated asset handoff, not direct synthesis into assets.

## Take Ledger Boundary

Backlot's Narration Studio may prepare material before this stage. Treat that work
as candidate input: validate source text, stable line IDs, optional target
language, and script revision, then preserve the normal Studio gate for the
canonical `narration_lines` artifact. AI33 takes live under
`projects/<project-id>/narration_takes/<line-folder>/`; each line has an
`index.json` holding its stable `line_id`, `selected_take_id`, and every take's
`take_id`, file, sha256, mime, bytes, duration, synthetic provenance, and local
ASR transcript with word timings. That ledger is Backlot-owned: write it only
through the take routes, never by hand.

A selected AI33 take is a candidate source, not a production asset. The asset stage
copies each selected take under `assets/audio/` and records the line/take/scene
join in its validated handoff ledger. Until that handoff exists, a narrated line is
not satisfied for the assets gate.

## Quality Checklist

- [ ] User explicitly selected translation and/or narration; source-only branch skips paid and ASR requirements
- [ ] Every source line has one stable ID shared across translations, takes, scenes, assets, and exports
- [ ] Source text matches the Studio-approved script revision exactly
- [ ] Optional translation is reviewed, saved, and explicitly applied separately from narration approval
- [ ] A6 produced only an unsaved preview and never authored source text
- [ ] Optional per-line direction and pronunciation guides present where needed
- [ ] Timings follow the selected narration track and word timings
- [ ] No duplicate or silently renumbered stable line ID
- [ ] Every selected narrated line has a selected AI33 take with automatic local ASR word timings
- [ ] Full-track playback, line controls, seek, auto-advance, and synchronized source/target highlight verified when selected
- [ ] Paid batches have exact Backlot Studio consent for revision, clone voice, stable line IDs, sample, settings, outputs, and spend
- [ ] No take, asset, or approval-status field added to any line
- [ ] `narration_lines` validates against its registered schema or schema drift is reported
- [ ] Backlot Studio projection and Narration tab show the same lines, languages, text, takes, transcripts, and digest state
- [ ] Checkpoint is `awaiting_human`; Studio review link is provided; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Narration not selected | Skip translation, paid generation, ASR, and narration gate; continue from approved source script |
| Artifact name unregistered | Register schema + `ARTIFACT_NAMES`, or report unvalidated storage |
| Schema requires per-language duplicate identities | Report settled-contract drift; preserve stable source-line identity rather than silently renumbering |
| Narration tab or projection is empty | Fix artifact path, projection, or checkpoint inline shape; no parallel format |
| Translation overflows its slot | Flag in notes and adjust the visual scene plan before assets |
| User edits source text | Create a new narration revision under the stable line ID, invalidate dependent takes/downstream work, explicitly apply, and re-gate in Studio |
| User edits translation | Review, save, and explicitly apply; invalidate dependent takes and downstream work; translation save is not narration approval |
| AI33 voice ID missing or ambiguous | Stop; do not pick another clone or provider |
| Paid request ambiguous | Stop the batch for deliberate reconciliation and report; no automatic retry |
| Selected take lacks timed transcript | Re-run local ASR for the selected take before the Studio gate |
| Scene plan changes only visual grouping | Re-derive and re-gate scene plan/downstream work; preserve narration IDs, text, and timing |
| Narration content or timing changes | Reopen narration and every affected downstream gate in Studio |
