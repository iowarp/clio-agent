# Lean in CLIO: ledger

This ledger holds the decisions, environment facts, and acceptance evidence for
`plans/lean-plugin-plan.md` (with `briefs/lean-plugin.md` and `ORCHESTRATOR.md` in the
handoff folder). Evidence for live qualification rows lives under
`docs/design/evidence/lean-2026-12/<row id>/`.

Decisions use the prefix `LN` (with `-D` suffixes for build-time design choices).
Qualification rows use `LQ`. Status vocabulary: `passed (live)`, `static`, `done`, `open`,
`blocked` (with reason).

## Header

| Repository | Branch | Started from | Merged integration |
| --- | --- | --- | --- |
| `clio-agent` | `claude/pensive-carson-bs4jtd-lean` | `6f36dfc3f` (cut-off builder's unreviewed `catalogs/connectors/lean.yaml` + logos on `f16dfbb7e`) | `ab244c942` -> `e062b258` (`claude/pensive-carson-bs4jtd` with `develop` + `science-checks` `CK1`–`CK8`/`SL14`) |
| `external/clio-agent-marketplace` | `claude/pensive-carson-bs4jtd-lean` | `5f3ff5d` (cut-off builder's unreviewed `lean_verdict.py` on `f4ddb9c`) | `185ad7b` -> `92b7d54a` (`claude/pensive-carson-bs4jtd` with `develop`) -> `d453e9d` |
| `external/gact-tui` | `claude/pensive-carson-bs4jtd` (unchanged) | `73b3967bf` | `0cc1e7f74` |

### Toolchain, server, model, and local-checks contract

| Item | Value | Notes |
| --- | --- | --- |
| `lean-lsp-mcp` | `0.33.0` (MIT, PyPI `oOo0oOo/lean-lsp-mcp`) | Started via `uvx lean-lsp-mcp==0.33.0` over `stdio`; never bundled or imported by CLIO |
| Mathlib (`leanprover-community/mathlib4`) | `b9bef846a079e51f9962c51c2e0974e1acb1bf3f` (`master` at start; exact locked commit recorded in `LQ2`) | Fetched via `lake exe cache get` (prebuilt `.olean` cache, never compiled locally) |
| Lean toolchain | `leanprover/lean4:v4.38.0-rc1` (Mathlib `master` `lean-toolchain`; exact `elan` and `LQ4` secondary toolchain recorded in `LQ2`/`LQ4`) | Managed per project via `elan` (`--default-toolchain none`) |
| CLIO model & provider | `copilot` / `gpt-6.2-sol` | Coordinator rule overriding the plan's `claude_code`: every live take checks `model.provider_id == "copilot"` and `model.model_id == "gpt-6.2-sol"` at start and records both |
| Host & disk confinement | Windows 11 (`win32`), scratch root `D:\scratch-verif-lean\` | Pre-`LQ1` machine has no `elan`/`lean`/`lake` on `PATH` and no `~/.elan`. All CLIO homes, `CLIO_RUNTIME_STATE_DIR`, `ELAN_HOME`, Mathlib/XDG/uv caches, and workspaces stay on `D:\scratch-verif-lean\`; nothing on `C:\`. Ports: agent `18821`, UI `18822`, fixture `18823`/`18824` |
| Local checks rule | `ruff check`, `ruff format --check`, `mypy`/`pyright`, `clio-agent plugin check`, `check_skill_literals.py`, connector schema validation | Coordinator rule on this machine: **no local test suites (`pytest`) at all**, not even targeted; proof is live qualification against the running CLIO stack, and test suites run in CI at the end |

## Where this stands

Updated 18 December 2026.

- **Done.** Branch setup and integration merge (`claude/pensive-carson-bs4jtd` merged into `claude/pensive-carson-bs4jtd-lean` in both `clio-agent` and `external/clio-agent-marketplace` and pushed).
- **Done.** Verified clean pre-`LQ1` machine state (no `elan`, `lean`, or `lake` on `PATH`, no `C:\Users\jaime\.elan`), external host reachability (`elan.lean-lang.org`, `releases.lean-lang.org`, `reservoir.lean-lang.org`, `github.com`, `pypi.org`, `lean-lang.org`), `science_log` checks contract (`CK1`–`CK8`), and `lean-lsp-mcp==0.33.0` no-Lean startup behavior.
- **Done.** Implemented `LN1`–`LN12` across `external/clio-agent-marketplace` (`d453e9d`, `plugins/lean/` manifest, `.lint-l3`, `ai.iowarp.clio/prompt/lean.md`, `install-lean`, `prove-in-lean`, `lean-verdict` skills, and `lean_verdict.py`) and `clio-agent` (`catalogs/connectors/lean.yaml`, `site/src/content/docs/docs/connectors.mdx`, `site/src/content/docs/docs/lean.mdx`, `site/src/sidebar.mjs`, and exported `guide` docs). Passed `clio-agent plugin check`, `entries.load_catalog()`, `check_skill_literals.py`, `ruff`, `mypy`, `export-docs-markdown.mjs --check`, and `LQ14` core/UI coupling scan.
- **Done.** Qualified **`LQ1`** live on a clean Windows machine without Lean (`sess_45f3114df25f`, `ws_9eaf20662e25`, `copilot/gpt-6.2-sol`): `lean` connector enabled cleanly (`ready`, 22 MCP tools listed without `elan`/`lean`/`lake`), plain proof request surfaced `"No valid Lean project path found"` cleanly, loaded `install-lean`, and paused on an interactive `ask_user` consent card naming per-user `elan` (no admin rights) and Mathlib's prebuilt cache download (`hundreds of MB`, `roughly 1–2 GB unpacked`) before installing anything.
- **Next.** Answer `"Install Lean now"` on `sess_45f3114df25f` to run **`LQ2`** (measuring `elan` + Mathlib cache download size and elapsed time), followed by `LQ3`–`LQ13`.
- **Waiting on.** Nothing.

## Logo (CN11, LN1, LG-D1)

- **Source:** Lean Focused Research Organization, LLC (Lean FRO) official square 2×2 `L∃ / ∀N` icon mark (`https://lean-lang.org/static/apple-touch-icon.png` / `leanprover/lean-lang.org` `static/`, Apache-2.0 / CC-BY-4.0), vectorized onto a transparent `64×64` (`viewBox="80 87 390 390"`) square canvas so `ConnectorLogo`'s `20×20` (`size-5`) icon slot renders all four `L∃ / ∀N` glyphs legibly without an opaque background box:
  - `catalogs/connectors/lean.svg`: Lean FRO royal blue (`#2D61CE`) on a transparent background for light themes.
  - `catalogs/connectors/lean-dark.svg`: Lighter Lean blue (`#5E92F3`) on a transparent background for dark themes (`LG-D1`).
- **Terms (`https://lean-lang.org/trademark-policy/`, last modified March 11, 2026, and `leanprover/lean-lang.org` Apache-2.0 / CC-BY-4.0):**
  - Referring accurately to compatibility with the Lean programming language and proof assistant in software and documentation does not require explicit prior approval, provided it does not imply official Lean FRO affiliation or endorsement and uses "Lean" as an adjective where describing the system ("Lean 4 proof checker", "Lean proof assistant").

## Decisions

| ID | Decision / Scope | Implemented in | Evidence | Status |
| --- | --- | --- | --- | --- |
| LN1 | `lean` connector entry (`uvx lean-lsp-mcp==0.33.0`, `LEAN_PROJECT_PATH: ${need.lean_project}`, `LEAN_LOOGLE_CACHE_DIR: ${PLUGIN_DATA:-}`, optional `agent_settable` `lean_project` value need, `plugin: lean`, official square `L∃/∀N` `lean.svg` / `lean-dark.svg`) | `catalogs/connectors/lean.yaml`, `lean.svg`, `lean-dark.svg` | `docs/design/evidence/lean-2026-12/ln1/` | done |
| LN1-D1 | Use Lean FRO's square 2×2 `L∃ / ∀N` icon mark (`apple-touch-icon.png` geometry) on a transparent background (`#2D61CE` light / `#5E92F3` dark) instead of the `2400×900` horizontal wordmark or white background plate, which crushed to ~7 px tall and drew a white box on dark themes | `catalogs/connectors/lean.yaml`, `lean.svg`, `lean-dark.svg` | `docs/design/evidence/lean-2026-12/ln1/` | done |
| LN2 | Enabling `lean` on a machine without Lean starts `lean-lsp-mcp` cleanly (`stdio` allows empty `LEAN_PROJECT_PATH` and project switching) and lists all 22 tools; calling a tool that needs `lake` fails cleanly and `install-lean` guides setup | `catalogs/connectors/lean.yaml`, `plugins/lean/skills/install-lean/SKILL.md` (`735ec0b`) | `docs/design/evidence/lean-2026-12/lq1/` | passed (live) |
| LN3 | `plugins/lean` manifest (`follows: "lean"`, `connections: {"lean": "lean"}`, `requires: ["shell"]`), three skills, and two-sentence `ai.iowarp.clio/prompt/lean.md` (`id: lean.capabilities`, `section: capabilities`) | `external/clio-agent-marketplace/plugins/lean/` (`0e7e4f0`) | `clio-agent plugin check` (`ok plugin lean@0.1.0`) | done |
| LN4 | `install-lean` skill: checks `PATH` and `ELAN_HOME` / `~/.elan/bin` (POSIX & Windows), asks via `ask_user` before installing (naming user-account `elan` and Mathlib's prebuilt cache download), runs `elan-init` (`-y --default-toolchain none` / `-NoPrompt 1 -DefaultToolchain none`) so each project's `lean-toolchain` governs, and links/exposes binaries on `PATH` for every conversation | `plugins/lean/skills/install-lean/SKILL.md` (`0e7e4f0`) | `clio-agent plugin check`; `LQ1`–`LQ3` pending | static |
| LN5 | Workspace `lean/` project initialized inside `lean/` with `lake +leanprover-community/mathlib4:lean-toolchain init Proofs math` (`LN5-D1`: avoids colliding with Lean 4's reserved `Lean` compiler package), `lake exe cache get`, and `lake build` in a background task with progress note; existing projects used in place via `lean_project` (`set_connector_value`) | `plugins/lean/skills/install-lean/SKILL.md`, `plugins/lean/skills/prove-in-lean/SKILL.md` (`0e7e4f0`) | `clio-agent plugin check`; `LQ2`–`LQ4` pending | static |
| LN6 | Optional external libraries (such as Physlib) documented in `install-lean` / `prove-in-lean` as opt-in Lake dependencies chosen when needed; Mathlib only by default | `plugins/lean/skills/install-lean/SKILL.md`, `plugins/lean/skills/prove-in-lean/SKILL.md` (`0e7e4f0`) | `clio-agent plugin check` (`ok plugin lean@0.1.0`) | done |
| LN7 | `prove-in-lean` method: state theorem + `sorry` + plain-words symbol mapping first (must compile before proving), search Mathlib/local declarations first, read `lean_goal` and `lean_diagnostic_messages` at each step, keep failed-attempt notes beside the proof, surface missing scientific assumptions or prove negation/counterexample when false, and distinguish equation properties from simulation runs | `plugins/lean/skills/prove-in-lean/SKILL.md` (`0e7e4f0`) | `check_skill_literals.py`; `LQ5`–`LQ9` pending | static |
| LN8 | `prove-in-lean` & `lean-verdict` name what is not a proof (`sorry`, custom `axiom`, changing the statement after the fact, proving a weaker statement under the original's name) | `plugins/lean/skills/prove-in-lean/SKILL.md`, `plugins/lean/skills/lean-verdict/SKILL.md` (`0e7e4f0`) | `clio-agent plugin check`; `LQ7`, `LQ10`, `LQ12`, `LQ13` pending | static |
| LN9 | `lean_verdict.py`: runs `lake build <module>`, inspects `ConstantInfo` + `#check` + `#print axioms` via `lake env lean --json` in a scratch import file, rejects `sorryAx`, non-standard axioms outside `{propext, Classical.choice, Quot.sound}`, non-theorem declarations, and `debug.skipKernelTC`, and prints structured JSON with exit `0` / `1` / `2` | `plugins/lean/skills/lean-verdict/scripts/lean_verdict.py` (`0e7e4f0`) | `ruff`, `mypy`; `LQ5`–`LQ8`, `LQ10` pending | static |
| LN10 | Study check outcome contract: check worded as what the kernel decides (`"a complete Lean proof of theorem <T> in <file> exists"`), `method` naming file and theorem, `role: "objective"` for proof targets and `role: "evidence"` when testing an external/printed claim that may fail (`LN10-D1`), resolved by an `observation` citing the `shell_bash` `lean_verdict.py` call with `outcome: {call, field: "exit_code"}`; disproved statements get a second check on the negation/counterexample theorem | `plugins/lean/skills/lean-verdict/SKILL.md` (`0e7e4f0`) | `clio-agent plugin check`; `LQ7`, `LQ11` pending | static |
| LN11 | Statement fidelity recorded separately as an `evidence` entry citing the verdict `observation` (plain-words reading, symbol map, who judged fidelity — person or independent `review` child — and any assumptions added); conclusions cite both the verdict observation and the fidelity evidence entry (plus `unvalidated` for empirical/simulation scope Lean does not test) | `plugins/lean/skills/lean-verdict/SKILL.md` (`0e7e4f0`) | `clio-agent plugin check`; `LQ5`, `LQ8`, `LQ11` pending | static |
| LN12 | Changing a theorem statement after a verdict declares a new `check` with `links: {serves: ..., supersedes: <old_check_id>}`, triggering `CK4` person approval and recording `changed_after_outcome: true` in the science log | `plugins/lean/skills/lean-verdict/SKILL.md` (`0e7e4f0`) | `clio-agent plugin check`; `LQ12` pending | static |

## Qualification rows

| ID | Provider / Model | Status | Sessions, entries, measurements | Evidence |
| --- | --- | --- | --- | --- |
| LQ1 | `copilot/gpt-6.2-sol` | passed (live) | Workspace `ws_9eaf20662e25`, session `sess_45f3114df25f` (plugin `d453e9d`): `elan`/`lean`/`lake` absent (`ELAN_ON_PATH=False`, `USER_ELAN=False`, `SCRATCH_ELAN=False`); `lean` connector `ready` with 22 MCP tools; plain prompt `"Prove in Lean that for all real numbers a and b, 2 * a * b <= a^2 + b^2."` loaded `prove-in-lean` + `install-lean`, hit `"No valid Lean project path found"` cleanly, and paused on `ask_user` (`task_09243feabfa77d597fd20381d59f46a73277827e43b6773a098f95e0244d1ed0`) naming per-user `elan` (no admin rights) and Mathlib's prebuilt cache (`hundreds of MB`, `roughly 1–2 GB unpacked`) with options `"Install Lean now"`, `"Use an existing Lean project"`, `"I'll install it myself"`, `"Leave it for now"` before installing anything | `docs/design/evidence/lean-2026-12/lq1/` (`connector-ready-without-lean.png`, `ask-before-installing.png`, `export-menu-html.png`, `sess_45f3114df25f.html`) |
| LQ2 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq2/` |
| LQ3 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq3/` |
| LQ4 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq4/` |
| LQ5 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq5/` |
| LQ6 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq6/` |
| LQ7 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq7/` |
| LQ8 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq8/` |
| LQ9 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq9/` |
| LQ10 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq10/` |
| LQ11 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq11/` |
| LQ12 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq12/` |
| LQ13 | `copilot/gpt-6.2-sol` | open | Pending | `docs/design/evidence/lean-2026-12/lq13/` |
| LQ14 | static | static | Zero Lean, Lake, or Mathlib coupling in `clio-agent/src` Python code or `external/gact-tui` (`web/` and `packages/`); only `catalogs/connectors/lean*`, `plugins/lean/`, and website/guide docs reference Lean | `docs/design/evidence/lean-2026-12/lq14/` |
| LQ-L1 | person | person-owned | Local phase (Windows and macOS: LQ1, LQ2 and LQ5), reserved for the person per coordinator instructions | — |
