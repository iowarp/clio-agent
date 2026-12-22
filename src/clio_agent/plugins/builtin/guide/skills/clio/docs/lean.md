---
title: "Prove mathematics with Lean"
description: "State and prove mathematical claims in Lean 4 with Mathlib on your computer, check finished theorems with the Lean kernel, and record verdicts in a study."
source: https://clio.iowarp.ai/docs/lean/
---

# Prove mathematics with Lean

State and prove mathematical claims in Lean 4 with Mathlib on your computer, check finished theorems with the Lean kernel, and record verdicts in a study.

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

   ![CLIO 50% split view showing CLIO installing elan and Lean 4, proving SumSquares.lean, and verifying zero sorrys](plugin-asset://guide/captures/lean-proof-50.webp)
*CLIO installs Lean 4 automatically and verifies the proof in SumSquares.lean.*

2. Add the **Lean** plugin (`lean`) to a conversation from **Add plugin** in the
   **Agent** tab — or just ask CLIO to state or prove a theorem, and choose **Add** when
   the agent offers the connector and plugin.

   ![CLIO 100% full-width workbench view of SumSquares.lean with both verified summation theorems](plugin-asset://guide/captures/lean-proof-100.webp)
*Full-width view of the verified Lean 4 proof file.*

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

   

2. **Per-project toolchains.** When you approve installation, CLIO runs `elan`'s
   installer with `--default-toolchain none`, so no global version overrides your
   projects and each project's `lean-toolchain` file selects its own Lean version. One
   installation serves every conversation. Before running setup and proof steps in plan
   mode, CLIO shows the plan and its objective kernel-check checklist for your approval.

   

3. **Workspace project and prebuilt Mathlib.** For a new workspace project in
   `<workspace>/lean/`, CLIO initializes a Mathlib project (`Proofs`) inside `lean/` with
   `lake +leanprover-community/mathlib4:lean-toolchain init Proofs math`, then runs
   `lake exe cache get` and `lake build` in a background task, telling you while it runs
   and waiting for it to finish. Fetching the cache downloads Mathlib prebuilt rather than
   compiling it from source. Later conversations reuse the installed toolchain and built
   project without fetching again.

   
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

## Export a proof session

Open the conversation menu (**…**) and choose **Export → Download HTML** to save a
standalone archive of the proof session, including its transcript, Lean artifacts,
Science log, and loaded skills.

## On a phone

Approval prompts, rendered equations, Lean verdicts, and exported session archives fit a
phone screen without clipping.

## Next steps

- [Connectors](https://clio.iowarp.ai/docs/connectors/): Enable connectors, manage their settings, and bring them into conversations.
- [Choose what CLIO may do](https://clio.iowarp.ai/docs/permissions/): Approve installations, shell commands, and tool calls.
- [Agents and plugins](https://clio.iowarp.ai/docs/agents-and-plugins/): Add or remove plugins in a conversation and inspect what they bring.
