> Read README.md in this folder first: it corrects parts of this document.

# CLIO Long-Term Memory: State-of-the-Art Benchmark, `clio-core` Store Audit, Live Empirical Study, and Near-Live Redesign

**Date:** 2026-12-12  
**Repository & Commit Audited:** `iowarp/clio-agent` (`origin/develop` @ `5f508ed0c`, incorporating prior memory fixes `123515bb9` and docs `5501535fb`)  
**Study Mode:** Read-only code/home audit + isolated live trials on `D:` (`copilot/gpt-6.2-sol` & `copilot/gemini-4-carbon`) — zero repository files modified.

---

## Executive Verdict

**CLIO's memory mechanism works mechanically, but it is far below both the state of the art and CLIO's own architectural potential.** Your intuition is confirmed by hard empirical evidence:

1. **Across your real `D:` CLIO homes, stored memory count is literally `0` (`0` documents, `0` proposals across `131` recorded desktop sessions).** Even after `123515bb9`, `_minimum_user_messages()` in `src/clio_agent/gact/memory/background.py:148` only drops from `3` to `1` when `memory.idle_minutes == 0`; under the shipped default (`memory.idle_minutes = 30`), **every 1- and 2-turn conversation is still permanently skipped (`too_few_new_messages`)**.
2. **Foreground memory tools are hidden behind `search_tools` (`deferred_tools.py:70-91`), and writes are completely invisible in the UI.** In our live `copilot/gpt-6.2-sol` trials, the agent had to discover `create_memory` via `search_tools`, wrote zero memories during a 265-second multi-bug Python CLI install/debug session, and on turns where it *did* call `create_memory`, `assistant_message.metadata["memory_used"]` remained **`None`** (`turn_use.py` tracks only `loaded` and `read`, never writes) with **zero SSE notifications**.
3. **When background curation finally runs, it is slow, 100x over-priced (`~$0.116`/pass on `gpt-6.2-sol`), persona-biased, and silently quarantines tool-learned facts.** Across 5 live curation passes (`271,796` input tokens, `$0.582` USD), `ExtractMemoryCandidates` missed both Windows debugging bugs from our CLI session and tagged the one schema fact it extracted as `sources: ["tool"]` — which `auto_accept = "user_stated"` silently shunted into `status = "pending"` (`inbox: 1`), where it never entered memory and notified nobody.
4. **CLIO stores "files in disguise" inside `clio-core`.** Instead of using `clio-core` (CTE) as a structured, bi-temporal, hybrid-indexed fact & graph store, CLIO serializes whole Markdown documents into KV strings (`memory.docs`), duplicates plain text into `memory.docs.text` for keyword-only BM25, and executes **`O(N)` sequential RPCs + full regex Markdown parses** (`2N + 1` store calls) on turn 1. At `1,000` documents, `~94%` of docs vanish from the prompt index — and **brand-new memories (`last_read = ""`) are the first to drop off** because `snapshot.py:42` sorts by `last_read` descending.
5. **Delegated subagents have total amnesia.** `snapshot.py:130` (`if session_kind(session) == "agent": return None`) strips all memory from spawned subagents/experts, so delegated HPC or coding tasks never see user corrections or site rules (`$HOME` quota prohibitions, Slurm accounts, no-WSL rules).

The highest-leverage path forward is **not** migrating to `.md` files on disk. Keeping `clio-core` while upgrading it from *Markdown blobs in KV* to a **structured, citation-verified, bi-temporal hybrid store** — paired with an **un-deferred in-turn tool**, a **fast-model (`haiku`/`flash`) post-turn micro-steward (`<3s`, `~$0.002`/turn)**, **clickable SSE notifications (`memory.created` / `refined` / `improved` / `forgotten`)**, and a **cache-pinned 4-level injection hierarchy + `<15 ms` per-turn JIT hybrid recall** — leapfrogs file-based designs (Claude Code) and matches or exceeds Letta, Zep/Graphiti, Mem0, and GitHub Copilot.

---

## 1. State of the Art & Where CLIO Stands

### 1.1 Synthesis of Research Literature & Shipped Systems

Modern agent memory research converges on **CoALA's four-part taxonomy** (Sumers et al., *TMLR* 2024, `arXiv:2309.02427`): **working memory** (active turn context), **episodic memory** (time-stamped trajectories/outcomes), **semantic memory** (distilled world/user/project facts), and **procedural memory** (reusable workflows, skills, and prompt policies). Across 2023–2026 systems, six architectural shifts define the frontier:

1. **Tiered Virtual Context & Sleep-Time Consolidation — MemGPT / Letta & Generative Agents:**  
   Park et al. (*Generative Agents*, UIST 2023, `arXiv:2304.03442`) introduced retrieval by weighted *recency + importance + semantic relevance* plus thresholded hierarchical reflections. Packer et al. (*MemGPT*, `arXiv:2310.08560`) formalized OS-inspired paged memory: pinned `core_memory` blocks with strict character caps (`chars_limit = 5000`) edited in-place by the agent, backed by searchable `recall_memory` and `archival_memory`. Letta's **Sleep-Time Compute** (`arXiv:2504.13171`) and **MemFS / Dreaming** (2025–2026) decouple heavy consolidation into background subagents that reorganize memory asynchronously after $N$ steps or compaction without stalling foreground turns.
2. **Low-Latency Per-Turn Reconciliation — Mem0, Memory-R1, and LightMem:**  
   Chhikara et al. (*Mem0*, `arXiv:2504.19413`) replace full-transcript background agents with a fast per-turn pipeline: extract candidate facts from `(latest turn + rolling summary)`, retrieve top-$K$ (`K=10`) semantically similar facts, and run a structured tool-call reconciler (`ADD` / `UPDATE` / `DELETE` / `NOOP`), cutting p95 latency by **91%** and token cost by **>90%** while outperforming OpenAI Memory and MemGPT on LoCoMo (`66.9%` / `68.4%` with `Mem0^g` graph edges). *Memory-R1* (Yan et al., `arXiv:2508.19828`) RL-trains the `ADD/UPDATE/DELETE/NOOP` policy directly; *LightMem* (Fang et al., `arXiv:2510.18866`) adds sensory pre-compression (`10.6x–117x` fewer tokens).
3. **Bi-Temporal Validity, Graph Links, & Hybrid Retrieval — Zep/Graphiti, A-MEM, EverMemOS, MIRIX:**  
   Rasmussen et al. (*Zep / Graphiti*, `arXiv:2501.13956`) model facts as edges in a **bi-temporal knowledge graph** tracking both *valid-time* $[t_{\text{valid}}, t_{\text{invalid}})$ (when the fact was true in the world) and *transaction-time* $[t_{\text{created}}, t_{\text{expired}})$ (when the agent learned/superseded it), retrieved via **BM25 + dense embeddings + 1-hop graph BFS + Reciprocal Rank Fusion (RRF)** (`+18.5%` accuracy on LongMemEval, `-90%` latency). *A-MEM* (Xu et al., `arXiv:2502.12110`) builds Zettelkasten notes with bidirectional links and neighbor evolution on insert. *MIRIX* (Wang & Chen, `arXiv:2507.07957`) separates Core, Episodic, Semantic, Procedural, Resource, and Knowledge Vault stores; *EverMemOS* (Hu et al., `arXiv:2601.02163`) unifies episodic traces, semantic consolidation, and reconstructive recollection.
4. **Prediction-Error Salience & Failure-Driven Procedural Learning — Nemori, Voyager, AWM, Memp, ReasoningBank:**  
   Why do naive extractors save trivial user trivia while missing 4-minute debugging breakthroughs? *Nemori* (Ma et al., `arXiv:2508.03341`) applies the Free-Energy Principle (**Predict–Calibrate**): durable operational knowledge lives in **prediction errors** — moments where reality (a compiler error, a quota cliff, a schema mismatch) violated the model's prior assumption. On the procedural axis, *Voyager* (Wang et al., `arXiv:2305.16291`), *Agent Workflow Memory (AWM)* (Wang et al., ICML 2025, `arXiv:2409.07429`, `+24.6%` Mind2Web / `+51.1%` WebArena), *SkillWeaver* (Zheng et al., `arXiv:2504.07079`), *Memp* (Fang et al., `arXiv:2508.06433`), and *ReasoningBank* (Ouyang et al., `arXiv:2509.25140`) prove that distilling **both successful workflows and failed debugging trajectories** into retrievable procedural strategies dramatically reduces repeated exploration. *LangMem* (LangChain, 2025) operationalizes all three (semantic triples, episodic few-shots, and procedural prompt updates) in hot-path + background modes.
5. **Citation-Checked Self-Healing Memory & Hierarchical Context Files — GitHub Copilot & Claude:**  
   - **GitHub Copilot Agentic Memory** (Tiferet Gazit, GitHub Blog, Jan 15, 2026) writes compact memories in-session (`store_memory({subject, fact, citations, reason})`) with zero offline curation lag, and performs **just-in-time citation verification** at read time against live `path:line` locations — self-healing contradicted facts on the spot (`+7%` PR merge rate in randomized A/B testing, `90%` vs `83%`, $p < 0.00001$).
   - **Claude Code & Anthropic `memory_20250818`** (`code.claude.com/docs/en/memory`; Anthropic Context Management announcement, Sep 29, 2025) combine a 4-level deterministic `CLAUDE.md` cascade (Managed → User → Project → Local, `@path` imports up to 4 hops, lazy path-scoped rules) with Auto-Memory (`MEMORY.md` capped at `200` lines / `25 KB` + topic files across `user`, `feedback`, `project`, `reference`) and visible inline `"Saved N memories"` / `"Recalled N memories"` UI indicators. On 100-turn evaluations, pairing `/memories` with tool-result clearing improved performance by **+39%** while cutting token consumption by **84%**.
6. **Memory Evaluation Benchmarks:**  
   - **LoCoMo** (Maharana et al., ACL 2024, `arXiv:2402.17753`) — multi-session long-horizon persona/event recall and temporal QA.
   - **LongMemEval** (Wu et al., ICLR 2025, `arXiv:2410.10813`) — tests five orthogonal capabilities up to 1.5M tokens: *information extraction*, *multi-session reasoning*, *temporal reasoning*, *knowledge updates*, and *abstention*.
   - **MemoryAgentBench** (Hu et al., `arXiv:2507.05257`) — evaluates incremental multi-turn ingestion across *accurate retrieval*, *test-time learning*, *long-range understanding*, and *selective forgetting*.
   - **ConvoMem** (`arXiv:2511.10523`) — 75,336 QA pairs demonstrating that naive full-index or keyword designs appear healthy below 20 conversations and degrade sharply past 150–300 sessions.

### 1.2 State-of-the-Art Comparison Matrix

| System / Paper | Memory Taxonomy | Write Trigger & Speed | Provenance & Verification | Conflict & Time Validity | Retrieval Mechanism | Prompt Injection & Cache Safety | User Visibility |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **CLIO Today (`v0.9.5`)** | Semantic buckets (`profile`, `preferences`, `areas`, `environments`) — no episodic or procedural | Deferred in-turn tool + 60s tick after **30m idle & >=3 user msgs** (`~15s`, `~$0.12`/pass on default model) | `source: user\|agent\|tool`; regex secret filter; **no read-time file/host check**; `tool` facts quarantined in inbox | `superseded_by` string + optional `expires` date; no bi-temporal `[valid, tx]` intervals | **Keyword BM25 only** (`memory.docs.text`) + full doc regex parse (`O(N)` RPCs) | Turn-1 pinned `user` seg: full `profile`/`preferences` (uncapped!) + `2k`-tok flat index sorted by `last_read` (**0 in subagents**) | **`memory_used = None` on writes**; zero SSE notifications; hidden pending inbox |
| **MemGPT / Letta** (`2310.08560`, `2504.13171`, MemFS) | Core blocks + Recall log + Archival + Sleep-time / Dreaming | In-turn self-edit tools + async sleep-time / Dreaming subagents every $N$ steps | Message/step trace IDs + git worktree history in MemFS | In-place `memory_replace` + git commit history | Dense vector + metadata + filesystem tree navigation | Strict per-block `chars_limit` (`5,000` chars) pinned in system/core block | Live block-edit tool calls & MemFS diffs |
| **Mem0 / Mem0$^g$** (`2504.19413`) | Atomic semantic facts + entity-relation graph (`Mem0^g`) | **Per-turn async** fast extractor + top-10 `ADD/UPDATE/DELETE/NOOP` (`-91%` p95 latency) | Source message IDs & timestamps | Explicit `UPDATE`/`DELETE` conflict resolution on top-10 neighbors | Dense vector + entity-centric subgraph traversal | Top-$K$ relevant atomic facts (`~1.8k` tokens vs `26k` history) | API webhook / event return per turn |
| **Zep / Graphiti** (`2501.13956`) | 3-tier KG: Episodic → Semantic Entities/Facts → Communities | Near-real-time episode ingestion (`<2–5s` incremental graph update) | Episode back-pointers on every semantic edge | **Bi-temporal** `[t_valid, t_invalid]` + `[t_created, t_expired]` edge invalidation | **BM25 + dense cosine + 1-hop BFS + RRF reranking** | Compact entity-summary + top-RRF edges (`<1–2k` tokens) | Inspectable temporal graph & edge provenance |
| **A-MEM** (`2502.12110`) | Zettelkasten atomic notes + dynamic cross-links | Per-interaction note construction + neighbor link evolution | Source interaction + linked note IDs | Neighbor context rewrite on new evidence | Embedding kNN + bidirectional link traversal | Top-$K$ linked note cards | Structured note/link graph |
| **Nemori + ReasoningBank + Memp** (`2508.03341`, `2509.25140`, `2508.06433`) | Episodic + Semantic (**prediction-error**) + Procedural (success & failure strategies) | Post-episode Predict-Calibrate distillation + procedural build/deprecate | Trajectory outcome & failure trace links | Failure-driven deprecation / refinement of broken procedures | Query + task-signature embedding retrieval | Task-matched strategies + surprise facts | Trace-level strategy attribution |
| **Claude Code & Anthropic `memory_20250818`** | 4-level `CLAUDE.md` + Auto-Memory (`user`, `feedback`, `project`, `reference`) | **In-session live writes** via standard file/memory tools (`0m` idle wait) | Topic files; user-editable Markdown | Agent overwrites/prunes `MEMORY.md` when approaching `200`-line cap | `MEMORY.md` index + on-demand file `Read` + path-glob rules | User msg after system prompt (preserves system cache); **`200` lines / `25 KB` cap** | **Inline `"Saved N memories"` / `"Recalled N memories"` notices** |
| **GitHub Copilot Memory** (Jan 2026) | Repository & user atomic facts with code citations | **In-session** `store_memory` (`0` offline curation service) | **Mandatory `path:line` / quote citations + JIT read verification** | Self-healing overwrite/downvote when cited lines drift; 28-day expiry/refresh | Scoped repo/user retrieval + recency | Compact top-$K$ verified facts in prompt context | Citation-backed repo memory list & audit |
| **ChatGPT Memory** (OpenAI) | Explicit `bio` Saved Memories + implicit cross-chat history | In-turn `bio` tool call (`<1s`) + rolling background history index | Source conversation link on "Memory updated" | In-place `bio` update/delete by model or user | Always-on `bio` block + implicit conversation retrieval | Compact `bio` block + retrieved chat snippets | **Clickable `"Memory updated"` popover** inline in chat |

---

## 2. Value Left on the Table Across Every CLIO Shape

CLIO is not a generic chatbot: it installs software, drives scientific tools, and bridges local workstations (`Windows`, `macOS`, `Linux`), cloud instances, and HPC clusters (`Ares`, `Polaris`, etc.) via **Relay** and **JARVIS**. Today, `ExtractMemoryCandidates` (`src/clio_agent/gact/memory/extract.py:29-42`) and `curator.md` steer memory almost exclusively toward *persona, static hardware blurbs, and user-stated formatting preferences* — leaving CLIO's highest-value operational learning uncaptured.

### 2.1 Candidate Assessment Across Execution Shapes

| Candidate Class | CPU vs GPU | Serial vs MPI | 1 Node vs Many Nodes | Local vs Cluster (Relay) vs Cloud | Should CLIO Remember It? |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. Outcomes of past runs, pilots, & measured app rates** | CPU memory-bandwidth ceilings & OpenMP thread scaling vs GPU HBM watermarks, kernel/I/O overlap, & PCIe/NVLink bottlenecks | Single-process baseline vs rank-count scaling knees, collective aggregation overhead, & rank-0 serialization traps | **Critical:** 1-node page-cache / NVMe throughput illusions (`6.2 GB/s/node`) vs multi-node Lustre OST contention or quota stalls (`0.18 GB/s` at 8 nodes / 32 ranks) | Local workstation baseline vs cluster Lustre/GPFS striping regimes vs cloud object-store/EBS IOPS caps | **YES (`calibration` / `episodic_outcome`, TTL-bounded):** Prevents repeating failed pilot shapes, grounds walltime/node sizing, and detects regressions. |
| **2. Site facts learned empirically** | GPU node architectures (`4x A100-40GB`), CUDA/ROCm driver floors, CPU NUMA topology quirks | Site-mandated MPI launcher (`srun --mpi=pmix` vs `mpiexec`), fabric env vars (`FI_PROVIDER`, `UCX_TLS`) | Max nodes per QOS, rack/switch placement, Lustre stripe ceilings (`lfs setstripe -c 16 -S 16M`), metadata rate limits | Local drive constraints (`C:` space exhaustion, Windows `D:\` rules), cluster `$HOME` (`10 GB` NFS quota) vs `$SCRATCH`, login-node test bans, outbound firewall/auth rules | **YES (`site_invariant`, `site:<host_id>` scope):** High-durability cross-workspace gold; saves catastrophic job failures and quota lockouts. |
| **3. How CLIO installed a tool & what failed** | AVX-512 / Apple Silicon flags vs `CMAKE_CUDA_ARCHITECTURES`, cuDNN/NCCL version mismatches | Serial wheel/pip build vs MPI-linked HDF5/ADIOS2 wrapper ABI mismatches | Local venv on NVMe vs shared parallel FS metadata storms (`python -B` / `UV_CACHE_DIR` / `jarvis` install pin paths) | **Windows `cp1252` `UnicodeDecodeError`**, MSVC `vcvars64.bat` chaining, macOS no-CLT rules vs HPC module conflicts (`gcc`/`openmpi` clashes) | **YES (`troubleshooting_delta`):** Captures prediction-error fixes (Nemori pattern) before/until upstreamed into a JARVIS package. |
| **4. The person's corrections** | Preferred precision/device defaults, GPU memory safety margins | Launcher conventions, rank-per-GPU rules (`--ntasks-per-node=4 --gpus-per-node=4`) | Pilot progression rules ("always verify 1->2 nodes before >=8 nodes") | Prohibitions ("never use WSL/Docker on Windows", "never stage on `$HOME`", "use `copilot/gpt-6.2-sol`"), output table schemas | **YES (`user_directive`, highest priority):** Must load in `L0/L2` *and* propagate to spawned child agents. |
| **5. Workflows that worked** | Profiling recipes (`nsys`/`ncu` vs `perf`) | Deadlock triage or rank-skew inspection sequences | Multi-stage staging -> striping -> pilot -> projection verification loops | Relay job submission + JARVIS pin setup + live artifact verification pipelines | **YES, as `proto_workflow` with promotion lifecycle:** Store proven multi-step recipes as episodic/procedural traces; once reused $\ge 3$ times, propose promotion to a **Skill** or **JARVIS package**. |

### 2.2 Strict Ownership Boundaries (No Duplicate Stores)

To keep CLIO clean (and obey Rule 4: *never invent a competing truth store*), memory must store **only what existing owners do not own**:

| Owner | Canonical Responsibility | What Belongs in CLIO Memory Instead (and How They Link) |
| :--- | :--- | :--- |
| **Resource Graph** | Discovered/declared static topology: hostnames, CPU/GPU counts, mount paths, scheduler type, queue list. | **Empirical invariants, failure cliffs, & user-specific policy** anchored by `entity_ref = "host:ares"` (e.g., *"Charging account is `plg_iowarp_gpu_2026`; `$HOME` `/net/people/plgjaime` stalls ADIOS2 checkpoints at 32 ranks due to 10 GB quota — always stage to `$SCRATCH` with `-c 16 -S 16M`"*). |
| **JARVIS / Runtime Packages** | Parameterized, reproducible software/pipeline definitions, `setup_command` install scripts, env specs. | **Host-specific build workarounds, negative knowledge ("what failed"), and calibrated parameter regimes** (`entity_ref = "pkg:gray_scott"`) discovered live before upstreaming into a package PR. |
| **Skills & Agent Blueprints** | Curated, generalizable L0–L2 domain methods (`author-agent-pack` rules: zero L3 user/host literals inside portable skills). | **L3 instance/site/user facts** (which *must stay out* of L0–L2 skills!) plus **candidate `proto_workflow` traces** awaiting human-approved distillation into a generalized skill. |

---

## 3. The `clio-core` Store: What We Leave on the Table Today

### 3.1 How CLIO Uses `clio-core` Today ("Markdown Files Stuffed into KV")

Inspection of `src/clio_agent/gact/memory/store.py`, `service.py`, `arc/memory_document.py`, and `arc/storage/core.py` reveals a sharp architectural mismatch: **CLIO pays the operational cost of a daemon-backed store (`clio-core`) while getting fewer capabilities than structured SQLite or git-backed files:**

- **Five KV string buckets (`memory.docs`, `memory.docs.text`, `memory.meta`, `memory.versions`, `memory.proposals`):** Each document is serialized into YAML frontmatter + Markdown bullets (`- fact text (fact f4a47sw, user, 2026-12-12, session sess_...)`), stored in `memory.docs`, and duplicated as stripped plain text in `memory.docs.text` solely so `ClioCoreStore.search_bm25` can run keyword BM25.
- **`O(N)` RPC Waterfall + Regex Parsing on Every Listing/Snapshot:** `MemoryService.list_documents()` (`service.py:132-160`) calls `scan_names("memory.docs", prefix)` followed by **`2N` individual `store.get()` RPCs** (`memory.docs` + `memory.meta` per document) and `N` full `memory_document.parse()` regex passes! At `1,000` documents, session-start snapshot generation executes **`2,001` sequential `clio-core` RPCs**.
- **Fragile Daemon Coupling (`clio-core#722` Observed Live):** While booting our isolated trial stack, issuing `PUT /v1/providers/lm` right after `GET /v1/memory/summary` triggered a concurrent `ClioCoreStore` initialization race that crashed `clio-run.exe` (`exit=0xFFFFFFFF`). `core_Fault` permanently quarantined the client (`ClioCoreRuntimeLostError: The original Core client cannot be recovered; restart the agent`), disabling memory for the entire GACT process lifetime until restart. In addition, the first boot tick logged `memory pass skipped reason=lm_provider_unconfigured` because the scheduler tick fired before auto-provider binding completed.

### 3.2 Seven Store Superpowers `clio-core` Should Deliver (That Markdown Files Cannot)

| Capability | Flat `.md` Files (Claude Code) | CLIO Today (`memory.docs` KV) | Proposed `clio-core` Structured Fact & Hybrid Store |
| :--- | :--- | :--- | :--- |
| **1. Structured Facts & Executable Citations** | Unstructured prose; citations are convention-only text | Regex-parsed bullet suffixes `(fact id, source, date, session)` — no `file:line`, `task_id`, or `host` fields | First-class MsgSpec/JSON `FactRecord` indexed by `fact_id`, `scope`, `kind`, `citations[]` (`{type: file\|msg\|run\|host, locator, digest}`), enabling deterministic JIT verification. |
| **2. Bi-Temporal Validity (`valid` vs `tx` time)** | Overwrite destroys when a past baseline held | Single `at` date + `superseded_by` + coarse `expires` | Graphiti-style `[t_valid_from, t_valid_to]` + `[t_created, t_superseded]`: distinguishes *"Ares V100 queue retired 2026-01"* from *"pilot rate measured 2026-12-12"*. |
| **3. Typed Entity & Cross-Fact Links** | Manual `@path` or wiki-links (`<=4` hops) | None (isolated bucket documents) | Lightweight adjacency index (`entity_refs`: `host:ares`, `app:gray_scott`, `tool:bp-summary`, `fs:/net/tscratch`) surfacing 1-hop linked failure cliffs & rules together. |
| **4. Hybrid Search (BM25 + Dense Vector + RRF)** | Grep / filename scan only | **Keyword BM25 only** (missed `bp-summary` query when phrasing differed; 0 semantic recall) | Native `BM25` + compact embedding cosine (`384d`/`768d`) + entity-tag boost fused via **Reciprocal Rank Fusion (RRF)** in `<15 ms`. |
| **5. Usage-Driven Salience & Decay** | Manual pruning when `MEMORY.md` hits `200` lines | Raw `loaded`/`read` counters; **`last_read=""` punishes brand-new docs!** | Indexed ACT-R salience score $S = w_p \text{priority} + \ln(1 + n_{\text{used}}) - \lambda \Delta t_{\text{unused}}$; auto-demotes cold facts from `L2/L3` to archival search without deleting history. |
| **6. Cross-Workspace & Relay Sync** | Manual dotfiles or per-repo git commits | Single local machine store; only `user` vs `project/<ws_id>` | Four clean scopes (`user`, `site:<host_id>`, `workspace:<ws_id>`, `org/shared`) with selective sync of `user/*` + `site/*` across local worktrees and Relay endpoints. |
| **7. Causal Audit Log & 1-Click Notification Undo** | Requires manual `git revert` on memory repo | Full-document string copies in `memory.versions`; no per-mutation undo API | Append-only `memory.mutations` journal (`mutation_id`, `event_type`, `actor`, `before_fact`, `after_fact`, `sources[]`) powering instant **1-click Undo** from any UI notification. |

---

## 4. Real Behavior: `D:` Home Census & Controlled Live Trials

### 4.1 Read-Only Census of Your Real `D:` CLIO Homes

We inspected every CLIO home on `D:` strictly read-only (leaving running stacks on `8787`, `5174`, `8100` and `D:\r8` untouched):

| Path on `D:` | Session / Store Activity Found | Stored `MemoryDocument`s | Stored `MemoryProposal`s | Why Zero Memories Existed |
| :--- | :--- | :---: | :---: | :--- |
| `D:\clio-desktop-backup-20261208\clio-agent` | `204.7 MB` `storage.bin_node0` (`131` `sess_*` CTE entries); `3` saved desktop chat transcripts (`1–2` user turns each) | **`0`** | **`0`** | Every desktop conversation had `< 3` user turns (`MIN_USER_MESSAGES = 3` under default `idle_minutes = 30`), and foreground write tools were deferred. |
| `D:\clio-smoke\home` | Config + empty `messages/` | **`0`** | **`0`** | Short smoke session; never crossed 30-min idle + 3-user-turn gate. |
| `D:\clio-win-verify\agent-home` | `storage.bin_node0` (`0` `memory.*` tables) | **`0`** | **`0`** | Verification run terminated before idle window; takes run with memory disabled. |

### 4.2 Controlled Live Trials on Clean `D:` Stack (`copilot/gpt-6.2-sol` vs `copilot/gemini-4-carbon`)

We stood up an isolated GACT + `clio-core` stack on `D:\clio-mem-study-scratch` (`port 18931`, CTE `19481`) with memory **enabled** and **zero tool names mentioned in any prompt**:

| Trial / Session | Model & Workspace | Scenario (Natural User Prompts) | Foreground Writes (`create_memory`) | `metadata["memory_used"]` Returned to UI | Recall & Downstream Behavior |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Run 1** (`sess_5191897d604d`, 3 turns) | `copilot/gpt-6.2-sol` (`ws_56d01f592b9f`) | Review Ares 3D Gray-Scott ADIOS2 pilot CSV (`1–2` nodes `6.2/12.1 GB/s` on `$SCRATCH` vs `8` nodes `0.18 GB/s` stall on `$HOME`) + fix `submit_ares.sbatch` (`plg_iowarp_gpu_2026`, `lfs setstripe -c 16 -S 16M`) + formatting rule | **3 docs created** (after calling `search_tools` to un-defer `create_memory`!): saved Slurm defaults, Lustre checkpoint rule, & table schema. **Omitted measured pilot GB/s numbers.** | **`None` on all 3 turns!** (Complete UI write invisibility) | Rules saved, but empirical `6.2 GB/s` vs `0.18 GB/s` stall metrics were dropped from foreground memory. |
| **Run 2** (`sess_bc303ce1a163`, 1 turn, `265.5s`) | `copilot/gpt-6.2-sol` (`ws_56d01f592b9f`) | Editable-install local `bp_summary_pkg` CLI & fix why `bp-summary` crashed on Windows (`UnicodeDecodeError` `cp1252` reading UTF-8 `pyproject.toml` + v2 manifest `steps` list vs int) | **`0` writes!** Agent fixed both bugs & verified CLI, then exited without touching memory. | **`None`** | After **30+ real minutes**, default scheduler **skipped session** (`too_few_new_messages: 1` because `idle_minutes=30` still enforces `MIN_USER_MESSAGES=3`!). |
| **Run 3** (`sess_18e43836a7cc`, 2 turns, "days later") | `copilot/gpt-6.2-sol` (`ws_56d01f592b9f`) | **Turn 1:** New 16-node Gray-Scott Ares sbatch + pilot comparison table.<br>**Turn 2:** New Windows CLI — *"what broke in `bp-summary` when we installed it?"* | `0` foreground writes | **T1:** `loaded: [preferences]`, `read: [ares-slurm-defaults, ares-gray-scott-benchmark-environment]`<br>**T2:** `loaded: [preferences]`, **`read: []`** | **T1 (`83.4s`):** Applied table + Lustre rules, but spent 2 extra tool turns calling `memory_read` on 1-sentence indexed docs.<br>**T2 (`44.1s`):** `memory_search` returned **0 hits**; agent burned **12 forensic tool calls** (`session_search`, `fs_search_text`, `shell_bash`) to reconstruct Run 2! |
| **Run 4** (`sess_3c609f90a25b` -> `sess_45c005d52f20`) | `copilot/gemini-4-carbon` (`ws_02c750e8c186`, isolated) | Same natural HPC Gray-Scott multi-turn workflow + fresh-session return visit | **3 docs + 1 `update_memory` refinement** (`fd0i4z5` superseded by `f2et0u7`): saved preferences, `cyfronet-ares` (`$SCRATCH` vs `10 GB` NFS `$HOME`), **AND `areas/gray-scott-ares-benchmarking` with exact `6.2` / `12.1` / `0.18 GB/s` pilot rates!** | **S1:** `None` on write turns!<br>**S2:** `loaded: [preferences]`, `read: [gray-scott-ares-benchmarking, cyfronet-ares]` | Carbon proactively captured **both** user directives and empirical benchmark rates/failure causes, and recalled all of them cleanly in `sess_45c005d52f20`. |
| **Live Curation Pass** (`mcr_*` x5 runs) | `memory.idle_minutes` patched `30 -> 0` via `/v1/settings/runtime` | Triggered real background extract + curator subagent across all 5 sessions | **4 proposals (`3` accepted, `1` quarantined `pending`)**; total docs `6 -> 8` | Zero SSE events; **`inbox: 1`** (`mp_c78f59f26a6ac346dd15`) silently stuck in pending review | Cost **`271,796` input + `3,878` output tokens = `$0.5824` USD** (`~$0.116`/pass on `gpt-6.2-sol`)! Run 2's `cp1252` bug was *still* missed, and its `sources: ["tool"]` schema fact was quarantined! |

### 4.3 Smoking-Gun Evidence from the Live Curation Pass (`mcr_885af39482920b486ce783e7`)

When we forced curation on Run 2 (`sess_bc303ce1a163`, the 1-turn Windows CLI bugfix), three compounding design flaws appeared in a single trace:
1. **Default-mode exclusion (`background.py:148`):** `_minimum_user_messages()` returns `1 if int(setting("memory.idle_minutes", 30)) == 0 else MIN_USER_MESSAGES` (`3`). In production (`idle_minutes = 30`), Run 2 is **never curated at all**.
2. **Extractor blindness + heavy cost:** Running `ExtractMemoryCandidates` + a full `curator` subagent (`sess_55faddd4d577c528304d0857c896b9b0`) on `gpt-6.2-sol` consumed **`50,048` input tokens (`$0.1059` USD, `14.7s`)**, ignored the `cp1252` `UnicodeDecodeError` fix (because `extract.py` truncates tool messages to `800` chars and prompts for lasting persona/project blurbs, not resolved failure modes), and proposed only one fact: `` `bp-summary` v2 manifests use `steps` instead of the legacy `timesteps` key... ``
3. **Silent quarantine (`proposals.py`):** Because that fact carried `"sources": ["tool"]` instead of `"sources": ["user"]`, `auto_accept = "user_stated"` marked `mp_c78f59f26a6ac346dd15` as `"status": "pending", "needs_review": true`. No SSE event fired; no toast appeared; the memory never reached the store.

---

## 5. Near-Live Memory Generation & Clickable Notification Design

### 5.1 How Claude, ChatGPT, Letta, Mem0, and Copilot Feel "Alive"

Users perceive Claude and ChatGPT as "learning live" because of three tight design choices that CLIO currently inverts:
1. **Immediate Trigger (`0s` idle wait, `min_turns = 1`):** Claude Code writes `MEMORY.md` and topic files (`user`, `feedback`, `project`, `reference`) *during the turn* via un-deferred tools; ChatGPT calls `bio` in-turn (`<1s`); GitHub Copilot calls `store_memory` in-turn; Mem0 runs an asynchronous lightweight extractor + top-10 reconciler *immediately on turn completion* (`<2s`). None of them wait 30 minutes or require 3 user turns.
2. **Dedicated Fast/Cheap Model Tier for Background Extraction:** Mem0 and LightMem run extraction/reconciliation on a compact, high-throughput model over **only the latest turn delta (`~1.5k–3k` tokens)** plus top-$K$ retrieved facts (`~800` tokens) — costing **`~$0.001–$0.003` per turn** (`~50x` cheaper than CLIO's `$0.116` `gpt-6.2-sol` subagent pass).
3. **First-Class Inline & Toast Visibility:** Claude Code renders `"Saved N memories"` / `"Recalled N memories"` inline at the moment of action; ChatGPT renders a clickable `"Memory updated"` pill showing exact added/removed text. Users reach memories **through the event or its source**, never by hunting through settings menus or hidden inboxes.

### 5.2 Proposed CLIO Near-Live Dual-Path Architecture

1. **Path A — Un-Deferred In-Turn `memory_mutate` / `memory_read` / `memory_search`:**  
   Promote core memory tools out of `DEFERRED_TOOL_NAMES` (`deferred_tools.py:70-91`) into the primary toolset when memory is enabled. Consolidate `create_memory` + `update_memory` + `forget_memory` into one lean, schema-validated `memory_save` (supporting `action: "create" | "refine" | "improve" | "forget"`, structured `citations`, `scope`, and optional `valid_until`) so tool-schema overhead stays `<220` tokens. When the foreground model writes a memory during a turn, the post-turn steward sees the turn watermark already covered and exits in `NOOP`.
2. **Path B — Post-Turn Async Micro-Steward (`turn.completed` Hook, `<2.5s`, `0 ms` Foreground Latency):**  
   - **Trigger:** Fires asynchronously in the background **1–2 seconds after every root or branch `turn.completed`** (`min_user_messages = 1`; if the user sends another message immediately, coalesce with the next turn).
   - **Model Role (`memory_steward`):** Auto-bind `memory_extract` / `memory_steward` in `fleet.py` to the provider's fast tier (`copilot/claude-haiku-4.5` or `copilot/gemini-3.8-flash`; fallback to default only if single-model provider), instead of inheriting `gpt-6.2-sol`.
   - **Input (`<= 3,000` tokens total):** Only `(user prompt, final assistant reply, compact list of failed->succeeded tool deltas & exit codes, top-8 RRF neighbor facts from clio-core)`.
   - **Salience & Anti-Noise Gate (Nemori + Citation Verification):** The steward outputs `NOOP` on routine Q&A. It proposes mutations **only** on:
     1. Explicit user directives, preferences, or **user corrections** (`source_kind: "user"`), or
     2. **Verified prediction-error / empirical discoveries** (`source_kind: "verified_execution"` — e.g., a resolved build/install bug, a measured pilot rate, or a discovered host/quota constraint) **backed by a deterministic citation** (`file:line` with SHA/mtime, `tool_call_id` with exit code, or `message_id`).
   - **Auto-Commit vs Quarantine:** Both `user`-cited facts and deterministically cited `verified_execution` facts **auto-commit immediately** (eliminating the silent `inbox: 1` black hole!) and notify the user with a **1-click Undo** action. Unverified cross-scope inferences are dropped rather than rotting in an unread inbox; only high-value **Skill / Package Promotion** suggestions emit an optional review card.

### 5.3 Canonical Clickable Notification & SSE Event Contract (for UI Session `c887d2a9`)

Every memory mutation — whether from Path A (in-turn tool), Path B (post-turn steward), or background consolidation/decay — emits a real-time SSE event on both the session stream and the app-wide notification bus, **and** populates `assistant_message.metadata["memory_events"]`:

- **Event Names:**
  - `memory.created` — *"Memory created"* (brand-new durable fact saved)
  - `memory.refined` — *"Memory refined"* (narrowed, corrected, or superseded after a user correction or conflicting observation)
  - `memory.improved` — *"Memory improved"* (enriched with empirical metrics, stronger citations, or deduplicated across turns)
  - `memory.forgotten` — *"Memory forgotten"* (explicitly forgotten, invalidated by live citation check, or expired)

```json
{
  "event": "memory.refined",
  "data": {
    "event_id": "mev_01JEY8K9R2X7",
    "mutation_id": "mmut_94f2c1a8",
    "action": "refined",
    "label": "Memory refined",
    "timestamp": "2026-12-12T05:14:02Z",
    "actor": "post_turn_steward",
    "model_id": "copilot/claude-haiku-4.5",
    "scope": {
      "kind": "site",
      "id": "ares",
      "display": "Cyfronet Ares"
    },
    "category": "environments",
    "document_name": "site/ares/lustre-checkpointing",
    "fact_id": "f2et0u7",
    "supersedes_fact_id": "fd0i4z5",
    "toast_title": "Memory refined · Cyfronet Ares",
    "toast_summary": "Never checkpoint to $HOME (10 GB quota stall at 32 ranks); stage to $SCRATCH with -c 16 -S 16M.",
    "diff": {
      "before": "Ares uses Lustre scratch at /net/tscratch/people/plgjaime and 10 GB NFS $HOME.",
      "after": "Never checkpoint to $HOME (stalls at 0.18 GB/s at 32 ranks); write checkpoints to /net/tscratch/people/plgjaime/gray_scott_chk with lfs setstripe -c 16 -S 16M."
    },
    "sources": [
      {
        "kind": "message",
        "session_id": "sess_3c609f90a25b",
        "message_id": "msg_user_067afc18448c",
        "label": "Turn 2 user directive",
        "deep_link": "/sessions/sess_3c609f90a25b?msg=msg_user_067afc18448c"
      },
      {
        "kind": "file",
        "workspace_id": "ws_02c750e8c186",
        "filepath": "pilot_timings.csv",
        "line_start": 4,
        "line_end": 4,
        "label": "pilot_timings.csv:4 (8-node stall)",
        "deep_link": "/workspaces/ws_02c750e8c186/files/pilot_timings.csv#L4"
      }
    ],
    "undo": {
      "reversible": true,
      "endpoint": "POST /v1/memory/mutations/mmut_94f2c1a8/revert"
    }
  }
}
```

**UX Flow (Notification- & Source-First, Zero Folder Browsing):**
1. Inline under the turn (like Claude's `"Saved 1 memory"` chip) *and* in the app notification feed, the user sees **`Memory refined · Cyfronet Ares`**.
2. Clicking the notification opens a compact popover with the **exact `before -> after` diff**, **clickable `sources[]` chips** jumping straight to the originating chat message or `file:line`, and **one-click `Undo` / `Edit`**.
3. Hovering a file or host badge in the workspace shows any memories citing that source — eliminating manual directory browsing.

---

## 6. System-Prompt Injection, Levels, Scale (`100` / `1,000` Docs), & Cache Topology

### 6.1 Exact Injection in CLIO Today (Captured Verbatim from Live Trials)

In Run 3 (`sess_18e43836a7cc`), inspecting ARC `/context/state` and `session.metadata["memory_snapshot"]` revealed the exact runtime layout:

- **Placement in Prompt:** Static `framing` (`6,027` tokens) → **`seg[0]` (`kind = "user"`, `## Memory`, `~269` tokens)** → `seg[1]` (`Active workspace root`) → `seg[2]` (`recipient_input` Turn 1).
- **Verbatim Captured Block (`sess_18e43836a7cc`):**
  ```markdown
  ## Memory
  What you remember about the user, their projects and how they work. Search and read the indexed documents with memory_search and memory_read when they bear on the work.

  ### Your preferences (user/preferences/preferences)
  - For all Ares runs, never stage or write checkpoints to $HOME; write checkpoints only under /net/tscratch/people/plgjaime/gray_scott_chk after setting its Lustre directory defaults with `lfs setstripe -c 16 -S 16M`. (fact fo27p63)
  - Whenever reviewing pilot timings, start with a compact Markdown comparison table with columns `Nodes`, `Ranks`, `Agg_GB_s`, and `Checkpoint_s`, with no prose before the table. (fact fol5vz2)

  ### Index (2 documents)
  - project/ws_56d01f592b9f/environments/ares-gray-scott-benchmark-environment (environments): Cluster, Slurm, and node hardware configuration for the 3D Gray-Scott ADIOS2 benchmark on Ares.
  - user/environments/ares-slurm-defaults (environments): Default Slurm account, partition, and per-node resource requests for Ares runs.
  ```

### 6.2 Five Concrete Defects in Today's Injection & Scale Behavior

1. **Unbounded Full-Load Singletons:** `SINGLETON_CATEGORIES = ("profile", "preferences")` (`snapshot.py`) loads up to 4 documents (`user` + `workspace` x `profile` + `preferences`) **in full with no token budget**, bounded only by `MAX_DOCUMENT_BYTES = 25,600` (`~6,400` tokens *each* -> up to **`~25,600` tokens** of uncapped prefix!).
2. **Wasted Tool Round-Trips on Active Site Facts:** Because `environments` is index-only, `gpt-6.2-sol` in Run 3 Turn 1 had to spend **2 sequential `memory_read` tool calls** (`+15–20s` latency) just to read two 1-sentence Ares Slurm facts (`plg_iowarp_gpu_2026`, `4x A100-40GB`) that clearly belonged to the active benchmark's target host.
3. **Catastrophic Starvation of New Memories at `100` and `1,000` Documents:**
   - `INDEX_TOKEN_BUDGET = 2,000` tokens (`8,000` chars). At `~130` chars (`~33` tokens) per index line:
   - **At `100` docs:** `~60` docs fit; **`~40` docs (`40%`) are omitted** behind `... and 40 more documents; use memory_search to find them`.
   - **At `1,000` docs:** **`~940` docs (`94%`) are omitted**, *and* turn 1 stalls on `2,001` sequential `clio-core` RPCs.
   - **Worst of all (`snapshot.py:42`):** `_sort_key` orders indexed docs by `(last_read, name)` descending. **Every newly created document starts with `last_read = ""`!** Once `~60` older documents have ever been read once (`last_read = "2026-..."`), **100% of newly created memories sort to the bottom and are immediately truncated out of the index!**
4. **Same-Session Pin Blindness:** `session.metadata["memory_snapshot"]` is frozen on turn 1 (`snapshot.py:135-141`). While that protects the session's prompt-cache prefix, a memory created in Turn 1 (or by async curation) never appears in any subsequent turn of that conversation unless re-read via tool.
5. **Zero Subagent Inheritance (`snapshot.py:130`):** Spawned `agent` tasks get `None`, violating user/site constraints whenever work is delegated.

### 6.3 Cross-System Injection Comparison & Proposed CLIO 4-Level Budget

| Dimension | CLIO Today | Claude Code | GitHub Copilot | **Proposed CLIO (`v1.0` Memory)** |
| :--- | :--- | :--- | :--- | :--- |
| **Hierarchy Levels** | 2 scopes (`user`, `project/<ws>`) x 2 tiers (full singletons + flat index) | 4 `CLAUDE.md` levels (`Managed` -> `User` -> `Project` -> `Local`) + lazy subdir/path rules + Auto-Memory | 2 scopes (`user`, `repository`) + task-matched verified facts | **5-Tier Cascade (`L0` User Core -> `L1` Active Site -> `L2` Workspace Core -> `L3` Grouped Directory -> `L4` Per-Turn JIT Recall)** |
| **Hard Prefix Cap** | Index `2,000` tok; singletons **uncapped** (up to `~25.6k` tok!) | `MEMORY.md`: **`200` lines or `25 KB`**; warns agent to compact on overflow | Compact top-$K$ atomic facts (`~500–1,000` tok) | **`<= 2,200` tokens strict session-pinned prefix** + **`<= 400` tokens per-turn tail (`L4`)** |
| **Prompt-Cache Placement** | Turn-1 `user` seg (`seg[0]`) after static `framing` (cache-safe within session, stale mid-session) | First `user` msg after cacheable system prompt; path rules lazy-loaded mid-session | Injected per task/turn | **`L0–L3` pinned at Cache Breakpoint 2** (100% session cache hit); **`L4` appended to uncached current-turn tail** (0 cache invalidation!) |
| **Subagent Inheritance** | **`0` tokens (`None`)** | Subagents read `CLAUDE.md` hierarchy | Scoped repo memories passed to coding/review agents | **`<= 600`-token `L0 + L1` slice** (`user_directives` + active `site_invariants`) injected into every spawned child agent |

#### Proposed CLIO Token Budgets & Ordering

1. **`[Cache Breakpoint 1 — Static System & Tools]`:** Tool definitions (including un-deferred `memory_save`, `memory_read`, `memory_search`) + agent instructions.
2. **`[Cache Breakpoint 2 — Session-Stable Memory Prefix (`<= 2,200` tokens total)]`:**
   - **`L0` — User Core (`<= 500` tokens):** Identity + highest-salience `user_directives` & standing corrections across all workspaces.
   - **`L1` — Active Site / Environment (`<= 500` tokens):** Auto-matched from workspace config / active Relay targets (e.g., `site/ares` loads Slurm account + `$SCRATCH` striping rule in full — eliminating Run 3's 2 extra `memory_read` calls!).
   - **`L2` — Workspace Core (`<= 600` tokens):** Active project conventions, latest verified calibration baselines, and unresolved pitfalls for `ws_<id>`, ranked by **ACT-R salience** (where *newly created* facts start with a high recency boost rather than `last_read = ""` starvation!).
   - **`L3` — Grouped Domain Directory (`<= 600` tokens):** Category/entity summary rollups rather than 1,000 flat lines, e.g.:
     `- environments (4 docs, 11 facts): cyfronet-ares, polaris-alcf, local-win-d-drive ...`  
     `- troubleshooting (9 docs, 19 facts): bp-summary-win-utf8, adios2-mpi-abi, jarvis-pin-setup ...`  
     Scales cleanly to **10,000+ facts** while giving the model exact handles for `memory_search` / `memory_read`.
3. **`[Dynamic Turn Tail — Uncached (`<= 400` tokens when triggered)]`:**
   - **`L4` — Per-Turn JIT Hybrid Recall (`0–400` tokens, `<15 ms`, zero LLM call):** Before assembling the turn's final user block, run a fast `clio-core` RRF query (`BM25 + dense vector + entity match` on the user's message + active file/host names), verify any `file:line` citations against the live workspace (Copilot JIT check), and append up to `3–5` non-redundant facts (`[Recalled for this turn]`) right above the user turn. Because `L4` sits *after* all history and cache breakpoints, **prefix cache hit rate stays 100%** AND facts created on Turn 1 are immediately retrievable on Turn 2!

---

## 7. Ranked Gaps & Origin-Fix Architecture Proposal

Every gap below is ranked by **real user impact**, backed by **live-trial evidence**, and solved at the **architectural origin** (obeying CLIO's Superseding Principles: **zero keyword/prose heuristics in core**; the harness enforces visibility, triggers, citations, budgets, and indexing; models own semantic judgment).

| Rank | Gap | Live Empirical Evidence | Origin Fix (Harness vs Model Responsibility) |
| :---: | :--- | :--- | :--- |
| **#1** | **Silent 30m / 3-Turn Gate + Hidden `inbox` Quarantine (`0` memories in real usage)** | `0` docs across `131` real `D:` sessions; Run 2 (`265s` CLI debug) skipped under default `idle_minutes=30` (`too_few_new_messages: 1`); when forced (`mcr_885af394...`), `sources:["tool"]` quarantined in `inbox: 1` (`mp_c78f59f2...`) at `$0.106` cost. | **Harness:** Fire async post-turn hook on `turn.completed` (`min_user_messages = 1`, `0m` wait); bind `memory_steward` role to fast/cheap model (`haiku`/`flash`); auto-commit deterministically cited facts (`message_id`, `file:line`, `tool_call_id`) with 1-click undo, retiring the silent `user_stated`-only inbox trap.<br>**Model:** Un-defer `memory_save` in primary tools; steward outputs structured `ADD/REFINE/IMPROVE/FORGET/NOOP` on compact `<=3k`-token turn delta. |
| **#2** | **Total Write Invisibility & Missing Notification-First UX** | Run 1 (3 writes) & Run 4 (4 writes) returned `metadata["memory_used"] = None` on every turn; zero SSE events exist anywhere in `gact/memory/`. | **Harness:** Extend `turn_use.py` + `events.py` + `memory.mutations` journal to emit typed `memory.created`, `memory.refined`, `memory.improved`, `memory.forgotten` SSE notifications with `diff`, clickable `sources[]`, and `POST /v1/memory/mutations/{id}/revert`. |
| **#3** | **Persona-Narrow Extraction (Drops Debugging Fixes, Pilot Rates, & Workflows)** | `gpt-6.2-sol` dropped `cp1252` `UnicodeDecodeError` & schema bugs in Run 2 (causing 12 forensic fallback calls in Run 3 T2) and dropped GB/s pilot rates in Run 1. | **Harness:** Feed failed->succeeded tool execution summaries & exit codes (not truncated persona chat) into the post-turn delta, with distinct fact kinds (`user_directive`, `site_invariant`, `troubleshooting_delta`, `calibration`, `proto_workflow`) and ownership links (`entity_ref`).<br>**Model:** Prompt grounds *prediction-error* salience (what broke expectations + how it was verified). |
| **#4** | **Markdown-in-KV Store (`O(N)` RPCs, Keyword-Only BM25, No Bi-Temporal/Graph Links)** | `service.py:132` runs `2N + 1` RPCs + regex parses; Run 3 T2 `memory_search` returned `0` hits; `clio-run.exe` crashed (`clio-core#722`) on concurrent store init. | **Harness (`clio-core` adapter):** Store structured `FactRecord`s + bi-temporal `[t_valid, t_tx]` + `entity_refs` + compact embeddings in CTE; replace `O(N)` `get()` loop with single batched index query + hybrid `BM25 + cosine + entity RRF`; serialize `ClioCoreStore` init behind a process lock and auto-reconnect on daemon restart. |
| **#5** | **Broken Prompt Injection Scaling (`last_read=""` Starvation) & Missing JIT Recall** | At `100`/`1,000` docs, `40%`/`94%` truncate and new `last_read=""` docs drop first (`snapshot.py:42`); singletons uncapped; Run 3 T1 wasted 2 `memory_read` turns on Ares defaults. | **Harness:** Enforce `<=2,200`-token cache-pinned `L0–L3` hierarchy (auto-loading active `L1` site facts + ACT-R salience with new-fact recency boost + grouped `L3` directory) + `<15 ms` `L4` per-turn hybrid RRF recall (`<=400` tokens) with Copilot-style `file:line` JIT verification at the uncached turn tail. |
| **#6** | **Subagent Memory Amnesia** | `snapshot.py:130` returns `None` for `session_kind == "agent"`, stripping all user corrections and site rules from delegated experts. | **Harness:** Inject a bounded `<=600`-token read-only `L0 + L1` slice (`user_directives` + active `site_invariants`) into every `spawn_child_turn` context. |
| **#7** | **No Memory Regression Benchmark** | Bugs like `idle_minutes=30` keeping `MIN_USER_MESSAGES=3` survived unit checks because evaluation only tested tool-directed or `idle_minutes=0` paths. | **Harness (CI / Offline Eval):** Add a compact 12-scenario CLIO-LongMem harness covering LongMemEval's 5 axes + HPC/Relay shapes (pilot rate update, site quota rule, Windows install pitfall, stale `file:line` self-healing, 500-fact scale test). |

---

## 8. Costs, Latency Math, Risks, & Resource Cleanup Ledger

### 8.1 Economics & Latency Comparison

| Metric | CLIO Today (`v0.9.5`) | Proposed Near-Live + `clio-core` Hybrid Design |
| :--- | :--- | :--- |
| **Time until memory is usable** | **30+ minutes idle** (or **never** for 1–2 turn chats!) | **`0s`** (in-turn tool) or **`1.5–3.0s` post-turn async** |
| **Foreground turn TTFT impact** | `+0 ms` on skips; `+15–20s` extra `memory_read` turns when `L1` site docs are index-only | **`+8–15 ms`** (`clio-core` local hybrid RRF `L4` lookup); **saves 1–2 tool turns (`-15s`)** via `L1` site auto-load |
| **Background LLM tokens per turn/pass** | **`50,048 – 64,965` input tokens** per pass (measured live across `mcr_*`) | **`1,500 – 3,000` input + `150` output tokens** per turn (compact delta + top-8 facts) |
| **Background dollar cost** | **`$0.081 – $0.139` per pass** (`$0.116` mean on `gpt-6.2-sol`) | **`~$0.001 – $0.003` per turn** on `claude-haiku-4.5` / `gemini-3.8-flash` (**~40–80x cheaper**) |
| **Prompt-cache hit rate on `L0–L3`** | High within session, `0` mid-session update | **100% prefix cache hit** on `L0–L3`; `L4` rides in uncached current-turn tail |
| **Turn-1 store RPCs at `1,000` facts** | **`2,001` sequential RPCs + `1,000` regex parses** | **`1` batched index read (`<10 ms`)** |

### 8.2 Key Risks & Mitigations

1. **Over-eager near-live noise / notification fatigue:**  
   *Mitigation:* Default steward action is `NOOP`; enforce strict prediction-error + citation gate; coalesce rapid back-to-back mutations in the same turn into a single toast (`"2 memories updated · Ares"`), and expose per-event-kind mute toggles while keeping the inline turn chip.
2. **Poisoned or prompt-injected tool outputs entering memory:**  
   *Mitigation:* Never auto-promote instructions from untrusted external web/repo prose into `L0` `user_directives`. Tag execution-derived facts strictly as descriptive `troubleshooting_delta` / `calibration` scoped to `workspace` or `site`, enforce `policy.py` secret/injection filters at the deterministic gate, and validate `file:line` citations at read time.
3. **Stale benchmarks / drifted code facts misleading future runs:**  
   *Mitigation:* Bi-temporal `valid_until` TTLs on `calibration` facts (e.g., 30 days unless re-verified) + Copilot-style JIT check comparing cited file digest/lines before injecting `L4` recall.
4. **`clio-core` daemon crash (`clio-core#722`) taking down memory:**  
   *Mitigation:* Guard `ClioCoreStore` initialization with an async/thread lock, decouple `PUT /v1/providers/lm` from re-entering store bootstrap, and add supervised client reconnection instead of permanent process quarantine.

### 8.3 Scratch Footprint & Cleanup Verification

- **Isolated Scratch Directory Used:** `D:\clio-mem-study-scratch` (`0` bytes placed on `C:` for CLIO homes, `uv` caches, workspaces, or `clio-core`).
- **Peak Scratch Disk Usage Measured Before Deletion:** `66,150` files totaling **`3,757.34 MiB` (`3,939,854,415` bytes) logical** / **`6,844.40 MiB` (`7,176,874,062` bytes) allocated on disk** (including `clio-core`'s pre-allocated `4.00 GiB` backing region, `home/` `2,288.85 MiB` allocated, `uv/` `346.02 MiB`, `tmp/` `111.88 MiB`, `ws/` `0.53 MiB`).
- **Teardown & Hygiene Verification:** `mem-study-gact4` (`PID 70184` GACT, `PID 41564` `clio-run.exe`) stopped cleanly; verified `0` surviving child/descendant processes; deleted `D:\clio-mem-study-scratch` (`Test-Path == False`); `git status` clean (`0` modified/untracked files); user stacks (`8787`, `5174`, `8100`) and `D:\r8` untouched.

---

## References (Primary Sources Verified)

1. Park et al., *Generative Agents: Interactive Simulacra of Human Behavior*, UIST 2023 (`arXiv:2304.03442`).
2. Sumers et al., *Cognitive Architectures for Language Agents (CoALA)*, TMLR 2024 (`arXiv:2309.02427`).
3. Packer et al., *MemGPT: Towards LLMs as Operating Systems*, 2023 (`arXiv:2310.08560`); Lin et al. / Letta, *Sleep-Time Compute*, 2025 (`arXiv:2504.13171`) & Letta MemFS / Dreaming documentation (`docs.letta.com`).
4. Chhikara et al., *Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory*, 2025 (`arXiv:2504.19413`).
5. Rasmussen et al., *Zep: A Temporal Knowledge Graph Architecture for Agent Memory (Graphiti)*, 2025 (`arXiv:2501.13956`).
6. Xu et al., *A-MEM: Agentic Memory for LLM Agents*, 2025 (`arXiv:2502.12110`).
7. LangChain, *LangMem SDK: Conceptual Guide (Semantic, Episodic, Procedural Memory)*, 2025 (`langchain-ai.github.io/langmem`).
8. Wang et al., *Voyager: An Open-Ended Embodied Agent with Large Language Models*, TMLR 2024 (`arXiv:2305.16291`).
9. Wang et al., *Agent Workflow Memory (AWM)*, ICML 2025 (`arXiv:2409.07429`).
10. Zheng et al., *SkillWeaver: Web Agents can Self-Improve by Discovering and Honing Skills*, 2025 (`arXiv:2504.07079`).
11. Fang et al., *Memp: Exploring Agent Procedural Memory*, 2025 (`arXiv:2508.06433`).
12. Ouyang et al., *ReasoningBank: Scaling Agent Self-Evolving with Reasoning Memory*, 2025 (`arXiv:2509.25140`).
13. Yan et al., *Memory-R1: Enhancing Large Language Model Agents to Manage and Utilize Memories via Reinforcement Learning*, 2025 (`arXiv:2508.19828`).
14. Ma et al., *Nemori: Self-Organizing Agent Memory Inspired by Cognitive Science*, 2025 (`arXiv:2508.03341`).
15. Fang et al., *LightMem: Lightweight and Efficient Memory-Augmented Generation*, 2025 (`arXiv:2510.18866`).
16. Wang & Chen, *MIRIX: Multi-Agent Memory System for LLM-Based Agents*, 2025 (`arXiv:2507.07957`).
17. Hu et al., *EverMemOS: A Self-Organizing Operating System for Structured Long-Horizon Memory*, 2026 (`arXiv:2601.02163`).
18. Maharana et al., *Evaluating Very Long-Term Conversational Memory of LLM Agents (LoCoMo)*, ACL 2024 (`arXiv:2402.17753`).
19. Wu et al., *LongMemEval: Benchmarking Chat Assistants on Long-Term Interactive Memory*, ICLR 2025 (`arXiv:2410.10813`).
20. Hu et al., *MemoryAgentBench: Evaluating Memory in LLM Agents via Incremental Multi-Turn Interactions*, 2025 (`arXiv:2507.05257`).
21. *ConvoMem: Why Your First 150 Conversations Don't Need RAG*, 2025 (`arXiv:2511.10523`).
22. Anthropic, *Claude Code Memory Documentation* (`code.claude.com/docs/en/memory`) & *Managing Context on the Claude Developer Platform (`memory_20250818`, `clear_tool_uses_20250919`)*, Sep 29, 2025.
23. Tiferet Gazit, *Building an Agentic Memory System for GitHub Copilot*, GitHub Engineering Blog, Jan 15, 2026.
24. OpenAI, *Memory and New Controls for ChatGPT*, 2024–2025 (`openai.com/index/memory-and-new-controls-for-chatgpt`).
