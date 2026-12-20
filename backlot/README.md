# Backlot — the living storyboard

A read-only local board that shows a production happening: pipeline stages
lighting up, the script as a screenplay page, the scene plan as a filmstrip
that fills in as assets generate, decisions, spend, and activity — all
derived from what the pipeline already writes to `projects/<id>/`.

```bash
python -m backlot open <project-id>   # start server if needed + open Overview board
python -m backlot open                # library view (all projects)
python -m backlot studio <project-id> # verified current Studio + browser
python -m backlot doctor              # read-only health/build/listener diagnostic
python -m backlot serve --port 4750   # run the server in the foreground
```

Backlot binds to `127.0.0.1` and accepts HTTP requests only for `127.0.0.1`
or `localhost`, on the selected port. Other `Host` headers receive HTTP 400
to protect local project data from DNS rebinding.

## Safe Studio recovery

Run commands from the module root. `python -m backlot doctor` probes the default
port and next candidate (4750/4751 unless `BACKLOT_PORT` is set), reports health
classification, listener PID/process evidence where available, and short hashes
for the current source and serving builds. It only sends loopback `GET
/api/health` requests and runs read-only OS process queries. It does not start
or stop a process, open a browser, or write projects/checkpoints. Exit 0 means
one exact current server was found and no conflicting candidate blocks launch;
exit 1 means inspection or manual recovery is needed. It is not an automatic
recovery command.

`python -m backlot studio <project-id>` prints the exact Studio URL to use. It
reuses a server only if its Studio capability, installation/projects/exports
scope, and startup source-build fingerprint all match the current module. A
stale, unidentified, wrong-scope, incompatible, or additional current Backlot
listener blocks launch: the launcher does not start another writer on the next
port. The alternate is used only when it is verified free or the occupied
candidate is positively identified as an unrelated HTTP service. Always use the
printed URL and re-read the new page's per-process token.

Safe recovery when launch is blocked:

1. Run `python -m backlot doctor` and preserve its output. On Windows, verify the
   reported PID, executable path, and command line in Task Manager or Process
   Explorer. `backlot_serve_command=unknown` or an owner-query warning is not
   proof that the process is Backlot; obtain independent owner evidence.
2. Stop and ask the user to identify and explicitly approve stopping only the
   confirmed stale/conflicting Backlot process. Never terminate by port alone,
   never kill an unidentified owner, and do not delete or rewrite `projects/`,
   `exports/`, checkpoints, history, receipts, or pending reviews.
3. After that user-approved manual stop, rerun `doctor`, then `studio`, and use
   the exact printed URL. Resume from the unchanged files; do not restart the
   pipeline or repeat completed approvals. If the conflict remains, stop again
   rather than trying more ports.

Cooperating `open`/`studio` launchers for the same identity use an OS-level
launch lock and re-verify health after startup. This reduces launcher races but
does not coordinate manually started servers or provide interprocess locks for
Studio writes. Detection is limited to the two candidate ports; a manual server
on any other port is outside this check. Do not run a manual `serve` alongside
another server for the same installation/projects/exports scope. Invalid
`BACKLOT_PORT` or `--port` values are rejected rather than silently replaced.
Browser refusal returns exit 1 and prints the verified URL for manual use.

## How it stays live

No agent involvement. A `watchfiles` watcher on `projects/` publishes change
notifications over SSE; the browser refetches board state. State sources:

| Board element | Disk source |
|---|---|
| identity / rail order | `project.json` + `pipeline_defs/<type>.yaml` |
| stage states, gates, versions | `checkpoint_<stage>.json` + `history/` |
| script card / modal | `artifacts/script.json` |
| filmstrip cards | `scene_plan × script × asset_manifest` join |
| generating shimmer, activity | `events.jsonl` (written by `BaseTool` instrumentation) |
| cost meter | checkpoint `cost_snapshot` |
| renders | `renders/*.mp4` (+ root-level mp4 heuristic) |

Projects without checkpoints degrade gracefully to a "what the watcher
found" view — media, snapshots, renders.

**Replay**: a completed run can be scrubbed end-to-end (▶ REPLAY RUN on the
board) — reconstructed from checkpoint history and event timestamps.

Try it without a real production:

```bash
python scripts/backlot_simulate_run.py          # live demo run (~1 min)
python -m backlot open backlot-demo-run
```

## Navigating one project

Library → project is one workspace with two views, and both pages say so:

- `/p/<id>` — **Overview**: the existing board (stage rail, script, storyboard,
  review gates).
- `/studio/<id>` — **Studio**: Workflow, Documents, Channel, Competitors, and
  Narration. These are Studio sections, not separate projects.

Both pages carry the same breadcrumb (`Backlot / Library / <project title>`),
the project title and id, a prominent Overview/Studio tab pair, and a
**Back to project library** link. Library cards expose two explicit actions —
**Open project** (board) and **Continue in Studio** — and the title
links to the board. New and existing videos use the unified `/openmontage-video`
conversation; Backlot tracks the project once it exists and does not launch a
separate setup or production workflow.

## Series

Several projects can be episodes of one show. Add an optional `series` label
to each episode's `project.json` (or pass `series=` to
`lib.checkpoint.init_project`). Folders stay flat in `projects/`; nothing moves.

```json
{ "title": "Episode 3: The Heist", "pipeline_type": "animation", "series": "my-show" }
```

- The library shows one card per series next to the loose projects.
- `/?series=my-show` opens the series: the usual project grid, filtered, with
  links back to the library and to the series list (`/?view=series`).
- An episode's board links back to its series.

Projects without `series` (including older projects with no `project.json`)
show as loose cards, exactly as before.

## Deleting a project

A project can be deleted permanently from its Studio Progress tab
("Danger zone"). The confirmation dialog names the exact project id, lists what
is destroyed (renders, assets, documents, gate history, narration takes), makes
you type the id, and requires a separate acknowledgement checkbox. An optional
"Also delete the export folder" checkbox also removes
`<EXPORTS_DIR>/<project-id>` (default `<module>/exports/<project-id>`); when it
is unchecked only the project folder is removed, and a missing export folder is
ignored. The library has no delete control; there is no undo, trash, or archive
step.

Server side, `DELETE /api/studio/<project-id>` is a guarded Studio write. It
requires the Backlot session token and a loopback Origin, a JSON body of
`{"confirm_project_id": "<exact id>", "acknowledge_permanent_delete": true}`
(optionally `"delete_exports": true`), and an existing direct child of the
projects root. The handler refuses `.`/`..`, separators, drive syntax, reserved
names (`exports`, `.backlot`, `_*`, Windows device names), symlinked or
junctioned roots and projects, nested links inside the tree, anything whose
resolved parent is not the resolved root, and module source directories. When
`delete_exports` is true it applies the same direct-child checks to the matching
export folder under `EXPORTS_DIR`; a missing export folder is skipped. Only then
does it call `shutil.rmtree` on the project folder (and the export folder when
present) and invalidate the project summary. The response is
`{"deleted": "<id>", "deleted_exports": <bool>}`.

Manual equivalent, deleting only a single project folder under
`lib.paths.PROJECTS_DIR` (default `<module>/projects`, overridable with
`OPENMONTAGE_PROJECTS_DIR`) and optionally its export folder under
`lib.paths.EXPORTS_DIR` (default `<module>/exports`, overridable with
`OPENMONTAGE_EXPORTS_DIR`):

```bash
rm -rf "<PROJECTS_DIR>/<project-id>"
rm -rf "<EXPORTS_DIR>/<project-id>"
```

Never point that at `PROJECTS_DIR` or `EXPORTS_DIR` itself, `.backlot/`, or the
module root.

Design doc: `internal/design/LIVING_STORYBOARD.md`.
