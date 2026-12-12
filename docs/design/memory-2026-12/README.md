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
4. **Structured facts with vector search in clio-core.** None of the four ships this: they all keep Markdown files or summaries. That makes it a CLIO design question, not established practice. clio-core is CLIO's core, developed by another team. If we choose it, it goes to that team as a design request with the evidence below, and clio-agent builds its side to use it.
   - Memory loads one document per call, one at a time (`2N + 1` calls on the first turn).
   - Search is keyword-only (BM25).
   - When a memory request and a model change each started a clio-core client at the same moment, the clio-core daemon exited (seen once on Windows; no logs kept). The study cites clio-core#722 for this, but #722 is a different, closed bug.

   These three are reported, not fixed, in clio-core#1534, a sub-issue of the clio-agent parent request clio-core#1335 (reviewed in the weekly meeting). Batching the reads is clio-agent's side and depends on the multi-get binding in clio-core#1337.
5. **L0-L4 injection layers** are only partly grounded:
   - Capping what is injected is common practice (Claude's 200 lines or 25 KB; Codex injects only the summary).
   - Memory for subagents is grounded in Claude Code.
   - The specific layers and token budgets are the study's own invention.
6. **The event contract.** The study proposes four event names, each carrying a diff, sources and undo. What is being built is a single `memory.changed` event with an `action` field (created, updated, refined, merged, forgotten, proposed), already consumed by gact-tui. The study's richer fields could become optional fields of that event later.

## 4. Revised recommendation, by path

Nothing is dispatched; this is the menu to decide on.

1. **Asynchronous (the main fix; Codex is the reference):**
   - Let short chats qualify: drop the 3-message minimum and keep an idle wait.
   - Apply cited facts instead of holding them in the inbox.
   - Optionally use a cheaper extraction model. One pass on gpt-6.2-sol cost about $0.12.
2. **Explicit (secondary; Claude and Gemini are the reference):** list `create_memory` directly instead of behind `search_tools`.
3. **Shared:**
   - Cap the memory index so the newest documents are kept. Today `snapshot.py:42` sorts by `last_read`, so brand-new documents are dropped first once there are 100 or more.
   - Give subagents memory.
   - Finish `memory.changed`.
4. **clio-core (decision, then a request to its team):** structured facts and better search, with the evidence in correction 4.
