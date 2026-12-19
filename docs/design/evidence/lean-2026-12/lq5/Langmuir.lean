import Mathlib.Tactic.Linarith
import Mathlib.Tactic.Ring
import Mathlib.Algebra.Order.Field.Basic
import Mathlib.Data.Real.Basic

/-- Equal Langmuir rates determine the fractional coverage `θ` at pressure `P`.
`ka` and `kd` are the adsorption and desorption rate constants. -/
theorem langmuir_of_rate_balance (θ P ka kd : ℝ)
    (hP : 0 ≤ P) (ha : 0 ≤ ka) (hd : 0 < kd)
    (hbal : ka * P * (1 - θ) = kd * θ) :
    θ = ((ka / kd) * P) / (1 + (ka / kd) * P) := by
  let q := (ka / kd) * P
  change θ = q / (1 + q)
  have hk : kd ≠ 0 := ne_of_gt hd
  have hq : 0 ≤ q := mul_nonneg (div_nonneg ha hd.le) hP
  have hscale : kd * q = ka * P := by
    dsimp [q]
    rw [← mul_assoc, mul_comm kd (ka / kd), div_mul_cancel₀ _ hk]
  have hnorm : q * (1 - θ) = θ := by
    apply mul_left_cancel₀ hk
    rw [← mul_assoc, hscale]
    exact hbal
  apply (eq_div_iff (show 1 + q ≠ 0 by linarith)).2
  linarith only [hnorm]
