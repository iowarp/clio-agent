module

public import Mathlib.Basic.Real.Basic
import Mathlib.Tactic.Ring

/-! # One-dimensional elastic collisions -/

/-- For fixed masses `m₁`, `m₂` and signed velocities `u₁`, `u₂` before and
`v₁`, `v₂` after, momentum conservation and reversal of relative velocity
imply conservation of total kinetic energy. -/
public theorem elastic_collision_kinetic_energy
    (m₁ m₂ u₁ u₂ v₁ v₂ : ℝ)
    (momentum : m₁ * u₁ + m₂ * u₂ = m₁ * v₁ + m₂ * v₂)
    (elastic : v₁ - v₂ = -(u₁ - u₂)) :
    m₁ * u₁ ^ 2 / 2 + m₂ * u₂ ^ 2 / 2 = m₁ * v₁ ^ 2 / 2 + m₂ * v₂ ^ 2 / 2 := by
  have hsum : u₁ + v₁ = u₂ + v₂ := calc
    u₁ + v₁ = u₂ + v₂ + ((v₁ - v₂) + (u₁ - u₂)) := by ring
    _ = u₂ + v₂ := by rw [elastic]; ring
  calc
    _ = ((u₁ + v₁) * (m₁ * u₁ - m₁ * v₁) +
        (u₂ + v₂) * (m₂ * u₂ - m₂ * v₂)) / 2 +
        (m₁ * v₁ ^ 2 / 2 + m₂ * v₂ ^ 2 / 2) := by ring
    _ = (u₂ + v₂) * ((m₁ * u₁ + m₂ * u₂) - (m₁ * v₁ + m₂ * v₂)) / 2 +
        (m₁ * v₁ ^ 2 / 2 + m₂ * v₂ ^ 2 / 2) := by rw [hsum]; ring
    _ = _ := by rw [momentum]; ring
