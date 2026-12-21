# Simple Proposal Director

Produce schema-valid `proposal_packet` and `decision_log` artifacts from the current research and supplied inputs. Select one workable concept and record the production plan; do not stop to present multiple concepts for approval.

Run preflight and query `video_compose.get_info()["render_engines"]`. **Present both** Remotion and HyperFrames (`hyperframes`) when both are available, including their tradeoffs and your recommendation, and record the person's explicit `render_runtime` choice in a `render_runtime_selection` decision. If only one is available, say so explicitly, proceed with it, and record the unavailable alternative with `rejected_because: "runtime not available on this machine"`. Never silently substitute a runtime. Present and log `composition_mode`; apply the taste-direction and bespoke-composition guidance appropriate to that choice.

Resolve and log the music plan and whether narration is selected. Default narration to source-only when the user did not select it. Announce consequential provider/model choices and ask before major changes as required by `AGENT_GUIDE.md`; routine stage completion itself needs no approval. AI33/A6 standing authorization does not remove exact plan validation, other-provider budgets, rights checks, or the prohibition on automatically retrying ambiguous paid outcomes.

Write canonical JSON only. The schema-required proposal `approval.status` remains `pending`; it is historical schema metadata, not a simple-mode gate. Validate both artifacts and complete the proposal checkpoint automatically with `human_approval_required: false`. Do not create a Backlot projection or receipt. Changed choices must append a new decision with the same category and subject and invalidate affected downstream work.
