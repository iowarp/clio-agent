# Paper twins and the paper audit: ledger

This ledger holds the decisions and acceptance evidence for the paper twin plan
(`plans/paper-twin-plan.md` in the project). Decisions follow the plan's prefix `PT`, and a
decision made while building is suffixed `-D` (for example `PT-D1`). Qualification rows use
`PQ`. Raw evidence for a row is under `/home/user/evidence/paper-twin/<row id>/` on the
building machine, and each row names what is also committed.

Status vocabulary: `passed (live)`, `tests only`, `static`, `done`, `open`, `waiting` with
what it waits on, `outside` with the host or the cause outside the code.

## Where this stands

Updated 19 December 2026 by the coordinator, from the files on the branch. The builder was
stopped by a usage limit during its first work block, and the list it had written here ran
ahead of what it had finished. This is what exists.

**Done.**

- Two scripts of `audit-paper` in the marketplace (`55e7a6a`, saved unfinished and untested):
  `plugins/paper-twin/skills/audit-paper/scripts/generator_test.py` (PT17) and
  `compare_references.py` (the references pass of PT16). Neither has a recorded run.
- Paper B's PDF and SPOT's annotations were fetched to the building machine, which is
  temporary. Both can be fetched again from the hosts in the table below.
- The network findings below, and the open point PT-N1 on Paper A's licence.

**Not started.** `plugin.json`, both `SKILL.md` files, the fragment, the two readers, the
claims, assumptions, findings and checks tables, the PDF annotation script, the set summary,
the notebook, and every qualification row. `clio-agent plugin check` has not been run on the
plugin, because there is no `plugin.json` yet.

**In progress.** Nothing is running.

**Next, in this order once the coordinator says each is on the integration branch.**

1. Merge the checks work (CK1 to CK8 with SL14, CK14). Then run the parts of the skills that
   declare and resolve checks against the live log, and adjust the skills' wording to the
   log's real field names and refusals.
2. Merge the marimo work (MR1 to MR10). Then build the notebook's five views with
   `build-marimo-app` and open a twin in app presentation.
3. Paper B's twin and audit (PQ9 to PQ15, PQ27), the tool-directed rows (PQ16, PQ25), the
   SPOT set (PQ22 to PQ24, PQ28, PQ29), then Paper A (PQ1 to PQ8, PQ18, PQ26) when its PDF
   can be had, then PQ17, PQ19, PQ20, PQ21.
4. The site page and the two exported sessions (Done 5).

**Waiting on.**

- The checks work and the marimo work on the integration branch.
- Paper A's PDF (see "The network and the papers"). It stops PQ1 to PQ8, PQ18 and PQ26, and
  the Paper A half of PQ16, PQ19 and PQ20.

## Header

| Repository | Branch | Started from |
| --- | --- | --- |
| clio-agent | `claude/pensive-carson-bs4jtd-paper-twin` | `36e8db76a`, the integration branch `claude/pensive-carson-bs4jtd` on 18 December 2026 (`develop` `554c7f55d` plus the submodule pins). This plan adds this ledger and a site page here |
| clio-agent-marketplace | `claude/pensive-carson-bs4jtd-paper-twin` | `f4ddb9c`, the integration branch (a merge whose tree is `develop` `75628fe`) |
| gact-tui | `claude/pensive-carson-bs4jtd-paper-twin` | `5ee0b518b`, the integration branch. Not changed by this plan |
| clio-schemas | none | pinned by clio-agent at `3ef57d04`. Not changed by this plan |

**Base.** The plan's base is the branches that carry the checks plan and the marimo plan. Here
that is the integration branch once both are merged into it. The commits that carry each are
added to this table when they are merged into this branch.

| Carries | Integration branch commit merged here | Date |
| --- | --- | --- |
| The checks work (CK1 to CK8, CK14, SL14) | not yet merged | |
| The marimo work (MR1 to MR10) | not yet merged | |
| The Lean plugin (optional, the mathematics pass) | not yet merged | |

**Stack.** `AGENT_PORT=8841 UI_PORT=5241 FIXTURE_PORT=8941 FIXTURE_TLS_PORT=8942
CLIO_CLOUD_ISOLATE=1`, run from the worktree root. Other servers take ports 24000 to 24999.

## The machine

| What | Value |
| --- | --- |
| Host | Linux, 4 cores, 15 GB, shared by four stacks |
| Model provider | `claude_code`. `CLIO_LM_MODEL` is recorded per row |

## The network and the papers (18 December 2026)

Raw answers are in `/home/user/evidence/paper-twin/network/`.

| What | Host | Result | Rows it bears on |
| --- | --- | --- | --- |
| Paper B, PDF and abstract page | `arxiv.org` | 200. `papers/paper-b/patt-sol-9304003.pdf`, 16 pages | PQ9 to PQ15, PQ27 |
| SPOT annotations | `huggingface.co` (`amphora/SPOT-MetaData`) | 200. One parquet file of 91 rows with the columns `title`, `paper_category`, `error_category`, `error_location`, `error_severity`, `error_annotation`. It carries no DOI and no PDF, so each paper is found by its title where it was published | PQ22 to PQ24 |
| Lemma's published twin | `lemma.axiomatic.ai` | 200. Not read until Paper A's twin is built (rule 2) | PQ7 |
| Paper A, metadata | `api.openalex.org`, `api.crossref.org`, `api.unpaywall.org`, `api.semanticscholar.org`, Europe PMC | 200 each. Every one gives the publisher's DOI page as the only open copy. Europe PMC holds no full text and no PDF, and no repository copy is listed | PQ1 to PQ8 |
| Paper A, the paper | `doi.org` to `opg.optica.org` | A scripted request is sent to a bot-check page (`validate.perfdrive.com`), not the paper. Not worked around. The person has been asked for the PDF | PQ1 to PQ8, PQ18, PQ26 |

**PT-N1. Paper A's licence, as the registries give it.** The plan says Paper A is open
access under CC BY, and PQ6 asks for "the CC BY attribution". Crossref's record for the DOI
names the licence `https://doi.org/10.1364/OA_License_v2#VOR-OA`, the publisher's own Open
Access Publishing Agreement, and OpenAlex, Unpaywall and Semantic Scholar each give
`other-oa`, not `cc-by`. PT13 has the agent read the licence from the paper itself or its
landing page, so the twin will show what the paper states. If the paper states the
publisher's agreement and not CC BY, PQ6's wording changes to "the attribution the paper's
licence asks for" in the plan's copy, with a decision row here. Open until the PDF is read.

## Decisions

Filled in as each decision is implemented. The table is in "Decisions, as implemented" below.
