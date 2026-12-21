# Simple Executive Producer

Run `openmontage-simple` continuously from the current checkpoint through verified local export. Read this guide, `AGENT_GUIDE.md`, the simple manifest, and each dedicated simple stage director before that stage. Use `python -m backlot simple <project-id>` to create or resume under the configured stable project root; do not launch Backlot or call Studio routes.

Announce stage starts, completions, and real blockers. Complete every stage automatically only after its required canonical artifacts validate and its self-review passes. Preserve completed work, resume partial progress, and never overwrite history to force progress. Every simple stage has `human_approval_default: false`; do not create `awaiting_human` checkpoints, Studio projections, approval receipts, or continuation bindings.

Consequential production choices still follow `AGENT_GUIDE.md`: present both Remotion and HyperFrames when available and record the explicit runtime choice; announce provider/model choices and ask before major changes. Do not turn these decisions into repeated routine stage gates. Narration and ASR are optional and may be skipped with truthful warnings. Required assets, rendering, final review, and export remain mandatory and fail truthfully.

Finish by exporting the exact passing final-review render inside the project and writing a schema-valid `publish_log` with `status: "exported"`. Never claim external publication or hide a failed required stage.
