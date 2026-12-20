---
title: "Why copper turns CO₂ into fuel"
description: "A recorded Quantum ESPRESSO study on Cu(100) with CO₂ and its first intermediates, run remotely on the Ares cluster and inspected live in CLIO."
source: https://clio.iowarp.ai/docs/examples/copper-co2/
---

# Why copper turns CO₂ into fuel

A recorded Quantum ESPRESSO study on Cu(100) with CO₂ and its first intermediates, run remotely on the Ares cluster and inspected live in CLIO.

This page follows CLIO's chemistry agent, Alembic, running Quantum ESPRESSO on Cu(100)
with CO₂ on the Ares cluster over [Remote compute](docs/compute/overview.md) (with Ares
configured on the [Compute page](https://clio.iowarp.ai/docs/compute/)). The two screenshots below are from a
real single-point `pw.x` SCF pilot on Ares (Slurm job `33229`, 3-layer 2×2 Cu(100) + CO₂
slab, 20 MPI ranks), followed by the full recorded multi-node relaxation and NEB study.

## Single-point SCF pilot on Ares

For a quick remote sanity check before launching multi-node relaxations, Alembic builds
the 3-layer 2×2 Cu(100) + CO₂ slab (`cu100_co2.xyz` and `cu100_co2.cif`), opens the
structure live in the Burette 3D viewer, downloads PBE PAW pseudopotentials, submits a
real `pw.x` SCF pilot to Ares (`compute` partition, node `ares-comp-10`, 20 MPI ranks),
and downloads `pw.out` into the workspace. The pilot converges in 12 SCF iterations to
`−2658.47774244 Ry` (`−36170.432 eV`, Fermi energy `0.1618 eV`) in `46.02 s` wall time,
and Alembic flags clearly that an unrelaxed single-point pilot is not an adsorption
energy.

![CLIO 50% split view showing the Quantum ESPRESSO Ares pilot results table (Slurm job 33229, -2658.47774244 Ry, 12 SCF iterations) alongside the live Burette 3D viewer of the Cu(100) + CO2 slab](plugin-asset://guide/captures/copper-co2-50.webp)
*Single-point pw.x SCF pilot on Ares (Slurm job 33229, 20 MPI ranks) with the live 3-layer 2×2 Cu(100) + CO₂ slab in Burette.*

![CLIO 100% full-width workbench view of pw.out downloaded from Ares showing Fermi energy 0.1618 eV, converged total energy -2658.47774244 Ry, and 12 SCF iterations](plugin-asset://guide/captures/copper-co2-qe-100.webp)
*Real pw.out downloaded from Ares and read by CLIO at 100% width: 12 SCF iterations, −2658.47774244 Ry, Fermi energy 0.1618 eV.*

## Full recorded study: the request

In the full multi-node study, a person switched a new conversation to **Plan** mode and
sent:

*"Why does copper turn CO2 into fuel? Build a Cu(100) surface with CO2 and the first
intermediates (COOH, CO), pre-relax it with UMA here, then compute the real DFT barrier
for the key step with Quantum ESPRESSO NEB on the Ares cluster. Show me the reaction
path as frames while it runs, with charge density if you can."*

Alembic offered to add chemistry plugins to the conversation. The person chose
**Not now**.

## The answer, then the plan

CLIO answered the question first. Copper holds on to part of the CO it makes, so the CO
can be reduced further, or two carbon intermediates can join into C–C products, instead
of the CO leaving as a gas. The applied voltage drives the reaction. It cited
[Cu(100) single-crystal experiments](https://doi.org/10.1021/acscatal.6b03147).

It then chose the step to compute: cis-\*COOH + \* → \*CO + \*OH. It said the result would
be a barrier for this model, not a reaction rate.

- It built and checked six Cu(100) starting structures, with CO₂, cis-COOH, CO, and CO
  and OH together.
- It found no ready-made force field suited to both the copper slab and the reactive
  molecules on it. So it proposed skipping the UMA pre-relaxation and starting the DFT
  calculation from the checked structures.
- It wrote a package to run Quantum ESPRESSO's `pw.x` and `neb.x` on Ares, with live
  ParaView output.
- Before sizing any production run, it would run pilots on 4, 6 and 8 nodes to measure
  the speed.

The person approved the plan.

## Calculations that would not settle

CLIO started the three pilots, with the starting structure open in ParaView.

Half an hour later the view had not changed, and the person asked:

*"The view still shows the first frame after half an hour and no pilot has logged an
ionic step. How are the pilots really doing?"*

CLIO read Quantum ESPRESSO's own logs. None of the three pilots had finished its first
electronic calculation. The error swung between 118 and 972 Ry instead of falling
toward the 10⁻⁸ Ry target. CLIO proposed ending the pilots and testing gentler charge
mixing on a single fixed geometry. The person agreed:

*"Agreed. End the three pilots and go ahead with that."*

## The fix, and two runs declined

With local Thomas–Fermi mixing and a mixing factor of 0.10, the fixed-geometry test
converged in 76 iterations, to 9.6 × 10⁻⁹ Ry, in 44 min 30 s. The atoms did not move in
that test, so it said nothing about how long a step of a relaxation takes.

CLIO then asked to run two 12-hour relaxations. The person declined them: nothing
measured supported their size. CLIO made a new plan, relaxation pilots on 4, 6 and 8
nodes, 3 hours each, and the person approved it.

## Launch problems

- The first new pilots stopped at once. From the error text, CLIO found it had left out
  the number of MPI processes, and resubmitted.
- All three then failed as MPI started, when Open MPI lost contact with its process on
  one Ares node. The cause was not confirmed. CLIO excluded that node from the jobs
  through Slurm, and checked that Slurm applied the exclusion.
- CLIO then applied the person's earlier "End the three pilots" to the new batch, and
  stopped runs that were healthy. It apologised and asked what to do. The person
  answered:

*"That 'End the three pilots' was about the earlier batch that died at launch. I wanted
these reruns to run to settling. Please resubmit the same three pilots now (4, 6, 8
nodes, 3 h, comp-19 excluded) and keep using the viewer that's up."*

## What the pilots measured

CLIO stopped each pilot itself once three step times after the first agreed within 20%.

| Nodes | Step times | Median | Node-hours per step | Outcome |
| --- | --- | --- | --- | --- |
| 4 | 804, 673, 772 s | 772 s | 0.858 | Settled, three accepted moves |
| 6 | none | none | none | Reached the limit of 160 electronic iterations at about 4 × 10⁻⁸ Ry, before any forces |
| 8 | 919, 771, 1010 s | 919 s | 2.043 | Settled, three accepted moves |

Four nodes were faster than eight and used less than half the node-hours per step.
Over the three moves, the largest force on an atom that was free to move fell from 2.06
to 0.67 eV/Å.

## The production run

CLIO's first production card was a relaxation capped at 8 steps, with a viewer that
would expire partway through. The person declined it: it would stop far from
convergence, and the live view would go dark.

CLIO made a new plan, and the person approved it:

- Relax cis-COOH fully, from the last accepted pilot geometry, with Quantum ESPRESSO's
  usual thresholds (forces below 6 × 10⁻⁴ Ry/bohr, about 0.015 eV/Å) and no step cap.
- From the 4-node speed, about 40 more steps, roughly ten hours before margin. CLIO
  said this was an estimate, not a promise of convergence, and asked for an 18-hour
  limit.
- 4 nodes for Quantum ESPRESSO and 1 node for ParaView in the same job, so the viewer
  starts first and cannot expire before the solver. Up to 90 node-hours in all.

The viewer came up before the solver. CLIO checked that the first frame on the person's
screen matched the last pilot geometry exactly.

| Step | Time | Energy (Ry) | Largest force (eV/Å) |
| --- | --- | --- | --- |
| 1 | 31 min, from a cold start | −14639.39953 | 0.669 |
| 2 | 14 min later | −14639.40046 | 0.555 |
| 3 | 14 min 43 s later | −14639.40161 | 0.486 |

The atoms move by 0.01 to 0.02 Å per step, so the frames look alike at the scale of the
slab. CLIO checked each new frame on the person's screen as it arrived.

## Still running

The relaxation is still running. Next come the relaxed cis-COOH structure, the
\*CO + \*OH endpoint, the barrier calculation with its reaction path as frames, and
charge density if possible.

## What the person did so far

One typed request, then questions and decisions:

1. Asked the question, in Plan mode.
2. Declined the plugin offer.
3. Approved the plan.
4. Asked how the pilots were really doing.
5. Agreed to end them and test the mixing.
6. Declined the two 12-hour relaxations.
7. Approved the measured pilots.
8. Corrected CLIO's mistaken stop.
9. Declined the capped production run.
10. Approved the full relaxation.
