# CLIO memory study: grounding and corrections

Date: 2026-12-11. Companion to `state-of-the-art-study.md` and `proposed-flow.md` in this folder. Read this one first: it corrects parts of the study and says which proposals other systems actually ship.

## 1. Two independent paths

CLIO writes long-term memory in two independent ways. The study blurred them.

| | Explicit creation | Asynchronous generation |
|---|---|---|
| What it is | The agent calls `create_memory` during a turn, because the person asked or because it decides to. | The background curator (`src/clio_agent/gact/memory/background.py`) reads idle conversations afterwards and decides what to keep. |
| Depends on | The model's initiative | Nobody. It is the path meant to fill memory on its own. |
| What limits it today | The tool is deferred behind `search_tools` (`deferred_tools.py:70-91`). This only affects unprompted saves; "remember this" still works. | A conversation qualifies only after `memory.idle_minutes` (default 30) **and** at least 3 new user messages (`MIN_USER_MESSAGES = 3`; `background.py:148`, `_minimum_user_messages()`). Its output is proposals. Only facts sourced purely from the user are auto-accepted (`memory.auto_accept = "user_stated"`, `proposals.py:292`). The rest wait in the inbox with no alert. |

**Why real homes hold 0 memories: the asynchronous path.** Most desktop chats are 1-2 turns, so the gate never lets them through. In the study, the passes that did run sent a tool-sourced fact to the inbox, where nobody saw it (`mp_c78f59f26a6ac346dd15`). Hiding the explicit tool behind `search_tools` only changes how often a model saves unprompted (gpt-6.2-sol: never in the trials; gemini-4-carbon: proactively). It is secondary, not the main cause. The study's headline overstates it.

## 2. What shipping systems do

| System | How memory gets written | When | What is injected |
|---|---|---|---|
| Claude Code (auto memory) | The main agent writes during the turn with its ordinary file tools. A `MEMORY.md` index links topic files, typed as user, feedback, project or reference. It skips anything derivable from the code. | In-turn | The first 200 lines or 25 KB of the index, with a compaction reminder near the limit. Subagents can opt into their own memory. |
| Codex (memories, off by default) | A background two-phase pipeline. Phase 1: a per-thread extraction model. Phase 2: a consolidation agent writes a git-tracked memories folder (`MEMORY.md`, `memory_summary.md`, `rollout_summaries`). An explicit request only queues an ad-hoc note that consolidation applies later. | At session startup, only for threads idle for 6 h or more (`min_rollout_idle_hours 6`), at most 2 per startup, at most 10 days old, needs 25% of the rate limit left. It skips short-lived sessions. Defaults in `codex-rs/config/src/types.rs`. | Only the summary; details are read on demand (`read_path_v2.md`). Replies cite memories. No memories are generated from subagents. |
| Gemini CLI | An explicit `save_memory` tool appends to `~/.gemini/GEMINI.md`. | When called | The whole `GEMINI.md` |
| Antigravity | Knowledge Items are extracted automatically; the timing is not documented. | Not documented | All item summaries; artifacts are read when relevant. |

Mapping to CLIO:
- CLIO's asynchronous path is Codex-like.
- Its explicit path is Claude- or Gemini-like.
- Codex applies what it extracts; CLIO holds most of it in an inbox.

## 3. Corrections to the study

1. **"The tool deferral is the main reason homes hold 0 memories"** is wrong. The asynchronous gate and the inbox are (section 1).
2. **Section 5.1 says no system waits before extracting.** This is wrong: Codex waits until a thread has been idle for 6 h and skips short sessions. What makes CLIO's gate a problem is not that it waits. It is the 3-message minimum together with holding output in the inbox.
3. **The per-turn "steward" running on every turn** is not something these systems ship. Mem0 does this; none of the four do.
4. **The `clio-core` boundary: physical store + BM25, with creation, search and retrieval in `clio-agent`.** None of the four shipping systems uses a structured/vector memory database: they keep Markdown files or summaries, and `clio-core` serves the exact same role for CLIO as the physical store plus BM25 index. All creation, search expansion and retrieval structure therefore live in `clio-agent` on top of today's `clio-core` API, without requesting schema or vector-index changes in `clio-core`:
   - `clio-agent` maintains a per-scope `memory_catalog` entry in `clio-core` (`service.py`), reducing `MemoryService.documents(scopes)` from `2N + 1` sequential RPCs to **1 catalog read per scope** (and zero per-document `usage.get()` RPCs during snapshot assembly).
   - `memory_search` uses `clio-core`'s BM25 index and expands matching documents directly with their `live_facts` and tier metadata so a single search call suffices without a mandatory follow-up `memory_read`.
   - Note on earlier daemon exit: when a memory request and a model change each started a `clio-core` client at the same moment, `clio-run` exited once on Windows (tracked in `clio-core#1534` under `clio-core#1335`; the study cited `clio-core#722`, which is an unrelated closed bug).
5. **System-prompt Core + summarized Index (skills-style progressive disclosure):**
   - Capping what is injected in the system prompt is common practice (Claude's 200 lines / 25 KB; Codex injects only the summary; skills list descriptions and load bodies on demand).
   - Memory for subagents is grounded in Claude Code.
   - Instead of five synthetic `L0-L4` layers, CLIO places a two-part `## Memory` block in `self.system_prompt` (alongside `skills_context`, pinned for the session's life and shared with subagents): a token-budgeted **Core memory** block (`memory.core_max_tokens = 1500`) plus a newest-first **summarized Index** (`memory.index_max_tokens = 2000`) expanded on demand via `memory_search` or `memory_read`.
6. **The event contract.** The study proposes four event names, each carrying a diff, sources and undo. What ships on `develop` (`17a375c8d`) is a single `memory.changed` event with an `action` field (`created`, `updated`, `deleted`, `forgotten`, `restored`, `proposed`, `accepted`, `rejected`), emitted from `MemoryService` and `ProposalStore`. Every mutation path — explicit `create_memory`, auto-applied curator proposals, and Core/Index pin changes — routes through `MemoryService` / `ProposalStore` so `memory.changed` fires uniformly.

## 4. Approved architecture & implementation, by path

1. **Asynchronous (`background.py`, `extract.py`, `proposals.py`, `models.py`, `creation_runs.py`):**
   - **Short chats qualify:** `MIN_USER_MESSAGES = 1` while keeping the `memory.idle_minutes` (default 30 min) idle gate.
   - **Cited facts apply automatically:** `memory.auto_accept` defaults to `"cited"`. Facts carrying non-import message/tool citations apply directly through `ProposalStore` -> `MemoryService` (emitting `memory.changed`), while genuinely uncertain candidates (`uncertain=True`) and non-user-stated writes to `profile` / `preferences` stay in the review inbox (`status="pending"`).
   - **Configurable cheap extraction model & per-pass cost:** `memory.extract_model` (`provider/model` override) or automatic fast-model catalog discovery (`fast_model_family` on the active provider, e.g. `haiku` / `mini` / `flash`) runs stage-1 extraction cheaply, and each creation run reports `estimated_cost_usd` and per-stage `stage_usage`.
2. **Explicit (`deferred_tools.py`, `builtin.py`, `tools.py`, `use.md`):**
   - `create_memory` is listed directly in the root agent's initial toolset (`defer=False`, `_NEVER_DEFER`) instead of hidden behind `search_tools`, stamps the active user `message` citation automatically, and supports optional `pinned` placement.
3. **System-prompt Core + Index & Subagent Sharing (`snapshot.py`, `builders.py`, `turn_start_offloop.py`, `routes/memory_documents.py`):**
   - **Core memory (`memory.core_max_tokens = 1500`):** Global always-loaded block in `self.system_prompt` holding `profile` and `preferences` by default plus any document pinned by the user (`pinned: true`; `pinned: false` demotes out of Core). Core documents exceeding the remaining Core token budget spill into the top of the Index (`core_overflow`) rather than dropping silently.
   - **Summarized Index (`memory.index_max_tokens = 2000`):** One-line summaries of all other documents sorted **newest-first** (`updated` descending, no 100-item count ceiling), expandable on demand via `memory_search` (which returns expanded `live_facts`) or `memory_read`. When older documents exceed the Index token budget, the tail states the exact omitted count, scopes, and `memory_search` / `memory_read` path.
   - **Shared with subagents:** Delegated subagent sessions inherit their parent session's pinned `## Memory` block when scopes match.
   - **`clio-core` as physical store + BM25:** No `clio-core` changes; `clio-agent` stores per-scope `memory_catalog` entries for `O(1)` scope reads and uses `clio-core` BM25 for search.
