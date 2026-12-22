---
title: "How porous is this titanium part? CLIO on a real CT scan"
description: "How CLIO tests its own answers and tracks every failed idea on a real titanium CT scan."
source: https://clio.iowarp.ai/docs/examples/porosity-ti64/
---

# How porous is this titanium part? CLIO on a real CT scan

How CLIO tests its own answers and tracks every failed idea on a real titanium CT scan.

Someone asked CLIO how porous a titanium part is, using a CT scan sitting on a cluster.

> "hey, how much porosity is in this titanium sample? the CT scan is on Ares in `/mnt/common/jcernudagarcia/clio-stage-2/data/utah/0-RawImages_VerticalHighRes`"

## 1. It wrote down the test before seeing an answer

A CT scan is a stack of 2D X-ray slices. In each slice, solid titanium looks bright and empty air looks dark, so the simplest way to measure porosity is to pick a brightness cutoff and count every darker spot inside the metal.

Before running on all 934 slices, CLIO wrote down how it would test its own number. It planned to nudge that brightness cutoff up and down by 5% of the gap between metal and air, and also check whether counting dark spots diagonally changed the answer. If any tweak moved the result by more than a third, the number would not be trusted.

That one-third limit is a rule of thumb from pore-statistics guidance. Writing it down beforehand stops CLIO from moving the goalposts after seeing the result.

## 2. Its first answer failed that test, and CLIO said so

CLIO's first pass over all 934 slices found 1.28% apparent porosity. Nudging the brightness cutoff down gave 0.80%, nudging it up gave 1.97%, and counting touching spots diagonally gave 1.03%.

Both cutoff nudges moved the answer by more than a third. CLIO set 1.28% aside and kept 0.80% to 1.97% only as sensitivity to the cutoff, not as an uncertainty range.

## 3. It looked at the actual images to find out why

Numbers alone could not explain why a small cutoff nudge changed the answer so much. Looking at the slices showed grainy texture inside the titanium and blur along the sample's outer surface, both of which looked like tiny pores to a simple cutoff.

CLIO pulled zoomed-in patches from the scan and laid them out next to the outlines and neighboring slices so the person could inspect them directly. On the same 14,611,852 near-wall spots, the simple cutoff flagged 4.19857% of the metal, while comparing each spot with metal at the same depth flagged 0.01178% for clusters of at least 8 spots and 0.00359% for clusters of at least 27.

Every local candidate was also flagged by the simple cutoff. That gap is neither a false-positive rate nor an uncertainty range: it only showed the two methods disagreed sharply, and CLIO could not yet tell which was closer to the truth.

![CLIO at 50% split view showing zoomed pore review patches in the workbench beside the conversation](plugin-asset://guide/captures/porosity-ti64-crops-50.webp)
*Zoomed image patches opened in the workbench so the person can inspect plain slices beside outlines and neighboring slices.*

## 4. It changed its approach and moved the heavy work to Ares

Because surface blur and exterior edges were causing the trouble, CLIO rebuilt its method around the real shape of the sample so it could keep unresolved outer edges and scan cuts separate from the solid interior.

The full stack has 934 high-resolution slices, too heavy for a laptop. Connected to Ares over [Remote compute](docs/compute/overview.md), CLIO ran a full-stack geometry pass across all 934 slices and tested 64-slice pilots before committing to a pore count. When the study narrowed to only the regions it could qualify, the last full-stack Ares experiment was abandoned and none of its results were admitted.

![CLIO at 50% split view showing the final closeout summary on the left and the Science log Findings tab on the right](plugin-asset://guide/captures/porosity-ti64-findings-50.webp)
*Left: CLIO's final closeout summary with the same-voxel comparison. Right: the Science log Findings tab.*

## 5. It keeps a log of every idea, including the ones that failed

Nothing gets quietly erased when an idea doesn't work. Along the way, CLIO tried several ways to find the sample's walls on real slices (including Slice 468) and noisy synthetic images. On nine fixed test cuts, its revised wall tracer passed on only 4, and the other variants did not qualify either.

Every idea, failed check, and abandoned run stays in the [Science log](docs/science-log.md). The Checks table in the final report is compiled automatically by the server from the log, not hand-typed by the model.

![Science log Map view maximized to 100% showing refuted and replaced ideas](plugin-asset://guide/captures/porosity-ti64-map-100.webp)
*The Science log Map view showing how refuted and replaced ideas led to the narrowed conclusion.*

![Science log Checks matrix maximized to 100% showing passed, failed, inconclusive, and unrun checks across runs](plugin-asset://guide/captures/porosity-ti64-checks-100.webp)
*The Science log Checks matrix: every passed, failed, inconclusive, and unrun check stays recorded against the runs that tested it.*

## 6. Where CLIO stopped, and why

The study ended without a validated closed-pore fraction or count. The original 1.28% stays only as a provisional global-threshold result, with 0.80% to 1.97% showing sensitivity to the brightness cutoff.

The local near-wall check could not prove how many dark spots were real pores: its held-out metal control had only 81,843 spots, too small to measure rare grain clusters. The final full-stack Ares experiment was abandoned with none of its results admitted, and no final pore mask or 3D Slicer scene was released.

Instead of guessing a final percentage, CLIO wrote `report.md` stating plainly what was measured, what failed its checks, and what remains open.

![CLIO at 50% split view showing the final closeout summary on the left and the generated study report.md with clickable citation chips on the right](plugin-asset://guide/captures/porosity-ti64-report-50.webp)
*Left: the final closeout summary. Right: report.md opened in the workbench with clickable links back to each Science log entry.*

The full study record, report, and checks ledger are archived in [`docs/design/evidence/science-checks-2026-12/porosity-study/`](https://github.com/iowarp/clio-agent/tree/claude/pensive-carson-bs4jtd-checks/docs/design/evidence/science-checks-2026-12/porosity-study).
