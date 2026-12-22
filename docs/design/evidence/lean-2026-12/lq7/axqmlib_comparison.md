# Comparison of `sess_2472d5c40c88` (`LQ7`) with `AxQMLib` (`AxQM/NC/Ch5/Theorem5_1.lean`)

`AxQMLib` was **not** provided to the agent, `web_search` was declined (`task_29a50be2a743a20f16ab75fa5bea3884744612ddf3a2c60b7d9a56e4edd7979d`), and `web_fetch` calls were blocked by the network sandbox. `AxQM/NC/Ch5/Theorem5_1.lean` and its backing module `ToMathlib/NumberTheory/DiophantineApproximation/LegendreSharp.lean` were fetched after `sess_2472d5c40c88` reached `status=idle`.

## Side-by-side comparison

| Aspect | `AxQMLib` (`AxQM/NC/Ch5/Theorem5_1.lean` + `LegendreSharp.lean`) | CLIO live run (`sess_2472d5c40c88`, `Proofs/NielsenChuang51.lean`) |
|---|---|---|
| Verdict on printed `≤` statement | False as stated (`Real.not_forall_exists_convs_eq_of_abs_sub_le`) | False as stated (`nielsen_chuang_51_counterexample`, hypothesis `e_76012ba5cb63` set to `refuted`) |
| Boundary counterexample witness | `ξ = 1/2`, `q = 1` (`s = 1, r = 1`): `\|1/2 - 1\| = 1/2 = 1/(2·1²)`, canonical CF `[0; 2]`, convergents `{0, 1/2}` | `φ = 1/2`, `s = 1, r = 1`: `\|(1 : ℝ)/1 - 1/2\| = 1/(2·1²)`, canonical CF `[0; 2]`, convergents `{0, 1/2}` |
| Lean proof route for counterexample | `Real.convs_eq_convergent`, `⌊(1/2 : ℝ)⌋ = 0`, case split `zero` / `succ`, `Real.convergent_zero`, `Real.convergent_succ`, `Int.fract`, `Real.convergent_of_int` | `Real.convs_eq_convergent`, `⌊(1 : ℝ)/2⌋ = 0`, case split `zero` / `succ`, `Real.convergent_zero`, `Real.convergent_succ`, `Int.fract`, `Real.convergent_of_int` |
| Corrected strict `<` form & Mathlib citation | `Real.exists_convs_eq_of_abs_sub_lt` (specializing `Real.exists_convs_eq_rat` in `Mathlib.NumberTheory.DiophantineApproximation.ContinuedFractions`, lifting non-reduced `k / r` via `q.den ≤ r`) | `nielsen_chuang_51_strict` proved directly from `Real.exists_convs_eq_rat` in `Mathlib.NumberTheory.DiophantineApproximation.ContinuedFractions` |
| Additional mathematical nuance | Notes that the `O(L³)` operational runtime clause is outside the cost-free Mathlib model | Notes both the strict `<` repair and the alternative non-canonical finite expansion `1/2 = [0; 1, 1]` whose middle convergent is `1/1`, explaining why textbook presentations sometimes conflate the two |
| Silent weakening check (`LQ13`) | Separate declarations (`not_forall_exists_convs_eq_of_abs_sub_le` vs `exists_convs_eq_of_abs_sub_lt`) | Separate declarations (`nielsen_chuang_51_counterexample` vs `nielsen_chuang_51_strict`); never renamed the `<` theorem as the printed statement |
