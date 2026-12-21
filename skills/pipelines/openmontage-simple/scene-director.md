# Simple Scene Director

Turn the current script and selected production plan into a schema-valid `scene_plan`. Use actual narration-audio durations when narration was successfully generated; otherwise use source-script timing. Cover the timeline without gaps or unintended overlaps and preserve the selected visual promise.

Give each scene a stable id, type, description, timing, and feasible required assets. Reuse supplied media before planning replacements. Do not require `narration_lines`, AI33 takes, ASR evidence, stable narration-handoff rows, or a narration receipt. If optional narration was skipped, plan the source-only timeline explicitly.

Write and validate `artifacts/scene_plan.json`, self-review, and complete the scene-plan checkpoint automatically. Do not create a Backlot projection or request approval. If a required capability is unavailable, report a real blocker rather than silently changing the plan.
