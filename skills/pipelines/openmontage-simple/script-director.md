# Simple Script Director

Reuse a valid supplied script when possible. Otherwise author a coherent monolingual source script directly; do not use an external text-generation provider. Follow the selected concept, duration, audience, delivery cues, and research evidence. Every factual claim needs a real source reference; soften or remove unsupported claims.

Write and validate `artifacts/script.json`. For source-only production, use section timings for later scenes. Optional narration does not require a separate narration-lines stage in simple mode.

Self-review and complete the script checkpoint automatically with `human_approval_required: false` and `human_approved: false`. Do not write `awaiting_human`, call a Backlot document route, create a projection, request a script receipt, or end the turn for approval.
