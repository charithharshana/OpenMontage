# Simple Edit Director

Build a schema-valid `edit_decisions` timeline from the current scene plan and validated asset manifest. Carry `render_runtime` unchanged from the selected proposal; an unavailable runtime or requested runtime change is a consequential decision, not a silent fallback.

Every cut must reference an existing validated asset. Preserve scene timing and hero moments, avoid gaps and unintended overlaps, and configure available music, subtitles, and overlays. Place successfully generated optional narration from its manifest asset using actual audio durations. For source-only production, omit narration segments and use the source-script timeline. Do not require `narration_lines` or a Studio narration-handoff ledger.

Write and validate `artifacts/edit_decisions.json`, self-review, and complete the edit checkpoint automatically with `human_approval_required: false`. Do not create a Backlot projection or request approval. Report missing assets or an infeasible timeline truthfully.
