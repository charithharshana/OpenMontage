# Simple Scene Director

Start only after current explicit narration confirmation. Turn the current script, selected production plan, and confirmed narration into a schema-valid `scene_plan`. Use actual selected narration-audio durations. Cover the timeline without gaps or unintended overlaps and preserve the selected visual promise. If confirmation is missing or stale, reopen Narration Studio instead of planning scenes.

Give each scene a stable id, type, description, timing, and feasible required assets. Reuse supplied media before planning replacements. After Done, preserve stable narration line ids and selected take/transcript joins; do not require a narration approval receipt. After Skip, omit narration lines, takes, and ASR requirements. If narration is unresolved, remain paused and do not complete this stage.

Write and validate `artifacts/scene_plan.json`, self-review, and complete the scene-plan checkpoint automatically with `human_approval_required: false` and `human_approved: false`. Verify the derived read-only `scene_plan` canonical projection is visible in Documents. Do not request approval. If a required capability is unavailable, report a real blocker rather than silently changing the plan.
