---
title: "Why copper turns CO₂ into fuel"
description: "A Quantum ESPRESSO study on Cu(100) with CO₂ and its first intermediates, planned in CLIO, launched across Ares compute nodes over relay, and inspected live in Burette."
source: https://clio.iowarp.ai/docs/examples/copper-co2/
---

# Why copper turns CO₂ into fuel

A Quantum ESPRESSO study on Cu(100) with CO₂ and its first intermediates, planned in CLIO, launched across Ares compute nodes over relay, and inspected live in Burette.

This page follows a single conversation where a person asks CLIO to investigate why
copper reduces CO₂ into fuels on Cu(100) using Quantum ESPRESSO on the Ares cluster over
[Remote compute](docs/compute/overview.md) (with Ares configured on the
[Compute page](https://clio.iowarp.ai/docs/compute/)) and the Burette 3D molecular viewer.

## The request, in Plan mode

The person opened a new session in **Plan** mode and typed:

*"Why does copper turn CO2 into fuel? Build a Cu(100) surface with CO2 and the first
intermediates (COOH, CO), pre-relax it with UMA here, then compute the real DFT barrier
for the key step with Quantum ESPRESSO NEB on the Ares cluster. Show me the reaction
path as frames while it runs, with charge density if you can."*

Before touching the cluster, CLIO inspected Ares over the relay. It found an existing
Quantum ESPRESSO 7.4 Spack build (`pw.x`, `neb.x`, `pp.x`), verified the PBE PAW
pseudopotentials for Cu, C and O, noticed that no hydrogen pseudopotential was staged
yet (required for COOH, \*H and H₂O), and checked idle compute nodes.

CLIO then paused with four choices that shape the study:

- **UMA pre-relaxation:** the gated UMA weights were not available on the machine, so
  the person chose to skip UMA and relax directly with DFT.
- **Key step:** \*COOH + \*H → \*CO + H₂O (splitting into two NEBs if an intermediate
  \*CO + \*OH + \*H minimum appears).
- **Cell budget:** a 2×2, 3-layer Cu(100) slab (12 copper atoms), with the caveat that
  adsorbates sit 5.1 Å from their periodic images on a crowded vacuum surface.
- **Execution:** run everything on Ares and monitor progress periodically.

The person approved the plan.

## Pilot SCF and 19 parallel DFT calculations on Ares

CLIO fetched `H.pbe-kjpaw_psl.1.0.0.UPF`, ran a single-node `pw.x` SCF pilot on Ares
(18 SCF iterations, 108 s wall time) to confirm the pseudopotentials and cutoffs
(40/320 Ry), and submitted **19 Quantum ESPRESSO `pw.x` calculations** across Ares
compute nodes: gas-phase references (H₂, H₂O, CO₂, CO), clean Cu(100), CO₂ and COOH
adsorption sites, three CO adsorption sites, \*H adsorption, four initial-state
candidates (`*COOH + *H`), and two final-state candidates (`*CO + H₂O`). It then armed
an automated monitoring schedule to check Slurm and `pw.out` convergence.

At roughly 35 minutes elapsed, **10 of the 19 calculations had converged** and 9 were
still relaxing with no errors:

| Calculation | Converged | Running |
| --- | ---: | ---: |
| Clean Cu(100) | 1 | 0 |
| CO₂ adsorption | 0 | 2 |
| COOH adsorption | 0 | 2 |
| CO adsorption | 3 | 0 |
| H adsorption | 1 | 0 |
| Reaction initial states | 0 | 4 |
| Reaction final states | 1 | 1 |
| Gas-phase references | 4 | 0 |
| **Total** | **10** | **9** |

## What the DFT results show so far

All three CO adsorption calculations converged. Referenced to the clean Cu(100) slab and
gas-phase CO (`E_ads = E(Cu+CO) − E(Cu) − E(CO(g))`):

| Starting adsorption site | DFT adsorption energy |
| --- | ---: |
| **Bridge** | **−0.865 eV** |
| Hollow | −0.824 eV |
| Atop | −0.808 eV |

The favorable binding is consistent with copper's catalytic role: CO stays bound to the
surface long enough for further hydrogenation or C–C coupling, though the 0.06 eV spread
across sites is too small to declare a definitive site preference without tighter
convergence checks.

Meanwhile, CLIO extracted the latest intermediate DFT geometries from Ares, centered the
adsorbates across periodic boundaries, and opened all four COOH and CO₂ snapshots live in
the **Burette** 3D viewer:

| Structure (relaxing snapshot) | Atoms | Nearest C–Cu | O–C–O angle |
| --- | ---: | ---: | ---: |
| COOH — atop | 16 | 1.990 Å | 121.3° |
| COOH — bridge | 16 | 2.140 Å | 119.7° |
| CO₂ — initially linear | 15 | 3.810 Å | 179.7° |
| CO₂ — initially bent | 15 | 3.223 Å | 178.3° |

Even before full convergence, the trajectories separate physically: the initially bent
CO₂ molecule straightened to 178.3° and drifted away from the neutral vacuum surface,
whereas COOH stayed chemisorbed near 2.0–2.1 Å.

![CLIO 50% split view showing the Cu(100) CO2 reduction conversation (10 of 19 Ares Quantum ESPRESSO calculations converged, COOH + H to CO + H2O next) beside the dark-theme Burette 3D viewer of the relaxing COOH bridge slab](plugin-asset://guide/captures/copper-co2-50.webp)
*50% split view: CLIO tracks the 19 Ares Quantum ESPRESSO calculations and opens the live COOH bridge DFT snapshot in Burette's dark-theme Mol* canvas.*

![CLIO 100% full-width maximized dark-theme Burette 3D viewer displaying the 3-layer 2x2 Cu(100) slab with chemisorbed COOH at the bridge site](plugin-asset://guide/captures/copper-co2-qe-100.webp)
*Maximized Burette 3D view of the relaxing Cu(100) + COOH bridge snapshot pulled directly from Ares.*

## Next: the climbing-image NEB barrier

Because five of the six reaction-endpoint candidates were still relaxing when these
snapshots were captured, CLIO explicitly refused to report an activation barrier early.
Once the initial and final states converge and pass bond-distance checks, its scheduled
monitor builds the 7-image IDPP interpolation and submits the climbing-image `neb.x` job
on Ares for \*COOH + \*H → \*CO + H₂O.
