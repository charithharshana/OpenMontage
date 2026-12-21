# Simple Narration Director

Run the deliberate post-Script narration checkpoint for `openmontage-simple`. Show the current Script in Documents at `/studio/<project-id>#documents` and offer **Open Narration Studio** at `/studio/<project-id>#narration`. This is an explicit workflow pause, not an approval wait, a Studio approval, or an approval receipt. Every stage remains `human_approval_default: false`.

Do not start Scene Plan until the user explicitly chooses Done or Skip and `POST /api/studio/<project-id>/narration/complete` verifies the result. End the turn with the project id and `/openmontage-video <project-id>` as the resume command. On resume, `python -m backlot simple <project-id>` must report `next_stage: scene_plan`; an unresolved or stale narration checkpoint keeps the workflow paused even if later checkpoint files exist. Once a later stage is completed, reject another Done/Skip decision rather than overwriting resolved work.

## Prepare and compare

1. Read the current canonical `script` and its digest. Keep it monolingual and unchanged. Prepare stable narration line ids from its sections when production narration is selected; preserve those ids across takes, transcripts, scenes, assets, and export.
2. Open Narration Studio and compare the source with a Sinhala (`si`) production translation line by line. Review every line before saving it as `translated_text` with artifact-level `target_language: "si"`. A Script reading-only preview is ephemeral, is not production translation, and never enters canonical production state or selects a branch.
3. Production translation is a separate paid language operation with its own explicit consent. Standing policy `openmotion-paid-ai33-a6-2026-12-20` does not cover it. If translation is declined or its provider fails, use the source language or let the user Skip; never silently substitute a provider.
4. Verify the current `narration_lines` canonical artifact and its `artifact_digest` from `GET /api/studio/<project-id>/narration`. The selected branch requires schema-valid `artifacts/narration_lines.json`.

## Record, import, or generate voice

- **Browser recording/audio import:** choose a narration line, record browser audio or choose a local file, preview the audio and metadata, then explicitly submit the raw audio body to `POST /api/studio/<project-id>/narration/{line_id}/takes`. Use a supported `Content-Type`: `audio/webm`, `audio/ogg`, `audio/wav`, `audio/mpeg`, `audio/mp4`, `audio/aac`, or `audio/flac`. Set `X-Narration-Digest` to the current narration digest. Optional headers are `X-Take-Label`, `X-Take-Language`, `X-Take-Duration-Seconds`, and `X-Take-Sha256`; a supplied SHA-256 must match the bytes. Audio must be non-empty, at most 32 MiB and 60 minutes. The backend validates MIME, file signature, a real audio stream, duration, line membership, containment, and revision digest. Browser microphone access depends on permission and codec support; offer file import when unavailable. Verify the returned `recorded` take and, when not already selected, select it through `POST /api/studio/<project-id>/narration/{line_id}/takes/{take_id}/select` with `{expected_digest}`. Audio remains local until explicit submit; never retry an ambiguous accepted upload blindly.
- **Existing clone generation:** resolve an exact AI33 clone voice id and name from the live catalog, announce the voice, speed, line count, and output paths, and use `tts_selector` under the standing AI33 authorization after exact generation-plan validation. Use one request per stable line. Never create a clone, change provider/voice silently, or automatically retry an ambiguous paid outcome. Read `.kilo/skills/openmontage-provider-routes/SKILL.md` and `.kilo/skills/ai33-tts/SKILL.md` from the parent repository before generation.

Do not mix a recorded take and a synthetic take for the same line without an explicit user choice. Record the decision and invalidate affected downstream work when narration changes.

## Transcribe and preview

For every selected take, use `POST /api/studio/<project-id>/narration/{line_id}/takes/{take_id}/transcribe` with the actual audio language for local faster-whisper transcription. Done requires a selected recorded/AI33 take, text for the selected source/translation language, a word-timed transcript, and explicit transcript review for every line. Review the transcript against the audio through `POST /api/studio/<project-id>/narration/{line_id}/takes/{take_id}/review` with `{reviewed: true, actor?}`. Never invent transcript or word-timing evidence. ASR is not required after Skip.

Play selected audio through guarded `GET /api/studio/<project-id>/takes/{line_id}/{filename}` using the interface's authenticated fetch; do not put tokens in URLs. Compare source/Sinhala text and inspect the transcript and actual audio duration. Narration Studio provides audio preview, not video preview. After Compose, the actual finished render is available through `GET /api/studio/<project-id>/finished-video` for optional playback; it is not a narration or Compose approval gate.

## Done — complete selected narration

1. Validate `artifacts/narration_lines.json`, stable line ids, selected takes, actual durations/digests, reviewed word-timed transcript evidence for every line, and the current narration digest. Confirm the derived read-only `narration_lines` canonical projection is visible in Documents.
2. Call `POST /api/studio/<project-id>/narration/complete` with:

```json
{
  "action": "done",
  "expected_digest": "<current GET /narration artifact_digest>"
}
```

3. Verify `decision: "completed"`, `optional_branch: "selected"`, `next_stage: "scene_plan"`, and a completed checkpoint with `human_approval_required: false` and `human_approved: false`. No approval receipt is created.
4. Stop the turn. Tell the user to run `/openmontage-video <project-id>` to resume at Scene Plan. Do not run Scene Plan in this turn.

If validation, a route, or a digest check fails, report the exact error and remain paused. Do not mark Done manually or bypass the checkpoint.

## Skip narration — preserve source-only fast path

1. Confirm the user explicitly chooses **Skip narration**. Ordinary Close does not advance the workflow. Skip works both before and after Prepare.
2. Call `POST /api/studio/<project-id>/narration/complete` with:

```json
{
  "action": "skip"
}
```

3. Verify `decision: "skipped"`, `optional_branch: "not_selected"`, `next_stage: "scene_plan"`, and the authorized completed checkpoint with `human_approval_required: false` and `human_approved: false`. No approval receipt is created. Before Prepare, no narration artifact or takes exist. After Prepare, the draft file and takes may remain unchanged for audit, but are inactive: Narration Studio reports no active narration, Documents omits `narration_lines`, production artifacts are unavailable, and resume advances to Scene Plan. Do not fabricate a Documents entry for the inactive draft.
4. Stop the turn. Tell the user to run `/openmontage-video <project-id>` to resume at Scene Plan. On resume, skip further TTS, recording, paid translation, and ASR entirely; use source-script timings and supplied audio, text, or silence as planned.

## Documents and revisions

Every produced artifact must remain visible under Documents as a derived read-only canonical projection named by artifact. This checkpoint exposes `narration_lines` only for the selected branch. Simple Documents do not use Studio canonical apply or approval receipts. If a projection is missing, report the interface defect and keep canonical JSON authoritative; do not create a parallel format.

A Script, translation, voice, take, transcript review, or timing revision can make the narration checkpoint stale and return resume to this stage. Preserve stable line ids, append changed decisions with the same category and subject, and revalidate affected downstream work. Never overwrite completed history to force resume.
