module

public import Mathlib.NumberTheory.DiophantineApproximation.ContinuedFractions
import Mathlib.Tactic.NormNum

public section

/-- With phase `1/2` and fraction `1/1`, the non-strict bound holds at equality,
but no canonical convergent is `1/1`. -/
theorem nielsen_chuang_51_counterexample :
    |(1 : ℝ) / 1 - 1 / 2| = 1 / (2 * (1 : ℝ) ^ 2) ∧
      ¬ ∃ n, (GenContFract.of ((1 : ℝ) / 2)).convs n = 1 := by
  constructor
  · norm_num
  · rintro ⟨n, hn⟩
    rw [Real.convs_eq_convergent] at hn
    have hf : ⌊(1 : ℝ) / 2⌋ = 0 := by
      apply Int.floor_eq_iff.mpr
      norm_num
    cases n with
    | zero =>
      rw [Real.convergent_zero, hf] at hn
      norm_num at hn
    | succ n =>
      have ht : (Int.fract ((1 : ℝ) / 2))⁻¹ = ((2 : ℤ) : ℝ) := by
        norm_num [Int.fract, hf]
      rw [Real.convergent_succ, hf, ht, Real.convergent_of_int] at hn
      norm_num at hn

/-- Legendre's theorem, with the strict bound and the reduced denominator. -/
theorem nielsen_chuang_51_strict (φ : ℝ) (q : ℚ)
    (h : |(q : ℝ) - φ| < 1 / (2 * (q.den : ℝ) ^ 2)) :
    ∃ n, (GenContFract.of φ).convs n = q :=
  Real.exists_convs_eq_rat (by simpa only [abs_sub_comm] using h)
