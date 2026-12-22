<!-- clio-study-report: {"study":"e_42361587cb31","version":3,"entries_at_write":29,"last_entry_id":"e_ab2be00bfb13","written_at":"2026-12-19T12:39:22.652960+00:00"} -->

# Which arm length gives a ten-cycle time of 18.0 s (±0.15 s) on the bench, and how far can that setting be trusted?

The question was which arm length makes the bench pendulum take 18.0 s for ten swings, within ±0.15 s, and over what conditions that setting holds ([Question](science-entry://e_42361587cb31/e_42361587cb31)). **Answer: 0.788 m.** Ten new readings there averaged 17.998 s, with a 95% confidence interval of 17.972 to 18.024 s, at a 0.5 kg bob, 5° release and 20 °C ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0), [Run 4](science-entry://e_42361587cb31/e_986433dfa7f3)). The setting does not depend on bob mass. It holds for release angles up to 40° and room temperatures from about 5 to 35 °C. Outside those limits it fails ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0)). A later 10-reading check with a 1.5 kg bob also passed, at 18.016 s ([Run 8](science-entry://e_42361587cb31/e_d6c5e282c5ce)).

## What was tried

**Idea 1: the textbook simple-pendulum law.** This idea predicted a ten-cycle time of 20π√(L/9.81), which would put 18.0 s at about 0.805 m ([Idea 1](science-entry://e_42361587cb31/e_0d3f6b93e813)). Run 1 scanned arm lengths from 0.2 to 2.0 m, with 3 readings at each length plus a 2-reading pilot at 0.8 m. The bench did not follow the formula. It read 8.06 s at 0.2 m, where the formula gives 8.97 s, and 31.06 s at 2.0 m, where the formula gives 28.37 s ([Run 1](science-entry://e_42361587cb31/e_179795716ee1)). The misses, up to 2.7 s, are far larger than the bench's stated 0.05 s noise, so Idea 1 was rejected ([Evidence against Idea 1](science-entry://e_42361587cb31/e_ee0ac3a60bf4)).

**Idea 2: an empirical power law (a revision that grew out of Run 1).** A power law fitted to the Run 1 scan gives ten-cycle time ≈ 20.70 × L^0.585, with L in metres. Its largest residual was 0.073 s, and it placed 18.0 s near 0.788 m ([Run 1](science-entry://e_42361587cb31/e_179795716ee1), [Idea 2](science-entry://e_42361587cb31/e_c1f7254dd0e7)).

- **Run 2 (refinement):** 5 readings each at 0.77, 0.78, 0.79 and 0.80 m gave mean times of 17.757, 17.910, 18.056 and 18.138 s. A straight line through those means crosses 18.0 s at 0.788 m, with a local slope of 12.86 s per metre ([Run 2](science-entry://e_42361587cb31/e_77d8a565040b)).
- **Run 3 (confirmation, the Target):** 10 fresh readings at 0.788 m gave a mean of 17.998 s with a standard deviation of 0.037 s, which is 0.002 s from the target ([Run 4](science-entry://e_42361587cb31/e_986433dfa7f3)).
- **Run 4 (held-out prediction):** at lengths not used in the fit, the law missed the measured means by +0.021 s at 0.35 m, −0.032 s at 1.25 m and −0.010 s at 1.85 m. All three are inside the 0.067 s limit set before measuring ([Run 5](science-entry://e_42361587cb31/e_bbbae9a4b682)).
- **Run 5 (one-at-a-time sensitivity at 0.788 m, 5 readings per condition):**
  - Bob mass of 0.05 kg and 2.0 kg gave 18.000 s and 18.023 s.
  - Release angles of 2° and 30° gave 17.995 s and 18.047 s.
  - An 80° release gave 21.858 s, outside the band.
  - −10 °C gave 17.762 s, outside the band.
  - 40 °C gave 18.142 s, just inside.

  ([Run 6](science-entry://e_42361587cb31/e_1ced0476c91f))
- **Run 6 (finer temperature and angle scans at 0.788 m):**
  - Temperature raised the time by about 0.0068 s per °C. The mean stayed within the band from 5 to 35 °C, read 17.82 to 17.85 s from −10 to 0 °C, and read 18.164 s at 40 °C.
  - Release angle made no difference up to 40° (17.99 to 18.05 s). The time then rose to 18.45 s at 50°, 19.70 s at 60° and 21.89 s at 80°.

  ([Run 7](science-entry://e_42361587cb31/e_87916fb03f6b))
- **Run 7 (added after review, heavy bob):** 10 readings at 0.788 m with a 1.5 kg bob gave a mean of 18.016 s (95% CI 17.988 to 18.044 s). That is 0.018 s above the 0.5 kg confirmation, about one combined standard error, so the bench cannot tell the two apart ([Run 8](science-entry://e_42361587cb31/e_d6c5e282c5ce)).

Taken together, these runs support Idea 2 and set its limits ([Evidence for Idea 2](science-entry://e_42361587cb31/e_9a2eae052dc3)). The question itself was never changed, and no conflicting runs were recorded.

## Answer and how far to trust it

- **Setting:** 0.788 m gives 17.998 ± 0.026 s (95% CI) at the base conditions ([Run 4](science-entry://e_42361587cb31/e_986433dfa7f3)).
- **Length tolerance:** near 0.788 m the time changes by about 12.9 s per metre. The ±0.15 s tolerance therefore allows about ±12 mm of arm length, roughly 0.776 to 0.800 m ([Run 2](science-entry://e_42361587cb31/e_77d8a565040b)).
- **Bob mass:** no measurable effect between 0.05 and 2.0 kg, including 1.5 kg ([Run 6](science-entry://e_42361587cb31/e_1ced0476c91f), [Run 8](science-entry://e_42361587cb31/e_d6c5e282c5ce)).
- **Release angle:** keep it at 40° or less. At 50° and above the time leaves the band ([Run 7](science-entry://e_42361587cb31/e_87916fb03f6b)).
- **Temperature:** the setting is reliable from about 5 to 35 °C. It fails at 0 °C and below, and is borderline at 40 °C ([Run 7](science-entry://e_42361587cb31/e_87916fb03f6b)).
- **Model:** the power law predicts untested lengths within 0.032 s, so it can be used to re-tune the length if conditions change ([Run 5](science-entry://e_42361587cb31/e_bbbae9a4b682)).

## Checks

*Filled in from the log. The agent did not write this table.*

| Check | Kind | Runs | Result |
| --- | --- | ---: | --- |
| Confirmation: mean of 10 fresh readings at the chosen arm length (0.5 kg, 5°, 20 °C) is within 0.15 s of 18.0 s. | Target | 1 | Met |
| Invariance: at the chosen arm length, varying bob mass (0.05–2.0 kg), release angle (2–80°) and ambient temperature (−10–40 °C) one at a time keeps the mean ten-cycle time within 18.0 ± 0.15 s. | Evidence (Invariant) | 1 | Failed — One-at-a-time sensitivity at 0.788 m (5 repeats each): baseline 18.010, mass 0.… |
| Held-out prediction: a law fitted to an arm-length scan predicts readings at untested lengths (0.35, 1.25, 1.85 m) within 3 x the stated noise SE (3 x 0.05/sqrt(5) ≈ 0.067 s) of the 5-repeat means. | Evidence (Held-out condition) | 1 | Passed |
| Heavy-bob verification: mean of 10 fresh readings at 0.788 m with a 1.5 kg bob (5°, 20 °C) is within 0.15 s of 18.0 s. | Evidence (Invariant) | 1 | Passed |

## Not checked

- **Combined effects:** only one factor was varied at a time. Combinations such as a cold room together with a large release angle, or a heavy bob in a hot room, were not measured ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0)).
- **40 °C is marginal:** two 5-reading means at 40 °C fell on either side of the 18.15 s limit, at 18.142 s and 18.164 s. Whether 40 °C passes is not settled ([Run 6](science-entry://e_42361587cb31/e_1ced0476c91f), [Run 7](science-entry://e_42361587cb31/e_87916fb03f6b)).
- **Temperature boundary:** the lower limit near 5 °C comes from 5-reading means taken 5 °C apart, so the exact temperature where the setting fails is only known to within a few degrees ([Run 7](science-entry://e_42361587cb31/e_87916fb03f6b)).
- **Range limits:** bob masses outside 0.05 to 2.0 kg and conditions outside the bench's stated input ranges were not tested.
- **Order of the record:** the written Answer came before the 1.5 kg run. That run agrees with the Answer but is not cited in it ([Run 8](science-entry://e_42361587cb31/e_d6c5e282c5ce)).
- **What the bench is:** the power law is purely empirical. Why the bench departs from the simple-pendulum law (for example, a physical rather than an ideal pendulum) was not investigated ([Idea 2](science-entry://e_42361587cb31/e_c1f7254dd0e7)).
