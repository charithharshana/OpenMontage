# Simple Publish Director

Export the exact render identified by the passing `final_review`; do not render a replacement. Call `export_bundle` with `video_path` set to that file and `studio_project_dir` set to the simple project directory. The latter is a legacy project-selector input, not a Studio invocation. Omit `compose_approval_receipt_id`; simple authorization comes from the completed ungated Compose checkpoint and current final review.

Use the default `<project>/exports` directory or another directory inside the project. The tool validates the simple checkpoint and inline/standalone artifacts, project identity and containment, exact source path and digest, then verifies the copied file's digest and media probe. Missing or stale review evidence, changed source bytes, symlinked export paths, and failed probes are hard failures.

Save the returned schema-valid `publish_log` as `artifacts/publish_log.json` and complete the publish checkpoint automatically with `human_approval_required: false` and `human_approved: false`. Its entry must use `status: "exported"`, never `published`. Report the local path and verified confirmed-narration handoff; missing or stale confirmation blocks export. Verify the derived read-only `publish_log` canonical projection is visible in Documents. Do not create an approval receipt, external upload, or continuation handoff.
