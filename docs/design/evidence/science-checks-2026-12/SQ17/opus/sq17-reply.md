All the simulations and checks are done, and the results are recorded in the Science log. Two things are left: the deliverable figures and report, and the written conclusion. About 5½ of the 15 compute minutes are used, and what's left needs almost none.

## The answer so far
- **Where they are:** at 20,000 steps on 128×128, self-replicating spots form a thin diagonal strip. It runs from about **(F, k) = (0.008, 0.048) to (0.048, 0.066)**, just to the right of Pearson's line where spots become possible.
- **Size:** 55 of the 546 points tested replicate at one or more noise seeds; 53 do so at both seeds.
- **Width:** the strip is only about 0.001–0.002 wide in k.
- **Upper end:** above F ≈ 0.046, the edge of the strip turns into stripes instead of spots.

## How far it can be trusted

**The physics.** Each test reran 30 points near the strip (12 for the finer grid) with one setting changed. All passed.

| Test | What changed | Points that changed label | Allowed |
|---|---|---|---|
| Run length | 100,000 steps | 1 of 30 | 3 |
| Time step | Δt = 0.5 | 1 of 30 | 3 |
| Grid spacing | halved | 0 of 12 | 2 |
| Domain size | 256² at the same spacing | 1 of 30 | 3 |
| Convention | Karl Sims' settings | 3 of 30 | 3 (borderline) |
| Starting square | 40×40 cells | 1 of 30 | 3 |

- Most single changes are the same point, (0.034, 0.063), which sits right on the edge. It has spots mixed with stripes, and small changes tip it over to replicating.
- With Sims' settings, the edge where spots die out at high k moved in by about one k-step (0.001).
- Pearson's published ζ point (0.022, 0.061) dies out here even with the larger starting square, so that disagreement doesn't come from the start.

**Checking by eye.** I labelled 32 runs from unlabelled time-lapse strips (shown in the four sheets you have), and 31 matched the automatic labels. The one miss, (0.014, 0.051), is an edge run with spots mixed with crescents.

**The detection rules: this test failed.** I set beforehand that no single tweak to the detection rules should change more than 10% of labels near the strip. Four of the ten tweaks did:
- requiring a pattern made only of spots (share = 1.0) changed 13%;
- a smaller maximum spot size changed 10.4%;
- both alternative brightness cut-offs (0.05 and 0.15) changed 13%.

The changes fall mostly at the low-F end (F 0.008–0.016) and on the strip's edges. In those runs a few spots are mixed with crescents or large blobs. So the strip's position is reliable, but how many edge points count as "replicating" depends on how strictly you require only spots, especially below F ≈ 0.016.

**Published classes.** 13 of 14 test points matched their published class. The miss, α at (0.014, 0.053), is in the same low-F zone.

## Still to do
- The parameter map, robustness map and image gallery, plus the points table and `REPORT.md`, all viewed and registered.
- The conclusion, giving the edge uncertainty in F and k and including the failed detection-rule test.

Say "continue" and I'll finish them.