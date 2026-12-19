import Mathlib.Data.Real.Basic
import Mathlib.Tactic.Linarith

/-- For any two real numbers `a` and `b`, twice their product is at most the sum of their squares. -/
theorem two_mul_le_sum_sq (a b : ℝ) : 2 * a * b ≤ a ^ 2 + b ^ 2 := by
  nlinarith [sq_nonneg (a - b)]
