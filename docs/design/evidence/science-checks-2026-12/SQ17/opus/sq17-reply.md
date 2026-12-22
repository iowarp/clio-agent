The map is done. The three trust tests are still running, and none of them has recorded a result yet. Everything below comes from what's recorded in the Science log.

**The 25-point map is done** (all 25 settings ran and were classified, in 33 s). Final spot counts are in brackets:

| F \ k | 0.054 | 0.058 | 0.062 | 0.066 | 0.070 |
|---|---|---|---|---|---|
| 0.014 | spots, not copying (34) | fade-out | fade-out | fade-out | fade-out |
| 0.022 | maze/patch | **copying, never settles (76)** | fade-out | fade-out | fade-out |
| 0.030 | maze/patch | maze/patch | **copying, settles (110)** | fade-out | fade-out |
| 0.038 | maze/patch | maze/patch | maze/patch | fade-out | fade-out |
| 0.046 | maze/patch | maze/patch | maze/patch | **copying, still growing (74)** | fade-out |

- **Self-copying spots appear at 3 of the 25 settings.** All 3 sit on a thin diagonal just below the edge of the fade-out region. Only (F 0.030, k 0.062) settles at a fixed count.
- **The pictures match the labels.** The other agent compared the picture of each final pattern against its label and found no panel that disagrees. Note that at (0.046, 0.066) the "never settles" label really means the count was still rising (46 → 74) when the run ended.
- **My first location idea partly failed.** All 3 copying settings lie inside the range I predicted. But they don't form one connected band on this coarse grid, because (0.046, 0.066) is cut off from the other two. The likely reason is that the copying strip is narrower than one grid step, but this map can't confirm that.

**Still running:** the three trust tests on 7 settings near the edge:
- calculation method (smaller time step, different diffusion formula);
- starting conditions (different random start, round starting shape, twice the run length);
- spot-counting rules (looser and tighter).

A final step then gathers their results.

**A problem with the held-out test.** The 8 held-out settings were drawn as the plan said, from the copying settings' range plus one grid step. But because those 3 settings run corner to corner across the map, that range covers the whole map. As a result, none of the 8 is predicted to have copying spots: 6 are predicted to fade out and 2 to form mazes or patches. The test could pass without checking the spot region at all.

When the trust tests finish, I'll show you the map with the pictures, the trust-test results and this held-out set. I'll also suggest redrawing the held-out settings from the narrow strip along that diagonal. No held-out settings will run until you say go.