# Script Director — OpenMontage Studio Pipeline

## When to Use

You are the script stage of an `openmontage-studio` film. You have a
Backlot-Studio-approved `proposal_packet` with a selected concept, a runtime, a
playbook, a duration target, and an optional voice performance plan. Your job is
to author the monolingual source script yourself that later stages slice into
stable narration lines and then visual scenes.

Do not call `llm_selector`, `a6_llm`, or any other external text generator for
source-script drafting or revision. A6 is reserved for an explicit Backlot Script-editor
reading preview after the source script exists. That preview is ephemeral UI only:
never ask for its language during setup, save it to canonical artifacts, create/select
narration, change gates, or include it in handoff.

This is a Backlot Studio human gate. The canonical script and its readable,
editable, versioned projection are the contract narration lines, the scene plan,
and asset work all follow.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/script.schema.json` | Artifact validation |
| Prior artifact | `proposal_packet` | Selected concept, duration, tone, optional voice plan |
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

### Step 3: Write the source narration

Author the spoken text yourself, section by section, without an external text
provider. The script is monolingual — write in the source language only. Keep
sentences speakable: short clauses, concrete nouns, no nested parentheticals.
When voice performance is selected, mark speaker directions and delivery cues per
section (`pace`, `energy`, `emphasis_words`, pauses, delivery note, and a
provider-ready text variant with punctuation or SSML breaks).

### Step 4: Attach evidence

Every factual claim gets a `source_ref` pointing at a `research_brief` data point
or a URL. A claim with no source is cut or softened.

### Step 5: Plan enhancement cues

Add 1 cue per 8–10 seconds: overlay, b-roll, diagram, stat card, code snippet,
or animation. Cues describe intent, not final scene decisions — the scene plan
turns them into shots.

### Step 6: Write canonical artifact and readable projection

Write `projects/<project-id>/artifacts/script.json`, validate it, then save the
readable, editable, versioned projection with
`PUT /api/studio/<project-id>/documents/script` (`kind: "script"`) and a note
recording the duration and word count. Show the projection and canonical artifact
as synchronized with their revision and digest. A later projection edit requires
explicit canonical apply, validation, and re-derivation; never update JSON
silently.

### Step 7: Review and Studio gate

Run the reviewer against this stage's `review_focus`. Write
`checkpoint_script.json` with `status: "awaiting_human"` and the `script`
artifact, present the projection, summary, findings, and digests in Backlot
Studio, provide the review link, then end the turn. Only Studio approval creates
the immutable receipt; chat does not approve. An applied revision invalidates this
receipt and all affected downstream reviews.

## Quality Checklist

- [ ] Word count inside the duration band for the approved pace
- [ ] Arc holds from hook to landing
- [ ] Speaker directions and delivery cues present per section
- [ ] Provider-ready text variant present only when optional voice performance needs it
- [ ] Every factual claim carries a `source_ref`
- [ ] Enhancement cue density is 1 per 8–10 seconds
- [ ] Script is monolingual; no translations embedded
- [ ] `script` validates against its schema
- [ ] Backlot script projection saved with duration and word count note and synchronized canonical digest
- [ ] Source script was agent-authored without A6 or another text provider
- [ ] Checkpoint is `awaiting_human`; Studio review link is provided; turn ends at the gate

## Failure Handling

| Situation | Action |
|-----------|--------|
| Duration drifts beyond 10% | Cut or expand sections before gate; do not gate a long script |
| A claim has no source | Soften or cut it; note the change in the document |
| Optional voice plan missing from proposal | Proceed source-only unless the user explicitly selects narration; then return to proposal |
| User edits projection during review | Explicitly apply, validate and re-derive the canonical artifact, save a new projection version, invalidate downstream reviews, and re-gate in Studio |
