# Proposal Director — OpenMontage Studio Pipeline

## When to Use

You are the proposal stage of an `openmontage-studio` film. You have a validated
`research_brief`, a channel profile, competitor context, and a scripted topic.
Your job is to present genuinely different concepts, an honest production plan
and informational cost estimate, and to record the selected runtime before media
generation.

Proposal is editable and ungated. AI33 voice and A6 image generation use standing
authorization and require no budget or cost confirmation; other providers retain
their approval policies. Record choices in the canonical packet and decision log;
do not manufacture a Proposal approval receipt.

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

Proposals must record both a `renderer_family` (creative grammar) and a
`render_runtime` (technical engine) for the current revision.

**Mandatory workflow — present both runtimes, do not silently default:**

1. Query `video_compose.get_info()["render_engines"]`.
2. If both `remotion` and `hyperframes` are available, present both in plain
   language for this brief: what each is best at, its honest tradeoff, and your
   recommendation with the reason.
3. If only one is available, say so explicitly and record that constraint.
4. Ask the person to choose explicitly. Write that choice into
   `proposal_packet.production_plan.render_runtime` through normal canonical
   revision/apply. Proposal has no approval-time runtime selector or receipt.
   Later changes require a logged decision and downstream invalidation.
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
without, before media generation.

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

### Step 6: Assemble the editable proposal

Write the canonical packet and a readable, editable, versioned proposal projection.
Present the concepts, plan, cost, runtime choice, and your recommendation in
Studio. Preserve any existing approval metadata as history; do not reset it or
manufacture a new approval.

### Step 7: Complete without a Proposal gate

Validate `proposal_packet` and `decision_log`, then write
`checkpoint_proposal.json` with `status: "completed"`,
`human_approval_required: false`, `artifacts.proposal_packet`, and
`artifacts.decision_log`. Continue at `script`; no Proposal receipt is created.

A projection edit requires explicit canonical apply, schema validation, and
re-derivation. The new revision invalidates affected downstream work while
preserving prior versions and receipts.

## Quality Checklist

- [ ] At least 3 concepts, genuinely different
- [ ] Every concept grounded in named research findings
- [ ] Production plan matches the preflight envelope
- [ ] Cost itemized for information; AI33/A6 needs no budget confirmation and other-provider verdicts are stated
- [ ] Both runtimes presented and the choice logged
- [ ] Current proposal revision names the selected `render_runtime` and logs the choice
- [ ] Composition mode presented and logged
- [ ] Music plan resolved, not deferred
- [ ] Voice selection names delivery style and pacing policy
- [ ] `proposal_packet` and `decision_log` validate against their schemas
- [ ] Readable proposal projection and canonical artifact have matching revision/digest state
- [ ] Checkpoint is `completed` without a Proposal approval receipt
- [ ] Proposal remains readable/editable in Documents; dependent revisions are invalidated coherently

## Failure Handling

| Situation | Action |
|-----------|--------|
| Only one runtime available | Proceed with it, say so, log the other as unavailable |
| No music source configured | Say so at proposal; do not surface it later at assets |
| Another provider's budget is too low for the concept | Present the cheaper alternative path with its quality cost; do not block standing-authorized AI33/A6 generation for a cost prompt |
| User rejects all concepts | Re-run with new directions; archive the old checkpoint |
