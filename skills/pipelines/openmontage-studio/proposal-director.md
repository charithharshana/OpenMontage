# Proposal Director — OpenMontage Studio Pipeline

## When to Use

You are the proposal stage of an `openmontage-studio` film. You have a validated
`research_brief`, a channel profile, competitor context, and a scripted topic.
Your job is to present genuinely different concepts, an honest production plan
and informational cost estimate, and to lock the runtime before media generation.

This is the first editorial production-plan gate. AI33 voice and A6 image
generation use standing authorization and require no budget or cost confirmation;
other providers retain their approval policies. Chat presents the work and review
link but never approves the gate.

## Prerequisites

| Layer | Resource | Purpose |
|-------|----------|---------|
| Schema | `schemas/artifacts/proposal_packet.schema.json` | Artifact validation |
| Schema | `schemas/artifacts/decision_log.schema.json` | Decision audit trail |
| Prior artifact | `research_brief` | Grounding for every concept |
| Registry | `registry.provider_menu_summary()` | Real capability envelope |
| Meta | `skills/meta/taste-direction.md` | Design read and taste dials |
| Meta | `skills/meta/reviewer.md` | Self-review before checkpoint |

## Runtime Selection (required field — `render_runtime`)

Proposals must lock both a `renderer_family` (creative grammar) and a
`render_runtime` (technical engine).

**Mandatory workflow — present both runtimes, do not silently default:**

1. Query `video_compose.get_info()["render_engines"]`.
2. If both `remotion` and `hyperframes` are available, present both in plain
   language for this brief: what each is best at, its honest tradeoff, and your
   recommendation with the reason.
3. If only one is available, say so explicitly and record that constraint.
4. Ask the person to choose explicitly. Write that choice into
   `proposal_packet.production_plan.render_runtime` before presenting the proposal
   for Studio approval; approval locks the choice. For an older pending packet with
   no runtime, use Studio's explicit approval-time selector from its applicable
   options rather than applying an unchanged packet.
5. Log a `render_runtime_selection` decision in `decision_log` with both
   runtimes in `options_considered` (plus `ffmpeg` when it was realistic), the
   user's pick as `selected`, and the rationale as `reason`. An unavailable
   runtime is recorded as rejected with
   `rejected_because: "runtime not available on this machine"`.

A `render_runtime_selection` decision with only one option considered while both
were available is a CRITICAL reviewer finding.

Also present and log the **composition mode** (`composition_mode` decision:
`templated` vs `atelier`) as its own choice, and resolve the **music plan**
before the gate — check `registry.get_by_capability("music_library")`,
`get_by_capability("music_search")`, and `get_by_capability("music_generation")`,
then let the user pick a library track, bring their own, generate one, or go
without.

## Process

### Step 1: Absorb the research

Read every angle, data point, and audience question. Note which findings best
support each candidate concept, and which findings the user was most interested
in.

### Step 2: Run preflight

Run `registry.provider_menu_summary()` once. Record the real numbers: which
capability families are configured, which are blocked, and which setup offers
would change the plan. The production plan must reflect this envelope, not an
aspirational one.

### Step 3: Design 3+ concepts

Each concept needs an id, a specific title, a hook under 20 words, a narrative
structure, a visual approach, a target audience and platform, a duration, key
points, a core message, a call to action, and `grounded_in` references to the
research. Concepts must differ in structure, hook, or audience — three variations
of one idea is a review failure.

### Step 4: Build the production plan

Map the stages to actual tools, with a role and an availability flag per tool.
Include `delivery_promise` (`promise_type`, `motion_required`, `tone_mode`,
`quality_floor`), `renderer_family`, `render_runtime`, `composition_mode`,
`music_source`, and `voice_selection` with its delivery style and pacing policy.

### Step 5: Build the informational cost estimate

Itemize generation calls with tool, operation, quantity, and estimated cost when
known. State any other-provider budget verdict. AI33/A6 estimates are informational
under standing authorization, not a spending-approval prompt. Show alternative paths
at different price and quality points, and name concrete savings options for other
providers if their plan is near or over budget.

### Step 6: Assemble the approval gate

Set `approval.status: "pending"` until the user decides in Backlot Studio. Write
the canonical packet and a readable, editable, versioned proposal projection.
Present the concepts, plan, cost, runtime choice, projection/artifact digests, and
your recommendation in Studio.

### Step 7: Gate

Write `checkpoint_proposal.json` with `status: "awaiting_human"`,
`artifacts.proposal_packet`, and `artifacts.decision_log`, provide the Backlot
Studio review link, then end the turn. Only Studio records approval and appends an
immutable receipt binding the document version/digest, canonical artifact digest,
and review fingerprint; chat never writes approval.

A projection edit requires explicit canonical apply, schema validation, and
re-derivation. The new revision reopens this gate and marks every downstream stage
stale while preserving prior versions and receipts.

The proposal checkpoint can only complete from the current Studio decision with
`approval.status` set to `approved` or `approved_with_changes`. The reviewed packet
names `render_runtime`, or Studio records the person's explicit choice from the
applicable options while approving an older packet that omitted it. After approval,
read the completed checkpoint and receipt once and resume at `script`; do not apply
or approve the proposal again.

## Quality Checklist

- [ ] At least 3 concepts, genuinely different
- [ ] Every concept grounded in named research findings
- [ ] Production plan matches the preflight envelope
- [ ] Cost itemized for information; AI33/A6 needs no budget confirmation and other-provider verdicts are stated
- [ ] Both runtimes presented and the choice logged
- [ ] Reviewed proposal names `render_runtime`, or Studio's explicit approval-time selector supplies it for an older pending packet
- [ ] Composition mode presented and logged
- [ ] Music plan resolved, not deferred
- [ ] Voice selection names delivery style and pacing policy
- [ ] `proposal_packet` and `decision_log` validate against their schemas
- [ ] Readable proposal projection and canonical artifact have matching revision/digest state
- [ ] Checkpoint is `awaiting_human`; Studio review link is provided; turn ends at the gate
- [ ] Completion requires a current Studio approval receipt, not a chat reply

## Failure Handling

| Situation | Action |
|-----------|--------|
| Only one runtime available | Proceed with it, say so, log the other as unavailable |
| No music source configured | Say so at proposal; do not surface it later at assets |
| Another provider's budget is too low for the concept | Present the cheaper alternative path with its quality cost; do not block standing-authorized AI33/A6 generation for a cost prompt |
| User rejects all concepts | Re-run with new directions; archive the old checkpoint |
