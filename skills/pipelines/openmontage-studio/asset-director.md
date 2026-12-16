# Asset Director — OpenMontage Studio Pipeline

## When to Use

You are the assets stage of an `openmontage-studio` film. You have an approved
`narration_lines` artifact and an approved `scene_plan`. Your job is to produce
every asset the plan requires, record provenance and rights, and stay inside the
approved budget.

This is a human gate. The user reviews the generated assets — the Backlot
filmstrip and narration tab — before any draft render.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/asset_manifest.schema.json` | Artifact validation |
| Prior artifact | `narration_lines` | Line ids, text, approved digest, selected AI33 takes and timed transcripts |
| Prior artifact | `scene_plan` | Required assets per scene |
| Take ledger | `projects/<project-id>/narration_takes/<line-folder>/index.json` | Selected AI33 take and local ASR transcript per line |
| Prior artifact | `proposal_packet` | Approved tool path, budget, voice plan |
| Registry | `registry.get_by_capability(...)` | Real providers and status |
| Layer 3 | Tool `agent_skills` | Provider-specific prompting |

## Process

### Step 1: Read the plan

List every `required_asset` from the scene plan and every narration line. For
each, decide generate, source, or use the approved narration take. Read the
proposed budget and the approved voice plan before spending anything.

### Step 2: Read the AI33 take ledger; a selected take is not yet an asset

Backlot takes live under `projects/<project-id>/narration_takes/<line-folder>/`.
Narration uses AI33 clone-voice takes only; there is no microphone recording.
Each folder's `index.json` names the `line_id`, the `selected_take_id`, and every
take's `take_id`, `file`, `mime`, `bytes`, `sha256`, `duration_seconds`,
synthetic provenance (`voice_id`, `voice_name`, `decision_id`,
`narration_digest`), and local ASR transcript with word timings.

A selected take is a candidate source, not a production asset: nothing in the
asset plan references it until Step 7 copies it under `assets/audio/`, adds its
manifest entry, and writes the handoff ledger. Treat "every line has a selected
AI33 take" as input to the handoff, never as narration satisfied. Also check
`music_library/` before generating music. Do not pay to regenerate something the
user already generated or supplied.

### Step 3: Announce before spending

Before the first paid call, state the tool, provider, model or voice ID, reason,
and whether it is a sample or a batch. Announce every provider or model switch
and get approval when the change is material.

### Step 4: Generate in samples first

Generate one sample per asset family, review it, then batch. Narration was
sampled and consented per batch in `narration_lines`; regenerate it here only
when a line is revised and re-gated. Apply the voice performance plan: pacing,
pauses, emphasis, pronunciation guides.

### Step 5: Read Layer 3 skills

Before calling any generation tool, read the skills named in its `agent_skills`
field. Provider-specific prompt structure and parameters are the difference
between usable and cinematic output.

### Step 6: Write assets under the project

Every asset goes under `projects/<project-id>/assets/<type>/` with an explicit
`output_path`. Assets written elsewhere are invisible to the board and violate
the workspace contract.

### Step 7: Materialize the narration handoff

A selected AI33 take becomes a production asset only through this step. For
every line in the approved `narration_lines` artifact:

1. Read its take folder `projects/<project-id>/narration_takes/<line-folder>/index.json`
   and the `selected_take_id`. No selected AI33 take blocks the gate for that
   line. The selected take carries automatic local ASR transcript evidence with
   word timings; write a separate transcript JSON under
   `assets/audio/transcripts/` and carry that path, language, take id, and
   word-timed evidence in the open
   `asset_manifest.metadata.narration_handoff` row. Verify the evidence belongs
   to the selected take; it supports review/caption work and never replaces
   narration text or audio.
2. Copy the selected take to `assets/audio/<line_id><ext>`, where `<ext>` is the
   take's real extension from its `mime`. Copy, never move: the take folder is
   Backlot's ledger and a later reselect must not break it.
3. Hash the copy and record it in the ledger row. A byte-for-byte copy must equal
   the take's `sha256`; a mismatch means the copy is not the selected audio, so
   stop and re-copy rather than record it.
4. Add one `asset_manifest` entry for the line and one handoff ledger row.

If the runtime cannot read the take's container, transcode to `.wav` at copy time,
record `transcoded: true` plus both digests, and keep the take's own `sha256` as
provenance. A byte-for-byte copy is the default.

Read the take's `label` and `provenance` before classifying it. AI33 takes are
synthetic: record `state: "synthetic_voice"` with the take's `voice_id`,
`voice_name`, consent `decision_id`, and `narration_digest`. A paid synthetic
line written directly under `assets/audio/` is recorded the same way and adds
its `cost_usd` and consent `decision_id`.

Keep the join outside `narration_lines`: that artifact rejects unknown fields, so
`take_id` and the asset id live in the manifest entry and the ledger, bound to
the narration artifact's digest. The manifest item also rejects unknown fields:
its asset id is `id` (there is no `asset_id` or `status` field), so the ledger
row's `asset_id` points at that `id`, and status travels in `subtype` plus the
ledger's `state`. `line_id` and `take_id` go into `generation_summary` text and
the ledger row, never as extra asset fields.

The manifest entry uses only existing schema fields:

```json
{
  "id": "narration-s02-l003-en",
  "type": "narration",
  "subtype": "synthetic_voice",
  "path": "assets/audio/s02-l003-en.wav",
  "source_tool": "tts_selector",
  "provider": "ai33",
  "scene_id": "scene-02",
  "format": "wav",
  "duration_seconds": 4.2,
  "cost_usd": 0,
  "license": "synthetic-ai33",
  "generation_summary": "AI33 clone voice Aaron Ralby (clone_2698781) for line s02-l003-en, consent voice-consent-..., copied from narration_takes/s02-l003-en/take_20261215T101500123456Z.wav; sha256 9f2c..."
}
```

The asset `id` is `narration-<line_id>`; `scene_id` is the line's scene. Every
AI33 narration line uses `type: "narration"`, `subtype: "synthetic_voice"`,
`source_tool: "tts_selector"`, `provider: "ai33"`, its real `cost_usd`, and the
same id scheme. Write the file under `assets/audio/` with the same naming.

Record the ledger at `asset_manifest.metadata.narration_handoff` (open metadata,
so no schema change) with the narration digest once per artifact:

```json
{
  "narration_artifact_digest": "<sha256 of artifacts/narration_lines.json>",
  "narration_artifact_path": "artifacts/narration_lines.json",
  "lines": [
    {
      "line_id": "s02-l003-en",
      "scene_id": "scene-02",
      "language": "en",
      "state": "synthetic_voice",
      "take_id": "take-20261215T101500123456Z",
      "take_source_path": "narration_takes/s02-l003-en/take_20261215T101500123456Z.wav",
      "take_sha256": "9f2c...",
      "asset_id": "narration-s02-l003-en",
      "asset_path": "assets/audio/s02-l003-en.wav",
      "copy_sha256": "9f2c...",
      "transcoded": false,
      "voice_id": "clone_2698781",
      "voice_name": "Aaron Ralby",
      "decision_id": "voice-consent-...",
      "transcript": {
        "path": "assets/audio/transcripts/s02-l003-en_take-20261215T101500123456Z.json",
        "language": "en",
        "take_id": "take-20261215T101500123456Z"
      }
    }
  ]
}
```

An AI33 take row records `state: "synthetic_voice"`, the take fields, the
`voice_id`, `voice_name`, and consent `decision_id`. A paid synthetic line
generated directly into `assets/audio/` has no Backlot take and therefore omits
the take fields.

`narration_artifact_digest` is the sha256 of the raw bytes of
`artifacts/narration_lines.json`, the same value Backlot reports as
`artifact_digest` from `GET /api/studio/<project-id>/narration`. Confirm the two
agree before writing the ledger: a digest that matches nothing Backlot shows is
not bound to the approved revision.

### Step 8: Build the asset manifest

Each entry needs id, type, path, `source_tool`, and `scene_id`, plus prompt,
seed, model, cost, duration, and rights where applicable. Narration entries come
from Step 7 and carry its provenance summary. Validate against the schema.

### Step 9: Verify, validate the handoff, and gate

Verify every path resolves to a real file on disk, check style consistency
across images and clips, and total the spend against the approved budget.

Then validate the handoff before any checkpoint write:

- every `narration_lines` line has exactly one ledger row and one manifest entry;
- every row's `asset_path` resolves inside the project and its digest matches the
  copied file;
- every row's `take_id` still equals the line's current `selected_take_id` in the
  AI33 take ledger, and its `voice_id` and consent `decision_id` match the
  approved narration batch;
- `narration_artifact_digest` equals the digest of the narration artifact the
  `narration_lines` gate approved.

A missing, duplicate, stale, or unverified row means the narration handoff is
absent: the assets stage cannot complete, and the checkpoint stays un-gated until
the handoff exists. Write `checkpoint_assets.json` with `status: "awaiting_human"`,
the artifact, and a gate record in open checkpoint metadata:

```json
"metadata": {
  "narration_handoff": {
    "verified": true,
    "line_count": 42,
    "narration_artifact_digest": "<sha256 of artifacts/narration_lines.json>"
  }
}
```

The checkpoint's inline `asset_manifest` carries the full ledger, so the gate
record and the per-line rows travel together. Present the asset list, the
filmstrip, the narration handoff count, and the spend, then end the turn.

## Quality Checklist

- [ ] Every `required_asset` from the scene plan exists
- [ ] Every narration line has a selected AI33 take with local ASR word timings
- [ ] Every selected AI33 take is copied under `assets/audio/` with a matching digest
- [ ] Every line has exactly one manifest entry and one handoff ledger row
- [ ] Every handoff row names `line_id`, asset id, path, `take_id`, `voice_id`, consent `decision_id`, and transcript evidence
- [ ] `narration_artifact_digest` matches the approved narration artifact
- [ ] Every manifest path resolves to an existing file under the project
- [ ] Costs recorded per asset and total inside the approved budget
- [ ] Rights and provenance recorded for sourced media
- [ ] Style consistent across images and clips
- [ ] Paid calls announced; material swaps approved and logged
- [ ] `asset_manifest` validates against its schema
- [ ] Checkpoint is `awaiting_human` with the verified handoff; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Provider unavailable | Surface the family as degraded or blocked; do not silently substitute |
| Over budget mid-run | Stop, report spend, present cheaper options, wait |
| Generated asset lacks rights | Do not use it; source a cleared alternative |
| A line needs a new AI33 take | Revise `narration_lines` and re-gate before assets |
| No selected AI33 take for a line | Block that line; select or generate a consented AI33 take in Backlot |
| Selected take lacks timed transcript | Re-run local ASR for the selected take before the handoff |
| Copied take digest differs | Re-copy from the take folder; never record an unverified copy |
| AI33 take reselected after materialization | Re-run Step 7 for that line, update the row, re-verify |
