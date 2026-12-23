Not finished. The scans and robustness runs are done and the region table exists, but the figures, the trust report, the conclusion and the plan close-out are still to do. So this is a status, not the final answer.

**Provisional region (single noise seed, my frozen classifier, spots from either start)**
- **C1 (my primary convention):** replicating spots occupy a narrow band just above the saddle-node curve, from F ≈ 0.014 to 0.042.
  - The band runs from k ≈ 0.0525–0.055 at F = 0.014 to k ≈ 0.065–0.066 at F = 0.042.
  - Examples: F = 0.022 gives k 0.057 to 0.0605, F = 0.030 gives 0.060 to 0.064, and F = 0.038 gives 0.064 to 0.0655.
  - Rows at F ≥ 0.044 and F ≤ 0.012 have no interval. The only replicating point there is a lone one at k = 0.066, for F ≥ 0.044.
- **C2 and C3** give similar bands. C3 also has a sliver at F = 0.012 (k 0.052 to 0.053).
- **Core and fringe:** 25 points replicate in all three conventions on the shared grid, and 11 more replicate in at least one but not all.

**Checks (items 1–15)**
- **Pass:**
  - Items 1–7: engine fidelity, saddle-node bound, tracker, the two reference-map calibrations, noise-only control, and none of the 128 below-curve cases flagged.
  - Item 8: 1 of 56 labels changes between 100k and 200k steps.
  - Item 9: 15 of 16 labels persist at 1M steps.
  - Item 10: all 6 edges have seed spread ≤ 0.0005.
  - Item 13: 33 of 34 points agree at 256².
  - Item 14: dt = 0.5 changes 0 labels and the 9-point stencil changes 2.
- **Fail:**
  - Item 11, convention dependence: pairwise Jaccard C1–C2 0.84, C1–C3 0.80, C2–C3 0.72. The region depends on what "128×128" means.
  - Item 12, start dependence: Jaccard 0.72, so the fringe is partly nucleation-limited (patch start nucleates more than the single seed).
  - Item 15, threshold sensitivity: Jaccard 0.889 at V > 0.10, just under the 0.9 limit, and 0.934 at V > 0.20.

**Provisional trust, by the grading rule fixed in the plan**
- Supported: A (dividing spots exist above the saddle-node curve), C (edge placement), D (not a lattice artefact).
- Partly supported: B (the interval holds at longer runs and other thresholds), because item 15 fails. That makes the headline region partly supported.
- Not supported: E (independent of convention) and F (independent of start). That means the answer must be given per convention and per start.

**Deviations from the plan**
- **Smaller samples:** the table has only 6 interior points, so the samples came out at 56 instead of 75 (item 8), 16 instead of 30 (item 9, one point from the limit) and 34 instead of 40 (items 13 and 14).
- **Edge refinement:** the C1 edges got one bisection level (bracket 0.0005), not two.
- **Controls:** the reference-map checks are consistency tests, not independent validation, and the noise-only control is weak.

**Still to do:** inspect `phase_map.png` and `tiles.png` by eye, write the trust report, and log the hypothesis evidence and the conclusion. After that I close the plan and give the final answer with artifacts. Interactive views can't be captured here (no CLIO window open), so figures will be checked as PNGs only.