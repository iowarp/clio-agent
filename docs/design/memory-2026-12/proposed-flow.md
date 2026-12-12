> Read README.md in this folder first: it corrects parts of this document.

# Proposed CLIO Near-Live Memory & `clio-core` Architecture Flow (14 Nodes)

```mermaid
flowchart TD
    T[User & Agent Turn] -->|Explicit save| FG[In-Turn Memory Tools]
    T -->|Turn settled| HOOK[Post-Turn Hook]
    HOOK -->|Compact delta| DELTA[Fast-Model Steward]
    FG --> CITE[Citation & Secret Gate]
    DELTA -->|Surprise + user facts| CITE
    CITE -->|Top-K neighbors| REC[Add / Refine / Improve / Forget]
    REC -->|Structured facts + edges| CTE[(clio-core Hybrid Store)]
    REC -->|Typed SSE event| SSE[Clickable UI Notification]
    SSE -->|Inspect source or revert| UNDO[Source Jump & 1-Click Undo]
    UNDO -->|Audit rollback| CTE
    CTE -->|Threshold trigger| DREAM[Background Consolidation]
    DREAM -->|Merge & decay| CTE
    CTE -->|Session start <=2.2k tok| PRE[Cache-Pinned L0-L3 Prefix]
    CTE -->|Per-turn BM25 + Vector| JIT[Turn Recall L4 <=400 tok]
    JIT --> VER[JIT Citation Check]
    PRE --> T
    VER --> T
    PRE -->|<=600 tok rules + site| SUB[Child-Agent Slice]
```

## Node Key (14 Nodes)

1. **`User & Agent Turn`** — Active conversation turn executing with cache-pinned core memory (`L0–L3`) and turn-specific recall (`L4`).
2. **`In-Turn Memory Tools`** — Un-deferred `memory_save` / `memory_forget` tools available directly to the main agent without `search_tools` indirection.
3. **`Post-Turn Hook`** — Fires asynchronously immediately on `turn.completed` (`min_user_messages = 1`, `0` minute idle wait, `0 ms` foreground latency).
4. **`Fast-Model Steward`** — Dedicated low-cost/low-latency model role (`claude-haiku-4.5` / `gemini-3.8-flash`) reading only the compact turn delta (`~1.5k–3k` tokens).
5. **`Citation & Secret Gate`** — Deterministic harness gate enforcing secret scrubbing and structured provenance (`message_id`, `file:line`, `task_id`, `host`).
6. **`Add / Refine / Improve / Forget`** — Single-pass semantic reconciler against top-$K$ (`K=8`) retrieved facts (`NOOP` when nothing novel occurred).
7. **`clio-core Hybrid Store`** — Structured fact/edge/bi-temporal records + BM25 + dense vector index + append-only mutation log in CTE (no `O(N)` Markdown re-parsing).
8. **`Clickable UI Notification`** — Real-time SSE toast/chip (`memory.created`, `memory.refined`, `memory.improved`, `memory.forgotten`) naming what changed and why.
9. **`Source Jump & 1-Click Undo`** — Notification drawer opening exact source citations (message, file, run) and instant `mutation_id` revert without folder browsing.
10. **`Background Consolidation`** — Periodic sleep-time pass triggered by fact/token thresholds to merge duplicates, decay stale entries, and propose skill/package promotions.
11. **`Cache-Pinned L0-L3 Prefix`** — Session-stable `<=2,200`-token block (`L0` User Core, `L1` Active Site, `L2` Workspace Core, `L3` Grouped Domain Index) placed behind prompt-cache breakpoint.
12. **`Turn Recall L4 <=400 tok`** — Fast (`<15 ms`) per-turn hybrid CTE lookup appending `3–5` task-relevant facts to the dynamic turn tail without busting prefix cache.
13. **`JIT Citation Check`** — Verifies `file:line` / workspace citations against live repo state before injection, flagging or self-healing stale facts on the fly.
14. **`Child-Agent Slice`** — Propagates `<=600` tokens of mandatory user corrections + active site invariants (`L0 + L1`) into delegated `spawn_agent_task` subagents.
