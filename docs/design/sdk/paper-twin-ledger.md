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
  `plugins/paper-twin/plugin.json` (`PT1`),
  `plugins/paper-twin/ai.iowarp.clio/prompt/twin.md` (<150 tokens),
  `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`PT2`–`PT14`),
  `plugins/paper-twin/skills/audit-paper/SKILL.md` (`PT15`–`PT20`),
  `plugins/paper-twin/skills/audit-paper/scripts/annotate_pdf.py` (`PT18`), lazy `.parquet` and
  exit-code enhancements to `generator_test.py` (`PT17`) and `compare_references.py` (`PT16`),
  `plugins/paper-twin/.lint-l3` + `plugins/paper-twin/lint-denylist.txt`, and the repo-root
  `external/clio-agent-marketplace/CHANGELOG.md` (no plugin in the marketplace carries a
  per-plugin `CHANGELOG.md`).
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
| clio-agent | `claude/pensive-carson-bs4jtd-paper-twin` | `36e8db76a`, merged `origin/claude/pensive-carson-bs4jtd` (`ab244c942` → `5a30fb88b`, then `develop`-merged `e062b258`) | updated on commit |
| clio-agent-marketplace | `claude/pensive-carson-bs4jtd-paper-twin` | `f4ddb9c`, merged `origin/claude/pensive-carson-bs4jtd` (`185ad7b6` → `0364a6d9`, then `develop`-merged `92b7d54a`) | `65d082eb` |
| gact-tui | `claude/pensive-carson-bs4jtd-paper-twin` | `5ee0b518b`, fast-forwarded to `origin/claude/pensive-carson-bs4jtd` (`73b3967bf` → `0cc1e7f74`) | `0cc1e7f74` |
| clio-schemas | none | pinned by clio-agent at `3ef57d04` (or `pyproject.toml` pin on `e062b258`). Not changed by this plan | unchanged |

**Base.**

| Carries | Integration branch commit merged here | Date |
| --- | --- | --- |
| The checks work (CK1 to CK8, CK14, SL14) + moved `develop` | `e062b258` (`clio-agent`), `92b7d54a` (`clio-agent-marketplace`), `0cc1e7f74` (`gact-tui`) | 2026-12 |
| The marimo work (MR1 to MR10) + moved `develop` | `e062b258` (`clio-agent`), `92b7d54a` (`clio-agent-marketplace`), `0cc1e7f74` (`gact-tui`) | 2026-12 |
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
not CC BY). Consequences recorded here:
1. `paper-a.pdf` is never committed to git and remains only in scratch (`D:\scratch-verif-paper-twin\`).
2. Per `PT-N1`, `PQ6`'s criterion changes from `"the CC BY attribution"` to `"the attribution the
   paper's licence asks for"`, verifying that `build-paper-twin` reads the Optica Open Access
   Publishing Agreement directly from the PDF, states it in the Guide view, and handles display/reuse
   according to those non-CC-BY terms (`PT13`).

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
| PT1 | `external/clio-agent-marketplace/plugins/paper-twin/plugin.json`, `plugins/paper-twin/ai.iowarp.clio/prompt/twin.md`, `plugins/paper-twin/.lint-l3`, `plugins/paper-twin/lint-denylist.txt`, plus repo-root `external/clio-agent-marketplace/CHANGELOG.md` (`62e728d7`) | `clio-agent plugin check` (`1/1 passed`, `0` warnings); `PQ21` (`docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt`) |
| PT2 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`twins/<slug>/` layout: `paper/`, `claims.parquet`, `findings.parquet`, `assumptions.parquet`, `results/`, `checks.parquet`, `twin.py`, `public/`) | Static skill check (`62e728d7`); live proof pending in `PQ1`, `PQ9`, `PQ18` |
| PT3 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`The study`: root question, rebuild hypothesis with `refuting_prediction`, one experiment per figure/table/headline) | Static skill check (`62e728d7`); live proof pending in `PQ19` |
| PT4 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Claims reader via read-only `explore` child → `claims.parquet`, dropping unpinned claims) | Static skill check (`62e728d7`); live proof pending in `PQ1` |
| PT5 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Separate read-only `explore` method reader not shown `claims.parquet` and free of target claim values) | Static skill check (`62e728d7`); live proof pending in `PQ2` |
| PT6 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (One `role: "evidence"`, `kind: "reference value"` check per recomputable claim declared before the first rebuild call; quoted claims listed as quoted) | Static skill check (`62e728d7`); live proof pending in `PQ1` |
| PT7 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`How close counts`: stated uncertainty when present; otherwise one `ask_user` prompt per twin with rounding-precision suggestion recorded in `basis`) | Static skill check (`62e728d7`); live proof pending in `PQ8` |
| PT8 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`assumptions.parquet` for every unstated parameter/condition/derivation, `"not stated"` regimes, and sidebar controls under matching figure headings) | Static skill check (`62e728d7`); live proof pending in `PQ12`, `PQ13`, `PQ15` |
| PT9 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Fitted assumptions supersede the claim's check with `role: "objective"`, marking `used to fit` and naming the fitted claim) | Static skill check (`62e728d7`); live proof pending in `PQ16` |
| PT10 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Rebuild scripts from method report, slow tasks writing atomically into `results/`, observations deciding checks via `outcome`, and `unvalidated` conclusion lines) | Static skill check (`62e728d7`); live proof waiting on `PT-D1` (`838422c2`) |
| PT11 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`twin.py` reads only `twins/<slug>/` files; `checks.parquet` written from `query_log` and watched with `mo.watch.file`) | Static skill check (`62e728d7`); live proof pending in `PQ9`, `PQ19` |
| PT12 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Five views built with `build-marimo-app`: `Paper twin`, `Validation`, `Assumptions`, `Findings`, `Guide`, plus grouped `mo.sidebar` controls) | Static skill check (`62e728d7`); live proof pending in `PQ5`–`PQ6`, `PQ14`–`PQ15`, `PQ20` |
| PT13 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`Licence first`: reads licence from the paper/landing page before copying text or cutting figures, recording full citation + licence in Guide) | Static skill check (`62e728d7`) + `PT-N1`; live proof pending in `PQ6`, `PQ14` |
| PT14 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (App presentation via `use-marimo`, live pairing via `marimo-pair`, and `marimo export html-wasm` with `public/` copies) | Static skill check (`62e728d7`); live proof pending in `PQ17`, `PQ18` |
| PT15 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (Audit runs as second hypothesis alongside a twin, or standalone with `Findings` and `Guide` views and no rebuild) | Static skill check (`62e728d7`); live proof pending in `PQ27` |
| PT16 | `plugins/paper-twin/skills/audit-paper/SKILL.md` & `scripts/compare_references.py` (Four passes — `Mathematics`, `Agreement with itself`, `Data`, `References` — with `explore` candidate scouting, checks before scripts, and `literature_lookup`) | `ruff check` + `plugin check` (`62e728d7`); live proof waiting on `PT-D1` (`838422c2`) |
| PT17 | `plugins/paper-twin/skills/audit-paper/scripts/generator_test.py` (PEP 723 NumPy legacy/Generator and Python `random` column search with explicit `tried` summary and one-line match expression) | `ruff check` (`62e728d7`); live proof pending in `PQ25` |
| PT18 | `plugins/paper-twin/skills/audit-paper/SKILL.md` & `scripts/annotate_pdf.py` (`findings.parquet` classes `shown`/`reading`/`not tested` and `pypdf` highlight writer producing `paper/annotated.pdf`) | `ruff check` (`62e728d7`); live proof pending in `PQ22`, `PQ28` |
| PT19 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (Neutral cause-free, person-free wording on every finding and Guide explanation) | Static skill check (`62e728d7`); live proof pending in `PQ29` |
| PT20 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (Set audit via `run_workflow` writing `audits/<name>/summary.parquet` + `create-dashboard`) | Static skill check (`62e728d7`); live proof pending in `PQ22`–`PQ24` |

## Qualification rows

| ID | Scenario | Model | Status | Notes & evidence |
| --- | --- | --- | --- | --- |
| PQ1 | Paper A: `claims.parquet` exists and checks precede rebuild calls (`declared_after_run` false) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | `paper-a.pdf` staged in scratch |
| PQ2 | Paper A: rebuild scripts & method report contain no target claim values | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ3 | Paper A: edge density recomputed (`16 × 106.25 / 6.9 = 246.4 Gb/s/mm` vs `246`) & check passes | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ4 | Paper A: Fig. 1 annual growth rates recomputed from 2-year factors (`73.2%` vs `~75%`) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ5 | Paper A: every figure and table has a computed panel or stated reason | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ6 | Paper A: licence display & Guide view (`PT-N1`: Optica Open Access Publishing Agreement) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | Updated per `PT-N1` to verify the attribution/reuse Paper A's Optica OA licence asks for |
| PQ7 | Paper A: numerical comparison table against Lemma (`lemma.axiomatic.ai`) | `copilot/gpt-6.2-sol` | `waiting` (runs only after `PQ1`–`PQ6`, Rule 2) | Lemma kept unread until Paper A's twin is built |
| PQ8 | Paper A: person asked once how close counts with suggestion recorded in `basis` | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ9 | Paper B: background simulation tasks write to `results/` & open app updates live without reload | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | Pilot grid sized for 4 GB RAM envelope |
| PQ10 | Paper B: front-crossing speed check (`10,000–20,000` steps, `~1e-4`) decided by measured front speed | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ11 | Paper B: largest Lyapunov exponent check near `1.5e-3` at `F=0.02, k=0.059` (`20,000` steps, `1e-12`, 20 runs) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ12 | Paper B: named patterns without stated `(F, k)` listed under Assumptions as `"not stated"` | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ13 | Paper B: Fig. 1 kinetics phase diagram recomputed & supplied derivation recorded as assumption | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ14 | Paper B: `Paper twin` view shows citations/captions and none of the paper's figures; `Guide` states why | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ15 | Paper B: sidebar `(F, k)` control reruns short simulation behind run button; full run offered as task | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ16 | Tool-directed: fit unstated parameter → superseded by `objective`, Validation shows `used to fit`, Assumptions names claim | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ17 | Select region of computed panel & comment `"use a log axis here"` → updated via pairing kernel | `copilot/gpt-6.2-sol` | `waiting` (`PQ5`/`PQ9`) | |
| PQ18 | Export Paper A's twin (`html-wasm`) and serve locally (`public/` results + browser controls) | `copilot/gpt-6.2-sol` | `waiting` (`PQ5`) | |
| PQ19 | Study's Science log inspection (question, hypothesis, experiments, checks, conclusion, observation calls) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ20 | Both twins usable at `390×844` | `copilot/gpt-6.2-sol` | `waiting` (`PQ5`, `PQ9`) | |
| PQ21 | Search `clio-agent` and `gact-tui` for `"twin"` and either paper's name | n/a | `static` | Passed; see `docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt` |
| PQ22 | `"Check these papers for errors"` on SPOT Math/CS (26) + Materials Science subsets (annotations outside workspace) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | Staging open PDFs with SPOT ground truth strictly outside workspaces |
| PQ23 | Score `PQ22` against SPOT's annotations (`shown` / `reading` / absent + other findings + subset totals) | `copilot/gpt-6.2-sol` | `waiting` (`PQ22`) | |
| PQ24 | Audit fixed later versions of SPOT subset papers → fixed error not reported | `copilot/gpt-6.2-sol` | `waiting` (`PQ22`) | |
| PQ25 | Tool-directed: `generator_test.py` on scaled/shifted NumPy normal column vs Paper B twin column | n/a (mechanism) | `waiting` (Paper B `results/` from `PQ9`) | |
| PQ26 | Audit Paper A's reference list, plus copy with 1 altered title & 1 invented entry | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ27 | `"Check this paper for errors"` on Paper B alone (no rebuild; `Findings` + `Guide` views) | `copilot/gpt-6.2-sol` | `waiting` (`PT-D1` check-outcome commit) | |
| PQ28 | Open one SPOT paper's `Findings` view and `paper/annotated.pdf` (`/Highlight` annotations at findings) | `copilot/gpt-6.2-sol` | `waiting` (`PQ22`) | |
| PQ29 | Every finding text across `PQ22`–`PQ27` gives no cause and names no person | `copilot/gpt-6.2-sol` | `waiting` (`PQ22`–`PQ27`) | |
