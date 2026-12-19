import marimo

app = marimo.App(width="medium")

@app.cell
def _():
    from pathlib import Path
    import marimo as mo
    import pyarrow.parquet as pq
    root = Path(__file__).resolve().parent
    return mo, pq, root

@app.cell
def _(mo, pq, root):
    findings = pq.read_table(root / "findings.parquet").to_pylist()
    checks = pq.read_table(root / "checks.parquet").to_pylist()
    cards = [mo.md(f"**{row['location']}** (PDF p. {row['page']}) — *{row['class']}*\n\n{row['result']}") for row in findings]
    mo.vstack([
        mo.md("# Complex Patterns in a Simple System — audit"),
        mo.ui.tabs({
            "Findings": mo.vstack(cards + [mo.image(src=(root / "Figure 6 slope audit.png").read_bytes(), alt="Comparison of the digitized Figure 6 trace with the reported slope"), mo.accordion({"Check record": mo.ui.table(checks, selection=None)})]),
            "Guide": mo.md("**Shown** means a declared check failed; it does not establish how the discrepancy arose. **Reading** is an interpretation. **Not tested** marks missing evidence. Figure 6 was digitized from the published plot, not recomputed from simulation runs. A finding is a reason to ask the authors; simulated data have ordinary uses, and only the original records can settle how a result arose. The annotated PDF is for personal review; sharing follows the source licence."),
        }),
    ])
    return

if __name__ == "__main__":
    app.run()
