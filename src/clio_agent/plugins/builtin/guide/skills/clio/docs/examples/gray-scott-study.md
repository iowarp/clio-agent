---
title: "A Gray-Scott reaction-diffusion study"
description: "Ask which feed and kill rates produce self-replicating spots in the Gray-Scott model, then inspect how pre-declared evidence checks test solver invariants, published benchmarks, resolution, and an independent spectral solver."
source: https://clio.iowarp.ai/docs/examples/gray-scott-study/
---

# A Gray-Scott reaction-diffusion study

Ask which feed and kill rates produce self-replicating spots in the Gray-Scott model, then inspect how pre-declared evidence checks test solver invariants, published benchmarks, resolution, and an independent spectral solver.

A simulation study has to distinguish a genuine property of the equation from an
artefact of the grid, time step, initial seed, or classifier. This example is a
recorded session in which the **CLIO Science** agent, asked a plain question with
no tools or checks named, planned a parameter study of the Gray-Scott
reaction-diffusion equations, declared fourteen evidence checks before running its
grid sweeps, kept every failed check honestly on the record, and narrowed its
conclusion accordingly.

## The question

The session started from a single plain request:

```text
Which feed and kill rates (F, k) give self-replicating spots in the Gray-Scott
model on a 128 x 128 periodic grid, and how far can that answer be trusted?
```

## How the study ran

1. Before running parameter sweeps, the agent wrote a session plan, opened the
   study in the [Science log](docs/science-log.md), and proposed three competing
   **Ideas** (hypotheses):
   - that the replicating `(F, k)` band in Pearson's `128 x 128` discretization is
     already converged with respect to grid spacing, box size, time step, and
     classifier threshold;
   - that self-replicating spots follow the published `epsilon`, `zeta`, and
     `lambda` classes from Pearson (1993) and Munafo across `(F, k)` without
     crossing into non-dividing classes;
   - that self-replicating spots occur only above the uniform saddle-node line
     `k >= sqrt(F) / 2 - F`.
2. It pre-declared fourteen **Evidence** checks (`declared_after_run: false`)
   covering solver positivity and boundedness invariants, synthetic spot-division
   classifier cases, a uniform blank control, six published replicating points and
   twenty-four non-dividing points, the saddle-node boundary, seed-to-seed
   reproducibility, `dt = 0.5` halving, `256 x 256` grid refinement on the same
   `1.25` box, `256 x 256` box doubling (`2.5`), a Gaussian-cluster start pattern,
   doubled horizon `T = 40,000`, classifier threshold sensitivity, an independent
   pseudo-spectral `ETDRK4` solver, and a blind visual strip audit.
3. Each `(F, k, seed)` trajectory ran from a fresh initial condition with a frozen
   classifier, logging sixteen **Runs** across four experiments and copying each
   check's `pass` or `fail` outcome straight from the recorded analysis call.

![Science log tab in Map mode showing the Gray-Scott study question, three refuted ideas with their experiments and runs, and the accepted answer](plugin-asset://guide/captures/study-map.webp)
*Map: the study question, the three competing ideas, the four experiments with their check marks, and the final answer.*

## What the checks caught

Ten evidence checks passed, one was mixed, and four failed—refuting all three
initial hypotheses and shaping what the conclusion claims:

- **Time step, box size, seed, horizon, blank control, and spectral solver passed.**
  Halving `dt` to `0.5`, doubling the box to `2.5` at fixed grid spacing, changing
  the start pattern to Gaussian clusters, extending unresolved points to
  `T = 40,000`, and cross-checking the `F = 0.030` band edge with an independent
  pseudo-spectral `ETDRK4` solver all kept the band edges within `0.001` in `k`.
- **Grid spacing (`256 x 256` on the same `1.25` box) failed.** Refining the
  finite-difference mesh shifted the replicating band by more than one `k` step,
  showing that Pearson's per-cell `128 x 128` band is specific to that discrete
  spacing rather than the continuum PDE limit.
- **Saddle-node and published-point checks failed.** Replicating spots persisted
  slightly below `k = sqrt(F) / 2 - F`, and several published `3.2`-box points did
  not divide on the smaller `1.25` periodic box.
- **Classifier threshold sensitivity failed.** Re-scoring at extreme `V` thresholds
  (`0.05` and `0.20`) and strict division-count cutoffs shifted the marginal band
  edges by more than `0.001`.

Because evidence checks test what can be trusted rather than acting as tuning
targets, the conclusion gate accepted the **Answer** with all four failed checks
standing in full view. The answer reports the exact `128 x 128` replicating band
(`F = 0.006, k = 0.043` up to `F = 0.042, k = 0.064`) while stating explicitly
that the band shifts under mesh refinement on a fixed physical box.

![Science log tab in Findings mode showing the accepted Gray-Scott answer, passed and failed evidence checks, and How we know open beside the list](plugin-asset://guide/captures/study-findings.webp)
*Findings: the accepted answer alongside both passed and failed evidence checks, with How we know tracing a check outcome to its run.*

![Science log tab in Checks mode showing the matrix of Gray-Scott evidence checks across runs with Passed, Failed, and Mixed states](plugin-asset://guide/captures/study-checks.webp)
*Checks: every pre-declared evidence check across the sixteen runs, keeping failed continuum and threshold checks visible beside passing solver controls.*

## Open the session

- [Open the Gray-Scott study](https://clio.iowarp.ai/conversations/science-checks/gray-scott/): The recorded session: the conversation, session plan, views, and Science log with all 43 entries and 14 checks. 16 MB.

The page is a self-contained archive of the actual session (`Export -> Download HTML`).
Opening it does not run the agent or contact any service.
