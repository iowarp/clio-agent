import Mathlib.Data.Real.Basic
import Mathlib.Tactic.FieldSimp
import Mathlib.Tactic.Linarith

/-- Equal Langmuir adsorption and desorption rates determine the coverage.
`theta` is the occupied fraction, `P` the pressure, and `ka`, `kd` the rate constants. -/
theorem langmuir_of_rate_balance (theta P ka kd : ℝ)
    (hP : 0 ≤ P) (ha : 0 ≤ ka) (hd : 0 < kd)
    (balance : ka * P * (1 - theta) = kd * theta) :
    theta = (ka / kd * P) / (1 + ka / kd * P) := by
  have hk : 0 ≤ ka / kd * P := mul_nonneg (div_nonneg ha hd.le) hP
  have hden : 0 < 1 + ka / kd * P := by linarith
  apply (eq_div_iff hden.ne').2
  have h : ka / kd * P * (1 - theta) = theta := by
    field_simp [hd.ne']
    nlinarith only [balance]
  nlinarith only [h]
