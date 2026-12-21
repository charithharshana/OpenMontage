# Simple Edit Director

Build a schema-valid `edit_decisions` timeline from the current scene plan and validated asset manifest. Carry `render_runtime` unchanged from the selected proposal; an unavailable runtime or requested runtime change is a consequential decision, not a silent fallback.

Every cut must reference an existing validated asset. Preserve scene timing and hero moments, avoid gaps and unintended overlaps, and configure available music, subtitles, and overlays. After narration Done, place selected narration from its validated manifest asset using actual audio durations and preserve line/take joins. After Skip, omit narration segments and use the source-script timeline. Do not require a narration approval receipt.

Write and validate `artifacts/edit_decisions.json`, self-review, and complete the edit checkpoint automatically with `human_approval_required: false` and `human_approved: false`. Verify the derived read-only `edit_decisions` canonical projection is visible in Documents. Do not request approval. Report missing assets or an infeasible timeline truthfully.
