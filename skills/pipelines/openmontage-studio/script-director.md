# Script Director — OpenMontage Studio Pipeline

## When to Use

You are the script stage of an `openmontage-studio` film. You have an approved
`proposal_packet` with a selected concept, a runtime, a playbook, a duration
target, and a voice performance plan. Your job is to write the monolingual
script that later stages slice into narration lines and then scenes.

This is a human gate. The script is the contract narration lines, the scene
plan, and asset work all follow.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/script.schema.json` | Artifact validation |
| Prior artifact | `proposal_packet` | Selected concept, duration, tone, voice plan |
| Prior artifact | `research_brief` | Data points and sources to cite |
| Meta | `skills/meta/voice-performance-director.md` | Delivery, pacing, emphasis |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Extract the contract

From the approved concept: hook, structure, duration target, audience, tone, key
points, core message, and call to action. From `production_plan`: playbook,
renderer family, and complexity budget. Confirm the duration target in words at
the planned pace; state the word count band you are writing to.

### Step 2: Outline the arc

Write a section-by-section outline that covers hook, setup, build, climax, and
landing. Assign each section a duration. The total must land within 10% of the
approved target.

### Step 3: Write the narration

Write the spoken text section by section. The script is monolingual — write in
the source language only. Keep sentences speakable: short clauses, concrete
nouns, no nested parentheticals. Mark speaker directions and delivery cues per
section (`pace`, `energy`, `emphasis_words`, pauses, delivery note, and a
provider-ready text variant with punctuation or SSML breaks).

### Step 4: Attach evidence

Every factual claim gets a `source_ref` pointing at a `research_brief` data point
or a URL. A claim with no source is cut or softened.

### Step 5: Plan enhancement cues

Add 1 cue per 8–10 seconds: overlay, b-roll, diagram, stat card, code snippet,
or animation. Cues describe intent, not final scene decisions — the scene plan
turns them into shots.

### Step 6: Write artifact and document

Write `projects/<project-id>/artifacts/script.json`, validate it, then save
`PUT /api/studio/<project-id>/documents/script` (`kind: "script"`) with a note
recording the duration and word count.

### Step 7: Review and gate

Run the reviewer against this stage's `review_focus`. Write
`checkpoint_script.json` with `status: "awaiting_human"` and the `script`
artifact, present the summary and findings, then end the turn.

## Quality Checklist

- [ ] Word count inside the duration band for the approved pace
- [ ] Arc holds from hook to landing
- [ ] Speaker directions and delivery cues present per section
- [ ] Provider-ready text variant present where the voice needs it
- [ ] Every factual claim carries a `source_ref`
- [ ] Enhancement cue density is 1 per 8–10 seconds
- [ ] Script is monolingual; no translations embedded
- [ ] `script` validates against its schema
- [ ] Backlot script document saved with duration and word count note
- [ ] Checkpoint is `awaiting_human`; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Duration drifts beyond 10% | Cut or expand sections before gate; do not gate a long script |
| A claim has no source | Soften or cut it; note the change in the document |
| Voice plan missing from proposal | Stop; the proposal must carry it |
| User edits during review | Re-derive the artifact, save a new document version, re-gate |
