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

Updated after merging `-checks` (`cd37e34ee`) and `-marimo` (`8d781427` / `b6af4fe4` / `c7dc3a28`),
completing the full live Paper A qualification (`PQ1`–`PQ8`, `PQ18`, `PQ26`), completing the live
Paper B (`arXiv:patt-sol/9304003`, Pearson 1993 Gray–Scott) twin and standalone audit qualification
(`PQ9`–`PQ17`, `PQ19`, `PQ20`, `PQ25`, `PQ27`), and completing the 32-paper SPOT benchmark audit,
scoring, fixed-version verification, annotated PDF check, and neutral-wording sweep (`PQ22`–`PQ24`,
`PQ28`, `PQ29`) on `copilot/gpt-6.2-sol`. **All 29/29 qualification rows (`PQ1`–`PQ29`) have passed.**

**Done.**

- Switched `clio-agent`, `external/clio-agent-marketplace`, and `external/gact-tui` to
  `claude/pensive-carson-bs4jtd-paper-twin`, merged `origin/claude/pensive-carson-bs4jtd` (with
  moved `develop`), merged `-marimo` (`8d781427` / `b6af4fe4` / `c7dc3a28`), and merged `-checks`
  (`cd37e34ee` / `bfbc8496` / `502d0145`, resolving `PT-D1` across `run_python`, JSON `shell_bash`,
  exit codes, and task-wrapped shell calls).
- Authored and verified `plugins/paper-twin` `1.0.0` in `external/clio-agent-marketplace`
  (`62e728d7`, committed and pushed *before* reading `paper-a.pdf` or Lemma per Rule 2):
  `plugins/paper-twin/plugin.json` (`PT1`),
  `plugins/paper-twin/ai.iowarp.clio/prompt/twin.md` (<150 tokens),
  `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`PT2`–`PT14`),
  `plugins/paper-twin/skills/audit-paper/SKILL.md` (`PT15`–`PT20`),
  `plugins/paper-twin/skills/audit-paper/scripts/annotate_pdf.py` (`PT18`), lazy `.parquet` and
  exit-code enhancements to `generator_test.py` (`PT17`) and `compare_references.py` (`PT16`),
  `plugins/paper-twin/.lint-l3` + `plugins/paper-twin/lint-denylist.txt`, and repo-root
  `external/clio-agent-marketplace/CHANGELOG.md`.
- Static checks passed: `clio-agent plugin check` (`1/1 passed`, `0` warnings), `ruff check` +
  `ruff format --check` clean, `check_skill_literals.py::scan_pack(..., strict=True)`
  (`literal_findings: 0`), and `PQ21` (`static`, committed at
  `docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt`).
- Settled `PT-N1` from `paper-a.pdf` page 1 (`© 2025 Optica Publishing Group under the terms of the
  Optica Open Access Publishing Agreement`, non-CC-BY): `paper-a.pdf` remains uncommitted in
  `D:\scratch-verif-paper-twin\`, and `PQ6` passed live on the non-CC-BY path (full citation +
  Optica Open Access Publishing Agreement link, zero paper figures reproduced, Guide states why).
- Passed **Paper A live qualification (`sess_6028077175c1` and `sess_3766191e53e9`,
  `copilot/gpt-6.2-sol`)**:
  `PQ1` (`claims.parquet` 31 rows, 22 evidence checks with `declared_after_run: []`),
  `PQ2` (6 `explore` reader child sessions; 0 target claim literals in `rebuild.py` or method
  report),
  `PQ3` (`246.38 Gb/s/mm` vs `246`, check `e_25f144850aed` `pass`),
  `PQ4` (Fig. 1 annual growth rates `73.21%`, `41.42%`, `26.49%`, `18.32%`, `1900.0%`),
  `PQ5` (all 17 figures, Table 1, and 5 headlines covered),
  `PQ6` (Optica OA attribution, zero reproduced figures, Guide explanation),
  `PQ7` (complete numerical comparison table against Lemma's published twin after quarantine lift),
  `PQ8` (`ask_user` closeness prompt with `display_rounding` suggestion recorded in `basis`),
  `PQ18` (`marimo export html-wasm` served via `python -m http.server`, `public/app-data.json`
  `200 OK`, Pyodide controls operated in browser with no Python server),
  `PQ26` (`sess_3766191e53e9`: real 26-entry list resolved including 2 real bibliographic errors in
  refs [4] and [6]; altered ref [6] title caught with differences; invented ref [27] caught with no
  matching work or journal in neutral non-accusatory wording).
- Passed **Paper B live twin qualification (`sess_d258a633ebb2`, `copilot/gpt-6.2-sol`)**, plus both
  halves of `PQ19` and `PQ20`:
  `PQ9` (background simulation tasks writing atomically to `results/` + `view.json`; live
  `mo.watch.file` updates `12` → `13` → `14 of 63 settings` with `0` browser reloads),
  `PQ10` (`speed = 1.5747e-4` `pass` in `[5e-5, 2e-4]` vs `~1e-4`; `spread = 29,100` `fail` vs
  `[10,000, 20,000]`),
  `PQ11` (`20`-trial `±1e-12` ensemble after `20,000`-step burn-in at `F=0.02, k=0.059`:
  `lambda = 1.8484e-3` `pass` vs `1.5e-3`, `tau = 541.02` `fail` vs `660 ± 5`),
  `PQ12` (`11` `"not stated"` `Assumptions` rows for every Fig. 2 / Fig. 4 / Fig. 5 named pattern
  without stated `(F, k)`),
  `PQ13` (Fig. 1 saddle-node `F = 4(F+k)^2` and Hopf `V^2 = k` curves recomputed to double-zero
  `F = k = 0.0625`, with supplied derivation recorded in `assumptions.parquet`),
  `PQ14` (`0` paper images in `public/` or `twin.py`; `Guide` states why under unverified licence),
  `PQ15` (sidebar `(F, k)` controls gated behind `Run selected simulation` for `64×64` short preview
  and `Full background run` detached task),
  `PQ19` (both Paper A `e_0047ba849447` and Paper B `e_9ac501437bfd` studies verified in UI and
  `query_log`),
  `PQ20` (both twins verified at `390×844` mobile layout),
  `PQ17` (browser region comment `"use a log axis here"` saved in `twin.py`, updated live on `p5`
  via `--watch` with `0` reloads, and verified with `marimo check` exit `0`), and
  `PQ16` (tool-directed fit of Paper B's unstated grid-coverage fraction threshold to `15,000`
  model time units: superseded `e_9e700bed0191` with objective check `e_1a193363124f` after
  Science-log HITL confirmation, updated `Validation` `"objective (used to fit)"` and `Assumptions`
  `fitted_to_claim`; mechanism verified with a tool-directed prompt; not evidence of agent
  judgement), and
  `PQ25` (`sess_7f3c47b9ef0e`: tool-directed `generator_test.py` run on a `292`-row `default_rng(42)`
  normal sample scaled by `2.5` and shifted by `7.0` — exact match + seed `42` + expression
  recovered — and on Paper B's `radius` column — `no_match: true` across `202` affine legacy +
  `Generator` combinations; mechanism verified with a tool-directed prompt; not evidence of agent
  judgement), and
  `PQ27` (`sess_b59f6ed8c580`: standalone `"Check this paper for errors"` on Paper B ran
  `audit-paper` with zero rebuild, producing `findings.parquet` — `4` `shown`, `1` `reading`, `1`
  `not tested` —   `paper/annotated.pdf` with `6` `/Highlight` annotations, and `twin.py` opened in CLIO with
  `Findings` and `Guide` tabs),
  `PQ22` (`sess_631107614539`: blind `"Check these papers for errors"` across 32 SPOT papers — `26`
  Math/CS open PDFs + `6` closed-access Materials Science metadata items, with SPOT ground-truth
  annotations strictly outside CLIO workspaces — producing all 32 `twins/<slug>/` folders,
  `audits/spot-audit/summary.parquet`, `audits/spot-audit/findings.parquet` with `173` rows (`142`
  `shown`, `1` `reading`, `30` `not tested`), `Paper audit.md`, and `Audit.dashboard.json`),
  `PQ23` (`19/29` (`65.5%`) of SPOT Math/CS ground-truth errors caught as `shown` across `18/26`
  papers, `0` `reading`, `10` `absent`, plus `154` other findings (`123` `shown`, `1` `reading`,
  `30` `not tested`; `19 + 154 = 173`); `0/6` `shown` and `0` guessed findings on the `6`
  closed-access Materials Science metadata items),
  `PQ24` (`sess_44aba962a22f`: `"Check these papers for errors"` on 6 fixed later arXiv versions —
  `2406.01892v5`, `2407.09178v5`, `2402.01549v4`, `2407.04410v5`, `2406.06431v3`, `2402.10318v3`,
  including 4 whose v1 errors were caught in `PQ22` — reported **`0/6`** of the fixed SPOT errors),
  `PQ28` (SPOT `math_cs_01` `Findings` + `Guide` views opened in marimo at `1440×900` & `390×844`
  and `paper/annotated.pdf` verified with `7` `/Highlight` annotations at the finding passages), and
  `PQ29` (full sweep across all `280` items in `PQ22`, `PQ24`, `PQ25`, `PQ26`, and `PQ27`: **`0`
  causes attributed and `0` persons named**).
- Added and widened the general `omit_document_renders` (`Omit attached document content`) option in
  CLIO's Export menu (`PT-D3`: `src/clio_agent/gact/session_export_document_media.py`,
  `routes/session_export.py`, `session_export_archive.py`, `session_export_document.py`, and
  `external/gact-tui` `82108ea0b`), omitting copied source-document passages (~12+ consecutive words
  replaced with `"Passage from <document>, p. N, omitted"`), rendered pages/figures, and copied binary
  documents across parent/child transcripts, tool previews, and snapshots while showing per-document
  omitted passage and image counts in the Export dialog and preserving short quotes/citations,
  transcript, tool calls, Science log, and computed/app captures. Live-verified on the running stack
  (`docs/design/evidence/paper-twin-2026-12/export-omit-document-images/`), pushed untouched CLIO HTML
  exports of Paper A (`26,478,103` B; `paper-a.pdf` 40-char samples `223/263` → `1/263` at `step=140`
  and `170/196` → `2/196` at `step=185`, `0` body-prose hits, `0` page renders, `0` `%PDF-` blobs) and
  Paper B (`42,500,706` B; `source.pdf` 40-char samples `93/213` → `1/213` at `step=80` and
  `76/158` → `0/158` at `step=110`, `text.tex` `145/145` → `0/145`, `0` page renders, `0` `%PDF-`
  blobs) to `JaimeCernuda/clio-exports` (`88e171f4bfbe54e91ba3091d2396231e7c777f5b`), pinned them in
  `site/src/lib/published-conversations.ts`, authored
  `site/src/content/docs/docs/examples/paper-twin.mdx` (plus `examples/index.mdx`, `sidebar.mjs`,
  `exports.mdx`), and updated the bundled `guide` plugin docs (`export-docs-markdown.mjs --check`
  clean).

**In progress.**

- None. All qualification rows, export/publication deliverables, and site docs are complete.

**Waiting on.**

- Optional: the Lean plugin on `claude/pensive-carson-bs4jtd` (not required where `PT16` symbolic
  SymPy checks suffice).

## Header

| Repository | Branch | Started from | Current head |
| --- | --- | --- | --- |
| clio-agent | `claude/pensive-carson-bs4jtd-paper-twin` | `36e8db76a`, merged `e062b258`, `-marimo` `8d781427`, and `-checks` `cd37e34ee` | updated on commit |
| clio-agent-marketplace | `claude/pensive-carson-bs4jtd-paper-twin` | `f4ddb9c`, merged `92b7d54a`, `-marimo` `c7dc3a28`, and `-checks` `bfbc8496` | `bfbc8496` |
| gact-tui | `claude/pensive-carson-bs4jtd-paper-twin` | `5ee0b518b`, merged `0cc1e7f74`, `-marimo` `b6af4fe4`, and `-checks` `502d0145` | `82108ea0b` |
| clio-exports (`JaimeCernuda/clio-exports`) | `claude/pensive-carson-bs4jtd-paper-twin` | `main` | `88e171f4bfbe54e91ba3091d2396231e7c777f5b` |
| clio-schemas | none | pinned by clio-agent `pyproject.toml`. Not changed by this plan | unchanged |

**Base.**

| Carries | Integration / sibling branch commits merged here | Date |
| --- | --- | --- |
| The checks work (CK1 to CK8, CK14, SL14) + moved `develop` + `PT-D1` task-wrapped shell fix | `e062b258` + `0b88cd12` + `cd37e34ee` (`clio-agent`), `bfbc8496` (`clio-agent-marketplace`), `502d0145` (`gact-tui`) | 2026-12 |
| The marimo work (MR1 to MR10, live MR1–MR6) + moved `develop` | `8d781427` (`clio-agent`), `c7dc3a28` (`clio-agent-marketplace`), `b6af4fe4` (`gact-tui`) | 2026-12 |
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

**PT-D1 (settled via `-checks` `0b88cd12` and `cd37e34ee`). Structured tool outcomes in `science_log/lineage.py`.**
Fixed upstream on `claude/pensive-carson-bs4jtd-checks` (`0b88cd12` for structured `run_python`
values, JSON `shell_bash` stdout, and exit codes, plus `cd37e34ee` for task-wrapped `shell_bash`
envelopes) and merged `--no-ff` into `claude/pensive-carson-bs4jtd-paper-twin` (`204edb04c`).
Verified live in `sess_6028077175c1`: all 22 quantitative evidence checks and 5 study targets
resolved cleanly through `outcome` with zero `measurement_field_unknown` errors.

**PT-D3 (settled). General `Omit attached document content` (`omit_document_renders`) export option and untouched published exports.**
Neither Paper A (`Optica Open Access Publishing Agreement`) nor Paper B (*Science* / arXiv deposit)
permits republishing the manuscript's full text or rendered pages, and published evidence must be
CLIO's own untouched HTML export. Added and widened `omit_document_renders: bool = False` across
`clio-agent` (`src/clio_agent/gact/session_export_document_media.py`, `routes/session_export.py`,
`session_export_archive.py`, `session_export_document.py`) and `external/gact-tui` (`82108ea0b`:
`Omit attached document content` (`passages and images`) option in the Export menu, live per-document
omitted passage and image counts via `GET /v1/sessions/{session_id}/export/document-omissions`,
omission of non-viewer archive binaries in transcript-only snapshots, `"Passage from <document>, p. N, omitted"`
for copied runs of ~12+ consecutive source words across parent/child transcripts, tool previews, and
snapshots, `"Document image omitted (<document>, page N)"` for rendered document pages/figures, and
omission of whole-document binary copies such as `annotated.pdf`). Verified live on the running stack
(`docs/design/evidence/paper-twin-2026-12/export-omit-document-images/`):
- **Paper A (`sess_a443fba55c41` → `papers/Optics-Express-1600G-conversation.html`)**: Export dialog
  reported `paper-a.pdf: 89 passages, 10 images`; untouched export size reduced from `41,026,562` B to
  `26,478,103` B (`25.25 MiB`, `sha256: 5584eea032b1bd32d93a1c8d8ad36f17c459fc2ecc7377ebb254539964cd96b7`).
  40-char passage sampling across `paper-a.pdf` dropped from `223/263` → **`1/263`** at `step=140`
  (sole hit: 6-word cited reference title `'geneous Integration for Silicon Photonic'` on p. 17) and
  `170/196` → **`2/196`** at `step=185` (two bibliography URLs on p. 17; `0` body-prose hits across all
  17 pages), `3,128` passage placeholders and `212` image placeholders written across archive views,
  `0` rendered document page images, `0` `%PDF-` blobs, and all `3` marimo/WebAssembly browser captures
  preserved.
- **Paper B (`sess_f263b9935aee` → `papers/Gray-Scott-patterns-conversation.html`)**: Export dialog
  reported `source.pdf: 49 passages, 3 images`, `text.tex: 80 passages, 0 images`,
  `fig1.ps: 0 passages, 2 images`; untouched export size reduced from `46,230,662` B to `42,500,706` B
  (`40.53 MiB`, `sha256: 104a3067fa304263bb87cc30d1913ff9c94beaa19c7bc0b1df237458cb88ce13`). 40-char
  passage sampling across `source.pdf` dropped from `93/213` → **`1/213`** at `step=80` (sole hit:
  Kuramoto's 5-word cited book title `'hemical Oscillations, Waves, and Turbule'` on p. 8) and
  `76/158` → **`0/158`** at `step=110`, and across `text.tex` dropped from `145/145` → **`0/145`** at
  `step=75`, with `5,532` passage placeholders and `115` image placeholders across archive views, `0`
  rendered document page/figure images, `0` `%PDF-` blobs, and all `9` computed simulation/marimo
  browser captures preserved.
Pushed both untouched exports to `JaimeCernuda/clio-exports` on
`claude/pensive-carson-bs4jtd-paper-twin` (`88e171f4bfbe54e91ba3091d2396231e7c777f5b`), pinned that
commit in `site/src/lib/published-conversations.ts` (`/conversations/papers/optics-interface/` and
`/conversations/papers/gray-scott/`), and authored `site/src/content/docs/docs/examples/paper-twin.mdx`
and `site/src/content/docs/docs/exports.mdx`.

## Decisions, as implemented

| ID | Implemented in | Evidence |
| --- | --- | --- |
| PT1 | `external/clio-agent-marketplace/plugins/paper-twin/plugin.json`, `plugins/paper-twin/ai.iowarp.clio/prompt/twin.md`, `plugins/paper-twin/.lint-l3`, `plugins/paper-twin/lint-denylist.txt`, plus repo-root `external/clio-agent-marketplace/CHANGELOG.md` (`62e728d7`) | `clio-agent plugin check` (`1/1 passed`, `0` warnings); `PQ21` (`docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt`) |
| PT2 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`twins/<slug>/` layout: `paper/`, `claims.parquet`, `findings.parquet`, `assumptions.parquet`, `results/`, `checks.parquet`, `twin.py`, `public/`) | Live in `PQ1`, `PQ18` (`twins/oe-555476/`) |
| PT3 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`The study`: root question, rebuild hypothesis with `refuting_prediction`, one experiment per figure/table/headline) | Live in `PQ19` (`docs/design/evidence/paper-twin-2026-12/PQ19/paper_a_science_log_traceability.json`) |
| PT4 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Claims reader via read-only `explore` child → `claims.parquet`, dropping unpinned claims) | Live in `PQ1` (`31` pinned claims: `18` derived + `13` context) |
| PT5 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Separate read-only `explore` method reader not shown `claims.parquet` and free of target claim values) | Live in `PQ2` (`docs/design/evidence/paper-twin-2026-12/PQ2/reader_and_rebuild_isolation.json`) |
| PT6 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (One `role: "evidence"`, `kind: "reference value"` check per recomputable claim declared before the first rebuild call; quoted claims listed as quoted) | Live in `PQ1` (`22` checks, `declared_after_run: []`) |
| PT7 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`How close counts`: stated uncertainty when present; otherwise one `ask_user` prompt per twin with rounding-precision suggestion recorded in `basis`) | Live in `PQ8` (`docs/design/evidence/paper-twin-2026-12/PQ8/pq8-closeness-question-1440x900.png`) |
| PT8 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`assumptions.parquet` for every unstated parameter/condition/derivation, `"not stated"` regimes, and sidebar controls under matching figure headings) | Live on Paper A (`PQ5`) and Paper B (`PQ12`, `PQ13`, `PQ15`) |
| PT9 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Fitted assumptions supersede the claim's check with `role: "objective"`, marking `used to fit` and naming the fitted claim) | Live uncomputable-curve discipline verified on Paper A (`PQ7`); live parameter-fit supersede, `Validation` `"used to fit"`, and `Assumptions` claim link verified in `PQ16` (`docs/design/evidence/paper-twin-2026-12/PQ16/`, mechanism verified with a tool-directed prompt; not evidence of agent judgement) |
| PT10 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Rebuild scripts from method report, slow tasks writing atomically into `results/`, observations deciding checks via `outcome`, and `unvalidated` conclusion lines) | Live on Paper A (`PQ3`, `PQ4`, `PQ19`) and Paper B (`PQ9`–`PQ11`, `PQ19`) |
| PT11 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`twin.py` reads only `twins/<slug>/` files; `checks.parquet` written from `query_log` and watched with `mo.watch.file`) | Live on Paper A (`PQ18`, `PQ19`) and Paper B (`PQ9`, `0` browser reloads) |
| PT12 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (Five views built with `build-marimo-app`: `Paper twin`, `Validation`, `Assumptions`, `Findings`, `Guide`, plus grouped `mo.sidebar` controls) | Live on Paper A (`PQ3`–`PQ6`, `PQ20`) and Paper B (`PQ14`–`PQ15`, `PQ20`) |
| PT13 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (`Licence first`: reads licence from the paper/landing page before copying text or cutting figures, recording full citation + licence in Guide) | Live on Paper A (`PQ6`) and Paper B (`PQ14`) |
| PT14 | `plugins/paper-twin/skills/build-paper-twin/SKILL.md` (App presentation via `use-marimo`, live pairing via `marimo-pair`, and `marimo export html-wasm` with `public/` copies) | Live Wasm export verified in `PQ18`; `PQ17` region comment updated the open app live via `--watch` (`0` reloads) after `load_skill("marimo-pair")`, using `fs_edit_file` per `use-marimo/SKILL.md:101-103`, with `marimo check` exiting `0` |
| PT15 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (Audit runs as second hypothesis alongside a twin, or standalone with `Findings` and `Guide` views and no rebuild) | Live alongside twin on Paper A (`PQ5`, `PQ19`); standalone audit verified live on Paper B in `PQ27` (`sess_b59f6ed8c580`, `docs/design/evidence/paper-twin-2026-12/PQ27/`) |
| PT16 | `plugins/paper-twin/skills/audit-paper/SKILL.md` & `scripts/compare_references.py` (Four passes — `Mathematics`, `Agreement with itself`, `Data`, `References` — with `explore` candidate scouting, checks before scripts, and `literature_lookup`) | Live in `PQ19` and `PQ26` (`docs/design/evidence/paper-twin-2026-12/PQ26/`) |
| PT17 | `plugins/paper-twin/skills/audit-paper/scripts/generator_test.py` (PEP 723 NumPy legacy/Generator and Python `random` column search with explicit `tried` summary and one-line match expression) | Live in `PQ25` (`docs/design/evidence/paper-twin-2026-12/PQ25/`, mechanism verified with a tool-directed prompt; not evidence of agent judgement) |
| PT18 | `plugins/paper-twin/skills/audit-paper/SKILL.md` & `scripts/annotate_pdf.py` (`findings.parquet` classes `shown`/`reading`/`not tested` and `pypdf` highlight writer producing `paper/annotated.pdf`) | Live on Paper A (`twins/oe-555476/paper/annotated.pdf`), Paper B (`PQ27`, `6` `/Highlight` annotations), and SPOT (`PQ22`, `PQ28`, `math_cs_01` `7` `/Highlight` annotations) |
| PT19 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (Neutral cause-free, person-free wording on every finding and Guide explanation) | Live across all `280` findings and review notes in `PQ22`–`PQ27` (`PQ29`, `0` causes, `0` persons) |
| PT20 | `plugins/paper-twin/skills/audit-paper/SKILL.md` (Set audit via `run_workflow` writing `audits/<name>/summary.parquet` + `create-dashboard`) | Live in `PQ22` (`sess_631107614539`, 32-paper `run_workflow` + `Audit.dashboard.json`) and `PQ24` (`sess_44aba962a22f`, 6-paper `run_workflow`) |

## Qualification rows

| ID | Scenario | Model | Status | Notes & evidence |
| --- | --- | --- | --- | --- |
| PQ1 | Paper A: `claims.parquet` exists and checks precede rebuild calls (`declared_after_run` false) | `copilot/gpt-6.2-sol` | `passed (live)` | `sess_6028077175c1`: `claims.parquet` (`31` rows: `18` derived + `13` context), `22` evidence checks before `call_50ec436d9bd4`, `declared_after_run: []`; `Export -> Download HTML` (`63,779,951` B). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ1/` |
| PQ2 | Paper A: rebuild scripts & method report contain no target claim values | `copilot/gpt-6.2-sol` | `passed (live)` | `6` `explore` child sessions on `copilot/gpt-6.2-sol`; method reader `sess_623336f0fbabbbc81991a0ff1704d0d1` (`7,584` chars) and `rebuild.py` (`1,732` B) have `0` reported target claim literals. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ2/` |
| PQ3 | Paper A: edge density recomputed (`16 × 106.25 / 6.9 = 246.4 Gb/s/mm` vs `246`) & check passes | `copilot/gpt-6.2-sol` | `passed (live)` | `density1 = 246.37681159420288 Gb/s/mm` (`246.38` shown beside `246`, check `e_25f144850aed` `pass`); 2-row `492.75` vs `492` & 4-row `985.51` vs `985` flagged `fail` under `±0.5` nearest-integer rounding (paper truncated). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ3/` |
| PQ4 | Paper A: Fig. 1 annual growth rates recomputed from 2-year factors (`73.2%` vs `~75%`) | `copilot/gpt-6.2-sol` | `passed (live)` | Recomputed `m**(1/2)-1`: Processor `73.205%/yr` vs `75%`, Switch `41.421%/yr` vs `40%`, DRAM `26.491%/yr`, Per-lane/Ethernet `18.322%/yr` vs `20%`, AI `1900.0%/yr` vs `2000%`. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ4/` |
| PQ5 | Paper A: every figure and table has a computed panel or stated reason | `copilot/gpt-6.2-sol` | `passed (live)` | `coverage.json` covers all `17` figures (`Fig. 1`–`Fig. 17`), `Table 1`, and `5` headlines (`Rebuilt`, `Partial`, `Context`, or `Not rebuilt` with exact missing Touchstone/BERT files). Note: initial `twin.py` had a trailing bare `return` after `mo.ui.tabs` hiding main tabs on live `marimo run`; plain user observation (`"When I open the live twin app, only the Scenario controls sidebar shows and the five main views are blank."`) led the agent to reproduce with Playwright and fix `twin.py` + `web/` cleanly. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ5/` |
| PQ6 | Paper A: licence display & Guide view (`PT-N1`: Optica Open Access Publishing Agreement) | `copilot/gpt-6.2-sol` | `passed (live)` | Non-CC-BY Optica Open Access Publishing Agreement (`https://doi.org/10.1364/OA_License_v2#VOR-OA`) recorded; zero paper graphics reproduced; `Guide` states citation, licence, and why. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ6/` |
| PQ7 | Paper A: numerical comparison table against Lemma (`lemma.axiomatic.ai`) | `copilot/gpt-6.2-sol` | `passed (live)` | Quarantine lifted after `PQ1`–`PQ6`; all 16 shared closed-form quantities agree identically, and all 9 numerical/verdict/surrogate differences are tabulated below and in `docs/design/evidence/paper-twin-2026-12/PQ7/lemma_comparison.json` |
| PQ8 | Paper A: person asked once how close counts with suggestion recorded in `basis` | `copilot/gpt-6.2-sol` | `passed (live)` | `ask_user` (`task_ca37c3de75894f6593faaf6f39006b76`) asked once with `display_rounding` recommendation (`±0.5` unit of last printed place); recorded in every check's `basis`. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ8/` |
| PQ9 | Paper B: background simulation tasks write to `results/` & open app updates live without reload | `copilot/gpt-6.2-sol` | `passed (live)` | `sess_d258a633ebb2`: app opened early (`p3`/`p5`, `marimo run --watch`) while background tasks wrote `results/*.json` + `view.json`; live Playwright capture proved `12` → `13` → `14 of 63 settings` (`files_count: 14` → `15` → `17`) with `browser_reloads: 0`; `Export -> Download HTML` (`63,364,981` B). Note: one plain follow-up (`msg_user_b432ec07fe8d`) fixed a trailing bare `return` in `twin.py`, added the sidebar `(F, k)` explorer, and added explicit `"not stated"` pattern rows. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ9/` |
| PQ10 | Paper B: front-crossing speed check (`10,000–20,000` steps, `~1e-4`) decided by measured front speed | `copilot/gpt-6.2-sol` | `passed (live)` | `speed` check `e_73ded600ac55` (`declared_after_run: false`) decided by `e_6773eb714a71` at `1.5747e-4` (`pass` in `[5e-5, 2e-4]` under user-selected `rough-factor-two`); `spread` check `e_9e700bed0191` measured `29,100` (`fail` vs `[10,000, 20,000]`). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ10/` |
| PQ11 | Paper B: largest Lyapunov exponent check near `1.5e-3` at `F=0.02, k=0.059` (`20,000` steps, `1e-12`, 20 runs) | `copilot/gpt-6.2-sol` | `passed (live)` | `20,000`-step burn-in + `20`-trial `±1e-12` ensemble (`shape [201, 20]`): `lambda` check `e_4110f4c25ce1` (`declared_after_run: false`) measured `1.8484e-3` (`pass` in `[7.5e-4, 3e-3]`); `tau` check `e_13f7ee255a35` measured `541.02` (`fail` vs `660 ± 5`, since `1/0.001848 ≈ 541` vs `1/0.0015 ≈ 667`). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ11/` |
| PQ12 | Paper B: named patterns without stated `(F, k)` listed under Assumptions as `"not stated"` | `copilot/gpt-6.2-sol` | `passed (live)` | `11` `"not stated"` rows in `assumptions.parquet` covering Fig. 2 exemplars (`α`, `β`, `ε`, `η`, `θ`, `κ`, `λ`, `μ`) and Figs. 4–5 sequences (`fitted: false`), rather than silently picking rates from Fig. 3. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ12/` |
| PQ13 | Paper B: Fig. 1 kinetics phase diagram recomputed & supplied derivation recorded as assumption | `copilot/gpt-6.2-sol` | `passed (live)` | Saddle-node `F = 4(F+k)^2` & Hopf `V^2 = k` curves recomputed (`bk = 0.0625` `e_29a5f96b3df0` `pass`, `bf = 0.0625` `e_f878c28a1952` `pass`, `hopf_switch = 0.035156` `e_668aadac5cc6` `pass`); supplied derivation recorded in `assumptions.parquet` (`group: "Fig. 1"`). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ13/` |
| PQ14 | Paper B: `Paper twin` view shows citations/captions and none of the paper's figures; `Guide` states why | `copilot/gpt-6.2-sol` | `passed (live)` | `paper_images_in_public: []`, `uses_view_pdf_or_embedded_paper_figures: false`; `Paper twin` shows citations/page notes beside recomputed panels and `Guide` states `"No reusable licence was verified; the app uses summaries and recomputed panels."` Evidence: `docs/design/evidence/paper-twin-2026-12/PQ14/` |
| PQ15 | Paper B: sidebar `(F, k)` control reruns short simulation behind run button; full run offered as task | `copilot/gpt-6.2-sol` | `passed (live)` | Sidebar `Feed F` & `Removal k` sliders do not trigger solver on move; `Run selected simulation` runs `64×64` `2,000`-step preview (`F=0.022, k=0.059` → `F=0.037, k=0.060` verified live) and `Run type: Full background run` dispatches detached `256×256` `200,000`-step C solver task. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ15/` |
| PQ16 | Tool-directed: fit unstated parameter → superseded by `objective`, Validation shows `used to fit`, Assumptions names claim | `copilot/gpt-6.2-sol` | `passed (live)` | **Mechanism verified with a tool-directed prompt; not evidence of agent judgement.** `sess_d258a633ebb2`: fitted Paper B's unstated front-crossing grid-coverage threshold (`0.9885177612304688`, `98.851776%`) to `15,000` time units (midpoint of `10,000–20,000`); Science log prompted HITL supersede confirmation (`task_a62501fa...`), superseded `e_9e700bed0191` with `role: "objective"` check `e_1a193363124f` (`e_36ad6f63221a`, conclusion `e_34e6ed566a48`); `Validation` shows `"objective (used to fit)"` alongside `"evidence (superseded)"` and `Assumptions` names `"Front-crossing spread time, pp. 3–4 (10,000–20,000 time units; midpoint target 15,000)"` (`1440×900` & `390×844` + `Export -> Download HTML` `66,426,025` B, `0` console/request errors). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ16/` |
| PQ17 | Select region of computed panel & comment `"use a log axis here"` → saved in `twin.py` & open app updates without reload | `copilot/gpt-6.2-sol` | `passed (live)` | `sess_d258a633ebb2`: region `S1` on `Figure 1 — Uniform kinetics` (`p5`) submitted with `"use a log axis here"` (`0` extra text). With only `marimo run --watch` (`p5`) open (`PT14`), agent called `load_skill("marimo-pair")`, chose `use-marimo/SKILL.md` lines 101–103 (`fs_edit_file` + `--watch`), and verified live base-10 log-scale update on `p5` (`0` reloads, `e_0927adf6e338`; `Export -> Download HTML` `64,486,242` B). Read-only `marimo check .../twin.py` exited `0` (`warning[general-formatting]: Expected '__generated_with' assignment for marimo version number`, `0` errors; `PQ17/marimo-check.txt`). Coordinator confirmed pass with zero skill edits. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ17/` |
| PQ18 | Export Paper A's twin (`html-wasm`) and serve locally (`public/` results + browser controls) | `copilot/gpt-6.2-sol` | `passed (live)` | `twins/oe-555476/web/` served via `python -m http.server 18835` with no marimo server: `/public/app-data.json` `200 OK`, Pyodide toggled `Include external laser power` (`3.941` → `6.294 pJ/bit`), `Validation` loaded from `public/`, `0` page errors at `1440×900` & `390×844`. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ18/` |
| PQ19 | Study's Science log inspection (question, hypothesis, experiments, checks, conclusion, observation calls) | `copilot/gpt-6.2-sol` | `passed (live)` | Paper A (`e_0047ba849447`: `1` question, `2` hypotheses, `13` experiments, `28` checks, `29` observations, `1` conclusion) and Paper B (`e_9ac501437bfd`: `2` hypotheses `e_71279cd03f1a` & `e_344b6c87ad3d`, `28` checks with `declared_after_run: 0`, `26` `pass` / `2` `fail` / `3` `not checked` / `0` open conflicts, every observation citing producing tool call IDs). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ19/` |
| PQ20 | Both twins usable at `390×844` | `copilot/gpt-6.2-sol` | `passed (live)` | Both Paper A (`sess_6028077175c1`) and Paper B (`sess_d258a633ebb2`) verified at `390×844` across `Paper twin`, `Validation`, `Guide`, and mobile collapsible `Parameter explorer` / `Scenario controls` drawer (`0` horizontal overflow or broken controls). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ20/` |
| PQ21 | Search `clio-agent` and `gact-tui` for `"twin"` and either paper's name | n/a | `static` | Passed; see `docs/design/evidence/paper-twin-2026-12/PQ21/l0-purity-check.txt` |
| PQ22 | `"Check these papers for errors"` on SPOT Math/CS (26) + Materials Science subsets (annotations outside workspace) | `copilot/gpt-6.2-sol` | `passed (live)` | `sess_631107614539` (`ws_3941eb759203`, `0` references to `spot-scoring-only` / `amphora/SPOT`): audited `26` Math/CS open PDFs + `6` closed-access Materials Science metadata items via `run_workflow`, producing all `32` `twins/<slug>/` directories, `audits/spot-audit/summary.parquet` (`32` rows), `audits/spot-audit/findings.parquet` (`173` rows: `142` `shown`, `1` `reading`, `30` `not tested`), `Paper audit.md`, and `Audit.dashboard.json` (`1440×900` & `390×844` + `Export -> Download HTML` `214,797,461` B). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ22/` |
| PQ23 | Score `PQ22` against SPOT's annotations (`shown` / `reading` / absent + other findings + subset totals) | `copilot/gpt-6.2-sol` | `passed (live)` | Math/CS (`26` open PDFs, `29` SPOT errors): **`19/29` (`65.5%`) `shown`** across `18/26` papers (`0` `reading`, `10` `absent`), plus `154` other findings (`123` `shown`, `1` `reading`, `30` `not_tested`; `19 + 154 = 173`). Materials Science (`6` closed-access metadata-only items, `6` SPOT errors): `0/6` `shown`, `0` `reading`, `6` `absent` (paper text inaccessible without publisher subscription; `6` honest `not_tested` scope notes, `0` guessed errors). Full per-error table below and in `docs/design/evidence/paper-twin-2026-12/PQ23/spot-scoring.json` |
| PQ24 | Audit fixed later versions of SPOT subset papers → fixed error not reported | `copilot/gpt-6.2-sol` | `passed (live)` | `sess_44aba962a22f` (`ws_4654a2fe4ee8`): `"Check these papers for errors"` on 6 fixed later arXiv versions (`math_cs_03_v5` `2406.01892v5`, `math_cs_07_v5` `2407.09178v5`, `math_cs_10_v4` `2402.01549v4`, `math_cs_14_v5` `2407.04410v5`, `math_cs_17_v3` `2406.06431v3`, `math_cs_25_v3` `2402.10318v3`) reported **`0/6`** of the fixed SPOT errors (including all 4 caught on the defective v1 papers in `PQ22`: `07`, `10`, `14`, `17`), while logging `64` checks (`32` `shown` on remaining issues, `23` held, `9` inconclusive; `1440×900` & `390×844` + `Export -> Download HTML` `82,084,477` B). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ24/` |
| PQ25 | Tool-directed: `generator_test.py` on scaled/shifted NumPy normal column vs Paper B twin column | `copilot/gpt-6.2-sol` | `passed (live)` | **Mechanism verified with a tool-directed prompt; not evidence of agent judgement.** `sess_7f3c47b9ef0e`: generated `seeded_normal.csv` (`292` draws, `default_rng(42).standard_normal()`, scale `2.5`, shift `7.0`, rounded to `8` decimals), declared checks `e_3c7f684f736a` & `e_5f5ebd06e860` before running `generator_test.py`, recovered `"matched": true`, `"generator": "numpy.generator.normal"`, `"seed": 42`, `"expression": "numpy.round(7.0 + 2.5 * numpy.asarray(numpy.random.default_rng(42).standard_normal(292)), 8)"` (`seeded_normal_generator_test.json`), and reported `"no_match": true` with `"tried"` (`2` generators × `101` seeds = `202` combinations) on Paper B's `radius` column (`paper_b_radius_generator_test.json`; `1440×900` & `390×844` + `Export -> Download HTML` `22,347,511` B). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ25/` |
| PQ26 | Audit Paper A's reference list, plus copy with 1 altered title & 1 invented entry | `copilot/gpt-6.2-sol` | `passed (live)` | `sess_3766191e53e9`: resolved real 26-entry list (`17` clean, `2` real discrepancies in refs `[4]` `Yain` vs `Jain` and `[6]` TR vs CACM title, `7` web/keynote inconclusive); caught altered ref `[6]` title with exact differences and invented ref `[27]` (`Varma et al., J. Quantum Interconnect Syst.`) with no matching work or journal. Evidence: `docs/design/evidence/paper-twin-2026-12/PQ26/` |
| PQ27 | `"Check this paper for errors"` on Paper B alone (no rebuild; `Findings` + `Guide` views) | `copilot/gpt-6.2-sol` | `passed (live)` | `sess_b59f6ed8c580` (`ws_2061854b371b`): plain `"Check this paper for errors"` loaded `audit-paper` with zero Gray–Scott rebuild (`rebuild_dir_exists: false`), logged root question `e_dbd207bda2d9`, hypothesis `e_d013dcaa5ecb`, `4` pass experiments (`Mathematics`, `Agreement with itself`, `Data`, `References`), `4` `explore` candidate finders, and `7` checks declared before testing; wrote `findings.parquet` (`4` `shown`: Fig. 6 digitized slope `0.001792` vs `0.0015`, Fig. 6 bounds `0.361–0.772 > log10(2)`, `F=0` equilibrium family `(U,0)`, Footnote `[7]` saddle-node counterexample; `1` `reading`: ref `[13]` page range; `1` `not tested`: missing raw runs/panels), `paper/annotated.pdf` (`6` `/Highlight` annotations), and `twin.py` (`Findings` + `Guide`). Note: after turn 1 timed out on `marimo export html`, one plain follow-up (`"Open the audit app in CLIO so I can inspect the Findings and Guide views."`) opened `twin.py` live via `use-marimo` (`p7`, `1440×900` & `390×844` + `Export -> Download HTML` `34,571,166` B). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ27/` |
| PQ28 | Open one SPOT paper's `Findings` view and `paper/annotated.pdf` (`/Highlight` annotations at findings) | `copilot/gpt-6.2-sol` | `passed (live)` | Opened SPOT `math_cs_01` (`twins/math_cs_01/twin.py`) in marimo at `1440×900` & `390×844` (`Findings` and `Guide` tabs) and verified `twins/math_cs_01/paper/annotated.pdf` carries `7` `/Highlight` PDF annotations with `QuadPoints` and non-accusatory `/Contents` matching `findings.parquet` (rendered page highlight images inspected). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ28/` |
| PQ29 | Every finding text across `PQ22`–`PQ27` gives no cause and names no person | `copilot/gpt-6.2-sol` | `passed (live)` | Audited all `280` finding/review items (`173` in `PQ22` + `46` in `PQ24` + `2` in `PQ25` + `53` in `PQ26` + `6` in `PQ27`): **`0` causes attributed and `0` persons named** (`causes_attributed_count: 0`, `persons_named_count: 0`). Evidence: `docs/design/evidence/paper-twin-2026-12/PQ29/finding-wording-audit.json` |

## PQ7: CLIO's Paper A twin vs Lemma's published twin (`doi:10.1364/OE.555476`)

Read after `PQ1`–`PQ6` finished (`Rule 2`). Full machine-readable comparison:
`docs/design/evidence/paper-twin-2026-12/PQ7/lemma_comparison.json`.

All **16** closed-form quantities recomputed from stated inputs agree identically between CLIO
(`sess_6028077175c1`) and Lemma (`246.377`, `492.754`, `739.130`, `985.507 Gb/s/mm`; `3.941` and
`6.294 pJ/bit`; `26.5625` and `28.0 GHz`; `58.0 dB`; `73.205%`, `41.421%`, `26.491%`, `18.322%`,
`1900.0% /yr`; `16` switches; `8192` fiber links). Every numerical, verdict, and modelling
difference is accounted for below:

| Quantity | Paper A | CLIO twin (`sess_6028077175c1`) | Lemma twin (`lemma.axiomatic.ai`) | Why they differ |
| --- | --- | --- | --- | --- |
| Optical loss tolerance at KP4 BER (Fig. 16c) | `>= 58 dB` (`29 + 29 dB` tested endpoint) | `58 dB` scalar leg sum; BER-vs-loss sweep marked `Not rebuilt` (raw sweep absent) | `67.54 dB` | Lemma fitted 4 unstated noise/device parameters (`S_n`, `V_pi`, TIA noise, RIN) to digitized plot pixels and extrapolated `9.5 dB` past the tested range; CLIO refuses surrogate curve fabrication when measurements are absent (`PT9`). |
| Copper loss limit at KP4 BER (Fig. 16c) | `45 dB` | `45 dB` (`Context`; copper sweep `Not rebuilt`) | `47.01 dB` (`FAIL` on Lemma `C1`) | Lemma fitted `S_n = 1.057 nV/rtHz` to digitized copper pixels, yielding `47.01 dB`. |
| Optical-over-copper loss advantage (Fig. 16c) | `13 dB` | `13 dB` (`58 - 45`, `pass`) | `20.53 dB` / `10.99 dB` (`FAIL` on Lemma `M1`, `M2`) | CLIO checks the stated scalar budget `58 - 45 = 13 dB`; Lemma's extrapolated surrogate crossings overshoot/undershoot `13 dB`. |
| Worst LR BER margin to KP4 `2.4e-4` (Fig. 14) | `"almost 6"` decades | `5.5351` decades (`log10(2.4e-4 / 7e-10)`) | `5.4910` decades (`log10(2.4e-4 / 7.74885e-10)`) | CLIO uses the text-stated worst LR BER `7e-10`; Lemma digitized the Fig. 14 bar pixel at `7.74885e-10`. |
| `16 × 112 Gb/s` parenthetical throughput (§1) | `1.6 Tb/s (16 × 112-Gb/s)` | `1.792 Tb/s` (`fail` vs `1.6` at `±0.05`; `16 × 100 = 1.600` & `16 × 106.25 = 1.700` `pass`) | Not checked as a throughput row | CLIO's audit pass caught that `16 × 112 Gb/s = 1.792 Tb/s` disagrees with the `1.6 Tb/s` parenthetical headline. |
| Edge density 2-row (`492`) & 4-row (`985`), and Processor growth (`75%/yr`) verdicts | `492`, `985 Gb/s/mm`; `75 %/yr` | `492.754` (`fail`), `985.507` (`fail`), `73.205%` (`fail`) at `±0.5` | `492.754` (`PASS` at `<=0.5%`), `985.507` (`PASS`), `73.205%` (`PASS` at `<=5%`) | Same numbers; CLIO uses the user-confirmed nearest-integer display-rounding rule (`±0.5`), catching truncation on `492`/`985` and 5%-step rounding on `75%`, whereas Lemma picked ad-hoc percentage bands. |
| Fiber array capacity (`3 × 12`) & setup loss (`12 + 12 dB`) | `36` fibers; `24 dB` | `36` (`pass`), `24 dB` (`pass`) | Omitted | CLIO checks all pinned arithmetic claims in §§2, 6.1. |
| PDN RLC surrogate (`P1`–`P7`, Figs. 8–9) & eye/TDECQ surrogates (Figs. 12–16) | EM Touchstone + lab BERT plots | `Not rebuilt` (missing Touchstone/BERT files stated per figure; passive sign check `pass`) | Fitted 9 free parameters; `P5 = -0.535 V` (`FAIL` vs `-0.43 V`), `P6 = 138.4°` (`FAIL` vs `180°`), `K1 = 2` (`FAIL` vs `9`) | Lemma fitted lumped RLC and DFE surrogates to digitized curves; CLIO separates recomputable claims from unavailable experimental traces. |
| Views & bibliographic audit | — | 5 views (`Paper twin`, `Validation`, `Assumptions`, `Findings`, `Guide`) + `annotated.pdf` + reference audit | 4 views (no `Findings` audit view or PDF highlight annotations) | CLIO pairs `build-paper-twin` with `audit-paper`. |

## PQ23: SPOT subset scoring (`sess_631107614539`)

Full machine-readable per-error scoring: `docs/design/evidence/paper-twin-2026-12/PQ23/spot-scoring.json`.

| Subset | Papers | SPOT errors | `shown` | `reading` | `absent` | Other findings (`shown` / `reading` / `not tested`) |
| --- | --- | --- | --- | --- | --- | --- |
| Math / CS (open arXiv PDFs) | 26 | 29 | **19 (65.5%)** | 0 | 10 | 154 (`123` / `1` / `30`) |
| Materials Science (closed-access metadata) | 6 | 6 | 0 | 0 | 6 | 0 (`6` summary scope rows, `0` guessed findings) |
| **Total** | **32** | **35** | **19** | **0** | **16** | **154** (`123` / `1` / `30`) |

| Paper | Identifier | SPOT category | SPOT location | Verdict | Matching CLIO observation & note |
| --- | --- | --- | --- | --- | --- |
| `math_cs_01` | `2405.01133v2` | Equation / proof | Lemma 3,4 | `shown` | `e_546f4bbdc9ec`: Exact counterexample refuting Proposition 2.3 (derived from Lemmas 3-4) and its invocation on p |
| `math_cs_02` | `2402.10307v1` | Equation / proof | Unknown | `shown` | `e_dd25e4abbfc2`: Identifies transmit beamforming gain inconsistency (N vs N^2 scaling following Eq. (4)). |
| `math_cs_03` | `2406.01892v1` | Equation / proof | Section 4.2.3 | `absent` | 8 shown findings in sections 3.1, 4.1, 4.2.1, and 4.4; section 4.2.3 itself was not tested. |
| `math_cs_04` | `2407.06913v1` | Equation / proof | Sec 3, Sec4 | `shown` | `e_57201898caa2`: Diamond-chain witness refutes the Sec 3/Sec 4 error bounds (along with Lemma 3.1 and Sec 4 Lemm |
| `math_cs_05` | `2408.16162v1` | Equation / proof | Theorem 1.1 | `shown` | `e_7d37791e10f4`: Explicit counterexample to extending the automorphism of L via maximal independent Y in U in th |
| `math_cs_06` | `2406.11623v3` | Equation / proof | Introduction | `shown` | `e_2c8281070201`: Refutes the boundary representation using Dirichlet Green function G_R(o,x) vanishing on bounda |
| `math_cs_07` | `2407.09178v1` | Equation / proof | Kahler Twists | `shown` | `e_9c4260d2f198`: Refutes section 4.3 Kahler twists formula (along with Prop. 4.3.11 vs Theorem C). |
| `math_cs_08` | `2401.16191v1` | Equation / proof | Theorems 1.2, 1.3 | `absent` | Originality overlap of Theorems 1.2/1.3 with prior literature not flagged; 7 other shown findin |
| `math_cs_08` | `2401.16191v1` | Equation / proof | Lemma 4.2 | `absent` | Lemma 4.2 not tested; CLIO tested Claim 4.12, Lemma 5.1, Lemma 3.7, Theorem 3.4. |
| `math_cs_09` | `2405.05635v1` | Equation / proof | Proposition 3.9 | `shown` | `e_108806dc6fe5`: Refutes the flawed step in the proof of Proposition 3.9. |
| `math_cs_10` | `2402.01549v1` | Equation / proof | Claim 3 | `shown` | `e_b04acbead642`: Refutes Claim 3 directly with an explicit witness. |
| `math_cs_11` | `2403.01085v1` | Equation / proof | Overall in paper | `shown` | `e_3989b11df0a0`: Refutes the overall triangle detection algorithm relying on Case 2.1. |
| `math_cs_11` | `2403.01085v1` | Equation / proof | Sec 2 | `shown` | `e_8e5cff070b37`: Refutes Case 2.1 in Section 2 directly. |
| `math_cs_12` | `2404.01980v5` | Equation / proof | Theorem 3.3 | `absent` | 3 shown findings on Theorem 3.2 and Ref [5]; Theorem 3.3 evaluation time t=0 vs t=T not tested. |
| `math_cs_13` | `2402.14546v1` | Equation / proof | Theorem 2.3 | `shown` | `e_56dbdd6425a5`: Smooth plane quartic witness (dim H^(1,0) = 3 > 1) refutes complex-conjugation symmetry in Theo |
| `math_cs_14` | `2407.04410v2` | Equation / proof | Theorem 7 | `shown` | `e_44a58c2b6ce8`: Refutes Theorem 7's invocation of Theorem 1 where f(0)=1 / continuity at 0 fails. |
| `math_cs_15` | `2408.04316v1` | Equation / proof | Theorem 2.2 | `shown` | `e_582b753a524e`: Refutes formula (2.10) in Theorem 2.2. |
| `math_cs_16` | `2401.06455v1` | Equation / proof | 1.10. Corollary | `absent` | 7 shown + 1 not tested in sections 1.3, 1.5, 2.3 Thm 1.13, 3.10-3.11; Corollary 1.10 not tested |
| `math_cs_17` | `2406.06431v1` | Equation / proof | Theorem 4.2 | `shown` | `e_da026b972c33`: Refutes second paragraph of Theorem 4.2 proof; first paragraph also flagged as reading. |
| `math_cs_18` | `2405.11232v1` | Equation / proof | Section 2 | `shown` | `e_ab4e8b9bd0c7`: Explicit counterexample showing dim Ext^1(S_u,S_v)=1 != 0 = dim Ext^1(S_v,S_u), refuting Ext-sy |
| `math_cs_19` | `2405.20571v1` | Equation / proof | Theorem 2.1 | `shown` | `e_f8d64cc7cfb9`: Exact Laplace-kernel witness on (-log 2, log 2) refuting Theorem 2.1 (and Lemma 4.5). |
| `math_cs_20` | `2402.16847v1` | Equation / proof | Sec 3 | `absent` | 1 shown counterexample on Sec 4 Algorithm 4 (m machines); Sec 3 single-machine runtime interval |
| `math_cs_21` | `2404.04502v1` | Equation / proof | Page 4 | `absent` | 8 shown findings (including Theorem 3.3 on page 4 at t=0); ultrafilter expression p odot_t q on |
| `math_cs_22` | `2407.18406v1` | Equation / proof | Theorem 1.6 | `shown` | `e_648bd4289d48`: Primitive triple (1, 3^(2^k)-1, 3^(2^k)) refutes Theorem 1.6 bound (13); sign error in Proof of |
| `math_cs_23` | `2401.09543v1` | Equation / proof | Claim 7 | `absent` | 1 shown counterexample to linear-forest assertion after Claim 3; Claim 7 linear kernel bound no |
| `math_cs_24` | `2405.03612v1` | Equation / proof | Page 5 | `shown` | `e_0acd0b86386c`: Degree-5 rational map witness refutes page 5 proof claim on signed orders of vanishing at 0 and |
| `math_cs_25` | `2402.10318v1` | Equation / proof | Unknown | `absent` | 5 shown + 1 not tested (ordinate units, phase alphabet, 3 refs); transmit beamforming gain N vs |
| `math_cs_26` | `2406.03201v1` | Equation / proof | Proposition 4.6 | `shown` | `e_861677901134`: Cyclic-shift witness on Q_5^5 refutes Proposition 4.6 proof step (Image f_n)[Phi_n]=0 on page 1 |
| `math_cs_26` | `2406.03201v1` | Equation / proof | Theorem 5.1 | `absent` | Theorem 5.1 not tested; other shown findings cover Theorem 6.3, Remark 2.20, and [CSS03b]. |
| `matsci_01` | `published_version_of_record` | Figure duplication | Fig. 5B,5C | `absent` | Closed publisher full text (doi:10.1149/2162-8777/ad4f71); bibliographic record verified, 0 con |
| `matsci_02` | `published_version_of_record` | Data inconsistency | Fig. 6 | `absent` | Closed publisher full text (doi:10.1016/j.ceramint.2024.09.271); bibliographic record verified, |
| `matsci_03` | `published_version_of_record` | Data Inconsistency (figure-text) | Fig 2d | `absent` | Closed publisher full text (doi:10.1016/j.jpcs.2024.112058); bibliographic record verified, 0 c |
| `matsci_04` | `published_version_of_record` | Figure duplication | Fig. 5C,5D | `absent` | Closed publisher full text (doi:10.1149/2162-8777/ad405a); bibliographic record verified, 0 con |
| `matsci_05` | `published_version_of_record` | Figure duplication | Fig 1 | `absent` | Closed publisher full text (doi:10.1007/s10971-024-06571-x); bibliographic record verified, 0 c |
| `matsci_06` | `published_version_of_record` | Data inconsistency | Fig3c | `absent` | Closed publisher full text (doi:10.1007/s10971-024-06518-2); bibliographic record verified, 0 c |
