import Mathlib.Data.Real.Basic
import Mathlib.Tactic.FieldSimp
import Mathlib.Tactic.Linarith
import Mathlib.Tactic.NormNum

/-- Dropping positivity outright permits rate balance at full coverage with no desorption.
Lean totalizes division by zero, so even with that convention the formula fails. -/
theorem langmuir_without_desorption_positivity_counterexample :
    ∃ (theta P ka kd : ℝ), 0 ≤ theta ∧ theta ≤ 1 ∧ 0 ≤ P ∧ 0 ≤ ka ∧
      ka * P * (1 - theta) = kd * theta ∧
      theta ≠ (ka / kd * P) / (1 + ka / kd * P) := by
  refine ⟨1, 1, 1, 0, ?_⟩
  norm_num

/-- With nonzero desorption constant, no sign restrictions are needed.
Rate balance itself rules out a zero denominator in the coverage formula. -/
theorem langmuir_of_rate_balance_nonzero (theta P ka kd : ℝ)
    (hd : kd ≠ 0) (balance : ka * P * (1 - theta) = kd * theta) :
    theta = (ka / kd * P) / (1 + ka / kd * P) := by
  have h : ka / kd * P * (1 - theta) = theta := by
    field_simp [hd]
    nlinarith only [balance]
  have hm : theta * (1 + ka / kd * P) = ka / kd * P := by
    nlinarith only [h]
  have hden : 1 + ka / kd * P ≠ 0 := by
    intro hz
    rw [hz, mul_zero] at hm
    linarith only [hm, hz]
  exact (eq_div_iff hden).2 hm
