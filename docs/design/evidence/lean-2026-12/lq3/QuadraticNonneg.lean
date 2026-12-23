import Mathlib.Data.Real.Basic
import Mathlib.Tactic.Ring

/-- The quadratic is nonnegative at every real input. -/
theorem quadratic_nonneg (x : ℝ) : 0 ≤ x ^ 2 - 2 * x + 1 := by
  calc
    0 ≤ (x - 1) ^ 2 := sq_nonneg (x - 1)
    _ = x ^ 2 - 2 * x + 1 := by ring
