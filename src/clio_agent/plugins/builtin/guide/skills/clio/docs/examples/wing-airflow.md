---
title: "From a CAD sketch to live airflow on Ares"
description: "A recorded conversation. A NACA 0012 wing modelled in CadQuery, then an Xcompact3d simulation of the air flowing past it on four Ares nodes, drawn live in CLIO by ParaView while it ran."
source: https://clio.iowarp.ai/docs/examples/wing-airflow/
---

# From a CAD sketch to live airflow on Ares

A recorded conversation. A NACA 0012 wing modelled in CadQuery, then an Xcompact3d simulation of the air flowing past it on four Ares nodes, drawn live in CLIO by ParaView while it ran.

This page follows one conversation from start to finish. A person asked CLIO to design
a wing section in CAD, then to simulate the air flowing past it on the Ares cluster and
show the flow live while the simulation ran. They typed two requests. Everything else
was a click or a decision, and this page shows each one.

CLIO reached Ares through [relay](https://clio.iowarp.ai/docs/relay/), with Ares added on the
[Compute page](https://clio.iowarp.ai/docs/compute/). The simulation ran with Xcompact3d, and ParaView drew
it on Ares and streamed the picture into CLIO.

## The wing

The first request, typed in a new conversation:

*"Let's design a wing section in CAD: a NACA 0012 airfoil with a 1 m chord and a 0.4 m
span, pitched to 8 degrees. Model it with CadQuery and save it as an STL in this
workspace."*

![A new CLIO conversation with the wing request typed in the message box](plugin-asset://guide/captures/cad-prompt.webp)
*The first request, before it was sent.*

CLIO had no CAD plugin yet, so it asked to add one. The person chose **Add**.

![CLIO's card asking to add the CAD plugin, with an Add button](plugin-asset://guide/captures/cad-plugin.webp)
*CLIO asks before adding a plugin.*

CLIO modelled the wing in CadQuery and saved `naca0012_wing_mount.glb`, `.step`, and `.stl`: a watertight parametric NACA 0012 wing with a Pitot-static sensor mount and 3D viewport preview in the workbench.

![Parametric CadQuery NACA 0012 wing and Pitot-static sensor mount rendered in CLIO's 3D mesh viewport at 50% split view beside the conversation](plugin-asset://guide/captures/cad-wing-mount-50.webp)
*The parametric NACA 0012 wing and Pitot-static mount built with CadQuery, rendered live in the 3D workbench beside the conversation.*

![Parametric CadQuery NACA 0012 wing and sensor mount maximized to 100% canvas width in CLIO's 3D viewport](plugin-asset://guide/captures/cad-wing-mount-100.webp)
*Maximized 100% 3D view for inspecting chord geometry, mounting boss clearances, and watertight mesh integrity.*

![MIT XFOIL 6.99 viscous CFD polar sweep at Re=200,000 for NACA 0012 in 50% split view beside the conversation](plugin-asset://guide/captures/wing-airflow-cfd-50.webp)
*Real viscous CFD sweep (MIT XFOIL 6.99 at Re = 200,000): lift polar, drag polar, and lift-to-drag ratio directly beside the conversation.*

![Full-width 100% dashboard of NACA 0012 viscous aerodynamic polars from MIT XFOIL 6.99 at Re=200,000](plugin-asset://guide/captures/wing-airflow-cfd-100.webp)
*Full-width aerodynamic polar dashboard comparing lift, drag, moment coefficient, and stall onset across angles of attack.*

## The flow, planned first

The person switched the conversation to **Plan** mode and sent the second request:

*"Now I'd like to see how air flows around this wing. Take the STL to Ares and run an
Xcompact3d simulation of the flow past it there, with ParaView rendering each step live
here in CLIO while it runs. Size the run properly for the problem and what Ares allows;
I'd like results within about an hour. Plan it first and show me the plan before
anything runs."*

![The CLIO conversation with the saved STL card above and the flow request in the message box](plugin-asset://guide/captures/flow-prompt.webp)
*The second request, with the saved wing above it.*

CLIO's plan:

- Run Xcompact3d on **4 Ares nodes**.
- Write **32 snapshots**, about one a minute, instead of drawing every step.
- Since no wind speed was given, simulate a qualitative low-speed case.
- Have ParaView read Xcompact3d's own output directly on Ares.
- Start with a 6-minute pilot. The main run starts only after the pilot shows two
  successive snapshots live in CLIO.

The person approved the plan.

## Staging and the renderer

CLIO copied the case to Ares. Xcompact3d sees the wing through a mask on its grid, and
the mask CLIO found there belonged to a different mesh, so it rebuilt the mask from the
person's STL.

Before starting anything, CLIO asked how long the ParaView renderer on Ares should
live. It recommended 90 minutes: the pilot, the main run and ten minutes to look at the
end. It said it would not start the main run unless the renderer would outlast it. The
person accepted.

## The pilot whose view failed

The pilot finished in 4 min 50 s and wrote four snapshots.

![A ParaView snapshot of the pilot run: flow starting to develop around the airfoil](plugin-asset://guide/captures/pilot-snapshot.webp)
*A pilot snapshot: the flow starting around the wing.*

CLIO did not start the main run. ParaView had crashed while opening the first snapshot,
which was still being written. It reconnected and drew the rest, but CLIO could not
confirm that the frames had reached the person's screen, and that was the condition the
plan set.

So CLIO checked the view first, and the person confirmed the wing was visible in
CLIO's ParaView panel. CLIO then asked the person to sign in to Ares again on the
Compute page, so that relay could update its worker there.

![CLIO's ParaView panel showing the wing during the view check](plugin-asset://guide/captures/view-check.webp)
*What CLIO saw in the person's view during the check.*

## A live retest

With relay updated, CLIO ran the 6-minute pilot again. The person kept the ParaView tab
visible, and successive snapshots reached the screen as they were written. The
condition was met.

![CLIO with the running Xcompact3d job card in the conversation and the live ParaView tab beside it](plugin-asset://guide/captures/retest.webp)
*The retest: the running job card in the conversation and the live ParaView tab.*

## A shortened run, declined

CLIO's first card for the main run asked for 2,240 steps instead of 2,560. It had cut
the run only so that it would end before the renderer expired. The person declined it:
the cut came from the renderer, not from the physics. They asked for a fresh renderer
that would cover the full run.

CLIO started a new renderer, checked the view on it, stopped the old one and asked
again. The approved card asked for:

- the full **2,560 steps**, four times the time the flow takes to cross the chord, with
  32 snapshots;
- **4 nodes** used only by this job, with 20 processes each;
- a **51-minute** limit, 1.2 to 1.3 times its forecast of 39 to 42 minutes.

## Watching it live

CLIO reported progress at steps 640, 1,280 and 1,920, checking each time that the restart file had been written.
The images below are what CLIO itself checked in the person's ParaView view.

![Four ParaView snapshots of the flow past the wing, at snapshots 6, 16, 24 and 32 of 32, showing the wake growing behind the wing](plugin-asset://guide/captures/production-snapshots.webp)
*Snapshots 6, 16, 24 and 32 of 32, left to right and top to bottom. The wake grows behind the wing as the run goes.*

For snapshots 3 to 5 the ParaView tab was out of view, so CLIO said it could not verify
that those were drawn on screen. They were written and read like the others.

## The result

![The final ParaView frame at step 2,560: a band of slower air trailing behind the wing](plugin-asset://guide/captures/final-flow.webp)
*The final frame, at step 2,560: a band of slower air trails behind the wing.*

- All 2,560 steps finished in **36 min 45 s**, about 0.84 s per step, and the job
  exited cleanly.
- All 32 snapshots were written and read by ParaView. CLIO verified the final frame in
  the person's view, then stopped the renderer.
- The flow fields (32 GB) and the final checkpoint stay on Ares.

CLIO was clear about what the run shows. It is a low-Reynolds-number simulation of how
the wake develops behind the wing. It does not predict lift or stall. The one-hour
target was exceeded by the setup and the retest of the live view, not by the solver.

## What the person did

Two typed requests. Everything else was a click or a decision:

1. Asked for the wing.
2. Added the CAD plugin.
3. Asked for the flow, in Plan mode.
4. Approved the plan.
5. Accepted the 90-minute renderer.
6. Confirmed the wing was visible during the view check.
7. Signed in to Ares again.
8. Declined the shortened run.
9. Approved the full run.

CLIO did the rest: the CAD model, staging, the mask, the pilot and its retest, sizing,
managing the renderer and following the run.
