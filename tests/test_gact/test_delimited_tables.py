"""A CSV with comments before its table is the same table to a surface and to the file viewer.

The cases are the app's own (gact-tui ``web/src/components/clio/csv-preview.test.ts``): both
read the same files, so both must find the same columns in them.
"""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio_agent.gact.app import build_app

NOAA = """# ----------------------------------
# USE OF NOAA GML DATA
#
# and partner labs (INSTAAR) receive fair credit, for their work, please
#
year,month,decimal date,average,ndays
1958,3,1958.2027,315.71,-1
1958,4,1958.2877,317.45,-1
"""
SEMICOLONS = (
    "% Messung 7, Halle 2\r\n// export v1,2\r\n\r\n"
    "Station;Zeit;Wert\r\n007;12:00;1,5\r\n012;13:00;2,25\r\n"
)
TABS = (
    "\n##fileformat=VCFv4.2\n#CHROM\tPOS\tINFO\nchr1\t10177\tAC=1,2;AN=4\nchr1\t10352\tAC=3;AN=4\n"
)
PLAIN = '#,name,note\n1,Ada,"a, quoted cell"\n2,Grace,# not a comment\n'


@pytest.mark.parametrize(
    ("text", "first"),
    [
        (
            NOAA,
            {
                "year": 1958,
                "month": 3,
                "decimal date": 1958.2027,
                "average": 315.71,
                "ndays": -1,
            },
        ),
        (SEMICOLONS, {"Station": "007", "Zeit": "12:00:00", "Wert": "1,5"}),
        (TABS, {"CHROM": "chr1", "POS": 10177, "INFO": "AC=1,2;AN=4"}),
        (PLAIN, {"#": 1, "name": "Ada", "note": "a, quoted cell"}),
    ],
    ids=["noaa", "semicolons", "tabs", "plain"],
)
def test_the_table_after_the_comments(tmp_path: Path, text: str, first: dict[str, Any]) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "table.csv").write_bytes(text.encode())
    app = build_app(sessions_path=tmp_path / "sessions.json")
    client = TestClient(app, base_url="http://127.0.0.1:17800")
    workspace = {"name": "project", "root_path": str(folder), "metadata": {}}
    wid = client.post("/v1/workspaces", json=workspace).json()["id"]
    sid = client.post("/v1/sessions", json={"workspace_id": wid}).json()["id"]
    pin = client.post(f"/v1/sessions/{sid}/artifacts/pin", json={"path": "table.csv"})
    artifact = pin.json()["pinned"]["artifact_id"]

    asked = client.post(f"/v1/artifacts/{artifact}/table-query", json={"limit": 10})
    assert asked.status_code == 200, asked.text
    table = asked.json()
    assert table["totalRows"] == 2
    assert {name: values[0] for name, values in table["columns"].items()} == first

    names = list(first)
    preview = client.get(
        f"/v1/artifacts/{artifact}/table-preview", params={"columns": ",".join(names[:2])}
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["total_rows"] == 2


def test_two_workspaces_with_the_same_table(tmp_path: Path) -> None:
    """The rows of equal files are kept once; each answer is still about the file asked for."""
    app = build_app(sessions_path=tmp_path / "sessions.json")
    client = TestClient(app, base_url="http://127.0.0.1:17800")
    answers, artifacts, files = [], [], []
    for name in ("north", "south"):
        folder = tmp_path / name
        folder.mkdir()
        files.append(folder / f"{name}.csv")
        files[-1].write_text("x,y\n1,2\n3,4\n", encoding="utf-8")
        workspace = {"name": name, "root_path": str(folder), "metadata": {}}
        wid = client.post("/v1/workspaces", json=workspace).json()["id"]
        sid = client.post("/v1/sessions", json={"workspace_id": wid}).json()["id"]
        pin = client.post(f"/v1/sessions/{sid}/artifacts/pin", json={"path": f"{name}.csv"})
        artifacts.append(pin.json()["pinned"]["artifact_id"])
        asked = client.post(f"/v1/artifacts/{artifacts[-1]}/table-query", json={"limit": 10})
        assert asked.status_code == 200, asked.text
        answers.append(asked.json())
    north, south = answers
    assert [north.pop("cached"), south.pop("cached")] == [False, True]
    assert [north.pop("artifact_id"), south.pop("artifact_id")] == artifacts
    assert [north.pop("name"), south.pop("name")] == ["north.csv", "south.csv"]
    assert north == south
