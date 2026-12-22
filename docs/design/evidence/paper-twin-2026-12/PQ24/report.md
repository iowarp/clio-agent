# Error audit of six supplied papers

This was a targeted audit, not a proof certification. A passed check applies only to the statement, case, or metadata fields tested. Page numbers below are 1-based PDF page numbers.

## At a glance

| Supplied version | Decisive checks | Held | Confirmed findings | Readings |
|---|---:|---:|---:|---:|
| arXiv:2406.01892v5 | 7 | 5 | 2 | 0 |
| arXiv:2407.09178v5 | 10 | 2 | 8 | 1 |
| arXiv:2402.01549v4 | 12 | 4 | 8 | 2 |
| arXiv:2407.04410v5 | 10 | 4 | 6 | 1 |
| arXiv:2406.06431v3 | 5 | 3 | 2 | 0 |
| arXiv:2402.10318v3 | 11 | 5 | 6 | 1 |

## On the triviality of the unramified Iwasawa modules of the maximal multiple $\mathbb{Z}_p$-extensions

arXiv:2406.01892v5. [Supplied PDF](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/papers/pdfs/math_cs_03_v5.pdf), [annotated copy](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/twins/math_cs_03_v5/paper/annotated.pdf).

- **Confirmed, p. 42, Example 5.1.2 (m = 11):** In the reported cyclic group of order 24, eighth powers project onto its order-3 subgroup. If both powered classes are principal, the splitting quotient retains all of that subgroup; the printed triviality conclusion does not follow and is contradicted by those premises. Audit observation: `e_fe1f7c76a181`.
- **Confirmed, p. 42, Example 5.1.2 (m = 17):** In the reported cyclic group of order 120, fortieth powers project onto its order-3 subgroup. A single nonprincipal powered class generates that entire subgroup, making the splitting quotient trivial; the printed nontriviality conclusion is contradicted by those premises. Audit observation: `e_56387566481e`.
- **Not tested, p. 41, §5 Examples:** No author-supplied scripts, logs or underlying data located in the supplied materials or the inspected arXiv landing page; original computations not reproduced. Audit observation: `e_b5b2c1c371cf`.

**Coverage**

- **Mathematics:** Cyclic ray-class splitting quotients in Example 5.1.2; finite-field equivalence of (5.1)/(5.2) over six fields; one parameter check of the minus branch of equation (4.4). Not a full theorem or proof audit.
- **Agreement with itself:** Checked the prime-to-p exponent for each stated powered prime pair in the degree-six examples. Other tables/figures not exhaustively audited.
- **Data:** §5 reports computed examples. No independent scripts, underlying outputs or dataset identified in supplied PDF and arXiv landing page; class numbers, ray class groups and powered prime classes not independently recomputed.
- **References:** Checked [27] title, year, journal and page range against Crossref, and [28] version/year against official release. Other references not audited.

## Shafarevich-Tate groups of holomorphic Lagrangian fibrations II

arXiv:2407.09178v5. [Supplied PDF](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/papers/pdfs/math_cs_07_v5.pdf), [annotated copy](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/twins/math_cs_07_v5/paper/annotated.pdf).

- **Confirmed, p. 28, Proposition 6.3.9:** The statement tests H²(X), but the proof (p. 29) and Theorem D (p. 3) test H²(Xᵠ). A Kähler class on untwisted X restricts nontrivially to a smooth fiber regardless of the twist, so the printed condition does not distinguish the two cases. Audit observation: `e_32c3fb315911`.
- **Confirmed, p. 26, Lemma 6.3.1:** The “in particular” sentence names R¹π∗ℤ. The first Chern class, a closed (1,1)-form, and the displayed sheaf equality concern degree two, R²π∗ℤ. Audit observation: `e_72920898ce6b`.
- **Confirmed, p. 29, §6.3.12, proof of Theorem E:** The map f has source Xᵠ but the pullback class is printed in H²(X, ℝ). The next sentence restricts that class to a fiber of the twisted fibration. Audit observation: `e_c1338462d86e`.
- **Confirmed, p. 10, §3.1.5, Step 1:** The fiber equality h⁰(O)=1 over the regular locus is stated in Remark 2.1.15 (p. 7); §2.1.12 (p. 6) discusses pushforwards and does not state that fiber equality. Audit observation: `e_f9106a7106b6`.
- **Confirmed, p. 30, Reference [GJH03]:** The chapter title and pages 69–159 match DOI 10.1007/978-3-642-19004-9_2, which has one author, whereas the entry lists three. The in-text citation (p. 4) points to Part III, which is a different chapter on pp. 161–225 (DOI 10.1007/978-3-642-19004-9_3). Audit observation: `e_580fbc9d337f`.
- **Confirmed, p. 29, Remark 6.3.13:** The remark constructs BGⁿ(S) and defines its fibration, but its final restriction map names the domain cohomology H²(BGⁿ(A)). Audit observation: `e_8f06f4e8b3fe`.
- **Confirmed, p. 20, Immediately after Theorem 5.4.2:** The forward pointer is §5.4.6, which presents the chamber decomposition (p. 21); the proof of part (1) is in §5.4.10 (p. 22). Audit observation: `e_2921c531409e`.
- **Confirmed, p. 10, Lemma 3.1.4, proof Step 1:** On the Q-factorial surface xy=z² (the ±1 quotient of the affine plane), the Weil divisor D=(x,z) is Cartier off the vertex, and 2D=div(x). Its ideal needs both x and z at the vertex, so D is not Cartier there. O(D) on the punctured surface cannot extend as a line bundle; a positive tensor power does. This concerns the asserted extension step, not the lemma’s conclusion. Audit observation: `e_3c13553bac4d`.
- **Review note, p. 22, Lemma 5.4.8:** Disjointness uses distinct marked points in Theorem 5.4.7. Lemma 5.4.8 says “two” without explicitly restating distinctness; this can be read as implying distinct points. Not counted as an error. Audit observation: `e_76b49d7754a6`.
- **Not tested, p. 29, Remark 6.3.13:** No empirical data, tables, plots or repository links were identified in the supplied theoretical paper or its arXiv record (https://arxiv.org/abs/2407.09178). No deposited measurement comparison was possible. Audit observation: `e_4a9c5893e1bf`.
- **Not tested, p. 29, Remark 6.3.13 / Reference [Gua95]:** The publisher metadata for [Gua95] was accessible, but the full statement of its Theorem 2 was not available in the retrieved record; the cited value and its dimension range are not independently verified. Audit observation: `e_16747d198625`.

**Coverage**

- **Mathematics:** Selected scope: exact linear step in Proposition 6.3.10; Q-factorial extension in Lemma 3.1.4; distinctness reading in Lemma 5.4.8. No global proof verification.
- **Agreement with itself:** Targeted comparisons on pp. 10, 20–22, 26, 28–29, against cited internal text and visible PDF glyphs. Not an exhaustive cross-reference or theorem review.
- **Data:** No deposited empirical source values located in the paper or arXiv record; no data reproduction, simulation provenance, or figure comparisons performed.
- **References:** Targeted publisher/Crossref comparisons for [Hwa08] and [GJH03] only. [Gua95, Theorem 2] full text unavailable in retrieved materials. Remaining references not verified.

## Quantum advantage in zero-error function computation with side information

arXiv:2402.01549v4. [Supplied PDF](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/papers/pdfs/math_cs_10_v4.pdf), [annotated copy](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/twins/math_cs_10_v4/paper/annotated.pdf).

- **Confirmed, p. 9, §I-C, graph-product sandwich:** The overview prints an OR power with exponent n both in prose and in the inequality; Proposition 3 uses exponent m for the same m-instance graph. Audit observation: `e_25f1c404e8ec`.
- **Confirmed, p. 15, §IV, derivation beneath Eq. (4):** The derivation below Eq. (4) cites Lemma 1(b), which bounds independence number by theta. The displayed inequalities instead use the edge-inclusion monotonicity in Lemma 1(a). Audit observation: `e_3083e68d71f8`.
- **Confirmed, p. 41, Appendix H, proof of Lemma 7(c):** For the fully supported two-symbol identity function, G=K₂ and the two-instance graph is K₄ (all 6 pairs are confusable). It cannot be colored with χ(G)=2 colors. The lemma on p. 28 uses χ(G^(m)), not χ(G), and its bound is not contradicted by this example. Audit observation: `e_f1eb1ffe34af`.
- **Confirmed, p. 14, Theorem 2(a), edge-incidence construction:** For K₂ plus one isolate, the printed construction has [1, 1, 0] positive-support candidates at its vertices, so it violates Assumption 1 (p. 12) at the isolate. For a one-vertex edgeless input its whole sample space is empty, so no joint pmf exists by this recipe. This is a gap in the construction, not a counterexample to the existence statement. Audit observation: `e_e962c9b84f38`.
- **Confirmed, p. 41, Appendix H, Eq. (11) in proof of Lemma 7(e):** An optimal 4:2 coloring of K₂ may have S₁=S₂={u} and S₃=S₄={v}. Eq. (11) gives the only positive-probability outcome {u} mass 1/2 given u because Z is set-valued. Summing over distinct outcomes gives 1/2, not 1; therefore the entropy step on p. 42 does not follow from the printed distribution. Audit observation: `e_36c276cac272`.
- **Confirmed, p. 19, §V-B1, proof of Proposition 6, OR-power display:** The display starts with ≥, justified by (3), followed by =, justified by Proposition 2(a). The prose below it calls each of these the first equality. Audit observation: `e_a5697454ccfc`.
- **Confirmed, p. 10, §II, definition of subgraph:** The definition prints E′ ⊆ E′. With the same two vertices, empty parent edge set and one candidate edge, the printed test accepts the candidate although its edge is absent from the parent; the test needs E′ ⊆ E. Audit observation: `e_d444948027d7`.
- **Confirmed, p. 27, Tables VII–VIII, displayed joint distributions:** Table VII has ten entries of 1/2 and Table VIII has fifteen of 1/3, so each table sums to 5, not 1. Each row sums to 1; as printed the tables are labeled joint p.m.f.s. Audit observation: `e_3b00d6448275`.
- **Review note, p. 12, §III, strict product comparisons for the mixed table:** At m=1, both powers and the mixed confusion graph are C₅. The page places its strict inequalities after it describes the one-instance identity and illustrates them at m=2, so the strict comparisons can be read as applying only to multiple instances. No error is counted for the unstated lower limit. Audit observation: `e_4d6fb2beb84a`.
- **Review note, p. 12, Observation 1, equal outputs for Table IV:** The rendered Table IV gives 1 and 1 at the cited inputs. The sentence uses the unadorned generic f symbol rather than Table IV’s g with a tilde; it may denote the current function generically, so no disagreement in outputs is counted. Audit observation: `e_e69fd9bf0130`.
- **Not tested, p. 31, §VII-D1/E, numerical calculations citing [49]:** Located the public notebook descriptions, but did not inspect notebook inputs or independently reproduce the numerical results from the deposit. Third-party code was not run.

**Coverage**

- **Mathematics:** Sampled the subgraph condition, two-instance pentagon-table graphs, the strong-product construction for isolated vertices, and two proof steps in Appendix H. No complete verification of all graph results or any cryptographic or security-hardness claims.
- **Agreement with itself:** Sampled the product-power index, Lemma 1 and Proposition 6 cross-references, the Table IV worked example, and exact totals of the printed probability arrays. Ambiguous readings are distinguished from errors.
- **Data:** Located three public notebooks via [49], but did not inspect or run third-party code and did not verify numerical outputs against deposited notebook inputs. Printed tables were verified separately as internal claims. No empirical measurements were analyzed.
- **References:** Sampled selected metadata fields for [17] (Crossref) and [45] (Springer); no full bibliography or citation-support audit.

## On the Existence of an Extremal Function for the Delsarte Extremal Problem

arXiv:2407.04410v5. [Supplied PDF](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/papers/pdfs/math_cs_14_v5.pdf), [annotated copy](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/twins/math_cs_14_v5/paper/annotated.pdf).

- **Confirmed, p. 1, Abstract vs Theorem 9:** The abstract says closedness suffices, but Theorem 9 requires a closed neighborhood of 0. On G=ℝ, Ω=[1,2] is closed and of finite measure; f(0)=1 forces 0 into the positive support, so the class is empty. Audit observation: `e_c421e081f261`.
- **Confirmed, p. 3, Notation and Preliminaries: P₁(G):** Page 1 requires real-valued functions. On pp. 2–3, P₁ is defined inside the complex-valued function space with no real-valued restriction. On ℤ/3ℤ the character χ(k)=exp(2πik/3) satisfies χ(0)=1 and the printed quadratic form equals |Σc_i χ(g_i)|², but χ(1) is nonreal, so the two definitions admit different functions. Audit observation: `e_5f46f1a43186`.
- **Confirmed, p. 4, Theorem 3: empty class:** In the empty-class case the proof cites (3), which on p. 5 compares integrals of f_n, not the two extremal constants. The sequence f_n is introduced only after assuming the classes are nonempty. Audit observation: `e_fab555f068a7`.
- **Confirmed, p. 8, Theorem 8: Equation (7):** The rendered left side of (7) has λ_G(g) with no d; the corresponding left integral of (5) has dλ_G(g). Audit observation: `e_2a18b4c7459a`.
- **Confirmed, p. 9, Theorem 8: normalization argument:** Two displays in the normalization argument print dλ_G(Ω) for the integral of f(g) over G; the bound being used, displayed just above, has dλ_G(g). Audit observation: `e_fb0d6520f51e`.
- **Confirmed, p. 10, References: [5]:** The paper prints “New upper bounds for sphere packings, I”; the Annals of Mathematics record gives “New upper bounds on sphere packings I”. The preposition differs. Audit observation: `e_44a256e817db`.
- **Review note, p. 4, Theorem 3: empty-class supremum convention:** The empty-class argument assigns the value 0; the definition on p. 2 does not state a convention. The extended-real supremum is −∞, whereas the supremum in [0,∞] is 0. This is separate from the tested equation reference.
- **Not tested, p. 10, References: [7]:** The PDF prints volume 2; the targeted literature search did not return an authoritative record confirming or contradicting that volume. Not counted as a mismatch. Audit observation: `e_35db0d2757f0`.
- **Not tested, p. 1, Source-material inventory:** No numerical tables, plotted data, or deposited numerical source/code link was identified in the paper and arXiv v5 abstract record inspected. No numerical recomputation was possible. Audit observation: `e_35fc7f46024d`.

**Coverage**

- **Mathematics:** Visually checked the two conjugations on p. 3 and rederived the Fatou/dominated-convergence step on pp. 8–9. Did not verify every lemma or proof step.
- **Agreement with itself:** Compared abstract and Theorem 9 scope, the two P₁ definitions, the empty-case reference to Eq. (3), and the displayed Haar differentials in Theorem 8. Rendered PDF pages 1–5 and 8–10 were used for these checks.
- **Data:** Inspected the supplied proof article and arXiv v5 abstract record (https://arxiv.org/abs/2407.04410v5). No deposited numerical dataset or code link identified; no recomputation performed.
- **References:** Targeted metadata only: [5] title checked against https://annals.math.princeton.edu/2003/157-2/p09; [18] title and version checked against https://arxiv.org/abs/math/0306405v1; [7] volume remained unverified. Other references and whether the citations support surrounding claims were not checked.

## CR functions at CR singularities: approximation, extension, and hulls

arXiv:2406.06431v3. [Supplied PDF](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/papers/pdfs/math_cs_17_v3.pdf), [annotated copy](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/twins/math_cs_17_v3/paper/annotated.pdf).

- **Confirmed, p. 18, §6, equation (24) and final convergence claim:** For the admissible f≡1, equation (24) gives 0 ≤ Q_n(0) ≤ ||χ||∞ ε²/n, using c_n=1/(πn). Thus Q_n(0) tends to 0, not 1. The printed convergence step does not hold. Audit observation: `e_ae63fc0527e9`.
- **Confirmed, p. 7, Lemma 3.8; Definition 3.3 (4), p. 6:** For X the closed unit disc and q=0, the discs φ_t(ζ)=t/m+tζ/(4m), m≥2, have boundaries in X, start at q, and have strictly increasing center distance t/m, so 1/m lies in SADH₀(X). Their endpoints converge to 0, which the strict increase in (4) excludes. The printed set is not closed. Audit observation: `e_9fe33eaec13d`.
- **Not tested, p. 1, Abstract and source-data availability:** The paper presents analytical examples. No source dataset was supplied or identified in a search of the PDF text and arXiv v3 record; source-data reproduction was not tested.

**Coverage**

- **Mathematics:** Three point checks: §6 constant-function limit, §8 quadratic inversion, and Lemma 3.8 closedness with the strict endpoint rule. Rendered PDF pp. 6, 7, 18 and 21 inspected. No full proof audit.
- **Agreement with itself:** Introduction → Definition 3.4 verified; no exhaustive cross-reference check.
- **Data:** No dataset supplied or identified in the paper text or arXiv v3 abstract record. No empirical recomputation.
- **References:** Only [19] verified against arXiv:2402.19057 for title, author count and preprint ID/type; remaining references and support for citation-context claims not checked.

## Multi-Antenna Towards Inband Shift Keying

arXiv:2402.10318v3. [Supplied PDF](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/papers/pdfs/math_cs_25_v3.pdf), [annotated copy](workspace-file:/D:/scratch-verif-paper-twin/workspaces/spot-fixed-audit/twins/math_cs_25_v3/paper/annotated.pdf).

- **Confirmed, p. 6, § III.C, FFT window decay sufficiency:** T>N alone does not guarantee an exactly flat interval: after an isolated transition, an untruncated Gaussian-filtered rectangle has derivative proportional to g(t+D/2)−g(t−D/2), strictly negative for t>0. Exact separation requires an additional condition (e.g., a suitably truncated pulse); p. 7 notes residual crosstalk in practice. Audit observation: `e_141301ec75c2`.
- **Confirmed, p. 10, References [4]:** The PDF prints 54(11), 40–47, November 2018; the matched IEEE Crossref deposit gives 19(1), 69-77, January 2018 (DOI 10.1109/mmm.2017.2759618). Audit observation: `e_16c63414195c`.
- **Confirmed, p. 5, Figures 4 and 5, ordinate units:** Figs. 4–5 label the ordinate ∂φ/∂t in kHz/MHz, but φ is in radians: a 1-kHz tone has ∂φ/∂t=2π·1000 rad/s. For cyclic frequency the ordinate is (1/2π)∂φ/∂t. Audit observation: `e_7ea444a345e1`.
- **Confirmed, p. 9, References [1]:** The PDF lists May/June 2014; the matched IEEE Crossref record for vol. 102, no. 3 lists March 2014 (DOI 10.1109/jproc.2014.2299397). Audit observation: `e_87ab42750bf2`.
- **Confirmed, p. 5, Figure 3, four-point phase constellation:** The four printed angles reduce to two distinct sampled phases modulo 2π: −3π/2≡π/2 and 3π/2≡−π/2. Four distinct frequency trajectories can still result; they are not four distinct PSK phase points. Audit observation: `e_594669360f00`.
- **Confirmed, p. 5, Figures 3–4, phase shifts and carrier offsets:** Fig. 4 transition separations of roughly 0.113–0.120 ms and Fig. 3–4 offsets of roughly ±34 and ±102 kHz imply about ±π/4 and ±3π/4 per chip at 32 chips per symbol, not captioned ±π/2 and ±3π/2. Conservative phase bounds in turns: 0.109–0.139, 0.346–0.398, versus 0.25 and 0.75 turns. Audit observation: `e_f3339f74d2a2`.
- **Review note, p. 9, § IV, temporal combining-gain explanation:** The 18.1 dB agrees with the 64-chip FFT calculation. The sentence linking a gain above 18 dB to T > N does not specify a combining rule different from the N-chip window; the audit did not test a separate simulation estimator. Audit observation: `e_f4ea72fe68aa`.
- **Not tested, p. 7, § IV, Figures 5–6 and Table I:** No source data or simulation code was supplied or linked from the inspected PDF or arXiv v3 abstract page. Figures and table cannot be independently reproduced from those materials. Audit observation: `e_1740814b6a5b`.
- **Not tested, p. 8, Fig. 6 dashed curves versus Fig. 2:** Fig. 6’s dashed red trace appears wider than its dashed blue trace; this is compatible with comparing binary and quaternary signals at equal bit rate, but trace identities were not independently verified.

**Coverage**

- **Mathematics:** Tested exact Gaussian-pulse sufficiency, phase-label dimensions, modulo-2π cardinality and the arithmetic of the 37%→46% statement. Did not establish exact simulation truncation, spectral optimality or bandwidth threshold.
- **Agreement with itself:** Tested §IV rate/spacing, SIR rounding, stated N-chip combining gain, and Fig. 3–4 plateau interpretation. Did not independently verify Fig. 6 trace assignments, the 5G mask or simulated interference levels.
- **Data:** Inspected supplied materials and arXiv v3 abstract metadata; no source simulation data/code found there. General web search was not authorized. Figures 2–6 and Table I were not reproduced from deposited values.
- **References:** Targeted entries [1] and [4] against the IEEE-deposited Crossref records, and [15] against official revision-specific ITU catalog metadata; remaining entries and evidentiary support for in-text citations were not audited.

The six supplied PDFs and the manifest were unchanged (SHA-256 comparison).
