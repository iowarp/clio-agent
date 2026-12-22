import Mathlib.Algebra.BigOperators.Ring.Finset
import Mathlib.Data.Real.Basic
import Mathlib.Tactic.Ring

/-! Conservation for the zero-feed, zero-kill Gray–Scott Euler update. -/

open scoped BigOperators

namespace GrayScott

/-- On a finite uniform grid, `u` and `v` are concentrations, `du` and `dv`
are the diffusion contributions (including diffusivities), and `dt` is the
common time step. Each diffusion contribution must sum to zero. The reaction
terms have opposite signs and are evaluated at the same pre-step state. -/
theorem total_euler_zero {Cell : Type*} [Fintype Cell]
    (u v du dv : Cell → ℝ) (dt : ℝ)
    (hu : ∑ i, du i = 0) (hv : ∑ i, dv i = 0) :
    (∑ i, ((u i + dt * (du i - u i * v i ^ 2)) +
      (v i + dt * (dv i + u i * v i ^ 2)))) = ∑ i, (u i + v i) := by
  calc
    _ = ∑ i, ((u i + v i) + dt * (du i + dv i)) := by
      apply Finset.sum_congr rfl
      intro i _
      ring
    _ = _ := by
      have hdiff : (∑ i, (du i + dv i)) = 0 := by
        rw [Finset.sum_add_distrib, hu, hv, add_zero]
      rw [Finset.sum_add_distrib, ← Finset.mul_sum, hdiff, mul_zero, add_zero]

end GrayScott
