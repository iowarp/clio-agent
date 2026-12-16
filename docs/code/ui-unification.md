# CLIO Code UI Unification

This document describes how `external/gact-tui` (HEAD `dd691e392`) renders CLIO Code through the shared Agent conversation surface, what Wave 2 unified and deleted, and which Code-specific components intentionally remain.

## 1. Producer-Contract Architecture

Rather than maintaining a parallel transcript renderer, interaction dock, prompt queue, and tool formatter for Code, `CodePage` (`external/gact-tui/web/src/routes/code-page.tsx`, 397 lines) adapts `code.*` SSE frames into the exact v3 view models consumed by the Agent UI.

```text
/v1/code/sessions/{sid}/live + SSE stream + /v1/sessions/{sid}/interactions
  |
  v
useCodeSessionStream (223 lines)  --->  code-conversation-adapter.ts (573 lines)
  |                                       projects messages, tools, subagents,
  |                                       compactions, checkpoints, hooks, interactions
  v
CodePage (397 lines)
  |-- WorkspaceSessionProviders (scope = "code:<sid>")
  |-- ClioAppShell
  |     |-- contextBar: ClioSessionContextBar + branch badge + CodeContextPopover
  |     |-- navigation: CodeSidebar (reuses shared NavigationHeader)
  |     |-- toolbarActions: "Send to Agent" handoff button
  |     |-- workbench: ClioWorkbench (Changes, Terminal, Browser previews, Files + HDF5)
  |     `-- children:
  |           |-- ClioConversation (shared transcript, run summaries, rewind, tool cards)
  |           `-- CodeThreadComposer -> ClioComposer + ClioPendingInteractions + useComposerQueue
```

### Shared Primitives Consumed Directly by `CodePage`

| Shared Component / Hook | Path (Lines) | How Code Uses It |
| --- | --- | --- |
| `ClioConversation` | `web/src/components/clio/conversation.tsx` (730) | Renders user/assistant messages, folded run summaries, backend-projected `ToolInvocation` cards, subagent rows, compaction notices, steer messages, and checkpoint rewind controls. |
| `ClioComposer` | `web/src/components/clio/composer.tsx` (710) | Handles prompt entry, `@` worktree context references, image uploads (when engine + model support images), slash commands (merging session commands with engine commands via `withEngineCommands`), confirmation policy (`ask`, `auto-edits`, `bypass`), reasoning `effort`, model picker, steer (`Ctrl+Enter`), and stop. |
| `ClioPendingInteractions` | `web/src/components/clio/pending-interactions.tsx` (588) | Renders ACP permission approvals, `ask_user_question` bundles, and MCP form/URL elicitations in the single shared dock above the composer via `/v1/sessions/{sid}/interactions` and `/v1/sessions/{sid}/interactions/{id}/respond`. |
| `ClioWorkbench` | `web/src/components/clio/workbench.tsx` (797) | Provides the right-hand canvas scoped to `workspaceId = codeWorkbenchId(sessionId)` (`"code:<sid>"`), exposing Changes (`CodeDiffInspector`), Terminal (fenced PTY over `/v1/sessions/{sid}/terminal/stream`), Browser (published localhost port previews), and Files (including PDF, table, and HDF5 viewers via `workspace_file_scope.py`). |
| `useComposerQueue` | `web/src/hooks/use-composer-queue.ts` (151) | Drives the durable prompt queue backed by the shared session mailbox; `queued_message.*` SSE events invalidate `queryKeys.queuedMessages`. |
| Unified workspace references | `GET /v1/workspaces/code:<sid>/references` | `ClioComposer` queries the exact same reference endpoint as Agent; `references.py` detects the `code:` prefix and searches the thread's git worktree. |

### Projection Pipeline

`useCodeSessionStream` hydrates once from the transcript (each assistant reply's `metadata.code_timeline`) plus `GET /v1/code/sessions/{sid}/live`, then subscribes to SSE from the returned cursor. `hydrateCodeConversation` replays stored frames through the same `applyFrame` reducer that `applyCodeEvent` uses for live frames (with `replaying = true`, so replays never flip `isRunning`). The reducer fills `CodeConversationState` (`messages`, `tools`, `subagents`, `compactions`, `checkpoints`, `hooks`, `engineCommands`, `context`, `isRunning`); `projectCodeConversation(state, interactions)` joins pending permission interactions to tool rows by `invocation_id` before `ClioConversation` and `ClioPendingInteractions` render. The hook also invalidates the `codeGit`, `codeSessions`, `queuedMessages`, and `pendingInteractions` query keys on the matching frames.

### Backward Compatibility for Pre-Pass-3 Archived Frames

Commit `dd691e392` added a narrow fallback in `code-conversation-adapter.ts`: if an older persisted `code.tool.update` frame lacks a backend-projected `tool` object, the adapter preserves accumulated state (`pending`/`running`/`succeeded`/`failed`/`cancelled`), `rawInput`, and subject (`command` or `path`) so pre-Pass-3 archived threads remain readable without restoring the deleted frontend tool-formatting layer.

## 2. Wave 2 Unification Passes and Deletions

Across Wave 2 (`c12a9ea51..dd691e392`), `external/gact-tui` changed 76 files with 3,883 insertions and 5,814 deletions, achieving a **net reduction of 1,931 lines**:

| Commit | Pass | Diffstat | What Was Unified |
| --- | --- | --- | --- |
| `5027993c1` | Pass 1a | 41 files, +3,011 / -3,622 (-611) | Rendered Code threads directly through `ClioConversation` and shared shell chrome (`ClioAppShell`, `ClioSessionContextBar`). |
| `b1ae95533` | Pass 1b | 30 files, +1,753 / -1,949 (-196) | Unified ACP permission approvals and questions onto `ClioPendingInteractions` (`/v1/sessions/{sid}/interactions`), durable prompt queue onto `useComposerQueue`, and providers onto `WorkspaceSessionProviders`. |
| `a85998178` | Pass 2 | 25 files, +373 / -424 (-51) | Reused shared model catalog, session defaults, diff primitives, schedule views, and rail primitives. |
| `0ffe230d9` | Pass 3 | 28 files, +1,161 / -1,823 (-662) | Consumed backend `ToolPresentation` from `gact/acp/tool_presentation.py`, unified `@` mentions onto `/v1/workspaces/code:<sid>/references`, and removed frontend tool/bridge presentation duplication. |
| `dd691e392` | Pass 3 fix | 1 file, +24 / -6 (+18) | Preserved tool state and subject for pre-Pass-3 archived frames lacking `payload.tool`. |

### Deleted Code-Specific Files (14 Files Removed in Wave 2)

* `web/src/components/clio/code/code-thread.tsx` and `code-thread.test.tsx` (replaced by `ClioConversation`)
* `web/src/components/clio/code/code-thread-model.ts` and `code-thread-model.test.ts` (replaced by `code-conversation-adapter.ts`)
* `web/src/components/clio/code/code-thread-dock.tsx` (replaced by `ClioPendingInteractions` inside `CodeThreadComposer`)
* `web/src/components/clio/code/code-thread-toolbar.tsx` and `code-thread-toolbar.test.tsx` (replaced by `ClioSessionContextBar`)
* `web/src/components/clio/code/code-tool-adapter.ts` and `code-tool-adapter.test.ts` (moved to backend `src/clio_agent/gact/acp/tool_presentation.py`)
* `web/src/components/clio/code/code-bridge-call.ts` and `code-bridge-call.test.ts` (moved to backend `present_bridge_call`)
* `web/src/components/clio/code/code-git-problem.ts` (folded into `code-engine.ts` and shared `Alert`)
* `web/src/components/clio/code/use-code-thread-draft.ts` (replaced by shared composer draft handling)
* `web/src/hooks/use-code-prompt-queue.ts` (replaced by `useComposerQueue`)

## 3. What Stays Code-Specific (`external/gact-tui`)

Only genuinely Code-domain controls remain under `external/gact-tui/web/src/components/clio/code/` (17 files including tests, 2,944 lines total) and Code hooks/APIs:

| File | Lines | Responsibility |
| --- | ---: | --- |
| `web/src/routes/code-page.tsx` | 397 | Top-level `/code/:sessionId?` route wiring `ClioAppShell`, `ClioConversation`, `ClioWorkbench`, `CodeContextPopover` (engine binary, worktree, base commit, `libfx/hook` events), and "Send to Agent" handoff. |
| `web/src/components/clio/code/code-conversation-adapter.ts` | 573 | Pure state machine translating `code.*` SSE frames and `metadata.code_timeline` replays into `ClioConversation` props (`messages`, `tools`, `subagents`, `compactions`, `checkpoints`, `hooks`, `interactions`). |
| `web/src/components/clio/code/code-diff-inspector.tsx` | 385 | Workbench Changes tab: worktree status, diff viewer, per-file/all revert, commit form, land to base branch, push, and PR creation (mutating actions disabled while a turn runs). |
| `web/src/components/clio/code/code-sidebar.tsx` | 372 | Repository-grouped Code thread list headed by the shared `NavigationHeader`, new thread dialog, and delete flow. |
| `web/src/hooks/use-code-session-stream.ts` | 223 | Hydrates `/v1/code/sessions/{sid}/live` + transcript, subscribes to SSE, invalidates git/session/queue/interaction queries, and exposes `sendPrompt`, `sendSteer`, `cancelTurn`, `restore`, and `respondInteraction`. |
| `web/src/components/clio/code/code-thread-composer.tsx` | 182 | Thin adapter connecting `ClioComposer`, `ClioPendingInteractions`, `useComposerQueue`, image uploads, and engine slash commands. |
| `web/src/lib/code-api.ts` | 145 | Typed transport client for `/v1/code/*` session, turn, steer, handoff, and git endpoints. |
| `web/src/components/clio/code/code-scheduled-runs.tsx` | 131 | Scheduled Code job list and creation view backed by `/v1/code/schedules`. |
| `web/src/components/clio/code/code-engine.ts` | 121 | Engine blocker diagnostics, `storedEngineState`, `parseCodeContext`, `withEngineCommands`, and `gitProblem`. |
| `web/src/hooks/use-code-model-options.ts` | 112 | Fetches `/v1/code/models` and maps provider catalog options into `ClioComposer`. |
| `web/src/components/clio/code/code-thread-delete.tsx` | 111 | Two-step deletion confirmation guarding active turns (`session_active`) and unlanded worktree changes (`unlanded_work`). |
| `web/src/hooks/use-code-sessions.ts` | 96 | Manages `/v1/code/sessions`, `/v1/code/engines`, create/update/delete, and Agent handoffs. |
| `web/src/components/clio/code/code-git-error.tsx` | 91 | Structured error presentation (`conflicts`, `unknown_remote`, `session_active`, etc.) using shared `Alert`. |
| `web/src/components/clio/code/code-new-thread-model.tsx` | 65 | Model selector in the New Code Thread dialog. |
| `web/src/components/clio/code/code-archives.tsx` | 61 | Banner linking pre-rewind archived thread snapshots (`metadata.code_archives`). |
| `web/src/components/clio/code/surface-mode-toggle.tsx` | 62 | Agent / Code surface switcher in the shared header. |
| `web/src/lib/code-schedules-api.ts` | 41 | Typed client for `/v1/code/schedules`. |
| `web/src/hooks/use-code-git.ts` | 24 | React Query hook for worktree git status and diff. |
| `packages/core/src/v3/code-domain.ts` | 317 | Shared TypeScript domain types for Code sessions, turns, steers, git status/diff/land/PR, and engines. |
| `packages/core/src/v3/tool-presentation-domain.ts` | 80 | Shared TypeScript contract for backend-projected `ToolPresentation` blocks. |

## 4. Playwright E2E Coverage (`web/e2e/code-surface.spec.ts`, 173 lines)

Six deterministic Playwright scenarios verify the unified surface against `web/e2e/code-fixture.mjs` (1,008 lines) and `web/e2e/code-fixture-data.mjs` (484 lines):

1. **Review thread approval and git gating**: verifies folded run summaries, absence of raw `"toolCallId"` / `"rawInput"` leaks, dock-only approval, Commit disabled during an active turn and enabled after Stop, per-file revert, Revert all confirmation, commit, conflict error on Land, and `unknown_remote` error on Push.
2. **Live turn edit, approval, commit, and land**: sends a prompt, approves in the dock, expands `pytest -q` output (`3 passed`), inspects `calc.py` in Changes, commits, and lands cleanly.
3. **Confirmation policy, `@` mentions, steer, and stop**: switches policy to `Workspace edits` (`auto-edits`), autocompletes `@calc.py`, runs without approval prompt, steers mid-turn (`Ctrl+Enter`), and stops cleanly.
4. **Fenced PTY terminal and clipboard**: opens the Terminal tab, types `git status --short` immediately without an extra click, and verifies `Ctrl+Shift+C` clipboard copy.
5. **Unlanded thread delete guard**: verifies `session_active` refusal while running, Stop, unlanded file warning (`notes/scratch.txt`), and `Discard and delete`.
6. **Phone viewport (390x844)**: verifies transcript, sidebar toggle, confirmation policy, approval button, and Changes panel remain reachable with zero horizontal overflow.
