---
title: "How porous is this titanium part? CLIO on a real CT scan"
description: "How CLIO tests its own answers and tracks every failed idea on a real titanium CT scan."
source: https://clio.iowarp.ai/docs/examples/porosity-ti64/
---

# How porous is this titanium part? CLIO on a real CT scan

How CLIO tests its own answers and tracks every failed idea on a real titanium CT scan.

:::note
The full scan is still running on Ares. We'll add the final number when it finishes.
:::

Someone asked CLIO how porous a 3D-printed titanium part is, using a CT scan sitting on a university cluster.

> "hey, how much porosity is in this titanium sample? the CT scan is on Ares in `/mnt/common/jcernudagarcia/clio-stage-2/data/utah/0-RawImages_VerticalHighRes`"

## 1. It wrote down the test before seeing an answer

A CT scan is a stack of 2D X-ray slices. In each slice, solid titanium looks bright and empty air looks dark, so the simplest way to measure porosity is to pick a brightness cutoff and count every darker spot inside the metal.

Before running on all 934 slices, CLIO wrote down how it would test its own number. It planned to nudge that brightness cutoff up and down by 5% of the gap between metal and air, and also check whether counting dark spots diagonally changed the answer. If any tweak moved the result by more than a third, the number would not be trusted.

That one-third limit is a rule of thumb from pore-statistics guidance. Writing it down beforehand stops CLIO from moving the goalposts after seeing the result.

## 2. Its first answer failed that test, and CLIO said so

CLIO's first pass over all 934 slices found 1.28% porosity. Nudging the brightness cutoff down gave 0.80% (down 38%), nudging it up gave 1.97% (up 54%), and counting touching spots diagonally gave 1.03% (down 20%).

Both cutoff nudges moved the answer by more than a third. CLIO set 1.28% aside and kept 0.80% to 1.97% only as a rough range.

## 3. It looked at the actual images to find out why

Numbers alone could not explain why a small cutoff nudge changed the answer so much. Looking at Slice 468 showed grainy image noise inside the titanium and blur along the sample's outer surface, both of which looked like tiny pores to a simple cutoff.

CLIO pulled zoomed-in patches from the scan and laid them out next to the outlines and neighboring slices so the person could inspect them directly. Near the edge, the simple cutoff flagged about 4% of the metal, and a stricter check that compared each spot with metal at the same depth flagged about 0.01%. That gap showed the method mattered more than the metal, and CLIO couldn't yet tell which was closer to the truth.

![CLIO at 50% split view showing zoomed pore review patches in the workbench beside the conversation](plugin-asset://guide/captures/porosity-ti64-crops-50.webp)
*Zoomed image patches opened in the workbench so the person can inspect plain slices beside outlines and neighboring slices.*

## 4. It changed its approach and moved the heavy work to Ares

Because surface blur was causing the trouble, CLIO rebuilt its method around the real shape of the sample so it could keep the blurry edge separate from the solid interior.

The full stack has 934 high-resolution slices, too heavy for a laptop. Connected to Ares over [Remote compute](docs/compute/overview.md), CLIO tested small slices first: a 48-slice pilot to check brightness against synthetic test images, then a 64-slice pilot across 20 cores after single-core runs took about 17 seconds per slice. When an 8-node job waited behind busy nodes, the user had CLIO cancel it and start one exclusive 20-core node (job 33603, six-hour limit) to process all 934 slices.

![CLIO at 50% split view showing Ares job 33603 running on the left and the Science log Findings tab on the right](plugin-asset://guide/captures/porosity-ti64-findings-50.webp)
*Left: job 33603 running on a 20-core Ares node while CLIO tracks progress. Right: the Science log Findings tab with five open checks waiting on the run.*

## 5. It keeps a log of every idea, including the ones that failed

Nothing gets quietly erased when an idea doesn't work. Along the way, CLIO tried several ways to find the sample's walls on real slices and noisy synthetic images. None was good enough yet, and each failure stays in the [Science log](docs/science-log.md).

At one point CLIO tried to wrap up early. Its own open checks (13 of them) stopped it.

![Science log Map view maximized to 100% showing refuted and replaced ideas](plugin-asset://guide/captures/porosity-ti64-map-100.webp)
*The Science log Map view showing how refuted and replaced ideas led to the narrowed conclusion.*

![Science log Checks matrix maximized to 100% showing five pending checks for job 33603 above earlier passed and failed checks](plugin-asset://guide/captures/porosity-ti64-checks-100.webp)
*The Science log Checks matrix: five checks are waiting on job 33603, above earlier passed and failed checks.*

## 6. It says plainly what it doesn't know yet

Right now, there is still no final porosity number. Five checks are waiting for job 33603 to finish, covering the scan geometry, run timings, control regions, an independent recount of the pores, and reopening the final 3D mask in 3D Slicer alongside `report.md`.

Until those five checks pass, CLIO says plainly that the answer isn't ready yet.
