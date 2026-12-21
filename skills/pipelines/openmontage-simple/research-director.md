# Simple Research Director

Produce a schema-valid `research_brief` for `openmontage-simple` using supplied research, channel records, media, and verifiable sources. Reuse supplied evidence before gathering more. Do not require a Backlot channel, competitor route, Studio document, channel profile, or competitor list.

Record only evidence actually inspected, with source URLs and dates where available. Never invent metrics, audience quotations, or sources. If research is limited, record that limitation in `metadata` and use the verified supplied material. The canonical schema still controls required landscape, data-point, audience, angle, and source fields; do not mark the stage complete with an invalid artifact.

Write `artifacts/research_brief.json`, validate it, self-review against the simple manifest, and write the research checkpoint as `completed`, `human_approval_required: false`, and `human_approved: false`. Do not create a Studio projection or request approval.
