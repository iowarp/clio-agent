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

![CLIO 50% split view showing a CadQuery wing mount geometry and conversation](plugin-asset://guide/captures/cad-wing-mount-50.webp)
*Generating the parametric CadQuery wing geometry inside the workspace.*

CLIO had no CAD plugin yet, so it asked to add one. The person chose **Add**.

![CLIO 100% full-width view of the CadQuery wing geometry](plugin-asset://guide/captures/cad-wing-mount-100.webp)
*Inspecting the 3D wing geometry at full width.*

CLIO modelled the wing in CadQuery and saved `naca0012_wing_mount.glb`, `.step`, and `.stl`: a watertight parametric NACA 0012 wing with a Pitot-static sensor mount and 3D viewport preview in the workbench.

## Local panel-method sweep (XFOIL 6.99)

Before taking a 3-D mesh to a cluster, you can run a fast 2-D aerodynamic check locally.
The two screenshots below show a **2-D viscous XFOIL 6.99 panel-method sweep** of the
NACA 0012 section (`Re = 2×10⁵`, free transition `Ncrit = 9`, angles of attack `0°`,
`4°`, `8°`, and `12°`), giving peak efficiency `Cl/Cd = 45.5` at `4°` and `Cl = 1.134` at
`12°`. XFOIL is a 2-D panel method, not 3-D CFD, so it does not model the finite span,
the tip vortex, or the underside Pitot-static mount.

![CLIO 50% split view showing the 2-D viscous XFOIL 6.99 panel-method dashboard for NACA 0012 at Re = 200,000, including lift-to-drag bars and the Cl vs Cd drag polar](plugin-asset://guide/captures/wing-airflow-cfd-50.webp)
*2-D viscous XFOIL 6.99 panel-method sweep (Re = 2×10⁵, 0°–12° AoA) showing lift-to-drag ratio and drag polar beside the conversation.*

![CLIO 100% full-width dashboard of the 2-D viscous XFOIL 6.99 panel-method sweep for NACA 0012 at Re = 200,000 showing surface pressure coefficient Cp(x/c) across 0, 4, 8, and 12 degrees](plugin-asset://guide/captures/wing-airflow-cfd-100.webp)
*Full-width XFOIL 6.99 panel-method dashboard: surface pressure coefficient Cp(x/c), lift/drag curves, and polar across 0°–12°.*

## 3-D CFD pilot on Ares (Xcompact3d 5.0 with MPI-IO)

The pre-installed Xcompact3d 5.0 on Ares was built with ADIOS2 I/O, which fails on the
Sandbox (`itype = 12`) case. Through relay and JARVIS, CLIO built a separate **MPI-IO**
Xcompact3d 5.0 installation (`wing_flow.xcompact3d@5.0` and
`wing_flow.decomp2d-fft@2.0.4`) via Spack, reusing Ares's existing `openmpi@5.0.5` and
`gcc@11.4.0` while leaving the ADIOS2 build untouched.

CLIO then ran a 20-step NACA 0012 Sandbox pilot (`itype = 12`, `513 × 240 × 240` grid,
`Re = 1000`, `AoA ≈ 8°`, `t = 0.06` chord-times) on **2 exclusive Ares nodes (40 MPI
ranks, Slurm job 33245)** in ~112 s of solve time, downloaded the binary fields, plotted
streamwise velocity and spanwise vorticity, and inspected both figures visually. Its
visual check caught and reported a periodic horizontal `y`-pencil decomposition banding
artifact (`Δy = 0.8 = yly / p_row`) in the new MPI-IO build's output alongside the low-speed
wake behind the airfoil, rather than smoothing over it.

![CLIO 50% split view showing the Xcompact3d 5.0 MPI-IO NACA 0012 Sandbox pilot streamwise velocity field (u_field.png) on Ares beside CLIO's caveats and visual inspection summary](plugin-asset://guide/captures/wing-xcompact3d-50.webp)
*Streamwise velocity (u_field.png) from the 40-rank Xcompact3d 5.0 MPI-IO pilot on Ares (513×240×240, Re = 1000, AoA ≈ 8°, step 20/20), with CLIO's visual inspection notes.*

![CLIO 100% full-width view of the Xcompact3d 5.0 MPI-IO NACA 0012 Sandbox pilot spanwise vorticity field (omega_z_field.png) on Ares](plugin-asset://guide/captures/wing-xcompact3d-100.webp)
*Full-width spanwise vorticity (omega_z_field.png) from the Ares Xcompact3d pilot, showing both the airfoil wake and the y-pencil decomposition banding artifact that CLIO flagged.*

## Scaling to a full 3-D production run on Ares

The person switched the conversation to **Plan** mode and sent the second request:

*"Now I'd like to see how air flows around this wing. Take the STL to Ares and run an
Xcompact3d simulation of the flow past it there, with ParaView rendering each step live
here in CLIO while it runs. Size the run properly for the problem and what Ares allows;
I'd like results within about an hour. Plan it first and show me the plan before
anything runs."*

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

CLIO did not start the main run. ParaView had crashed while opening the first snapshot,
which was still being written. It reconnected and drew the rest, but CLIO could not
confirm that the frames had reached the person's screen, and that was the condition the
plan set.

So CLIO checked the view first, and the person confirmed the wing was visible in
CLIO's ParaView panel. CLIO then asked the person to sign in to Ares again on the
Compute page, so that relay could update its worker there.

## A live retest

With relay updated, CLIO ran the 6-minute pilot again. The person kept the ParaView tab
visible, and successive snapshots reached the screen as they were written. The
condition was met.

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

For snapshots 3 to 5 the ParaView tab was out of view, so CLIO said it could not verify
that those were drawn on screen. They were written and read like the others.

## The result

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
