-- For any two natural numbers m and n, their sum is unchanged by swapping them.
-- There are no additional hypotheses.
theorem natAdditionComm (m n : Nat) : m + n = n + m := by
  exact Nat.add_comm m n
