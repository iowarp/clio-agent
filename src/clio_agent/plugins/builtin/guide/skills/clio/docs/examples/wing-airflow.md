---
title: "From a CAD sketch to live airflow on Ares"
description: "A recorded conversation. A NACA 0012 wing modelled in CadQuery, then an Xcompact3d simulation of the air flowing past it on Ares, streamed live in CLIO by ParaView while it ran."
source: https://clio.iowarp.ai/docs/examples/wing-airflow/
---

# From a CAD sketch to live airflow on Ares

A recorded conversation. A NACA 0012 wing modelled in CadQuery, then an Xcompact3d simulation of the air flowing past it on Ares, streamed live in CLIO by ParaView while it ran.

This page follows one conversation from start to finish. A person asked CLIO to model
a wing section in CAD, then to simulate the air flowing past it on the Ares cluster and
render each step live in CLIO while the solver ran. They typed two requests; everything
else was a decision or approval, and every image below comes from that run.

CLIO reached Ares through [relay](https://clio.iowarp.ai/docs/relay/), with Ares configured on the
[Compute page](https://clio.iowarp.ai/docs/compute/). The solver was Xcompact3d 5.0 (MPI-IO build) on four
compute nodes, paired with a fifth node running ParaView (`pvserver`) that streamed the
live views directly into CLIO's workbench.

## 1. Modelling the wing in CadQuery

The first request, typed in a new conversation:

*"Let's design a wing section in CAD: a NACA 0012 airfoil with a 1 m chord and a 0.4 m
span, pitched to 8 degrees. Model it with CadQuery and save it as an STL in this
workspace."*

CLIO wrote `naca0012_wing.py` using CadQuery, generated a watertight `naca0012_wing.stl`
(1.0 m chord, 0.4 m span, 8.0° pitch, 3.3 MB), verified the mesh bounds and closed
volume (`0.03267 m³`), and opened the STL in the workbench's 3D viewer.

![CLIO 50% split view showing the NACA 0012 wing STL in the 3D workbench viewer beside the conversation](plugin-asset://guide/captures/wing-cad-50.webp)
*The CadQuery NACA 0012 wing (`naca0012_wing.stl`) open in the 3D viewer beside the conversation.*

![CLIO 100% full-width 3D view of the NACA 0012 wing STL](plugin-asset://guide/captures/wing-cad-100.webp)
*Inspecting the watertight NACA 0012 wing geometry at full width.*

## 2. Planning and sizing the Ares run

The person switched the conversation to **Plan** mode and sent the second request:

*"Now I'd like to see how air flows around this wing. Take the STL to Ares and run an
Xcompact3d simulation of the flow past it there, with ParaView rendering each step live
here in CLIO while it runs. Size the run properly for the problem and what Ares allows;
I'd like results within about an hour. Plan it first and show me the plan before
anything runs."*

Because the request did not fix the flow speed or duration, CLIO asked three focused
questions before drafting the plan: Reynolds number (`Re = 1000`, laminar, no turbulence
model), flow-through duration, and how long the ParaView server should linger after the
solver finishes (`10 minutes`).

Once the plan was approved, CLIO staged `naca0012_wing.stl` to Ares and ran short scaling
pilots on **4 nodes** (`3.80 s/step`) and **8 nodes** (`3.86 s/step`). Because Ares's
interconnect is TCP-only MPI, going from 4 to 8 nodes did not speed up the `513 × 240 × 240`
grid (29.5 M points, ~64 points per chord). CLIO reported the pilot timing and sized the
production job accordingly:

- **4 solver nodes (80 MPI ranks)** running Xcompact3d 5.0 (`8 × 10` pencil
  decomposition, `dt = 0.005`, RK3, `Re = 1000`).
- **1 dedicated ParaView node** running `pvserver` (ParaView 5.13.1 with OSMesa) in the
  same 5-node Slurm allocation, lingering 10 minutes after the solver exits.
- **700 steps (`3.5` chord flow-times)** with a snapshot every 25 steps (**29 frames**,
  `wing_000000.vtr` through `wing_000700.vtr`), trimmed from 5.0 to 3.5 flow-times with
  the person's approval so the run would finish comfortably within the requested hour.

## 3. Watching the flow live in ParaView

As soon as Xcompact3d wrote its first frames on Ares, CLIO opened two live ParaView views
inside the workbench — a mid-span slice (`wing-prod-ux`) and a cross-flow wake plane at
`x = 3.3` (`wing-prod-wake`, 0.3 chord behind the trailing edge) — and followed the
simulation as new frames arrived.

During the run, CLIO also checked the physics directly in the live view:

- **Immersed-boundary mask check (`t = 0.75`):** verified `|u| = 0` on all 76 distinct
  grid points inside the NACA 0012 section at mid-span, confirming the solid wing sat
  exactly where the STL placed it.
- **Numerical health:** `CFL_x ≈ 0.36–0.40`, `CFL_y ≈ 0.12–0.18`, `CFL_z ≈ 0.10–0.17`,
  domain-mean `u_x ≈ 1.000`, and zero `NaN` or error lines in the solver logs.

![CLIO 50% split view showing the live ParaView workbench tab wing-prod-wake streaming frame 27 of 27 from Ares while Xcompact3d runs](plugin-asset://guide/captures/wing-paraview-live-50.webp)
*Live ParaView view (`wing-prod-wake`) streaming directly from Ares at frame 27 of 27, showing the counter-rotating wingtip vortex pair while the simulation runs.*

## 4. Results after 700 steps

All 700 steps finished cleanly in **44.5 minutes** (`2,667 s` solver wallclock, `3.81 s/step`,
Slurm job `33304`, exit `0`), writing all 29 frames (~118 MB each) on Ares.

Before saving the final mid-span figure, CLIO inspected its own capture, noticed that
ParaView had auto-rescaled the color bar to `0.9965–1.00` when advancing to the final
step, locked the range back to `0.70–1.30`, and verified the corrected render: leading-edge
stagnation slowdown, upper-surface suction speedup (`u_x` up to `1.113`), and a smooth
downwash wake trailing from the 8°-pitched airfoil.

![CLIO 50% split view showing the final ParaView mid-span streamwise velocity slice at t = 3.5 beside the conversation](plugin-asset://guide/captures/wing-midspan-50.webp)
*Final mid-span streamwise velocity (`ux / U_inf`, locked to 0.70–1.30) at t = 3.5 (step 700), rendered in ParaView on Ares.*

![CLIO 100% full-width ParaView render of the mid-span streamwise velocity field around the NACA 0012 wing at t = 3.5](plugin-asset://guide/captures/wing-midspan-100.webp)
*Full-width mid-span streamwise velocity slice at t = 3.5: nose stagnation, upper-surface acceleration, and developed downwash wake.*

When the original `pvserver`'s 10-minute linger expired during export of the wake
animation, CLIO started a short 1-node ParaView session against the saved frames on Ares
to finish the 1920×1080 wake-plane figure and 29-frame wake animation. At `x = 3.3`, the
counter-rotating wingtip vortices arrive around `t = 0.375–0.5`, peak at `|ω_x| ≈ 5.5`
near `t = 0.75`, and diffuse smoothly to `|ω_x| ≈ 3.1` by `t = 3.5` as the wake deficit
deepens (`u_x,min = 0.342`).

![CLIO 50% split view showing the counter-rotating wingtip vortex pair at x = 3.3, t = 3.5 beside CLIO's final summary and caveats](plugin-asset://guide/captures/wing-wake-50.webp)
*Counter-rotating wingtip vortices (`ω_x` at x = 3.3, t = 3.5) alongside CLIO's final deliverables and honest scope limits.*

![CLIO 100% full-width ParaView render of streamwise vorticity ω_x at the wake plane x = 3.3, t = 3.5](plugin-asset://guide/captures/wing-wake-100.webp)
*Full-width wake-plane streamwise vorticity (`ω_x`, ±1.0 scale) at x = 3.3, t = 3.5 showing the counter-rotating tip vortex pair.*

## What CLIO delivered and how far to trust it

CLIO wrote `wing_flow_report.md`, `wing_flow_statistics.csv` (per-frame velocity and
vorticity statistics across all 29 steps), both 1920×1080 ParaView figures, and two
29-frame MP4 animations (`wing_midspan_ux.mp4`, `wing_wake_vorticity.mp4`) into the
workspace, leaving the 29 raw `.vtr` frames on Ares and shutting down both ParaView
servers so no compute nodes were left idle.

Its final report explicitly noted the limits of the run:

- **Qualitative laminar regime:** `Re = 1000` is four orders of magnitude below a
  full-scale wing; no lift or drag coefficients were computed.
- **Developing wake:** `3.5` chord flow-times captures startup and wake roll-up, not a
  fully settled steady state.
- **Single grid:** one `513 × 240 × 240` mesh was run without a grid-convergence study,
  and the immersed-boundary mask volume is 4.6% larger than the STL.
- **Wake export re-render:** the final wake figure and animation were re-rendered on a
  short 1-node ParaView server from the same Ares frames after the original live server's
  10-minute linger ended.
