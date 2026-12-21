---
title: "Why copper turns CO₂ into fuel"
description: "A Quantum ESPRESSO DFT and CI-NEB study on Cu(100) with CO₂ and its first intermediates, planned in CLIO, run across Ares compute nodes over relay, and inspected live in Burette."
source: https://clio.iowarp.ai/docs/examples/copper-co2/
---

# Why copper turns CO₂ into fuel

A Quantum ESPRESSO DFT and CI-NEB study on Cu(100) with CO₂ and its first intermediates, planned in CLIO, run across Ares compute nodes over relay, and inspected live in Burette.

This page follows a single conversation where a person asks CLIO to investigate why
copper reduces CO₂ into fuels on Cu(100) using Quantum ESPRESSO 7.4 on the Ares cluster
over [Remote compute](docs/compute/overview.md) (with Ares configured on the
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
- **Key step:** \*COOH + \*H → \*CO + H₂O (splitting into two NEBs only if an
  intermediate \*CO + \*OH + \*H minimum appears).
- **Cell budget:** a 2×2, 3-layer Cu(100) slab (12 copper atoms), with the caveat that
  adsorbates sit 5.1 Å from their periodic images on a vacuum surface.
- **Execution:** run everything on Ares and monitor progress periodically.

The person approved the plan.

## Pilot SCF and 19 DFT relaxations on Ares

CLIO fetched `H.pbe-kjpaw_psl.1.0.0.UPF`, ran a single-node `pw.x` SCF pilot on Ares
(18 SCF iterations, 108 s wall time) to confirm the pseudopotentials and cutoffs
(40/320 Ry), and submitted **19 Quantum ESPRESSO `pw.x` calculations** across Ares
compute nodes: gas-phase references (H₂, H₂O, CO₂, CO), clean Cu(100), CO₂ and COOH
adsorption sites, three CO adsorption sites, \*H adsorption, four initial-state
candidates (`*COOH + *H`), and two final-state candidates (`*CO + H₂O`).

All **19 relaxations converged** (restarting seven that hit Quantum ESPRESSO's 50-step
default `nstep` with `nstep = 300`). Referenced to the clean Cu(100) slab and gas-phase
CO (`E_ads = E(Cu+CO) − E(Cu) − E(CO(g))`), CO binds moderately at all three sites:

| Starting adsorption site | DFT adsorption energy |
| --- | ---: |
| **Bridge** | **−0.865 eV** |
| Hollow | −0.824 eV |
| Atop | −0.808 eV |

For the initial and final states of \*COOH + \*H → \*CO + H₂O, the bridge start state
(−2660.84281 Ry, tied within 0.0005 eV with the top-site start state) and bridge end
state (−2660.86824 Ry) both passed bond-distance checks, giving an exothermic reaction
energy of **−0.346 eV** between the relaxed endpoints.

## 5-node climbing-image NEB on Ares

CLIO built a 7-image IDPP interpolation between the converged endpoints and launched a
**5-node, 100-rank Quantum ESPRESSO `neb.x` CI-NEB** on Ares (`-ni 5`, one node per
moving image, 40G interconnect fabric with Docker bridge interfaces excluded, Broyden
optimizer, climbing image enabled). A background watcher copied each new path and energy
profile from Ares every two minutes and opened the trajectory frames live in Burette.

At iteration 118, the climbing image (frame 4) converged below the 0.05 eV/Å threshold
(**0.044 eV/Å**), with the activation barrier holding steady at **1.020 eV** for more
than 30 iterations (and independently corroborated at 1.04 eV by a parallel `quick-min`
restart):

| Frame | Energy (eV) | Force (eV/Å) | C–O breaking (Å) | O–H forming (Å) | C–Cu (Å) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 (start: \*COOH + \*H) | 0.000 | 0.021 | 1.479 | 3.417 | 2.121 |
| 2 | 0.227 | 0.141 | 1.946 | 2.891 | 1.986 |
| 3 | 0.511 | 0.195 | 2.425 | 2.413 | 1.888 |
| **4 (climbing image, TS)** | **1.020** | **0.044** | **2.749** | **1.701** | **1.880** |
| 5 | −0.241 | 0.076 | 3.035 | 1.002 | 1.870 |
| 6 | −0.457 | 0.047 | 3.204 | 0.977 | 1.914 |
| 7 (end: \*CO + H₂O) | −0.346 | 0.014 | 3.258 | 0.972 | 1.940 |

The path proceeds in a single concerted step without an intermediate \*CO + \*OH + \*H
minimum: C–O stretches smoothly from 1.479 Å to 3.258 Å while O–H closes from 3.417 Å
to 0.972 Å and C–Cu tightens from 2.121 Å to 1.880 Å at the saddle point. CLIO also
flagged two caveats: frames 2, 3 and 5 remained above 0.05 eV/Å (max 0.195 eV/Å on
frame 3), and frame 6 sat 0.11 eV below frame 7 in a more favorable water orientation.
CLIO re-relaxed frame 6 separately on Ares (job 33456, converged in 53 BFGS steps to
−2660.8785527542 Ry), placing the final \*CO + H₂O end state **−0.486 eV** below the
start state (reverse barrier **1.51 eV**, water binding next to CO **0.20 eV**, with CO
on a bridge site at C–Cu 1.92 / 2.00 Å and C–O 1.18 Å, and water flat with O 2.35 Å
from the nearest Cu) without changing the 1.02 eV forward barrier.

![CLIO 50% split view showing the final Cu(100) CO2 DFT study summary (1.020 eV transition state at frame 4 of 7, −0.486 eV re-relaxed end state, 1.51 eV reverse barrier) beside the dark-theme Burette 3D viewer displaying frame 4 of 7](plugin-asset://guide/captures/copper-co2-50.webp)
*50% split view: CLIO's final study summary (1.02 eV barrier, −0.486 eV re-relaxed end state) beside the dark-theme Burette viewer open to frame 4 of 7 (the climbing-image transition state).*

![CLIO 100% full-width maximized dark-theme Burette 3D viewer displaying the 7-frame CI-NEB reaction path on Cu(100) paused at frame 4 of 7 (the transition state) with dark playback and toolbar controls](plugin-asset://guide/captures/copper-co2-qe-100.webp)
*Maximized Burette 3D view of the 7-frame CI-NEB reaction path (`path_it118.xyz`) paused at frame 4 of 7, highlighting the breaking C–O and forming O–H bonds above the Cu(100) slab.*

## Transition-state charge density and free-energy ladder

After accepting the iteration-118 transition state, CLIO ran Quantum ESPRESSO `pp.x` on
Ares for the transition-state total electron density (`ts_rho.cube`) and the
adsorbate–slab density difference (`ts_delta_rho.cube`, Cu₁₂ slab vs. the five adsorbate
atoms):

- **Electron conservation:** the full system integrates to **150.0000 e** at the start,
  transition and end states (132.0000 e for Cu₁₂ + 18.0000 e for C, O, O, H, H), and the
  density difference integrates to 6×10⁻⁶ e (range +0.155 to −0.097 e/bohr³).
- **Bonding redistribution:** charge accumulates along the forming O–H bond and shifts
  into C–Cu as C–O cleaves, with a net +0.06 e gain in the adsorbate region (14.7–16.4 Å)
  relative to the region just above the copper surface (13–14 Å).

Combining the converged DFT energies with computational hydrogen electrode (CHE)
free-energy corrections at 0 V vs. RHE:

| Step | ΔE (eV) | ΔG (eV) |
| --- | ---: | ---: |
| CO₂ → \*CO₂ | +0.03 | — |
| CO₂ + (H⁺ + e⁻) → \*COOH | +0.27 | **+1.07** |
| \*COOH + (H⁺ + e⁻) → \*CO + H₂O | −0.39 | −0.77 |
| \*CO → CO(g) | +0.86 | +0.31 (−0.20 with PBE gas-phase CO correction) |

In this vacuum 2×2 Cu(100) model, forming \*COOH is the uphill bottleneck, converting
\*COOH to \*CO + H₂O is thermodynamically downhill once the 1.02 eV thermal barrier is
crossed, and \*CO remains bound moderately (~0.86 eV) rather than desorbing immediately
or poisoning the surface—consistent with copper's ability to reduce CO further into
hydrocarbons and alcohols.
