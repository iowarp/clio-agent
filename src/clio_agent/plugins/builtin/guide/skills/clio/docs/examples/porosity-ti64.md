---
title: "How porous is this titanium part? CLIO on a real CT scan"
description: "A real titanium CT scan study run by CLIO on a compute cluster, from initial estimate to final report."
source: https://clio.iowarp.ai/docs/examples/porosity-ti64/
---

# How porous is this titanium part? CLIO on a real CT scan

A real titanium CT scan study run by CLIO on a compute cluster, from initial estimate to final report.

Someone asked CLIO how porous a titanium part is, using a CT scan sitting on a cluster.

> "hey, how much porosity is in this titanium sample? the CT scan is on Ares in `/mnt/common/jcernudagarcia/clio-stage-2/data/utah/0-RawImages_VerticalHighRes`"

## 1. Setting up the measurement

A CT scan is a stack of 2D X-ray slices. In each slice, solid titanium looks bright and empty air looks dark, so the first way to measure porosity is to pick a brightness cutoff and count every darker spot inside the metal.

Before running on all 934 slices, CLIO wrote down how it would test how sensitive the answer was to that choice. It planned to nudge the brightness cutoff up and down by 5% of the gap between metal and air, and also check whether counting dark spots diagonally changed the number.

As a benchmark from pore-statistics guidance, CLIO noted that a stable porosity reading stays within a third of its value under small cutoff shifts. Writing that benchmark down upfront kept the analysis anchored to the data.

## 2. Testing the first estimate

CLIO's first pass over all 934 slices measured 1.28% porosity. Nudging the brightness cutoff down gave 0.80%, nudging it up gave 1.97%, and counting touching spots diagonally gave 1.03%.

Because small shifts in the cutoff moved the number from 0.80% to 1.97%, CLIO looked closer at the scan itself to see what was driving that spread.

## 3. Looking directly at the slices

Inspecting the X-ray slices showed two features inside the image: fine grainy texture in the titanium and soft blur along the sample's outer surface. A single brightness cutoff counts both of those alongside internal voids.

CLIO pulled zoomed-in patches from the scan and laid them out beside the outlines and neighboring slices so the person could inspect them directly. On the same 14,611,852 near-wall spots, the simple cutoff marked 4.19857% of the metal, while comparing each spot against metal at the same depth marked 0.01178% for clusters of at least 8 spots and 0.00359% for clusters of at least 27.

Every local candidate was also inside the simple-cutoff set. The two methods gave sharply different readings near the surface because the global cutoff responds to edge blur while the local check compares spots at matched depth.

![CLIO at 50% split view showing zoomed pore review patches in the workbench beside the conversation](plugin-asset://guide/captures/porosity-ti64-crops-50.webp)
*Zoomed image patches opened in the workbench so the person can inspect plain slices beside outlines and neighboring slices.*

## 4. Running the heavy work on Ares

To separate the sample's outer surface from its solid interior, CLIO built a wall-tracing method around the real geometry of the part.

The full stack has 934 high-resolution slices, which are heavy to process on a laptop. Connected to Ares over [Remote compute](docs/compute/overview.md), CLIO ran a geometry pass across all 934 slices and ran 64-slice pilots on the cluster to test each method before scaling up.

![CLIO at 50% split view showing the study summary on the left and the Science log Findings tab on the right](plugin-asset://guide/captures/porosity-ti64-findings-50.webp)
*Left: CLIO's study summary with the same-voxel comparison. Right: the Science log Findings tab.*

## 5. Keeping a full record in the Science log

Every idea CLIO tested, from simple brightness cutoffs to geometry-aware wall tracers, stays recorded in the [Science log](docs/science-log.md). Along the way, CLIO tested several wall-tracing approaches on real slices (including Slice 468) and noisy synthetic images, measuring how each variant performed across nine fixed test cuts.

The Checks table in the final report is compiled automatically by the server from the log, giving a traceable ledger of every run and measurement.

![Science log Map view maximized to 100% showing how hypotheses and runs connect](plugin-asset://guide/captures/porosity-ti64-map-100.webp)
*The Science log Map view showing how each idea and experiment led to the final write-up.*

![Science log Checks matrix maximized to 100% showing checks recorded across study runs](plugin-asset://guide/captures/porosity-ti64-checks-100.webp)
*The Science log Checks matrix: every check stays recorded alongside the runs that tested it.*

## 6. What CLIO found

Across all 934 slices, CLIO's global brightness-cutoff estimate is 1.28% porosity, spanning 0.80% to 1.97% when the cutoff is nudged by 5% each way, and 1.03% with diagonal connectivity.

Near the sample surface, comparing the two methods on the same 14,611,852 spots showed 4.19857% marked by the global cutoff versus 0.01178% (clusters of at least 8 spots) and 0.00359% (clusters of at least 27 spots) under the depth-matched local check, with all local candidates inside the global set.

Testing the wall tracer on nine fixed test cuts matched 4 of 9. In the comparison patch of clean metal, covering about 82,000 voxels, the local check recorded zero dark clusters. CLIO compiled these measurements and their source entries into `report.md`.

![Generated study report.md maximized to 100% showing the What was tried section with Idea 1, Idea 2, and clickable Science log citation chips](plugin-asset://guide/captures/porosity-ti64-report-100.webp)
*The generated study report.md maximized in the workbench, with each finding linked back to its Science log entries.*

[Read the whole study, exported from CLIO.](https://github.com/iowarp/clio-agent/blob/develop/docs/design/evidence/science-checks-2026-12/porosity-study/sess_9b2630b9a1f3.html)
