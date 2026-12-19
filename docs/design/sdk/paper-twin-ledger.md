# Paper twins and the paper audit: ledger

This ledger holds the decisions and acceptance evidence for the paper twin plan
(`plans/paper-twin-plan.md` in the handoff folder, with `briefs/paper-twin.md`). Decisions follow
the plan's prefix `PT`, and a decision made while building is suffixed `-D` (for example `PT-D1`).
Qualification rows use `PQ`. Committed evidence for each row lives under
`docs/design/evidence/paper-twin-2026-12/<row id>/`; disposable runtime state, workspaces, caches,
and downloaded papers live under `D:\scratch-verif-paper-twin\` (deleted at task completion; nothing
is placed on `C:`).

Status vocabulary: `passed (live)`, `tests only`, `static`, `done`, `open`, `waiting` with
what it waits on, `outside` with the host or the cause outside the code.

## Where this stands

Updated after transferring the plan to the Windows verification machine, merging the integration
branch, building `plugins/paper-twin` `1.0.0`, and reading Paper A's licence (`PT-N1`).

**Done.**

- Switched `clio-agent`, `external/clio-agent-marketplace`, and `external/gact-tui` to
  `claude/pensive-carson-bs4jtd-paper-twin` and merged `origin/claude/pensive-carson-bs4jtd`
  (`clio-agent` `ab244c942` → `5a30fb88b`, `clio-agent-marketplace` `185ad7b6` → `0364a6d9`,
  `gact-tui` `73b3967bf`), bringing in the science-checks work (`CK1`–`CK8`, `CK14`, `SL14`) and
  the marimo app work (`MR1`–`MR10`).
- Authored and verified `plugins/paper-twin` `1.0.0` in `external/clio-agent-marketplace`
  (`62e728d7`, committed and pushed *before* reading `paper-a.pdf` or Lemma per Rule 2):
  `plugin.json` (`PT1`), `ai.iowarp.clio/prompt/twin.md` (<150 tokens),
  `skills/build-paper-twin/SKILL.md` (`PT2`–`PT15`), `skills/audit-paper/SKILL.md` (`PT15`–`PT20`),
  `skills/audit-paper/scripts/annotate_pdf.py` (`PT19`), lazy `.parquet` and exit-code enhancements
  to `generator_test.py` (`PT17`) and `compare_references.py` (`PT16`), `.lint-l3` +
  `lint-denylist.txt`, and `CHANGELOG.md`.
- Static checks passed: `clio-agent plugin check` (`1/1 passed`, `0` warnings), `ruff check` +
  `ruff format --check` clean, `check_skill_literals.py::scan_pack(..., strict=True)`
  (`literal_findings: 0`), and `PQ21` (`static`, committed at
  `docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt`).
- Settled `PT-N1`: Paper A's supplied PDF (`D:\clio-verification-handoff\papers\paper-a.pdf`)
  states on page 1 `© 2025 Optica Publishing Group under the terms of the Optica Open Access
  Publishing Agreement` (not CC BY). Paper A's PDF stays in scratch (`D:\scratch-verif-paper-twin\`),
  is never committed to git, and `PQ6` on Paper A checks that the twin records the Optica Open
  Access Publishing Agreement attribution and renders CLIO's own rebuilt plots rather than
  embedding cut original figures in redistributed artefacts.
- Surfaced `PT-D1` to the coordinator (`science_log/lineage.py:139-166` structured `outcome:
  {call, field}` lookup vs `code_mode/kernel_main.py:330` `repr(result)` string,
  `native_code.py:345-355` background task payload, and `shell_output.py:458` raw string `stdout`);
  routed by coordinator to the `science-checks` session (`838422c2`).

**In progress.**

- Preparing the isolated Windows verification stack (`D:\scratch-verif-paper-twin\`, ports
  `18831`–`18839`, `@clio/hdf5-viewer` build, `StorageAuth` seeding for `copilot` /
  `gpt-6.2-sol`), and prefetching Paper B (`patt-sol/9304003`) plus SPOT metadata and open-access
  PDFs (`amphora/SPOT-MetaData`, with SPOT's ground-truth columns held strictly outside any CLIO
  workspace).

**Waiting on.**

- The `science-checks` (`838422c2`) commit fixing structured `outcome: {call, field}` extraction
  across tool shapes (`PT-D1`) before running live check-resolution rows (`PT10`, `PT16`).
- Optional: the Lean plugin on `claude/pensive-carson-bs4jtd` for formal Lean verification in the
  mathematics pass (`PT16`).

## Header

| Repository | Branch | Started from | Current head |
| --- | --- | --- | --- |
| clio-agent | `claude/pensive-carson-bs4jtd-paper-twin` | `36e8db76a`, merged `origin/claude/pensive-carson-bs4jtd` (`ab244c942` → `5a30fb88b`) | updated on commit |
| clio-agent-marketplace | `claude/pensive-carson-bs4jtd-paper-twin` | `f4ddb9c`, merged `origin/claude/pensive-carson-bs4jtd` (`185ad7b6` → `0364a6d9`) | `62e728d7` |
| gact-tui | `claude/pensive-carson-bs4jtd-paper-twin` | `5ee0b518b`, fast-forwarded to `origin/claude/pensive-carson-bs4jtd` (`73b3967bf`) | `73b3967bf` |
| clio-schemas | none | pinned by clio-agent at `3ef57d04`. Not changed by this plan | `3ef57d04` |

**Base.**

| Carries | Integration branch commit merged here | Date |
| --- | --- | --- |
| The checks work (CK1 to CK8, CK14, SL14) | `ab244c942` (`clio-agent`), `185ad7b6` (`clio-agent-marketplace`), `73b3967bf` (`gact-tui`) | 2026-12 |
| The marimo work (MR1 to MR10) | `ab244c942` (`clio-agent`), `185ad7b6` (`clio-agent-marketplace`), `73b3967bf` (`gact-tui`) | 2026-12 |
| The Lean plugin (optional, the mathematics pass) | not yet merged | |

**Stack.** Isolated Windows stack under `D:\scratch-verif-paper-twin\`:
`AGENT_PORT=18831 UI_PORT=18832 FIXTURE_PORT=18833 FIXTURE_TLS_PORT=18834`, marimo/export servers
on `18835–18839`, with `CLIO_AGENT_HOME`, `CLIO_RUNTIME_STATE_DIR`, `UV_CACHE_DIR`, `TMP`/`TEMP`,
and an explicit scratch `CLIO_SERVER_CONF` all on `D:`. One stack at most, run only during live
rows when free RAM ≥ 3 GB and stopped immediately afterward.

## The machine

| What | Value |
| --- | --- |
| Host | Windows native (no WSL, no Docker; ~4 GB free RAM shared with sibling verification sessions; nothing deployed on `C:`) |
| Local verification rule | **Machine rule override:** no local test suites at all (no `pytest`, not even targeted). Local checks are `ruff`, `pyright`/`mypy`, and `clio-agent plugin check` only; proof is live qualification rows against a running CLIO, and contract tests run in CI at the end |
| Model provider | `copilot`, strongest model `gpt-6.2-sol` (seeded via `StorageAuth` in the OS store; `model.provider_id` and model ID verified at the start of every take and recorded per row) |

## The network and the papers

| What | Host | Result | Rows it bears on |
| --- | --- | --- | --- |
| Paper A, supplied PDF | `D:\clio-verification-handoff\papers\paper-a.pdf` (copied only to `D:\scratch-verif-paper-twin\papers\paper-a.pdf`) | 17 pages; de Valicourt et al., *Optics Express* 33(7) 15338 (2025), `doi:10.1364/OE.555476`. Supplied by the person because `opg.optica.org` redirects scripted fetches to Radware bot protection (`validate.perfdrive.com`) | PQ1 to PQ8, PQ16, PQ18 to PQ20, PQ26 |
| Paper B, PDF and abstract page | `arxiv.org` | 200 (`patt-sol/9304003`, 16 pages; *Science* `science.org` returns 403, so the open arXiv copy is used per plan) | PQ9 to PQ16, PQ19, PQ20, PQ25, PQ27 |
| SPOT annotations | `huggingface.co` (`amphora/SPOT-MetaData`) | 200. One parquet file of 91 rows (`title`, `paper_category`, `error_category`, `error_location`, `error_severity`, `error_annotation`); ground-truth error columns kept strictly outside any CLIO workspace (`PQ22`) | PQ22 to PQ24, PQ28, PQ29 |
| Lemma's published twin | `lemma.axiomatic.ai` | 200. Kept unread until after Paper A's twin is built live (Rule 2) | PQ7 |
| Crossref & OpenAlex | `api.crossref.org`, `api.openalex.org` | 200 each | PQ16 (references pass), SPOT paper lookup |

**PT-N1 (settled). Paper A's licence, read from the PDF.** Page 1 of `paper-a.pdf` prints:
`© 2025 Optica Publishing Group under the terms of the Optica Open Access Publishing Agreement`
(confirming Crossref's `https://doi.org/10.1364/OA_License_v2#VOR-OA` and OpenAlex's `other-oa`,
not CC BY). Consequences recorded here per `ORCHESTRATOR.md`:
1. `paper-a.pdf` is never committed to git and remains only in scratch (`D:\scratch-verif-paper-twin\`).
2. `PQ6` on Paper A verifies "the attribution the paper's licence asks for" — specifically that
   `build-paper-twin` reads and records the Optica Open Access Publishing Agreement from the PDF,
   cites Paper A's figures and equations by number, and uses CLIO's own rebuilt plots and
   paraphrased text rather than embedding cut original figures in redistributed artefacts (`PQ8`,
   `PT21`).

**PT-D1 (waiting on `science-checks` `838422c2`). Structured tool outcomes in `science_log/lineage.py`.**
In `src/clio_agent/gact/science_log/lineage.py:139-166`, `outcome_value` walks dict keys in the
stored tool result (`result[part]`). On the merged base (`5a30fb88b`), `code_mode/kernel_main.py:330`
serializes `value = repr(result)` (`str`), `native_code.py:345-355` omits `value`/`output` when
completing background Python tasks, and `shell_output.py:458` keeps `stdout` as an unparsed string,
preventing `outcome: {call, field}` from resolving structured metrics outside `shell_bash`
`exit_code`. Reported to coordinator and routed to `science-checks` (`838422c2`); live
check-resolution rows (`PT10`, `PT16`) are held until that commit merges.

## Decisions, as implemented

| ID | Implemented in | Evidence |
| --- | --- | --- |
| PT1 | `external/clio-agent-marketplace/plugins/paper-twin/plugin.json`, `ai.iowarp.clio/prompt/twin.md`, `.lint-l3`, `lint-denylist.txt`, `CHANGELOG.md` (`62e728d7`) | `clio-agent plugin check` (`1/1 passed`, `0` warnings); `PQ21` (`docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt`) |
| PT2 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Input section: DOI, URL, arXiv ID, local PDF, or title + open-access search) | Static skill check (`62e728d7`); live proof pending in `PQ1`, `PQ9` |
| PT3 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`twins/<slug>/` workspace layout, `study` entry, atomic `.tmp` + `os.replace` writes) | Static skill check (`62e728d7`); live proof pending in `PQ1`, `PQ9` |
| PT4 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Claims reader via `explore` subagent → `claims.json` without reading code/supplements) | Static skill check (`62e728d7`); live proof pending in `PQ1`, `PQ9` |
| PT5 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Method reader via separate `explore` subagent + check declaration before rebuild + single precision-derived `ask_user` closeness prompt) | Static skill check (`62e728d7`); live proof pending in `PQ2`, `PQ9` |
| PT6 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`assumptions.parquet` schema with `source` in `stated`/`inferred`/`fitted`/`supplied`, `"not stated"` regimes, and supplied derivations) | Static skill check (`62e728d7`); live proof pending in `PQ3`, `PQ10` |
| PT7 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Fitted assumptions recorded as `objective` checks that supersede prior checks rather than silently overwriting) | Static skill check (`62e728d7`); live proof pending in `PQ3`, `PQ10` |
| PT8 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Rebuild scripts in `rebuild/` taking assumptions/parameters, free of target claim values, run as background tasks when >a few seconds, writing `results/*.parquet` + `checks.parquet`) | Static skill check (`62e728d7`); live proof pending in `PQ4`, `PQ11` |
| PT9 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Every rebuild step cites its `method` and inputs in the science log) | Static skill check (`62e728d7`); live proof pending in `PQ4`, `PQ11` |
| PT10 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Observation resolution via `outcome: {call, field}`, gated conclusion, and `checks.parquet` refresh) | Static skill check (`62e728d7`); live proof waiting on `PT-D1` (`838422c2`) |
| PT11 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`twin.py` Pyodide-safe marimo app with five views: Summary, Rebuilt figures, Explore, Assumptions, Audit, reading parquet/JSON from disk) | Static skill check (`62e728d7`); live proof pending in `PQ5`–`PQ7`, `PQ12`–`PQ14` |
| PT12 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Explore view controls bound to model assumptions/regimes causing real recomputation without kernel errors) | Static skill check (`62e728d7`); live proof pending in `PQ5`, `PQ13` |
| PT13 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Licence-first rule reading the PDF's own licence statement; CC BY cut-figure pairing vs non-CC-BY rebuilt plots + figure citations) | Static skill check (`62e728d7`) + `PT-N1`; live proof pending in `PQ6` |
| PT14 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Pairing edits across chat/app/notebook + visual review at `1440×900` and `390×844` before settling) | Static skill check (`62e728d7`); live proof pending in `PQ14`, `PQ26`, `PQ27` |
| PT15 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` & `skills/audit-paper/SKILL.md` (`marimo export html-wasm twins/<slug>/twin.py -o twins/<slug>/site --mode run` with `public/` data assets) | Static skill check (`62e728d7`); live proof pending in `PQ8`, `PQ15` |
| PT16 | `plugins/paper-twin/skills/audit-paper/SKILL.md` & `scripts/compare_references.py` (Four passes — internal consistency, mathematics, data/tables, references — with `explore` candidate scouting, checks declared before deciding scripts, and resolved observations) | `ruff check` + `plugin check` (`62e728d7`); live proof waiting on `PT-D1` (`838422c2`) |
| PT17 | `plugins/paper-twin/skills/audit-paper/scripts/generator_test.py` (PEP 723 MT19937 subsequence & LCG consecutive-triple search over CSV/TSV/JSON/Parquet columns, with `--fail-on-match`) | `ruff check` (`62e728d7`); live/tool-directed proof pending in `PQ25` |
| PT18 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (`findings.parquet` classes `shown`/`reading`/`not tested`, severity, figure/table anchor, evidence path, and strict neutral cause-free/person-free wording) | Static skill check (`62e728d7`); live proof pending in `PQ18`, `PQ20`, `PQ22`–`PQ24` |
| PT19 | `plugins/paper-twin/skills/audit-paper/scripts/annotate_pdf.py` (PEP 723 `pypdf>=4.0` writer attaching `/Highlight` annotations at matched spans/pages to `annotated.pdf`) | `ruff check` (`62e728d7`); live proof pending in `PQ19` |
| PT20 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (Standalone single-paper audit with Findings + Guide marimo views, and multi-paper `run_workflow` writing `audits/<name>/summary.parquet` + `create-dashboard`) | Static skill check (`62e728d7`); live proof pending in `PQ22`–`PQ24`, `PQ28`, `PQ29` |
| PT21 | Docs site example page under `docs/` with static twin export and session links | `open` (runs after Paper A & Paper B live twins complete) |

## Qualification rows

| ID | Surface | Model | Status | Notes & evidence |
| --- | --- | --- | --- | --- |
| PQ1 | Paper A claims reader & study | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | `paper-a.pdf` staged in scratch |
| PQ2 | Paper A method reader, checks & closeness prompt | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ3 | Paper A `assumptions.parquet` & fitted check | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ4 | Paper A rebuild scripts & check outcomes | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ5 | Paper A marimo 5-view app & Explore controls | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ6 | Paper A licence handling (`PT-N1` Optica OA Agreement) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | Verifies non-CC-BY attribution + rebuilt plots (no cut original figures) |
| PQ7 | Paper A comparison against Lemma (`lemma.axiomatic.ai`) | `copilot/gpt-6.2-sol` | `waiting` (runs only after `PQ1`–`PQ6` settle, Rule 2) | Lemma kept unread until Paper A's twin is built |
| PQ8 | Paper A static `html-wasm` export | `copilot/gpt-6.2-sol` | `waiting` (`PQ5`) | |
| PQ9 | Paper B claims & method readers (`patt-sol/9304003`) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ10 | Paper B `assumptions.parquet` (`"not stated"` regimes) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ11 | Paper B Gray-Scott pilot rebuild & check outcomes | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | Pilot grid sized for 4 GB RAM envelope |
| PQ12 | Paper B marimo 5-view app | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ13 | Paper B Explore $(F, k)$ regime switching | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ14 | Paper B pairing edit in live app | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ15 | Paper B static `html-wasm` export | `copilot/gpt-6.2-sol` | `waiting` (`PQ12`) | |
| PQ16 | Four-pass audit on Paper A & Paper B (tool-directed check) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ17 | Synthetic planted-fault calibration audit | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ18 | Plain-request audit on Paper A | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ19 | `annotated.pdf` `/Highlight` verification (`pypdf`) | `copilot/gpt-6.2-sol` | `waiting` (`PQ16`/`PQ18`) | |
| PQ20 | Neutral wording audit across `findings.parquet` & prose | `copilot/gpt-6.2-sol` | `waiting` (`PQ18`, `PQ22`–`PQ24`) | |
| PQ21 | `clio-agent` and `gact-tui` stay L0 | n/a | `static` | Passed; see `docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt` |
| PQ22 | SPOT workspace isolation & Math/CS set audit | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | Prefetching open PDFs with SPOT ground truth isolated outside workspaces |
| PQ23 | SPOT Materials Science subset audit | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ24 | SPOT recall/precision scoring & failure taxonomy | `copilot/gpt-6.2-sol` | `waiting` (`PQ22`, `PQ23`) | |
| PQ25 | `generator_test.py` on MT19937/LCG vs Paper B simulation | n/a (mechanism) | `waiting` (Paper B `results/*.parquet` from `PQ11` for negative half) | |
| PQ26 | Paper A visual review (`1440×900` & `390×844`) | `copilot/gpt-6.2-sol` | `waiting` (`PQ5`) | |
| PQ27 | Paper B visual review (`1440×900` & `390×844`) | `copilot/gpt-6.2-sol` | `waiting` (`PQ12`) | |
| PQ28 | Set audit `run_workflow` & `audits/<name>/summary.parquet` | `copilot/gpt-6.2-sol` | `waiting` (`PQ22`) | |
| PQ29 | Set audit `create-dashboard` visual check | `copilot/gpt-6.2-sol` | `waiting` (`PQ28`) | |
