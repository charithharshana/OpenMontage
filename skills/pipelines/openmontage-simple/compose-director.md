# Simple Compose Director

Render `edit_decisions` with its selected `render_runtime`, unchanged from the proposal. Remotion renders React compositions; HyperFrames renders HTML/CSS/GSAP and requires `hyperframes lint` and `hyperframes validate`; ffmpeg handles supported cuts, concat, trims, and subtitles. Never silently substitute Remotion, HyperFrames, or ffmpeg. Read the selected runtime's required Layer 3 guidance before rendering.

Render to `projects/<project-id>/renders/final.mp4`. Probe the actual output for container, duration, resolution, frame rate, codecs, audio, and size. Inspect at least four frames across the video for black frames, missing assets, broken overlays, and unreadable text. Check audio when the plan requires it and check optional narration only when it was actually generated. A source-only video may validly have no narration or audio when planned.

Write schema-valid `render_report` and `final_review` artifacts with the exact output path and sha256. Set `final_review.status` to `pass` only when the real technical and visual checks pass; record the evidence. A failed render, probe, required audio check, or review is a blocker and must not be marked complete.

Write both inline checkpoint artifacts and matching standalone canonical JSON files, then complete Compose automatically with `human_approval_required: false` and `human_approved: false`. Verify separate derived read-only `render_report` and `final_review` canonical projections are visible in Documents. The actual finished render is available through `GET /api/studio/<project-id>/finished-video` for optional playback, not a human-playback gate. Do not create a Compose receipt or invoke continuation. Re-rendering creates a new file identity and requires a new review.
