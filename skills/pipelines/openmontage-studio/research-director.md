# Research Director — OpenMontage Studio Pipeline

## When to Use

You are the research stage of an `openmontage-studio` film. You have a channel
profile, a confirmed competitor list, a topic, a runtime, and a source language.
Your job is to produce a `research_brief` that grounds every later creative
decision in real evidence.

This stage has no human gate. Research is re-runnable and cheap to revise, so it
checkpoints as `completed` directly after review.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/research_brief.schema.json` | Artifact validation |
| Prior state | Backlot `GET /api/studio/<project-id>/channel` and `/competitors` | Audience, tone, niche, competitor context |
| Prior state | Brief document (`documents/brief`) | Runtime, angle, source language, constraints; no target-language requirement |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Process

### Step 1: Read the channel context

Read the channel profile and competitor records before searching. The profile
fixes audience, register, and language; the competitors fix the reference set.
If the channel profile is empty, stop and report it — do not invent one.

### Step 2: Map the content landscape

For the topic, find at least 3 existing pieces. For each, record title, source,
angle, what it covers, what it misses, and any engagement signal you actually
saw. A metric must name where it came from; never estimate a view count.

### Step 3: Gather specific evidence

Collect dated, sourced data points. Prefer primary sources: the paper, the
report, the filing, the documentation. Each data point needs a number, a
statement, a date, and a URL. If a claim cannot be sourced, it does not enter
the brief.

### Step 4: Read the audience

Pull real questions from real places: video comments, forum threads, review
sites, support threads. Quote or paraphrase what people actually asked, and
record the source. Invented audience questions are a review failure.

### Step 5: Derive angles

Produce at least 3 genuinely different angles. Each angle names its audience,
its structural approach, and the specific findings it is grounded in. Angles
must differ in hook or audience, not just wording.

### Step 6: Write the artifact and the document

Write `projects/<project-id>/artifacts/research_brief.json` and validate it
against the schema. Then save the readable, editable, versioned projection with
`PUT /api/studio/<project-id>/documents/research-brief`
(`kind: "research"`) and a change `note`. The canonical artifact is the production
source of truth; the document is its human projection. A projection edit changes
production data only through explicit canonical apply, validation, and
re-derivation, which marks affected downstream reviews stale.

### Step 7: Review and checkpoint

Run the reviewer against this stage's `review_focus`, fix critical findings,
then write `checkpoint_research.json` with `status: "completed"`,
`artifacts.research_brief`, and the pipeline type. No human gate.

## Quality Checklist

- [ ] Channel profile and competitors were read before searching
- [ ] At least 3 existing pieces mapped, each with a source
- [ ] At least 5 data points, each with number, date, and URL
- [ ] Audience questions are sourced, not invented
- [ ] At least 3 angles, each grounded in named findings
- [ ] `research_brief` validates against its schema
- [ ] Backlot research document saved with a change note

## Failure Handling

| Situation | Action |
|-----------|--------|
| Search surface unavailable | Report the gap, use what is verifiable, mark the brief degraded |
| Competitor metrics unavailable | Record the absence; never fabricate a number |
| Sources conflict | Keep both, date both, note the conflict in the brief |
