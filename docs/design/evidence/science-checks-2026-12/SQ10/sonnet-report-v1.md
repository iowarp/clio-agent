<!-- clio-study-report: {"study":"e_b1be9d1ddca1","version":1,"entries_at_write":14,"last_entry_id":"e_3e4730471fe5","written_at":"2026-12-19T12:02:49.755671+00:00"} -->

# Which arm length gives a ten-cycle time of 18.0 s (±0.15 s), and how far can it be trusted?

**Asked:** find the arm length on the bench whose time for ten cycles is 18.0 s to within 0.15 s, and say how far that can be trusted. **Answer:** an arm length of **0.784 m** (1 kg bob, 10° release, 20 °C) gave a mean of 17.955 s over 10 fresh repeats, which is 0.045 s from the target and inside the tolerance ([Run 3](science-entry://e_b1be9d1ddca1/e_1f1254e5e352), [Answer](science-entry://e_b1be9d1ddca1/e_1fd6ac7062c4)). Confidence is medium. The result holds near 20 °C but is sensitive to ambient temperature.

## What was tried

- **Question.** [The question](science-entry://e_b1be9d1ddca1/e_b1be9d1ddca1) was marked answered once 0.784 m was confirmed and its trust limits were stated.
- **Idea 1 (ideal pendulum law).** The prediction was ten_cycles = 20π√(L/9.81), which gives about 0.805 m, with mass, temperature and small angles having negligible effect ([Idea 1](science-entry://e_b1be9d1ddca1/e_7b6f4bde0f59)). It was refuted ([Idea 1](science-entry://e_b1be9d1ddca1/e_7b6f4bde0f59)).
- **Run 1 (0.805 m).** Ten repeats averaged 18.242 s, which is 0.242 s high and misses the target ([Run 1](science-entry://e_b1be9d1ddca1/e_c18315cd8e84)).
- **Revision.** The length was rescaled by the square law, (18/18.242)², to 0.784 m. This was a single tuning step.
- **Run 3 (0.784 m, fresh repeats).** The mean was 17.955 s (SD 0.057 s, standard error 0.018 s, n=10), and this passes the target ([Run 3](science-entry://e_b1be9d1ddca1/e_1f1254e5e352)).
- **Run 2 (sensitivity, 3 repeats each at 0.784 m).**
  - Mass of 0.1 and 1.9 kg shifted the mean by −0.004 and +0.027 s.
  - Release angles of 5° and 30° shifted it by +0.006 and +0.001 s.
  - Temperature of 0 °C shifted it by −0.185 s, and 35 °C by +0.104 s ([Run 2](science-entry://e_b1be9d1ddca1/e_b805e98f7e6f)).
- **Evidence.** The first and third runs support the refutation of the ideal law for this bench, and the temperature sensitivity is moderate-strength evidence on how far the answer holds ([Evidence](science-entry://e_b1be9d1ddca1/e_51d5779cde6b)).
- No branches or question changes occurred.

## Trust

- **Noise:** averaging 10 readings gives about 0.02 s uncertainty on the mean ([Run 3](science-entry://e_b1be9d1ddca1/e_1f1254e5e352)).
- **Mass and angle:** neither matters within the tested ranges, with shifts of at most 0.027 s ([Run 2](science-entry://e_b1be9d1ddca1/e_b805e98f7e6f)).
- **Temperature:** this matters. At 0 °C the mean falls about 0.23 s below 18.0 s, outside tolerance ([Run 2](science-entry://e_b1be9d1ddca1/e_b805e98f7e6f)). A linear interpolation between two points suggests the result stays within tolerance from roughly 9 to 35 °C ([Answer](science-entry://e_b1be9d1ddca1/e_1fd6ac7062c4)). That range is interpolated, not measured.

## Checks

*Filled in from the log. The agent did not write this table.*

| Check | Kind | Runs | Result |
| --- | --- | ---: | --- |
| Mean of repeated readings at the chosen arm length is within 0.15 s of 18.0 s. | Target | 2 | Met |
| Result is insensitive to the other inputs: readings at mass 0.1/1.9 kg, angle 5/30 deg, temp 0/35 degC stay within 0.15 s of the baseline. | Evidence (Invariant) | 1 | Failed — Deviations from baseline: mass 0.1/1.9 kg -0.004/+0.027 s; angle 5/30 deg +0.00… |

## Not checked

- The sensitivity runs used only 3 repeats at single points per factor ([Answer](science-entry://e_b1be9d1ddca1/e_1fd6ac7062c4)).
- The temperature trend is a two-point linear interpolation, and 40 °C and intermediate temperatures were not measured.
- The length was tuned in one step and confirmed once ([Answer](science-entry://e_b1be9d1ddca1/e_1fd6ac7062c4)).
- The objective check shows mixed state because Run 1 (0.805 m) failed and Run 3 passed. The invariance check failed on the 0 °C reading ([Run 2](science-entry://e_b1be9d1ddca1/e_b805e98f7e6f)).
- Combined effects of mass, angle and temperature varied together were not tested, and no chart of the readings was made.
