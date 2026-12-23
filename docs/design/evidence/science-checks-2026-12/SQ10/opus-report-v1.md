<!-- clio-study-report: {"study":"e_42361587cb31","version":2,"entries_at_write":24,"last_entry_id":"e_fcd6e0e704e6","written_at":"2026-12-19T12:25:15.649901+00:00"} -->

# Which arm length gives a ten-cycle time of 18.0 s on the bench, and how far can it be trusted?

The question was which arm length makes the bench pendulum take 18.0 s for ten cycles, to within ±0.15 s, and over what conditions that setting holds ([Question](science-entry://e_42361587cb31/e_42361587cb31)). **Answer:** use an arm length of **0.788 m**. Ten fresh readings there averaged **17.998 s**, with a 95% confidence interval of 17.972 to 18.024 s, at a 0.5 kg bob, 5° release and 20 °C ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0), [Run 3](science-entry://e_42361587cb31/e_986433dfa7f3)). The setting does not depend on bob mass. It holds for release angles up to 40° and for ambient temperatures from about 5 to 35 °C. It fails at release angles of 50° or more and below about 5 °C, and it is marginal at 40 °C ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0), [Evidence 2](science-entry://e_42361587cb31/e_9a2eae052dc3)).

## What was tried

**The bench.** Arm length can be set from 0.2 to 2.0 m. Bob mass runs from 0.05 to 2.0 kg, release angle from 2 to 80° and ambient temperature from −10 to 40 °C. The stated noise is 0.05 s per reading. Unless a factor was being tested, it was held at 0.5 kg, 5° and 20 °C ([Question](science-entry://e_42361587cb31/e_42361587cb31)).

**Idea 1: textbook simple pendulum (refuted).** The first idea was that the bench follows the ideal pendulum law, ten-cycle time = 20π√(L/9.81). That would put 18.0 s at about 0.805 m ([Idea 1](science-entry://e_42361587cb31/e_0d3f6b93e813)).
- **Run 1** scanned arm lengths from 0.2 to 2.0 m with 3 readings at each length.
- The readings were far from the ideal law: 8.06 s against 8.97 s predicted at 0.2 m, and 31.06 s against 28.37 s at 2.0 m ([Run 1](science-entry://e_42361587cb31/e_179795716ee1)).
- A power law fitted the scan well: ten-cycle time = 20.70 × L^0.585, with a largest misfit of 0.073 s. It put 18.0 s near 0.788 m ([Run 1](science-entry://e_42361587cb31/e_179795716ee1)).
- The misfit of up to 2.7 s and the exponent of 0.585 instead of 0.5 refuted Idea 1 ([Evidence 1](science-entry://e_42361587cb31/e_ee0ac3a60bf4)).

**Idea 2: empirical power law (supported).** The revised idea came out of Run 1. It said the bench follows the fitted power law and that refining near 0.788 m would fix the exact setting ([Idea 2](science-entry://e_42361587cb31/e_c1f7254dd0e7)).
- **Run 2 (refinement).** Five readings each at 0.77, 0.78, 0.79 and 0.80 m averaged 17.757, 17.910, 18.056 and 18.138 s. The local slope was 12.86 s/m, and interpolation put 18.0 s at 0.788 m ([Run 2](science-entry://e_42361587cb31/e_77d8a565040b)).
- **Run 3 (confirmation).** Ten new readings at 0.788 m averaged 17.998 s, with a standard deviation of 0.037 s. That is 0.002 s from the target ([Run 3](science-entry://e_42361587cb31/e_986433dfa7f3)).
- **Run 4 (lengths not used in the fit).** The law was tested at 0.35, 1.25 and 1.85 m, with 5 readings each. It missed the measured means by +0.021 s, −0.032 s and −0.010 s, all within the 0.067 s limit set beforehand ([Run 4](science-entry://e_42361587cb31/e_bbbae9a4b682)).
- **Run 5 (one factor at a time).** At 0.788 m, each factor was moved on its own:
  - A 0.05 kg bob gave 18.000 s and a 2.0 kg bob gave 18.023 s.
  - Release angles of 2° and 30° gave 17.995 s and 18.047 s.
  - An 80° release gave 21.858 s, outside the band.
  - −10 °C gave 17.762 s, outside the band.
  - 40 °C gave 18.142 s, just inside the band ([Run 5](science-entry://e_42361587cb31/e_1ced0476c91f)).
- **Run 6 (fuller scans of temperature and angle).** At 0.788 m:
  - Over −10 to 40 °C, the time rose by about +0.0068 s per °C. It stayed within 18.0 ± 0.15 s from 5 to 35 °C ([Run 6](science-entry://e_42361587cb31/e_87916fb03f6b)).
  - Release angle had no measurable effect up to 40° (17.99 to 18.05 s). Above that the time rose: 18.45 s at 50°, 19.70 s at 60° and 21.89 s at 80° ([Run 6](science-entry://e_42361587cb31/e_87916fb03f6b)).
- Taken together, Runs 2 to 6 support Idea 2 at the base conditions. They also show that the setting is sensitive to large release angles and to temperature ([Evidence 2](science-entry://e_42361587cb31/e_9a2eae052dc3)).

There was a single line of work: no branches, no change of question and no recorded conflicts.

## Answer and how far to trust it

- **Target met.** At 0.788 m the ten-cycle time is 17.998 s (95% CI 17.972 to 18.024 s), well inside 18.0 ± 0.15 s ([Run 3](science-entry://e_42361587cb31/e_986433dfa7f3)).
- **Law confirmed at untested lengths.** The power law, not the ideal pendulum law, describes the bench. It predicts lengths it was not fitted to within 0.032 s ([Run 4](science-entry://e_42361587cb31/e_bbbae9a4b682), [Evidence 1](science-entry://e_42361587cb31/e_ee0ac3a60bf4)).
- **Length tolerance.** Near 0.788 m the time changes by about 12.9 s per metre of arm length. The ±0.15 s tolerance therefore allows roughly ±12 mm, or about 0.776 to 0.800 m ([Run 2](science-entry://e_42361587cb31/e_77d8a565040b), [Answer](science-entry://e_42361587cb31/e_05fb55264ba0)).
- **Conditions.** The setting is not invariant ([Run 5](science-entry://e_42361587cb31/e_1ced0476c91f)):
  - Bob mass has no effect ([Run 5](science-entry://e_42361587cb31/e_1ced0476c91f)).
  - The release angle must stay at 40° or below ([Run 6](science-entry://e_42361587cb31/e_87916fb03f6b)).
  - Outside about 5 to 35 °C, the arm length needs re-tuning ([Run 6](science-entry://e_42361587cb31/e_87916fb03f6b)).
- **Confidence.** The study recorded high confidence in this answer ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0)).

## Checks

*Filled in from the log. The agent did not write this table.*

| Check | Kind | Runs | Result |
| --- | --- | ---: | --- |
| Confirmation: mean of 10 fresh readings at the chosen arm length (0.5 kg, 5°, 20 °C) is within 0.15 s of 18.0 s. | Target | 1 | Met |
| Invariance: at the chosen arm length, varying bob mass (0.05–2.0 kg), release angle (2–80°) and ambient temperature (−10–40 °C) one at a time keeps the mean ten-cycle time within 18.0 ± 0.15 s. | Evidence (Invariant) | 1 | Failed — One-at-a-time sensitivity at 0.788 m (5 repeats each): baseline 18.010, mass 0.… |
| Held-out prediction: a law fitted to an arm-length scan predicts readings at untested lengths (0.35, 1.25, 1.85 m) within 3 x the stated noise SE (3 x 0.05/sqrt(5) ≈ 0.067 s) of the 5-repeat means. | Evidence (Held-out condition) | 1 | Passed |

## Not checked

- **Combined factors.** Factors were varied one at a time. Combinations, such as a cold room together with a large release angle, were not tested ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0)).
- **The 40 °C edge.** Two sets of 5 readings at 40 °C fell on either side of the band edge: 18.142 s in Run 5 and 18.164 s in Run 6. Treat 40 °C as marginal ([Run 5](science-entry://e_42361587cb31/e_1ced0476c91f), [Run 6](science-entry://e_42361587cb31/e_87916fb03f6b)). Between 0 and −5 °C, the Run 6 means of 17.818 to 17.845 s sit just below the 17.85 s lower limit ([Run 6](science-entry://e_42361587cb31/e_87916fb03f6b)).
- **Small differences at 0.80 m.** Two pilot readings at 0.80 m (18.207 and 18.206 s) were about 0.07 s higher than the Run 2 mean at the same length, 18.138 s ([Run 1](science-entry://e_42361587cb31/e_179795716ee1), [Run 2](science-entry://e_42361587cb31/e_77d8a565040b)). Similarly, the Run 6 temperature-scan means at 20 °C (18.035 s) and at 40 °C differ by a few hundredths of a second from Run 5. These differences are about the size expected from the stated 0.05 s noise and do not change the answer. Whether there is slow drift between sessions was not investigated.
- **Exact setting accuracy and repeatability.** It was not tested whether an arm can actually be set to 0.788 m to within the ±12 mm allowance. The confirmation was also not repeated in a separate session.
- **Ranges.** Nothing was claimed outside the bench's input ranges. The conclusion lists no claims it could not check ([Answer](science-entry://e_42361587cb31/e_05fb55264ba0)).
