@AGENTS.md

Use Desktop or Web for current CLIO. The legacy TUI is frozen and unsupported
as of 0.9.5.1; do not install or run its old binaries, images or build instructions.
Use `clio start` / `clio-agent serve` for headless services and `clio web` for Web.

## Tool authoring

For new tools and changes to existing inputs, results or lifecycle, follow
[Adding or changing a tool](docs/tool-result-presentation.md#adding-or-changing-a-tool).
Include the readable input/output showcase in the implementation, using the
shared presentation contract and GACT readers. A callable tool with only raw
JSON or an acknowledgement in its human result is unfinished.

## Cloud sessions

Cloud sessions install dependencies through the SessionStart hook (`scripts/cloud/session_start.sh`). Its log is `.cloud-run/session_start.log`.

- `bash scripts/cloud/stack.sh start|stop|restart|status|logs` runs the GACT server on 8787 and the gact-tui web UI on 5173. The model provider defaults to `claude_code`, which uses the Claude CLI that cloud sessions ship already signed in.
- `node scripts/cloud/ui_check.mjs [--send TEXT] [--steps FILE] [--width W --height H] [--touch] [--label NAME]` drives the UI in headless Chromium (`--touch` emulates a touch phone, for `locator.tap()`). It prints screenshot paths, console errors and failed requests. Read the screenshots to check UI work yourself.
- Other providers, HPC systems and the Tauri desktop are not reachable from a cloud session.

## What a live scenario proves

A prompt that names the tool, its arguments or the steps (for example "Start a workflow with run_workflow and approve_edits true… call workflow_add_step") verifies the mechanism only. It is not evidence of agent judgement: whether the agent picks that tool, flow or plan from a plain request, or whether a critic adds a step because the claim needs it. Record such a result as "mechanism verified with a tool-directed prompt; not evidence of agent judgement", never as a correctness pass. Only a plain request with no tool or steps named counts as evidence of the agent's choices, and so of the marketplace prompts and injected guidance that steer them.

Read a run by its timeline as well as by its result: `python scripts/turn_timeline.py SESSION --url URL` (or the path of a saved message list or export) prints what each step of a turn cost the model, the tools and the waits, the largest arguments, and what was written or called twice. A correct result that was reached by sending the same text again, asking again or waiting is a defect to report, with the step and its seconds; the input and output of the task do not show it.

## Current campaign

The plugins, agent SDK and flows change follows `docs/design/sdk/megachange-plan.md`. Read it before changing anything under `gact/` that touches blueprints, agents, prompts or workflows.

The plugin platform (plugins as classes, behaviors, views, the documents helper) is built on the `plugin-platform` branch and follows `docs/design/sdk/plugin-platform/work-plan.md`, with the four plans and the studies of the code beside it. Read the work plan before changing plugins, hooks, the permission gate, file viewers or document conversion on that branch.
