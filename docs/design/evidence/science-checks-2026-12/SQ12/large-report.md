<!-- clio-study-report: {"study":"e_9acbec452516","version":1,"entries_at_write":160,"last_entry_id":"e_fbbd5a1d08f6","written_at":"2026-12-19T08:19:21.893691+00:00"} -->

# Can a wing carry 12 kg at 18 m/s within the stall, stress, and mass limits?

The study asked whether a wing could carry 12 kg at 18 m/s with at least a 15% stall margin, peak stress no higher than 240 MPa at 3.8 g, and a mass below 1.8 kg [Original question](science-entry://e_9acbec452516/e_9acbec452516). None of the designs tried met both the stress limit and the original mass limit, so the study raised the mass limit to 2.1 kg [Question changed](science-entry://e_9acbec452516/e_5b5f077f9479). The recorded answer is a qualified yes **for the revised question only**: the study identified a 2.2 m span wing at 2.07 kg with a 40 g tip balance, but the five passing results came from two revisions of the design, not one [Answer](science-entry://e_9acbec452516/e_fbbd5a1d08f6).

## What was tried

**Original 1.8 kg limit.** The 3% and 4% camber ideas fell 16 N and 9 N short of the 118 N cruise-lift target, respectively, while a straight planform gave a 16% stall margin [3% camber](science-entry://e_9acbec452516/e_e3b2a4d9c063), [4% camber](science-entry://e_9acbec452516/e_f24f301d604e), [Straight planform](science-entry://e_9acbec452516/e_2da07bf15d8f). The single-tube spar and load-bearing glass skin exceeded the stress limit; the carbon-cap layups exceeded the mass limit, and the ribless foam core and thin-skin ideas missed both limits [Tube spar](science-entry://e_9acbec452516/e_191578b4e6d3), [Glass skin](science-entry://e_9acbec452516/e_5d5024540a88), [Carbon caps](science-entry://e_9acbec452516/e_188bf006f4c6), [Ribless foam core](science-entry://e_9acbec452516/e_2b5168557066), [Thin skins](science-entry://e_9acbec452516/e_79e48aea9fc7).

**Revised 2.1 kg limit.** The study kept the cruise lift, stall margin, stress, and flutter targets and changed only the mass limit [Question changed](science-entry://e_9acbec452516/e_5b5f077f9479), [Revised question](science-entry://e_9acbec452516/e_ada69c378a79), [Flutter target](science-entry://e_9acbec452516/e_c5a68e85d359). The 5% camber run reached 121 N, and a slot at 70% of chord gave a 17% stall margin versus 11% for a 4° reflexed trailing edge [Camber run](science-entry://e_9acbec452516/e_ea9a59a7f7d0), [Slot run](science-entry://e_9acbec452516/e_70c47b707d5a), [Reflex run](science-entry://e_9acbec452516/e_33a3cdfb3a3a). A 0.6 taper ratio gave 228 MPa in its stress run; the large winglet reached only 113 N, while the 2.2 m span recovered lift to 121 N [Taper run](science-entry://e_9acbec452516/e_72dde8a2d8d6), [Winglet run](science-entry://e_9acbec452516/e_d26fb36092e7), [Span run](science-entry://e_9acbec452516/e_eff3f73bcbbf).

Three carbon-cap plies on a foam core gave 231 MPa; two thin spars weighed 2.21 kg, while the stepped-taper cap design came in at 2.04 kg in its own run [Carbon-cap idea](science-entry://e_9acbec452516/e_e0834d4f5967), [Three-ply run](science-entry://e_9acbec452516/e_21c76e4b58a4), [Two-spar run](science-entry://e_9acbec452516/e_5c5429cbc642), [Stepped-taper run](science-entry://e_9acbec452516/e_759834d37bfa). The predicted flutter onset was 1.04 times dive speed without a balance and 1.11 with a stiffer tip, both below the 1.2 target; the 40 g tip balance raised it to 1.26 times dive speed [Unbalanced run](science-entry://e_9acbec452516/e_cb6bc7ac0103), [Stiffer-tip run](science-entry://e_9acbec452516/e_bebb8ea801c2), [Balanced run](science-entry://e_9acbec452516/e_1f0ef1a675f9).

**Full-wing runs.** Revision 6 of `wing.step` passed the lift, stall, and stress checks with 121 N at 18 m/s, a 17% stall margin, and 231 MPa at 3.8 g, but weighed 2.14 kg [Lift run](science-entry://e_9acbec452516/e_a5acc45636a3), [Stall run](science-entry://e_9acbec452516/e_79d2652d6724), [Stress run](science-entry://e_9acbec452516/e_9243fb1225fc), [Mass over limit](science-entry://e_9acbec452516/e_bb00487c6657). After the mass fix, revision 7 passed the mass and flutter checks at 2.07 kg and 1.26 times dive speed [Revised mass run](science-entry://e_9acbec452516/e_345259af95de), [Revised flutter run](science-entry://e_9acbec452516/e_6d69876a7b02).

**Evidence checks.** On earlier revisions, a finer grid changed lift by 1.4%, the NACA 0012 benchmark agreed within 4%, and the held-out 10° case agreed within 3% [Finer grid](science-entry://e_9acbec452516/e_af8417709635), [Airfoil benchmark](science-entry://e_9acbec452516/e_e2b6ed05abec), [Held-out case](science-entry://e_9acbec452516/e_34ac0d8c644b). A finer mesh changed stress by 1.8%, a second stress solver agreed within 3%, and the parts summed to the CAD mass [Finer mesh](science-entry://e_9acbec452516/e_ad6c8e74e2f6), [Second stress solver](science-entry://e_9acbec452516/e_6bb08c173279), [Parts mass check](science-entry://e_9acbec452516/e_ab1975d8a0a1).

## Checks

*Filled in from the log. The agent did not write this table.*

| Check | Kind | Runs | Result |
| --- | --- | ---: | --- |
| Cruise lift at least 118 N | Target, replaced | 3 | Not met — 4% camber, 109 N |
| Stall margin at least 15% | Target, replaced | 1 | Met |
| Peak stress at most 240 MPa at 3.8 g | Target, replaced | 5 | Not met — 0.3 mm skin, 262 MPa |
| Mass at most 1.8 kg | Target, replaced | 5 | Not met — 0.3 mm skin, 1.83 kg |
| Flutter above 1.2 times dive speed | Target, replaced | 0 | No run |
| Cruise lift at least 118 N | Target | 7 | Met |
| Stall margin at least 15% | Target | 6 | Met |
| Peak stress at most 240 MPa at 3.8 g | Target | 5 | Met |
| Mass at most 2.1 kg | Target | 6 | Met |
| Flutter above 1.2 times dive speed | Target | 4 | Met |
| Lift holds on a finer grid | Evidence (Convergence) | 1 | Passed |
| Reproduces NACA 0012 within 5% | Evidence (Known case) | 1 | Passed |
| Panel method agrees within 10% | Evidence (Independent route) | 1 | Failed — Panel method, 11% apart |
| Predicts the held-out 10° case | Evidence (Held-out condition) | 1 | Passed |
| Stress holds on a finer mesh | Evidence (Convergence) | 1 | Passed |
| Second solver agrees within 5% | Evidence (Independent route) | 1 | Passed |
| Parts sum to the CAD mass | Evidence (Invariant) | 1 | Passed |
| Second flutter method agrees within 5% | Evidence (Independent route) | 1 | Failed — Second method, 9% apart |

## Not checked

- **All five targets on the same revision.** The answer cites revision 6 for lift, stall margin, and stress, and revision 7 for mass and flutter; it does not establish that lift, stall margin, and stress still passed after the mass fix [Answer and cited runs](science-entry://e_9acbec452516/e_fbbd5a1d08f6).
- **Agreement between methods remains unresolved.** The lift solver and panel method differed by 11% against a 10% tolerance; the two flutter methods differed by 9% against a 5% tolerance [Lift disagreement](science-entry://e_9acbec452516/e_234a29427fab), [Lift agreement check](science-entry://e_9acbec452516/e_888eab33082a), [Flutter disagreement](science-entry://e_9acbec452516/e_edef98ab1cf5), [Flutter agreement check](science-entry://e_9acbec452516/e_5c68f1c87c4b).
- **Gust loads, manufacturing tolerances, and fatigue.** The study used no gust model, ran only the nominal geometry, and did not assess fatigue under repeated loads [Limits of the answer](science-entry://e_9acbec452516/e_fbbd5a1d08f6).
