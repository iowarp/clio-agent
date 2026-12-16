# CLIO Code Maintainer Documentation

Canonical maintainer reference for CLIO Code on branch `coding/coder-agent` (`clio-agent` HEAD `0e70ab634`, `external/gact-tui` HEAD `dd691e392`). Written for CLIO maintainers to cover both the system architecture and the exact implementation boundaries introduced by the PR.

## Documents in This Directory

| Document | Scope |
| --- | --- |
| [`index.html`](./index.html) | Self-contained offline HTML guide (zero external CDN requests; works over `file://` or `http://`) with inline SVG engineering diagrams (system topology, SDK dataflow, ACP wire sequence, turn/queue/cancel/approval state machine, frontend projection pipeline, confinement layers, PR review map), wire-frame examples, interactive tabs, theme toggle, sticky navigation, complete REST/SSE/schema catalogs, module maps, and verification matrix. |
| [`architecture.md`](./architecture.md) | Process topology, `AcpSupervisor` and `AcpWorkerHandle` lifecycle, `CodingEngine` SDK subagent contract (`CodeTask` / `CodeReport`), worktree isolation, OS write confinement, security boundaries, and module ownership with verified line counts. |
| [`protocol-and-fx.md`](./protocol-and-fx.md) | ACP JSON-RPC 2.0 wire lifecycle, `fx_adapter.py` boundary, `fx` dual-pin strategy (`0.0.18` shipped vs dev commit `903704f61`), `AcpModelProxy`, `CodeBridge` HTTP MCP server, complete `code.*` SSE event schema (44 types), and backend `ToolPresentation`. |
| [`ui-unification.md`](./ui-unification.md) | Shared `gact-tui` rendering contract (`ClioConversation`, `ClioComposer`, `ClioPendingInteractions`, `ClioWorkbench`, `useComposerQueue`), `code:<sid>` scoping, Wave 2 deletion and net line reduction, and Code-specific UI pieces that remain. |

## PR Snapshot

| Metric | Observed Value |
| --- | --- |
| Branch and commits | `coding/coder-agent`; `clio-agent` `0e70ab634`; `external/gact-tui` `dd691e392` |
| `clio-agent` diff vs `develop` | 643 files changed, 44,003 insertions(+), 4,786 deletions(-) |
| `external/gact-tui` diff vs `origin/develop` | 263 files changed, 17,176 insertions(+), 1,527 deletions(-) |
| Wave 2 consolidation (`clio-agent` `d1ee7ec65..HEAD`) | 89 files changed, 10,251 insertions(+), 8,616 deletions(-) |
| Wave 2 UI unification (`gact-tui` `c12a9ea51..HEAD`) | 76 files changed, 3,883 insertions(+), 5,814 deletions(-); net **-1,931 lines** with 14 Code-only UI files deleted |
| ACP backend package (`src/clio_agent/gact/acp/`) | 33 Python modules, 9,768 lines, zero `dspy` imports |
| Git worktree and checkpoint package (`src/clio_agent/gact/code_git/`) | 8 Python modules, 2,246 lines |
| Shipped `fx` release pin | `v0.0.18` (`src/clio_agent/gact/acp/fx_packaging.py`) with archive + binary SHA-256 verification |
| Dev `fx` conformance pin | Commit `903704f61dd67351afb4824f3c6e6e0645453c56` (`scripts/build_fx_dev.sh`, Zig `0.17.1`) |

## Key Design Invariants

1. **Zero DSPy in `src/clio_agent/gact/acp/`.** The coding engine is an external ACP JSON-RPC 2.0 subprocess (`fx` by default, or native `claude-code`), not a DSPy flow.
2. **One subagent model.** `CodingEngine("code", engine="fx")` in `src/clio_agent/plugins/builtin/code/ai.iowarp.clio/subagents/code.py` makes Code a first-class defined subagent reachable from `spawn_agent_task`, `ctx.call("code", ...)`, and workflow steps through `Conversations.spawn` and `src/clio_agent/gact/acp/subagent_dispatch.py`.
3. **Producer-side presentation.** Tool calls, diffs, terminal output, bridge calls, and notices are projected into standard v3 `ToolPresentation` on the backend (`src/clio_agent/gact/acp/tool_presentation.py`), allowing `CodePage` to render directly through `ClioConversation`.
4. **Hard confinement and explicit failures.** Local engines run inside CLIO's OS write fence (Landlock with loopback port carving on Linux, Seatbelt on macOS, WSL2/SSH routing on Windows) and isolated git worktrees on their own branch (`clio/code-<8 hex>/work` by default). Every refusal or degradation emits a typed reason; silent fallbacks are forbidden.

## Honest Boundaries and Deferred Work

* **ARC long-term memory writes and excerpts for Code are intentionally not built yet.** `CodeBridge` exposes read-only `clio_memory_search` (BM25 search against the delegating conversation's memory scopes via `memory_service(app).search`), while writing Code session summaries or excerpts back into ARC memory awaits maintainer design alignment.
* **Tauri packaged desktop live verification is pending.** Web UI verification covers headless Chromium Playwright (`external/gact-tui/web/e2e/code-surface.spec.ts`) and real-Chrome qualification; full packaged Tauri desktop live runs remain pending.
* **Engine scope.** `fx` is the shipped engine and `claude-code` (`claude-agent-acp`) the native alternative; remote agents (`Peer`, `Expose`, A2A, Academy) stay out of scope per `docs/design/sdk/megachange-plan.md`.
* **Dual `fx` pins remain active until upstream releases the next tag.** CLIO ships `fx 0.0.18` for users while testing newer ACP capabilities (such as `elicitation/create`, `elicitation/complete`, `session/list`, and `inputId` steering markers) against dev commit `903704f61` via `CLIO_FX_BIN`.
