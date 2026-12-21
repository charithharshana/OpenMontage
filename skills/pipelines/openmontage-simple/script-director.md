# Simple Script Director

Reuse a valid supplied script when possible. Otherwise author a coherent monolingual source script directly; do not use an external text-generation provider. Follow the selected concept, duration, audience, delivery cues, and research evidence. Every factual claim needs a real source reference; soften or remove unsupported claims.

Write and validate `artifacts/script.json`. Keep the source Script monolingual; Sinhala translation and comparison belong to the following narration checkpoint and never rewrite this source artifact. Later source edits in Narration Studio create a canonical Script version and require narration to be rebuilt and confirmed again.

Self-review and complete the script checkpoint automatically with `human_approval_required: false` and `human_approved: false`. Verify the derived read-only `script` canonical projection is visible in Documents at `/studio/<project-id>#documents`. Do not request a script receipt or end the turn for Script approval. Then enter the narration workflow pause: offer Open Narration Studio at `/studio/<project-id>#narration` and end the turn with `/openmontage-video <project-id>` as the resume command. The pause is not an approval gate.
