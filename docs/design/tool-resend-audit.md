# Tools that make the agent send again what it already wrote

A tool that takes only whole texts turns a two-line fix into a full rewrite, and the model
writes that rewrite at the speed it writes anything: in the run this audit started from,
`make_plugin` was sent 25,286, 28,383 and 30,061 characters for one 700-line viewer, and
those three calls took the model 537 of 1,255 seconds.

## What was measured

`scripts/turn_timeline.py` over the 23 recorded conversations in
`docs/design/ndp-runs/exports/`: 524,000 characters of arguments. The arguments that repeat
at least half of an earlier one in the same turn:

| Tool | Calls | Characters repeated | Model time of those steps |
| --- | --- | --- | --- |
| `shell_bash` (a script typed into the command again, corrected) | 25 | 16,800 | 215 s |
| `run_code` | 16 | 12,200 | 98 s |
| `shell_bash` holding a file `fs_write_file` had written | 3 | 7,000 | 81 s |
| `create_a2ui_surface` | 5 | 5,800 | 33 s |
| `geo_render_feature_map` (the geospatial server) | 3 | 4,200 | 19 s |
| `update_a2ui_components` | 1 | 2,000 | 12 s |
| `create_artifact` | 2 | 1,200 | 16 s |

The conversations are data work: none edits a note, a linked file or a long plan, so the
absence of those tools here is not evidence that they are cheap.

## The tools

"Part" is how a part is changed. "Lean" is whether the result leaves out what the call sent.

| Content | Tool | Part | The description says so | Lean result |
| --- | --- | --- | --- | --- |
| Files | `fs_write_file` | `fs_edit_file` | Now; it did not name the edit tool | Yes for a new file; a replaced file returns its difference |
| Files | `fs_edit_file` | `old_string`, `new_string` | Yes | Returns the difference: the change and three lines around it |
| Scripts | `shell_bash` | A file changed with `fs_edit_file`, run by path | Now | Yes |
| Scripts | `run_python`, `run_code` | The kernel keeps functions and variables | Now also "send only what is new" | Yes |
| Plan | `plan_update` | `old`, `new` | Yes | Yes |
| Todos | `write_todos` | **Added**: `changes` by number | Now | Yes: the changed lines and the counts |
| Widgets | `create_a2ui_surface` | **Added**: a refused definition is kept and fixed with `changes`; `components_path` for a file | Now | Yes |
| Widgets | `update_a2ui_components` | **Added**: `changes` by id and path; before, a component was sent whole | Now | Yes |
| Widget data | `update_a2ui_data_model` | A JSON Pointer and a value | Yes | Yes |
| Dashboards | `publish_dashboard_report` | A file (`definition_path`) with `report_id` | Yes | Yes |
| Notes | `knowledge_edit` | **Added**: `old_string`, `new_string`; `content_path` | Now | Yes |
| Notes | `knowledge_create` | **Added**: `content_path` | Now | Yes |
| Linked files | `connected_data_write` | **Added**: `old_string`, `new_string`; `content_path` | Now | Yes |
| Artifacts | `create_artifact` | `path` registers a file again as the next version | Yes | Yes: a record for each item |
| Documents, LaTeX, notebooks | `prepare_document`, `latex_build` | Files; the tools take a path | Yes | Yes |
| Workflows | `run_workflow` | **Added**: the path of a `.json` file; a running one takes `workflow_add_step` | Now | Yes |
| Tasks for agents | `spawn_agent_task`, `spawn_agents_parallel` | `send_agent_message` and `restart_agent` continue a child; a brief for several children can name a file | Yes | **Fixed**: the receipt repeated each task, the parallel one twice |
| Messages | `send_agent_message`, `ask_user`, `raise_alert_card` | Each is new content | Not applicable | Yes |
| Memory | `create_memory`, `update_memory`, `propose_memory_change` | One fact, by id | Yes | Yes |
| Science log | `log_entry` | Append only; an entry is a few fields, and a refused one is sent again | Not applicable | Yes |
| Goals, loops, schedules | `set_goal`, `set_loop`, `cron_create` | None: a change is a new call of a sentence or two | No | Yes |
| Plugins | `make_plugin` | Another change (the plugin builder) | Not here | Not here |
| Maps | `geo_render_feature_map` | None: `layers` is sent whole to change a title or the output path | No | Yes |

`geo_render_feature_map` belongs to the geospatial server in CLIO Kit. Its layers name files,
but their styles are inline; an argument that reads the layers from a file would end the
re-send.

## What a two-line change costs now

Characters of the call's argument. The widget rows are the recorded calls, and the same
change written as `changes`.

| Change | Before | After |
| --- | --- | --- |
| Four grid files of a refused map | 2,759 | 627 |
| Title, height, label angle and legend place of a chart | 2,306 | 416 |
| Two todos of six | 508 | 87 |
| One number in a 6,000-character note or linked file | 6,140 | 251 |
| One target of a workflow of 5,000 characters kept in a file | 5,000 | about 150 (`fs_edit_file`) and the path |
| Starting three children with 2,000 characters each: the result sent back | 12,000 | 0 |

## The shape

A text is changed by an exact passage that occurs once and its replacement, as
`fs_edit_file` does (`tools/exact_replace.py`); a passage that is missing or ambiguous
changes nothing. A widget is structured, so a passage of its JSON would depend on how the
JSON was spaced; `changes` names a place in it as `update_a2ui_data_model` does, and
takes the passage form for the texts inside. Content already on disk is named by its path
(`gact/session_text_file.py`). The person sees the difference in the tool's row; the
model, which wrote it, reads only the outcome.
