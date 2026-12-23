"""Give an agent data that is not in its folder, and look at the clusters it could use.

    python survey_data.py                                             # a demo folder
    python survey_data.py --bucket s3://noaa-gsod-pds/1929 --region us-east-1

The agent reads the source and never changes it. The script checks the demo's answer, then
lists the compute sites that this CLIO reaches and the jobs running on them.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

import clio
from clio import ClaudeCode, Provider, Scratch, data
from clio.marketplace.default import Standard

RAIN = {"boise": [0.0, 4.2, 1.1], "payette": [0.3, 0.0, 12.6], "weiser": [2.0, 2.2, 0.4]}
FOLDER = Path(tempfile.gettempdir()) / "clio-demo-rain"


class Surveyor(Standard):
    """A data analyst who says what a collection of files holds."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    workspace = Scratch()  # an empty folder, removed when the script ends
    data = [data.folder(FOLDER, label="rain")]  # read only


def list_compute() -> None:
    """Print the sites CLIO reaches through its relay plugin, and what runs there."""

    with clio.connect(banner=False) as client:
        sites = client.compute.sites().sites
        print("sites:", ", ".join(site["id"] for site in sites) or "none")
        if sites:
            for job in client.compute.jobs(live=True).jobs:
                print(f"  {job.label or job.job_id} on {job.site_id}: {job.state}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", type=Provider.parse, metavar="PROVIDER/MODEL")
    parser.add_argument("--bucket", metavar="s3://BUCKET/FOLDER", help="a public bucket instead")
    parser.add_argument("--region", help="the bucket's region")
    args = parser.parse_args()
    FOLDER.mkdir(exist_ok=True)
    for name, millimetres in RAIN.items():
        rows = [f"2024-06-0{day},{mm}" for day, mm in enumerate(millimetres, start=1)]
        (FOLDER / f"{name}.csv").write_text("\n".join(["date,mm", *rows]) + "\n", "utf-8")

    if args.bucket:
        # A run's list takes the place of the class's.
        result = Surveyor.run(
            "What is in this bucket? Look at one file and describe its columns.",
            data=[data.s3(args.bucket, region=args.region)],
            model=args.model,
        )
    else:
        result = Surveyor.run("Which site had the wettest day, and when?", model=args.model)

    print(f"\n== Agent ({result.status})\n{result.text}")
    if result.error:
        print(f"Error: {result.error.message}")
    list_compute()
    if args.bucket:  # the script knows nothing of a bucket it was given, so it checks nothing
        print("\nVERDICT: not checked; read the agent's answer above")
        return 0 if result.status == "completed" else 1
    right = "payette" in result.text.lower()
    print(f"\nVERDICT: {'answered from the data' if right else 'not verified'}")
    return 0 if result.status == "completed" and right else 1


if __name__ == "__main__":
    sys.exit(main())
