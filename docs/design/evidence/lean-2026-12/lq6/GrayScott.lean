import Mathlib.Analysis.Real.Sqrt
import Mathlib.Tactic.Linarith
import Mathlib.Tactic.LinearCombination
import Mathlib.Tactic.Ring

namespace GrayScott

/-- The nontrivial steady-state equations for concentrations `u`, `v`. -/
def Nontrivial (F k u v : ℝ) : Prop :=
  v ≠ 0 ∧ -u * v^2 + F * (1 - u) = 0 ∧ u * v^2 - (F + k) * v = 0

/-- Discriminant for the steady-state equation in `u`. -/
noncomputable def discr (F k : ℝ) : ℝ := 1 - 4 * (F + k)^2 / F

/-- Classification of all nontrivial steady states for positive feed and total loss. -/
theorem classify (F k u v : ℝ) (hF : 0 < F) (ha : 0 < F + k) :
    Nontrivial F k u v ↔
      0 ≤ discr F k ∧ v = (F + k) / u ∧
        (u = (1 + Real.sqrt (discr F k)) / 2 ∨
         u = (1 - Real.sqrt (discr F k)) / 2) := by
  have hdiv : ((F + k)^2 / F) * F = (F + k)^2 :=
    ((div_eq_iff (ne_of_gt hF)).mp (rfl : (F + k)^2 / F = (F + k)^2 / F)).symm
  have hsq : (2 * u - 1)^2 = discr F k ↔ F * u * (1 - u) = (F + k)^2 := by
    unfold discr
    constructor
    · intro h
      linear_combination -F / 4 * h + hdiv
    · intro h
      have he : F * ((2 * u - 1)^2 - (1 - 4 * (F + k)^2 / F)) = 0 := by
        linear_combination -4 * h + 4 * hdiv
      have hz := (mul_eq_zero.mp he).resolve_left (ne_of_gt hF)
      linarith
  constructor
  · rintro ⟨hv, h1, h2⟩
    have hvprod : v * (u * v - (F + k)) = 0 := by
      linear_combination h2
    have huv : u * v = F + k := sub_eq_zero.mp ((mul_eq_zero.mp hvprod).resolve_left hv)
    have hu : u ≠ 0 := by
      intro hz
      rw [hz, zero_mul] at huv
      exact (ne_of_gt ha) huv.symm
    have hquad : F * u * (1 - u) = (F + k)^2 := by
      linear_combination u * h1 + (u * v + (F + k)) * huv
    have he := hsq.mpr hquad
    have hd : 0 ≤ discr F k := he ▸ sq_nonneg (2 * u - 1)
    refine ⟨hd, (eq_div_iff hu).mpr (by simpa [mul_comm] using huv), ?_⟩
    have hroot := Real.sq_sqrt hd
    have hz : (2 * u - 1 - Real.sqrt (discr F k)) *
        (2 * u - 1 + Real.sqrt (discr F k)) = 0 := by
      linear_combination he - hroot
    rcases mul_eq_zero.mp hz with hp | hm
    · left; linarith
    · right; linarith
  · rintro ⟨hd, rfl, hr⟩
    have hroot := Real.sq_sqrt hd
    have he : (2 * u - 1)^2 = discr F k := by
      rcases hr with rfl | rfl <;> linear_combination hroot
    have hquad := hsq.mp he
    have hu : u ≠ 0 := by
      intro hz
      rw [hz, mul_zero, zero_mul] at hquad
      exact (ne_of_gt (by positivity : 0 < (F + k)^2)) hquad.symm
    have hv : (F + k) / u ≠ 0 := div_ne_zero (ne_of_gt ha) hu
    let v := (F + k) / u
    change Nontrivial F k u v
    have huv : v * u = F + k := ((div_eq_iff hu).mp (rfl : v = (F + k) / u)).symm
    have he1 : u * (-u * v^2 + F * (1 - u)) = 0 := by
      linear_combination hquad - (v * u + (F + k)) * huv
    refine ⟨hv, (mul_eq_zero.mp he1).resolve_left hu, ?_⟩
    linear_combination v * huv

/-- Existence is equivalent to nonnegativity of the discriminant. -/
theorem exists_iff (F k : ℝ) (hF : 0 < F) (ha : 0 < F + k) :
    (∃ u v, Nontrivial F k u v) ↔ 0 ≤ discr F k := by
  constructor
  · rintro ⟨u, v, hs⟩
    exact ((classify F k u v hF ha).mp hs).1
  · intro hd
    let u := (1 + Real.sqrt (discr F k)) / 2
    exact ⟨u, (F + k) / u, (classify F k u _ hF ha).mpr ⟨hd, rfl, Or.inl rfl⟩⟩

end GrayScott
