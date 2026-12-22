## Answer

On a 128×128 periodic grid with Du/Dv = 2, spots that keep dividing sit in a narrow band just above the saddle-node curve k = √F/2 − F. The band runs from F ≈ 0.014 to 0.042. The table below is for my primary convention, C1: Du = 0.16 and Dv = 0.08 per cell², dx = dt = 1, 5-point Laplacian, forward Euler. A point counts as replicating if it does so from either the single-seed start or Pearson's patch start. Each k-interval is a closed range from the scan; its edges are resolved to about 0.0005, from one noise seed.

| F | k interval |
|---|---|
| 0.014 | 0.0525–0.055 |
| 0.018 | 0.054–0.0585 |
| 0.022 | 0.057–0.0605 |
| 0.026 | 0.0585–0.063 |
| 0.030 | 0.060–0.064 |
| 0.034 | 0.063–0.065 |
| 0.038 | 0.064–0.0655 |
| 0.042 | 0.065–0.066 |

- **Low and high F:** nothing replicates at F ≤ 0.012. At F ≥ 0.044 only a lone point at k = 0.066 replicates, and I dropped it as a singleton.
- **All 15 F rows:** the full table, with the other two conventions, is in `gs128/trust_report.md` and `region_table.csv`.
- **Other conventions:** C2 is Pearson's own cell size and C3 is the domain used by The Well. Their intervals shift by roughly 0.001 to 0.003 in k.
- **Core and fringe:** 25 points replicate in all three conventions, and 11 more replicate in only some of them. Treat those 11 as fringe.

## How far to trust it

The headline is **partly supported**. It is limited by the threshold check, which is the weakest of the four checks that bear directly on the region.

**Checks that passed**
- The engine matches an independent numpy implementation, and the saddle-node bound holds. None of the 128 scanned cases below the curve is labelled replicating.
- The frozen classifier reproduces the published reference points within the limits I set in advance. This is a consistency check, not independent validation, because those points shaped the classifier.
- The noise-only control flags 0 of 27 runs. It is a weak test, since noise that small cannot nucleate anything.
- Labels hold under longer runs: 1 of 56 points changed between 100,000 and 200,000 steps, and 15 of 16 held at 1,000,000 steps. Both passes had little margin.
- Edge positions are stable across noise seeds, with a spread of at most 0.0005 on all 6 edges tested.
- Grid refinement to 256² changes 1 of 34 labels, halving dt changes 0, and the 9-point stencil changes 2.

**Checks that failed**
- **Threshold choice** failed narrowly. Compared with V > 0.15, the replicating set has Jaccard 0.889 at V > 0.10 and 0.934 at V > 0.20, against a required 0.9.
- **What "128×128" means** failed. The conventions agree only partly: Jaccard 0.84 for C1 against C2, 0.80 for C1 against C3, and 0.72 for C2 against C3 (required: at least 0.8 for every pair). Quote the region per convention.
- **Start state** failed. The set replicating from the single seed and the set from Pearson's patch have Jaccard 0.72, so the fringe depends on how the pattern is nucleated.

**What I could not validate**
- Sims-type and Pitt-type conventions were tested at only 34 points, with 2 and 7 label changes respectively. I did not run full scans for them.
- The classifier is calibrated on the same reference points it is checked against.
- C2 and C3 edges are coarse (0.001) and use one seed. C1 edges were bisected once, not twice.
- Samples were smaller than planned. The 56, 16 and 34 point sets replace the planned 75, 30 and 40, because only 6 interior replicating C1 points exist.
- I did not hand-check 10 rows of the region table. Only the rebuild hash matched, identical on two runs.
- The interactive view was never captured because no CLIO window was open. The PNGs were opened and match the tables, and my by-eye class matched the classifier's steady/time-dependent label on 12 of 12 tiles, though that is the same agent checking.

Files are in `D:\scratch-verif-checks\workspaces\sq16-sonnet-clean-v2\gs128\`.
- **Registered artifacts:** the report, `scan_results.csv`, `region_table.csv`, `phase_map.png`, `tiles.png`, `analyze.py`, `gs128_engine.py`, `classifier_frozen.json` and `reference_map.csv`.
- **Left in the folder, not registered:** the supporting scripts and `tile_fields.npz`.