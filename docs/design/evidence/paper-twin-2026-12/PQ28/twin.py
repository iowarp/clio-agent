import marimo
app = marimo.App(app_title="Paper audit")

@app.cell
def _():
    import json
    import marimo as mo
    from pathlib import Path
    return Path, json, mo

@app.cell
def _(Path, json, mo):
    folder = Path(__file__).resolve().parent
    stored = json.loads((folder / "review.json").read_text(encoding="utf-8"))
    coverage = [{"Pass": k, "Tested": v["tested"], "Held": v["held"], "Coverage": v["coverage"]} for k,v in stored["passes"].items()]
    findings = [{"Class": f["class"], "PDF page": f["page"], "Location": f["location"], "Result": f["result"], "Observation": f["observation_id"]} for f in stored["findings"]]
    guide = "### How to read this audit\nThis is a targeted review, not certification. A demonstrated discrepancy is a reason to ask the authors, not evidence of intent. Generated data has ordinary uses; only the authors’ records settle how a result arose. PDF pages are counted from the start of the file."
    mo.vstack([mo.md("# " + stored["title"] + "\n" + stored["identifier"] + "\n\nStored audit assembled " + stored["assembled_at"]), mo.ui.tabs({"Findings": mo.vstack([mo.ui.table(coverage), mo.ui.table(findings) if findings else mo.md("No findings recorded in these checks.")]), "Guide": mo.md(guide + "\n\nReuse: " + stored["license"])})])
    return

if __name__ == "__main__":
    app.run()
