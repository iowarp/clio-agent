---
title: "Prove mathematics with Lean"
description: "State and prove mathematical claims in Lean 4 with Mathlib on your computer, check finished theorems with the Lean kernel, and record verdicts in a study."
source: https://clio.iowarp.ai/docs/lean/
---

# Prove mathematics with Lean

State and prove mathematical claims in Lean 4 with Mathlib on your computer, check finished theorems with the Lean kernel, and record verdicts in a study.

> **Note: Development build**
>
> The Lean connector and plugin are in the development build. See
> [Features and versions](https://clio.iowarp.ai/docs/versions/).

Lean 4 is a proof checker. A mathematical statement and its proof are written as code,
and Lean's small trusted kernel either accepts the proof or rejects it. With the **Lean**
connector and the `lean` plugin, CLIO's own agent writes the statement and proof through
[lean-lsp-mcp](https://github.com/oOo0oOo/lean-lsp-mcp) (`0.33.0`), checks finished
theorems with the Lean kernel on this computer, and records the result in a study as an
objective check alongside a separate record of what the formal statement means.

## Turn it on

1. Open **Extensions → Discover** and enable **Lean**. Its card has one optional setting:
   - **Lean project folder**: leave empty to use `<workspace>/lean/`. Set it to the path
     of an existing Lean project folder (the folder holding `lakefile` and
     `lean-toolchain`) to work inside that project instead.

   ![Settings, Extensions and connectors, Lean: the Lean plugin card showing 3 skills (install-lean, lean-verdict, prove-in-lean), 1 MCP server, the optional Lean project folder field marked The agent can set this, and Enable](plugin-asset://guide/captures/lean-discover-card.webp)
*Lean in Extensions and connectors, with its three skills, MCP server, and optional Lean project folder setting.*

2. Add the **Lean** plugin (`lean`) to a conversation from **Add plugin** in the
   **Agent** tab — or just ask CLIO to state or prove a theorem, and choose **Add** when
   the agent offers the connector and plugin.

   ![A conversation on the Langmuir isotherm where CLIO states the algebraic proof and shows an Add Lean to this conversation card with Add, Not now, and Add for this turn](plugin-asset://guide/captures/lean-offer-card.webp)
*When a request asks to prove a theorem and Lean is not yet in the conversation, CLIO offers to add Lean for machine-checking.*

When you point **Lean project folder** at an existing project, that project's own
`lean-toolchain` and `lakefile` govern its Lean version and dependencies, and setup does
not alter its files.

**Lean project folder** is marked **The agent can set this**. If you ask the agent in a
conversation to work inside a particular Lean project folder, it can set that value for
the current conversation without changing your default setting in Extensions.

## First-time Lean and Mathlib setup

The Lean connector runs `lean-lsp-mcp` (`0.33.0`) through `uvx`. The server starts and
lists its tools even on a computer that does not have Lean installed yet. When a tool
needs Lean and `elan`, `lean` or `lake` is not found on `PATH` or in `elan`'s home
folder, the `install-lean` skill handles setup:

1. **Ask before installing.** The agent asks whether to install `elan` now, let you
   install it yourself, or leave it. The prompt states that `elan` is installed for your
   user account (no administrator rights required) and warns up front that Mathlib's
   prebuilt cache is a large download.

   ![CLIO asking how to proceed when Lean and Mathlib are not found, explaining that elan installs for the user account with no administrator rights and noting the Mathlib cache download size, with options Install Lean now, Use an existing Lean setup, I'll install it myself, and Leave it for now](plugin-asset://guide/captures/lean-install-ask.webp)
*Before installing anything, CLIO asks how to proceed and states both the user-account scope and Mathlib's download size.*

2. **Per-project toolchains.** When you approve installation, CLIO runs `elan`'s
   installer with `--default-toolchain none`, so no global version overrides your
   projects and each project's `lean-toolchain` file selects its own Lean version. One
   installation serves every conversation. Before running setup and proof steps in plan
   mode, CLIO shows the plan and its objective kernel-check checklist for your approval.

   ![Plan card titled Kernel-check the Langmuir isotherm theorem showing Objective, a three-item Acceptance checklist requiring lean_verdict.py exit 0 with no sorry or nonstandard axioms, Execute Automatic, and Request changes](plugin-asset://guide/captures/lean-plan-card.webp)
*The plan card lists the setup and independent kernel checks before execution starts.*

3. **Workspace project and prebuilt Mathlib.** For a new workspace project in
   `<workspace>/lean/`, CLIO initializes a Mathlib project (`Proofs`) inside `lean/` with
   `lake +leanprover-community/mathlib4:lean-toolchain init Proofs math`, then runs
   `lake exe cache get` and `lake build` in a background task, telling you while it runs
   and waiting for it to finish. Fetching the cache downloads Mathlib prebuilt rather than
   compiling it from source. Later conversations reuse the installed toolchain and built
   project without fetching again.

   ![A running Lean conversation showing Write file TwoMulLeSumSq.lean completed and a background shell task running toolchain and Mathlib setup while CLIO waits and reports elapsed time](plugin-asset://guide/captures/lean-setup-progress.webp)
*While toolchain and Mathlib setup run in the background, CLIO shows live progress and waits for completion.*
4. **Optional libraries only when needed.** Only Mathlib is configured by default.
   Additional Lean libraries, such as Physlib, are added to a project's Lake dependencies
   only when a statement needs them and you agree.

## How CLIO proves a statement

The `prove-in-lean` skill guides the agent through a disciplined loop:

- **State first.** The agent writes the claim as a `theorem` with every assumption
  explicit as a hypothesis and `sorry` as its proof, then checks that it elaborates and
  compiles before attempting any proof. Beside the Lean file, it writes a plain-words
  reading of the theorem and a symbol-to-quantity map naming what each symbol represents.
- **Search Mathlib first.** Many lemmas needed in a derivation already exist in Mathlib
  or the local project. The agent searches before proving intermediate facts from scratch.
- **Step from the actual goal.** After each step, the agent reads the live goal state and
  diagnostics from the server and works from what Lean reports, not from what it expected.
  It keeps a short notes file beside the proof recording approaches that failed and why.
- **Surface missing assumptions.** When a proof will not close because an informal
  derivation left out a domain constraint (such as positive rate constants or a nonzero
  denominator), the agent adds that assumption as an explicit hypothesis only when the
  science supports it, and names every added hypothesis explicitly.
- **Report false statements honestly.** When a claim fails — for instance at a boundary
  point or with a counterexample — the agent reports that failure and, where it can,
  proves the negation or counterexample theorem. It does not silently weaken a statement
  or prove a weaker theorem under the original claim's name.

![A completed Langmuir isotherm proof in CLIO: the conversation states that Lean 4 kernel-checked both theorems with standard axioms and no sorry, beside Langmuir.lean open in the workbench showing langmuir_rate_balance_iff and langmuir_coverage_range](plugin-asset://guide/captures/lean-verified-verdict.webp)
*A kernel-checked verdict: the verified equivalence and admissible range on the left, with Langmuir.lean open in the workbench.*

![A follow-up asking to drop the positivity hypothesis: CLIO explains why the original theorem is false at zero desorption (k_des = 0 gives coverage 1 while division by zero yields 0 in Lean) and opens the kernel-checked LangmuirWithoutPositivity.lean counterexample in the workbench](plugin-asset://guide/captures/lean-failed-verdict.webp)
*When a hypothesis is dropped and the original claim fails, CLIO exhibits and kernel-checks the zero-desorption counterexample instead of silently weakening the theorem.*

> **Note: What stays on this computer**
>
> All elaboration, compilation, and kernel proof checks run locally on this computer. The
> server's external library search tools (LeanSearch, Loogle, Lean Finder and premise
> search) send the search query to those public search services.

A file that compiles is not automatically a valid proof. Leaving `sorry`, introducing a
custom `axiom`, bypassing the kernel, changing the statement after the fact, or proving a
weaker claim under the original name all produce compiling files without proving what was
asked. The independent verdict script and the separate statement record below catch both
kinds of failure.

## What a Lean result establishes

A passing Lean proof establishes three things: that the statement follows from its
hypotheses and the library's definitions; that no step was skipped (a proof with a gap
does not compile); and that any assumption the informal argument left out is genuinely
needed (the proof does not close without it).

It does not establish everything a scientific claim needs:

| Question | Lean decides | Lean does not decide |
| --- | --- | --- |
| **Whether the assumptions hold in nature** | That the statement follows from its hypotheses and the library's definitions | That the hypotheses hold in the world. A derivation can be valid and its model wrong |
| **Whether simulation code implements the equation** | Mathematical properties of the equations as stated in the theorem | That a program computes what the theorem says. Theorems are about real numbers, and codes run in floating point |
| **Whether the Lean statement says what was meant** | That an assumption the informal argument left out is needed: the proof does not close without it | That the formal statement says what the scientist meant. A person, or a reviewer that did not write the proof, judges that |
| **Incomplete or altered proofs** | That no step was skipped: a proof with a gap does not compile, and the verdict check rejects `sorry`, custom axioms and skipped kernel checks | Whether a theorem was weakened or changed after the fact to make a proof close — the separate statement record and superseding check catch that |

So Lean serves the theory part of a study: a derivation, an identity, a bound, a limit, or
a claim in a paper's mathematics. It does not validate a simulation or a measurement —
checking what a simulation code actually does still requires running the simulation.

## Independent kernel verdict and studies

The kernel, not the agent's prose, decides whether a theorem is proved. The
`lean-verdict` skill runs `lean_verdict.py` outside the interactive language server:

1. Builds the theorem's module with `lake build`.
2. Imports the compiled module in a fresh scratch file and inspects the theorem with
   `lake env lean`.
3. Verifies that the declaration is a theorem whose type is in `Prop`, contains no `sorry`
   (`sorryAx`), does not use `debug.skipKernelTC`, and depends only on Lean's three
   standard axioms: `propext`, `Classical.choice` and `Quot.sound`.
4. Prints structured JSON with Lean's printed statement, the axioms found, and any errors
   or `sorry` positions, exiting `0` only when every check passes.

In a study using the [Science log](docs/science-log.md):

- **Objective check and outcome.** A derivation check is worded as what the kernel can
  decide — that a complete Lean proof of theorem `T` in file `F` exists — naming the file
  and theorem in its `method`. The resolving observation cites the shell call that ran
  `lean_verdict.py` and maps its `exit_code` to `pass` (exit `0`, proved) or `fail`
  (non-zero, not proved, which is not the same as false). When the agent disproves a
  claim, it records a separate check on the negation or counterexample theorem, resolved
  the same way.
- **Separate statement fidelity record.** Whether the formal Lean theorem actually says
  what was asked is never merged into the kernel verdict. It is recorded as a separate
  `evidence` entry citing the verdict observation, with the plain-words reading, the
  symbol-to-quantity map, who judged it faithful (you, or an independent `review` child
  that did not write the proof), and every assumption added along the way.
- **Conclusions and unvalidated scope.** A conclusion that relies on a Lean result cites
  both the verdict observation and the fidelity `evidence` entry, and lists under
  `unvalidated` what Lean does not test (such as whether physical assumptions hold or how
  simulation code behaves).
- **Revising a statement after an outcome.** If a theorem statement needs to change after
  a verdict has been recorded, CLIO does not overwrite the earlier check. It asks for your
  approval and records a new check that supersedes the old one (`changed_after_outcome`),
  leaving the change visible in the science log.

Outside a study, the agent shows the same verdict result, plain-words reading, symbol
map, and added hypotheses directly in the conversation.

![The Science log workbench open beside the Langmuir counterexample conversation, showing Concluded, 1 of 1 evidence checks passed, the study graph from question to supported verdict, and the unvalidated empirical note](plugin-asset://guide/captures/lean-study-log.webp)
*The Science log records the kernel check, the supported conclusion, and what remains outside Lean's deductive scope.*

## Export a proof session

Open the conversation menu (**…**) and choose **Export → Download HTML** to save a
standalone archive of the proof session, including its transcript, Lean artifacts,
Science log, and loaded skills.

![The conversation menu open to Export, showing Transcript is always included, checkboxes for Artifacts and Workspace files, and Download HTML](plugin-asset://guide/captures/lean-export-menu.webp)
*Exporting a Lean proof conversation with its artifacts as a standalone HTML archive.*

![A downloaded Langmuir isotherm HTML session archive opened offline on its Science log tab, showing Conversation and activity, Results, Science log, and Evidence and skills tabs above the concluded Langmuir rate-balance study (1 of 1 targets met) and its study map](plugin-asset://guide/captures/lean-exported-html.webp)
*The exported Langmuir study archive opened offline on its Science log tab, preserving the concluded study map, kernel verdict, and tabs for Conversation, Results, and Evidence.*

## On a phone

Approval prompts, rendered equations, Lean verdicts, and exported session archives fit a
phone screen without clipping.

![The pre-install Lean question at phone width, showing the user-account install note and the four choices](plugin-asset://guide/captures/lean-install-ask-phone.webp)
*The first-time Lean setup question at phone width.*

![The verified Langmuir isotherm verdict and Langmuir.lean attachment at phone width](plugin-asset://guide/captures/lean-verified-verdict-phone.webp)
*A kernel-checked verdict and its Lean artifact at phone width.*

![The zero-desorption counterexample explanation and nonvanishing conditions at phone width](plugin-asset://guide/captures/lean-failed-verdict-phone.webp)
*A refuted statement and counterexample explanation at phone width.*

![The exported Langmuir isotherm HTML archive at phone width, showing the rate-balance derivation, verified coverage formula, and Langmuir.lean](plugin-asset://guide/captures/lean-exported-html-phone.webp)
*The exported Langmuir HTML archive opened offline at phone width.*

## Next steps

- [Connectors](https://clio.iowarp.ai/docs/connectors/): Enable connectors, manage their settings, and bring them into conversations.
- [Choose what CLIO may do](https://clio.iowarp.ai/docs/permissions/): Approve installations, shell commands, and tool calls.
- [Agents and plugins](https://clio.iowarp.ai/docs/agents-and-plugins/): Add or remove plugins in a conversation and inspect what they bring.
