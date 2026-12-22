---
title: "Measuring porosity in a Ti-6Al-4V micro-CT scan"
description: "A real micro-CT porosity investigation on a Ti-6Al-4V titanium sample run from a laptop to the Ares cluster over relay, tracked end to end in CLIO's Science log with overturned ideas, failed checks, and an active 934-slice full-volume run."
source: https://clio.iowarp.ai/docs/examples/porosity-ti64/
---

# Measuring porosity in a Ti-6Al-4V micro-CT scan

A real micro-CT porosity investigation on a Ti-6Al-4V titanium sample run from a laptop to the Ares cluster over relay, tracked end to end in CLIO's Science log with overturned ideas, failed checks, and an active 934-slice full-volume run.

:::note[Study in progress — draft showcase]
This page was drafted while the full 934-slice native scan (Ares job `33603`) was still
running on `ares-comp-17`. Every number, refuted idea, and check status below comes
directly from the session's live Science log (`37` ideas, `112` runs). Once job `33603`
finishes, the five final acceptance checks run, and CLIO writes the study report and
opens the accepted label volume in 3D Slicer, this page will be updated with the final
result.
:::

This page follows a single conversation where a scientist asks CLIO to measure the
porosity of an additively manufactured Ti-6Al-4V titanium sample from a high-resolution
micro-CT stack stored on the Ares cluster, working from a laptop over
[Remote compute](docs/compute/overview.md) and tracking every idea, run, and check in
CLIO's [Science log](docs/science-log.md).

## The question and the data

The person opened a session and asked:

*"hey, how much porosity is in this titanium sample? the CT scan is on Ares in
`/mnt/common/jcernudagarcia/clio-stage-2/data/utah/0-RawImages_VerticalHighRes`"*

Before proposing a number, CLIO inspected the volume on Ares over the relay and verified
its geometry and acquisition metadata:

- **Volume size:** `934` native 16-bit TIFF slices (`934 × 1014 × 985` voxels).
- **Voxel spacing:** isotropic `5.034986 µm` (`0.005034986 mm`), confirmed against the
  scan header and the scientist.
- **Grey-level scale:** air peak around `11,167.0` and solid titanium peak around
  `21,152.0`.
- **Field of view:** the specimen intersects the `z−`, `z+`, and `x+` scan boundaries, so
  this dataset is a zoomed crop of a larger printed Ti-6Al-4V part rather than a
  whole-part volume. Any porosity estimate applies strictly to the scanned interior, not
  to the un-imaged part.

## Working from laptop to Ares: pilots before full runs

Because the stack is nearly a billion voxels on remote storage, CLIO did not start with a
blind full-volume batch job. At each stage it staged small pilots on Ares, checked
timings and controls locally, and only scaled up after the checks passed:

1. **Central 48-slice pilot** to verify the native TIFF partition, air/metal histogram,
   and synthetic phantom and blank controls before running the first full-volume pass.
2. **Parallelization timing pilot (`job 33560`)** after single-core wall-tracking runs
   averaged roughly `17 s/slice` (and an earlier single-core job, `33486`, hit its `900 s`
   cap). Using 20 physical cores and one plane fit per slice, job `33560` completed 64
   owned planes (126 fits, full native raster, readback, and `tmpfs` cleanup) well inside
   its 30-minute limit and showed that contact checks dominated runtime.
3. **Production full-volume submission (`job 33603`)**: an initial 8-node job (`33602`)
   queued behind 21 busy cluster nodes, so the scientist had CLIO cancel `33602` and
   submit a single exclusive 20-core node (`ares-comp-17`, 8 MPI ranks, 6-hour wall
   limit). All eight ranks passed startup checks for core pinning, memory headroom, and
   shared-storage readback before starting the 934-slice run.

![CLIO at 50% split view showing Ares job 33603 running on ares-comp-17 on the left and the Science log Findings tab with five open acceptance checks on the right](plugin-asset://guide/captures/porosity-ti64-findings-50.webp)
*Left: CLIO monitoring exclusive 20-core Ares job 33603 in real time, reporting honestly that no validated porosity result exists yet. Right: the Science log Findings tab listing the five open acceptance checks for Idea 37.*

## Ideas tested — including the ones that failed

The value of the Science log in this study is that it kept every weak or refuted method
visible instead of quietly replacing one number with another.

### 1. Global threshold (`1.28%` vol) — provisional, failed its stability check

CLIO's first full 934-slice pass used a nominal global midpoint threshold (`16,159.5`,
6-neighbor connectivity). That gave **1.28% apparent closed porosity by volume**
(`8,077,751` closed voxels = `1.031 mm³` inside `630,549,872` part voxels =
`80.485 mm³`), and an independent 3D Slicer label readback reproduced the exact count.

However, CLIO ran a pre-specified threshold-sensitivity check (`±499.25` grey-level step)
and a connectivity check before accepting the number:

| Variant | Threshold / connectivity | Apparent closed porosity | Closed void volume |
| --- | --- | --- | --- |
| Lower threshold | `15,660.25`, 6-neighbor | **0.80%** (`0.799%`) | `0.645 mm³` |
| Nominal global | `16,159.50`, 6-neighbor | **1.28%** (`1.281%`) | `1.031 mm³` |
| Upper threshold | `16,658.75`, 6-neighbor | **1.97%** (`1.972%`) | `1.578 mm³` |
| 26-neighbor nominal | `16,159.50`, 26-neighbor | **1.03%** (`1.033%`) | — |

Both threshold perturbations shifted the volume fraction by more than the pre-specified
one-third relative tolerance. **Idea 2 was refuted**, the stability check failed, and the
Science log recorded `1.28%` (`0.80%–1.97%` sensitivity range, not a confidence interval)
as a **low-confidence, provisional** baseline.

### 2. Depth-matched dark clusters vs. CT grain speckle — narrowed, inconclusive

Inspecting Slice 468, the scientist noticed that high-frequency CT grain speckle and
boundary mottling could masquerade as small pores under a global threshold. They asked
CLIO to inspect zoomed pore crops side by side and test whether dark clusters beat
matched bright-outlier controls at the same wall depth.

CLIO generated four numbered CT pore review sheets (`13` paired strips showing the plain
grey-level patch, outline + wall trace, `z − 1` and `z + 1` neighbors, and an axial
locator) and ran a matched-coverage comparison across `14,611,852` common eligible voxels
in the `0–20` voxel subsurface band:

- The global mask labeled `613,489` voxels (**4.199%** of the band).
- Depth-matched local dark clusters labeled only `1,721` voxels (**0.01178%** at `≥ 8`
  voxels) and `525` voxels (**0.00359%** at `≥ 27` voxels).
- Every local dark cluster already sat inside the global mask (`local_only = 0`),
  **refuting Idea 4's omission prediction**.
- Band-averaged dark excess beat bright-outlier controls across `3/3` height thirds for
  `8–26` voxel clusters and `2/3` thirds for `≥ 27` voxel clusters, but held-out exposure
  was only `81,843` voxels (`0.53%`), so physical pore confirmation remained
  inconclusive.

![CLIO at 50% split view showing the CT pore review sheet crops-02.png opened in the Files viewer beside the conversation](plugin-asset://guide/captures/porosity-ti64-crops-50.webp)
*Pore review sheet 2/4 (followup/production/crops-02.png) opened in the workbench: 33 × 33 voxel patches for candidates #05–#08 showing plain greyscale, seed-connected outlines, z − 1 / z + 1 neighbors, and axial locators.*

![Science log Map view maximized to 100% showing refuted and replaced verdict cards feeding into the matched-coverage dark excess answer](plugin-asset://guide/captures/porosity-ti64-map-100.webp)
*The Science log Map view (Behind the answer) tracing how refuted and replaced ideas fed into the narrowed matched-coverage conclusion rather than disappearing from the record.*

### 3. Boundary geometry and wall-tracking recipes — ten ideas refuted

Because surface-connected notches and near-wall partial volume effects drove most of the
disagreement, CLIO reframed the study around the specimen's real geometry: two straight
wedge-facing titanium flanks, a curved free surface, a guarded interior, and a hard
`z = 27–906` axial guard.

Across `37` ideas and `112` runs, CLIO tested and **refuted** a sequence of wall-tracking
and profile-scoring recipes whenever they failed fixed native cuts or CT-textured
synthetic controls:

- **Ares `33477`:** raw corridor tracking accepted `0 / 18,240` corridors.
- **Ares `33514`:** a guarded deep-interior diagnostic (`10,602,944` eligible centers)
  found only `4` dark `8–26` voxel candidates (`38` voxels total), compared to `124,300`
  voxels in the historical global mask.
- **Ares `33520` and `33528`:** geometry-only 934-slice passes fell short of the 3M
  voxel matched-control target on the wedge flank.
- **Ares `33538` and frozen repaired v4:** failed Panel C and flank continuity checks
  (`4 / 9` native cuts passed: A `1/3`, B `3/3`, C `0/3`).
- **Multi-plane and multi-ray pooling:** 3-plane pairing dropped valid ordering from
  `926/1152` to `883/1152` without eliminating overlap; 9-ray pooling, 15-ray pooling,
  shoulder-anchored, and covariance-weighted recipes were each refuted on the same
  synthetic fixtures.

At one point the agent attempted to close the plan early, and CLIO's check gate
**blocked the stop** because `13` declared study checks were still open.

## What the checks show right now

The Science log **Checks** matrix tracks every check across all `112` runs so far. For
the active full-volume question (Idea 37), **five acceptance checks** must pass after
Ares job `33603` completes before CLIO can release a validated closed-pore count and
volume fraction:

1. Source and geometry identity, one-fit/one-write, and independent full-XY readback
   reconcile with frozen v4 and true acquisition context.
2. Pilot and full-run measured phase costs, pinning, and resource guards are recorded and
   fit the supported budget.
3. Reference and control membership replay exactly before residuals, with separated
   matched-exposure, height, and size gates.
4. Independent 26-neighbor topology and numerator/denominator readback reproduce the
   released counts, volume fractions, and `0/1/2/3` depth sensitivity.
5. The accepted native-grid label volume and 3D Slicer scene round-trip in exact native
   coordinates alongside the linked Science log report.

![Science log Checks matrix maximized to 100% showing five pending checks for the active full-volume run alongside passed and failed checks from earlier questions](plugin-asset://guide/captures/porosity-ti64-checks-100.webp)
*The Science log Checks matrix across runs 95–112: five acceptance checks remain pending (No run) while job 33603 runs, above the recorded Passed and Failed checks from earlier phases.*

## Current answer, uncertainty, and report status

- **Validated final porosity:** **none yet.** Job `33603` is actively running the full
  934-slice native scan on `ares-comp-17`.
- **Historical global baseline (unqualified):** `1.28%` vol (`0.80%–1.97%` under
  `±499.25` threshold perturbation; `1.03%` with 26-neighbor connectivity). Retained only
  as a refuted baseline because it failed its stability check and is sensitive to grain
  speckle and near-surface boundary effects.
- **Depth-matched subsurface band (`0–20` voxels):** repeatable band-averaged dark excess
  (`0.01178%` at `≥ 8` voxels, `0.00359%` at `≥ 27` voxels), but held-out exposure
  (`0.53%`) was too small to confirm physical closed-pore volume across the sample.
- **Final report and 3D Slicer view:** `report.md` has not been written yet and no final
  3D Slicer visualization job has been submitted; both follow once job `33603` and the
  five acceptance checks complete.
