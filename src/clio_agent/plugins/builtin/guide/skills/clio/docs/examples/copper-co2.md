---
title: "Why copper turns CO₂ into fuel"
description: "A recorded conversation, still running. A Cu(100) surface with CO₂ and its first intermediates, relaxed with Quantum ESPRESSO on Ares and shown live in CLIO, on the way to a reaction barrier."
source: https://clio.iowarp.ai/docs/examples/copper-co2/
---

# Why copper turns CO₂ into fuel

A recorded conversation, still running. A Cu(100) surface with CO₂ and its first intermediates, relaxed with Quantum ESPRESSO on Ares and shown live in CLIO, on the way to a reaction barrier.

:::note[Captures needed]
This conversation is still running. Still to add:

- the final relaxed cis-COOH frame;
- the \*CO + \*OH endpoint;
- the reaction path frames from the barrier calculation;
- charge density, if the run produces it;
- CLIO's closing summary.

When the page leaves draft, add its card to the worked examples index and the sidebar.
:::

This page follows one conversation with CLIO's chemistry agent, Alembic. A person asked
why copper turns CO₂ into fuel, and asked CLIO to compute the barrier for the key step
with Quantum ESPRESSO on the Ares cluster, showing the atoms live as the calculation
ran. They typed one request. Everything else was a question, a click or a decision, and
this page shows each one, including the calculations that would not settle and the runs
the person declined.

CLIO reached Ares through [relay](docs/relay/index.md), with Ares added on the
[Compute page](docs/compute.md). ParaView drew the atoms on Ares and streamed the picture
into CLIO.

## The request

The person switched a new conversation to **Plan** mode and sent:

*"Why does copper turn CO2 into fuel? Build a Cu(100) surface with CO2 and the first
intermediates (COOH, CO), pre-relax it with UMA here, then compute the real DFT barrier
for the key step with Quantum ESPRESSO NEB on the Ares cluster. Show me the reaction
path as frames while it runs, with charge density if you can."*

![A new CLIO conversation with the copper request typed in the message box](plugin-asset://guide/captures/prompt.webp)
*The request, before it was sent.*

Alembic offered to add chemistry plugins to the conversation. The person chose
**Not now**.

![The sent request in Plan mode, with Alembic's card offering chemistry plugins and the person's Not now](plugin-asset://guide/captures/plugin-offer.webp)
*Sent in Plan mode. The person declined the plugin offer.*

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

![The cis-COOH starting structure on the Cu(100) slab, shown in CLIO](plugin-asset://guide/captures/starting-structure.webp)
*The starting structure, as first shown in CLIO.*

## Calculations that would not settle

CLIO started the three pilots, with the starting structure open in ParaView.

![ParaView in CLIO showing the starting structure while the pilots run](plugin-asset://guide/captures/pilots-frame-zero.webp)
*The pilots running. The view shows the starting structure.*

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

![CLIO's apology and question after stopping the pilots, with the person's answer below it](plugin-asset://guide/captures/mistaken-stop.webp)
*CLIO asks after its mistaken stop, and the person answers.*

## What the pilots measured

CLIO stopped each pilot itself once three step times after the first agreed within 20%.

| Nodes | Step times | Median | Node-hours per step | Outcome |
| --- | --- | --- | --- | --- |
| 4 | 804, 673, 772 s | 772 s | 0.858 | Settled, three accepted moves |
| 6 | none | none | none | Reached the limit of 160 electronic iterations at about 4 × 10⁻⁸ Ry, before any forces |
| 8 | 919, 771, 1010 s | 919 s | 2.043 | Settled, three accepted moves |

![CLIO's comparison table of the 4-, 6- and 8-node pilots](plugin-asset://guide/captures/pilot-comparison.webp)
*CLIO's comparison of the three pilots.*

Four nodes were faster than eight and used less than half the node-hours per step.
Over the three moves, the largest force on an atom that was free to move fell from 2.06
to 0.67 eV/Å.

![A frame from the 8-node pilot: the copper slab with the adsorbate, atoms coloured by atomic number](plugin-asset://guide/captures/pilot-frame.webp)
*An accepted geometry from the 8-node pilot, coloured by atomic number.*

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

![The production job card: Quantum ESPRESSO on 4 Ares nodes and a ParaView server on 1](plugin-asset://guide/captures/production-card.webp)
*The production job: Quantum ESPRESSO on 4 nodes, ParaView on 1.*

The viewer came up before the solver. CLIO checked that the first frame on the person's
screen matched the last pilot geometry exactly.

![ParaView in CLIO showing the starting frame of the production relaxation](plugin-asset://guide/captures/production-start.webp)
*What CLIO saw in the person's view as production started.*

| Step | Time | Energy (Ry) | Largest force (eV/Å) |
| --- | --- | --- | --- |
| 1 | 31 min, from a cold start | −14639.39953 | 0.669 |
| 2 | 14 min later | −14639.40046 | 0.555 |
| 3 | 14 min 43 s later | −14639.40161 | 0.486 |

![ParaView in CLIO showing the production relaxation after its third step](plugin-asset://guide/captures/production-step3.webp)
*The relaxation after its third step.*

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
