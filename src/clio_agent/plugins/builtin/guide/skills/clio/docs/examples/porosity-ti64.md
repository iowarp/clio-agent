---
title: "Measuring porosity in a Ti-6Al-4V micro-CT scan"
description: "A micro-CT porosity investigation on a Ti-6Al-4V titanium sample run from a laptop to the Ares cluster over relay, tracked in CLIO's Science log with overturned claims, failed checks, and an active full-volume run."
source: https://clio.iowarp.ai/docs/examples/porosity-ti64/
---

# Measuring porosity in a Ti-6Al-4V micro-CT scan

A micro-CT porosity investigation on a Ti-6Al-4V titanium sample run from a laptop to the Ares cluster over relay, tracked in CLIO's Science log with overturned claims, failed checks, and an active full-volume run.

:::note[Study in progress — draft showcase]
This page was drafted while the full 934-slice scan (Ares job 33603) was still running.
Once the job finishes, the five final acceptance checks run, and CLIO writes the study
report and opens the accepted label volume in 3D Slicer, this page will be updated with
the final result.
:::

## The question, and where the answer stands

A scientist opened a CLIO session and asked:

*"hey, how much porosity is in this titanium sample? the CT scan is on Ares in
`/mnt/common/jcernudagarcia/clio-stage-2/data/utah/0-RawImages_VerticalHighRes`"*

There is **no validated final porosity number yet**. CLIO's first full-volume pass gave
**1.28% by volume**, but its own sensitivity check overturned that figure: a small shift
in the grey-level threshold moved the estimate from **0.80% to 1.97%**, well outside the
one-third stability tolerance set before the run. Closer inspection showed that CT grain
speckle and near-surface partial volume effects accounted for most of what the global
threshold called pores.

CLIO is now running a 934-slice boundary-guarded analysis on an exclusive 20-core Ares
node (job 33603). Five acceptance checks and the final report (`report.md`) remain open
until that run finishes.

## Inspecting the scan and scaling up on Ares

Working from the scientist's laptop to Ares over [Remote compute](docs/compute/overview.md),
CLIO first checked the raw volume: 934 16-bit TIFF slices at an isotropic 5.03 µm voxel
spacing. Because the specimen crosses three faces of the scan box, the stack is a zoomed
crop of a larger printed Ti-6Al-4V part rather than a whole-part scan, so any porosity
estimate applies only to the imaged interior.

Instead of launching a blind batch job across nearly a billion voxels, CLIO sized each
stage with a pilot first: a central 48-slice pilot to check air and metal grey levels and
synthetic controls, then a 64-plane, 20-core timing pilot after single-core runs averaged
roughly 17 seconds per slice. When an 8-node submission queued behind busy nodes on Ares,
the scientist had CLIO cancel it and start a single exclusive 20-core node (job 33603,
six-hour cap), which passed its pinning, memory, and storage readback checks before
processing the full stack.

![CLIO at 50% split view showing Ares job 33603 running on the left and the Science log Findings tab with five open acceptance checks on the right](plugin-asset://guide/captures/porosity-ti64-findings-50.webp)
*Left: CLIO tracking the active 20-core Ares run and stating plainly that no validated porosity result exists yet. Right: the Science log Findings tab listing the five open acceptance checks.*

## How the study unfolded

Every claim CLIO tested — including the ones that failed — stayed visible in the
[Science log](docs/science-log.md).

### A fast global threshold that failed its own check

The first claim was straightforward: a midpoint threshold between the air and titanium
peaks should separate closed pores from solid metal. On all 934 slices that gave **1.28%
closed porosity** (about 1.03 mm³ of void inside 80.5 mm³ of metal), and an independent 3D
Slicer readback reproduced the exact voxel count.

Before accepting the result, CLIO perturbed the threshold slightly up and down and
switched between 6-neighbor and 26-neighbor connectivity:

| Variant | Apparent closed porosity |
| --- | ---: |
| Lower threshold | **0.80%** |
| Nominal global threshold | **1.28%** |
| Upper threshold | **1.97%** |
| 26-neighbor connectivity | **1.03%** |

Because both threshold shifts moved the answer by more than a third, the global-threshold
claim was refuted and demoted to a low-confidence, provisional baseline (with 0.80%–1.97%
as a sensitivity range, not a confidence interval).

### Grain speckle, zoomed pore crops, and local darkness

Looking at Slice 468, the scientist spotted CT grain speckle that could fool a global
threshold. CLIO generated four zoomed pore review sheets — showing plain greyscale
patches beside outlines, neighboring slices, and axial locators — and compared dark
clusters against bright-speckle controls at the same distance from the specimen surface.

In the near-surface band, the global mask labeled roughly 4.2% of voxels as voids,
whereas local dark clusters accounted for only about 0.01% (and every one of them already
sat inside the global mask, refuting the claim that a local filter would uncover pores
the global threshold had missed). Dark clusters beat bright-speckle controls across the
height of the sample, but too few voxels survived the strict holdout to settle the true
physical pore fraction.

![CLIO at 50% split view showing the CT pore review sheet crops-02.png opened in the Files viewer beside the conversation](plugin-asset://guide/captures/porosity-ti64-crops-50.webp)
*Pore review sheet 2/4 (followup/production/crops-02.png) opened in the workbench: zoomed patches showing plain greyscale, outlines, neighboring slices, and axial locators.*

![Science log Map view maximized to 100% showing how refuted and replaced claims fed into the narrowed conclusion](plugin-asset://guide/captures/porosity-ti64-map-100.webp)
*The Science log Map view showing how refuted and replaced claims fed into the narrowed conclusion rather than disappearing from the record.*

### Wall-tracking recipes that were overturned, and a blocked early stop

Because surface-connected notches and near-wall blur drove most of the disagreement, CLIO
reframed the study around the specimen's real walls — two straight flanks, a curved free
surface, and a guarded interior away from the scan boundaries — and tested a series of
wall-tracking and profile-scoring recipes against fixed native slices and synthetic
controls with real CT texture.

Ten ideas were refuted along the way: raw corridor tracking accepted zero corridors,
single-core runs timed out, geometry-only passes fell short of the control budget on the
flanks, and multi-plane and multi-ray pooling recipes failed to separate real wall
profiles from competing artifacts. When the agent tried to close the study early, CLIO's
check gate blocked the stop because 13 declared checks were still open.

## What has to pass before an answer is released

The Science log **Checks** view tracks every check across all 112 runs. For the active
full-volume run, five acceptance checks must pass before CLIO can release a validated
closed-pore count and volume fraction:

1. Geometry identity and independent full-slice readback match the locked workflow and
   acquisition metadata.
2. Measured pilot and full-run timings, core pinning, and resource guards are recorded.
3. Reference and control regions replay cleanly before residuals are scored, with
   separate exposure, height, and size gates.
4. Independent 26-neighbor topology and volume readback reproduce the reported pore
   counts, volume fractions, and wall-depth sensitivity.
5. The accepted label volume and 3D Slicer scene round-trip in exact native coordinates
   alongside the linked study report (`report.md`).

![Science log Checks matrix maximized to 100% showing five pending checks for the active full-volume run alongside passed and failed checks from earlier phases](plugin-asset://guide/captures/porosity-ti64-checks-100.webp)
*The Science log Checks matrix: five acceptance checks remain pending while job 33603 runs, above the recorded Passed and Failed checks from earlier phases.*
