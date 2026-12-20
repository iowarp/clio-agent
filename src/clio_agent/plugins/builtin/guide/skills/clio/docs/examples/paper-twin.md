---
title: "Build a paper twin"
description: "Turn a scientific paper into an interactive reproducibility companion with declared checks, live simulations and a shareable Science log."
source: https://clio.iowarp.ai/docs/examples/paper-twin/
---

# Build a paper twin

Turn a scientific paper into an interactive reproducibility companion with declared checks, live simulations and a shareable Science log.

A paper twin is a reproducibility companion built from a paper's stated methods and
inputs. Rather than writing code to match the paper's numbers after reading them, the
**CLIO Science** agent with the **paper-twin** plugin separates reading the claims from
reading the methods, declares every check in the [Science log](docs/science-log.md)
before computing toward it, and opens a [marimo](https://clio.iowarp.ai/docs/apps/) companion where you can
explore what follows, what was unstated, and what could not be reproduced.

This page walks through two recorded sessions started from plain requests:

- an engineering systems paper on a 1.6-Tbps linear-drive optical interface
  (`doi:10.1364/OE.555476`);
- a dynamical-systems paper on reaction-diffusion patterns in the Gray–Scott model
  (`arXiv:patt-sol/9304003`).

You can open both exported conversations at the bottom of the page and trace every
recomputed quantity back to its check, observation, and tool call.

## What to bring

- A working [CLIO installation](docs/install.md) and [model connection](docs/connect-a-model.md).
  Both recorded runs used GitHub Copilot (`gpt-6.2-sol`) on Windows.
- A conversation started with the **CLIO Science** agent and the **paper-twin** plugin
  added from the marketplace.
- A PDF in the workspace or an open identifier (an arXiv ID or DOI) that CLIO can fetch.

## The requests

Each session started with one plain sentence naming the paper, with no tools, scripts,
or checks specified:

```text
Build a twin of this paper: @paper-a.pdf (doi:10.1364/OE.555476)
```

```text
Build a twin of this paper: arXiv:patt-sol/9304003
```

When a paper states no experimental uncertainty on its headline figures, the agent asks
once how close a recomputed value must be to count (for example, matching the paper's
printed rounding). Your answer becomes the recorded basis of those checks.

## How a paper twin runs

1. **Separate readers inspect claims and methods.** Read-only helper agents extract the
   paper's quantitative claims and its equations, parameters, and licence terms without
   leaking target numbers into the rebuild scripts.
2. **Checks are declared before computation.** Every testable claim is logged in the
   Science log as an `evidence` check before the first script computes toward it, so no
   check is retrofitted to a known output.
3. **Simulations and calculations write structured results.** Fast algebraic and
   phase-diagram checks finish immediately; longer PDE runs execute as background tasks
   writing into `results/` while the twin is already open, so panels update as runs
   land without reloading the page.
4. **Five views separate what holds from what was assumed.** Every twin opens with
   **Paper twin**, **Validation**, **Assumptions**, **Findings**, and **Guide**.

## Example 1: 1.6-Tbps optical interface

On `doi:10.1364/OE.555476` (de Valicourt et al., *Optics Express* 33(7), 2025), the
agent logged 22 evidence checks before running `rebuild.py`. From 16 lanes at
106.25 Gb/s across a 6.9 mm die edge, it recomputed the single-row edge density as
**246.38 Gb/s/mm** beside the paper's rounded **246 Gb/s/mm**, module energy efficiency
as **3.941 pJ/bit** beside **3.9 pJ/bit**, and the annual growth rates implied by
Figure 1's two-year multipliers (**73.2 %/yr** for a 3× two-year factor, beside the
text's rounded "~75 %").

![Two-column Gray-Scott reaction-diffusion Paper Twin in 50% split view beside the CLIO conversation](plugin-asset://guide/captures/papers-twin-50.webp)
*A Gray-Scott reaction-diffusion Paper Twin rendered in 50% split view beside the conversation, with MathML PDEs and 128x128 simulation figures.*

![Gray-Scott reaction-diffusion Paper Twin maximized to 100% canvas width showing two-column layout, equations, and figures](plugin-asset://guide/captures/papers-twin-100.webp)
*Maximized 100% manuscript view for inspecting equations, regime figures, and parameter tables.*

![Inline S1 comment badge and editor attached to a highlighted passage on the Gray-Scott Paper Twin](plugin-asset://guide/captures/comments-paper-region-50.webp)
*Mark a passage or figure region directly on the Paper Twin (S1 sits cleanly in the margin) to request a targeted revision.*

![Optical interface paper twin app showing scenario controls on the left and a table comparing what the paper reports against recomputed baseline values](plugin-asset://guide/captures/paper-twin-optics-twin.webp)
*The optical interface twin's main view: reported values beside recomputed baseline figures, with scenario controls kept separate from baseline validation.*

Every figure, table, and headline claim is accounted for in **Validation**: testable
derivations link to their Science log check, observation, and tool call IDs, while
laboratory measurements without deposited raw waveforms (BER curves, eye diagrams, fiber
coupling sweeps) are listed explicitly under **Reported only / quoted**. Because the PDF
carries Optica's Open Access Publishing Agreement rather than CC BY, the twin cites the
paper and agreement without reproducing its figures.

![Optical interface paper twin Validation view listing 22 baseline validation checks with check IDs, observation IDs, tool call references and statements, above Reported only / quoted items](plugin-asset://guide/captures/paper-twin-optics-validation.webp)
*Validation separates recomputed claims (each linked to its check and call IDs) from measured results that can only be quoted without raw instrument data.*

## Example 2: Gray–Scott reaction-diffusion patterns

On `arXiv:patt-sol/9304003` (Pearson, *Science* 261, 1993), the paper specifies the
256 × 256 periodic grid, diffusion coefficients, forward-Euler step, and seeded centre
perturbation, and makes quantitative claims about uniform kinetics (Figure 1), front
propagation speed, and a positive largest Lyapunov exponent at *F* = 0.02, *k* = 0.059.

The agent opened the marimo companion while background simulations were still writing to
`results/`, recomputed the saddle-node and Hopf curves to the double-zero point
*F* = *k* = 0.0625 (recording the supplied normal-form derivation under **Assumptions**),
measured the front speed (**1.57 × 10⁻⁴** space units per step, within the band around
the paper's ~10⁻⁴), and ran a 20-trajectory perturbation ensemble at 10⁻¹² after burn-in
(**1.85 × 10⁻³** vs the paper's **1.5 × 10⁻³**). Named Greek-letter patterns from Figure 2
whose exact (*F*, *k*) pairs are not given in the text are listed under **Assumptions** as
`not stated` rather than guessed.

![Complex Patterns in a Simple System Validation tab showing 28 checks including double-zero coordinates, Lyapunov exponent, front speed and solver checks, plus unvalidated and quoted results](plugin-asset://guide/captures/paper-twin-gray-scott-validation.webp)
*Validation on the Gray–Scott paper: analytical kinetics, front speed and 20-run Lyapunov ensemble checks, with unvalidated gallery claims listed plainly below.*

Sidebar sliders for *F* and *k* are gated behind **Run selected simulation** for a fast
64 × 64 preview and offer a 200,000-step 256 × 256 run as a background task rather than
launching a heavy solver on every slider move.

### Revise a figure by pointing at it

Because the twin runs live inside CLIO's workbench, you can mark a region directly on a
computed chart and ask for a change in plain words. Selecting Figure 1 and commenting
`use a log axis here` updated `twin.py` so the vertical feed-rate axis switched to a
base-10 logarithmic scale in place, without reloading the app or altering the validation
records.

![CLIO workbench with the Gray-Scott twin open on the right, region S1 drawn around Figure 1 Uniform kinetics, and Add 1 mark to message ready](plugin-asset://guide/captures/paper-twin-gray-scott-region-comment.webp)
*Marking Figure 1 in the workbench to attach a region comment directly to the conversation.*

![CLIO conversation and Gray-Scott twin after the region comment: Figure 1 now plots Feed rate F on a base-10 log scale, and a follow-up asks to see the code behind it](plugin-asset://guide/captures/paper-twin-gray-scott-log-axis.webp)
*After commenting 'use a log axis here', Figure 1 updates live under marimo --watch while keeping the underlying data and checks unchanged.*

## Inspect the Science log

Opening the **Science log** tab shows the study's question, hypotheses, experiments,
checks, and conclusion. If a parameter is later fitted to match a reported number—as was
tested in a follow-up at the end of the Gray–Scott session—CLIO requires human
confirmation to supersede the evidence check with an `objective` check, marks the row
`used to fit` in **Validation**, and records the change visibly on the study graph.

![Science log tab of the exported Gray-Scott session showing Concluded, 1 of 1 targets met, 26 of 27 evidence checks passed, and the study graph including a human-approved check change](plugin-asset://guide/captures/paper-twin-gray-scott-science-log.webp)
*The Gray–Scott study in the Science log, opened from the exported HTML review.*

## Share without republishing licensed content

During a session, reader and extraction tools copy passages from the source PDF into tool
results and render pages so a vision model can inspect equations, tables, and diagrams.
Neither paper's licence permits republishing the full text or full-page renders inside a
public transcript.

When exporting from the conversation menu (**⋯ → Export**), check **Omit attached
document content** before choosing **Download HTML**. The export menu shows the count of
omitted passages and images per document, and CLIO replaces every copied passage and
rendered page from a read source document with a short placeholder naming the document
and page (`Passage from paper-a.pdf, p. 3, omitted`), while keeping the agent's own
short quotes and citations, tool calls, Science log, and screenshots of your own apps
and charts untouched.

![Conversation menu open on Export with Omit attached document content checked, per-document omitted passage and image counts shown, and Download HTML ready](plugin-asset://guide/captures/paper-twin-export-omit-document-images.webp)
*Checking Omit attached document content lists the omitted passages and images per document and replaces them with placeholders so the untouched HTML export can be shared safely.*

## Open the sessions

Both files below are untouched CLIO HTML exports produced with **Omit attached document
content** checked. Opening them runs locally in your browser without contacting any
server.

- [Open the optical interface twin session](https://clio.iowarp.ai/conversations/papers/optics-interface/): The recorded Optics Express 1.6-Tbps session: blind reading passes, 22 pre-declared checks, marimo twin, WebAssembly export and Science log. 26 MB.

- [Open the Gray–Scott twin session](https://clio.iowarp.ai/conversations/papers/gray-scott/): The recorded reaction-diffusion session: background PDE runs, kinetics and Lyapunov checks, region-comment edit, fit-supersede check and Science log. 43 MB.

## What these recordings show

- **Plain initial requests.** Both twins started from `"Build a twin of this paper"`
  plus the paper's identifier, so the Decomposition, check declarations, rebuild scripts,
  and five-view marimo apps reflect the agent's own choices under the **paper-twin**
  skills.
- **Follow-up probes in the same sessions.** The optical interface export includes the
  follow-up request to export the twin as a standalone WebAssembly folder. The
  Gray–Scott export includes the region-comment axis edit (`use a log axis here`) and a
  tool-directed follow-up demonstrating what happens when an unstated threshold is fitted
  to a reported number (superseding an evidence check into an objective check).
- **Document passage and page placeholders.** Tool outputs that extracted raw PDF text
  carry `Passage from …, p. N, omitted` placeholders and `View image` calls on rendered
  document pages show `Document image omitted` placeholders; short citations, marimo app
  captures, and region-comment crops remain intact.

> **Note**
>
> The **paper-twin** plugin also includes an **audit-paper** skill for checking a single
> paper or a folder of papers ("Check this paper for errors") across mathematics,
> internal consistency, deposited data, and bibliography without building a simulation
> companion.

## Related

- [Science log](docs/science-log.md)
- [Apps in a conversation](https://clio.iowarp.ai/docs/apps/)
- [Comment on results](docs/comments.md)
- [Save and share your work](docs/sessions.md#export-the-conversation)
