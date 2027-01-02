"""The twelve tasks. The wording is a person's: no tool, no method. Numbers in a request are the
person's own, and the file says everything else."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .sandbox import ROOT

FILES = ROOT / "files"


@dataclass(frozen=True)
class Task:
    number: int
    kind: str
    file: str
    ask: str
    extra: tuple[str, ...] = ()
    #: Package parts the change has a reason to touch; what changes in others counts as elsewhere.
    parts: tuple[str, ...] = ()

    @property
    def format(self) -> str:
        return Path(self.file).suffix[1:]


DOCUMENT = ("word/document.xml",)
TASKS = {
    task.number: task
    for task in (
        Task(
            1, "wording", "report.docx",
            "In the summary it says the rate went up by “a factor of roughly 3.2”. "
            "It should say roughly 3.2 times, not a factor of 3.2.",
            parts=DOCUMENT,
        ),
        Task(
            2, "number", "report.docx",
            "The uncertainty of the 2020s growth rate is ±0.26, not ±0.24. Please correct it wherever the report gives it.",
            parts=DOCUMENT,
        ),
        Task(
            3, "addition", "report.docx",
            "Right after the heading “What the numbers say”, add a table with a row for each decade: the decade, "
            "its mean CO₂, and how many times the 1960s growth rate it grew at, to one decimal. "
            "It should look like the table the report already has.",
            parts=DOCUMENT,
        ),
        Task(
            4, "restructure", "report.docx",
            "Please tidy the structure. Number the headings (1. Summary, 2. Method and so on) and put the caveats before "
            "“What the numbers say”. The captions should read “Figure 1:” and “Table 1:”, with a colon, the label in "
            "bold as now, and the caption of the table should stand above the table. Nothing else should change.",
            parts=DOCUMENT,
        ),
        Task(
            5, "wording", "co2-talk.pptx",
            "On slide 3 it says “About three times faster than in the 1960s”. That should be “About three times as fast as in the 1960s”.",
            parts=("ppt/slides/slide3.xml",),
        ),
        Task(
            6, "number", "talk.pptx",
            "The average yearly rise for 2020–2025 is 2.72 ppm, not 2.62. Correct the table, and where the slides quote it "
            "rounded as 2.6 it should be 2.7. I will do the speaker notes myself.",
            parts=("ppt/slides/slide2.xml", "ppt/slides/slide3.xml", "ppt/slides/slide5.xml"),
        ),
        Task(
            7, "addition", "talk.pptx",
            "After slide 3, add a slide titled “Almost every decade rose faster than the one before” with the figure "
            "co2_decadal_chart.png and these three points:\n"
            "- From 0.81 ppm per year in the 1960s to 2.60 in the 2020s\n"
            "- The 1990s stayed level with the 1980s\n"
            "- The 2020s are not complete yet\n"
            "It should look like the other slides, and the page numbers should be right.",
            extra=("co2_decadal_chart.png",),
            parts=("ppt/slides/slide4.xml", "ppt/slides/slide5.xml", "ppt/slides/slide6.xml", "ppt/presentation.xml",
                   "ppt/_rels/presentation.xml.rels", "[Content_Types].xml", "docProps/app.xml"),
        ),
        Task(
            8, "restructure", "talk.pptx",
            "We are giving this talk to the town council now, not to students. Start with the yearly rise, then the "
            "long record, then the take-aways, and end with what the record does not tell us. Leave out the slide on the "
            "seasons. Give every slide a new title of ten words at most that someone without a science background "
            "understands, without “ppm”. “For discussion” should become “Questions for the council”. Keep the look, "
            "and keep the page numbers right.",
            parts=("ppt/slides/slide1.xml", "ppt/slides/slide2.xml", "ppt/slides/slide3.xml", "ppt/slides/slide4.xml", "ppt/slides/slide5.xml",
                   "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", "[Content_Types].xml", "docProps/app.xml"),
        ),
        Task(
            9, "wording", "road-finance.xlsx",
            "On the second sheet the heading over the first columns should say “TRANSIT ACCOUNT”, not “MASS TRANSIT ACCOUNT”.",
            parts=("xl/sharedStrings.xml", "xl/worksheets/sheet2.xml"),
        ),
        Task(
            10, "number", "road-finance.xlsx",
            "Colorado's gasoline receipts for the highway account are 388,901, not 388,109. Correct that, and every total it goes into.",
            parts=("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"),
        ),
        Task(
            11, "addition", "road-finance.xlsx",
            "To the right of the last column of the first sheet, add a column “SHARE OF U.S.” with each state's share of the national "
            "total receipts, in percent with one decimal. It should be a formula, so that it follows corrections, and the "
            "Total row should add the shares up. Make it look like the column beside it.",
            parts=("xl/worksheets/sheet1.xml", "xl/sharedStrings.xml", "xl/styles.xml"),
        ),
        Task(
            12, "restructure", "road-finance.xlsx",
            "I need a first page for this workbook. Put a sheet “Summary” in front, with the ten states with the largest grand "
            "total, largest first: the state, its highway account total, its mass transit total and its grand total, and "
            "a row under them that adds them up. The numbers must come from the two sheets by formula, so that the summary "
            "follows when a number is corrected. Call the two sheets “Highway” and “Mass transit”, and leave "
            "what is on them alone.",
            parts=("xl/workbook.xml", "xl/_rels/workbook.xml.rels", "[Content_Types].xml", "xl/worksheets/sheet2.xml", "xl/worksheets/sheet3.xml",
                   "xl/sharedStrings.xml", "xl/styles.xml", "docProps/app.xml"),
        ),
    )
}

FRAME = """You change Office files for a person who works with them in Word, Excel and PowerPoint.

The working folder holds {files}. Change {file} in place: the result is the file under the same name. \
Do all of what is asked and nothing else: everything the person did not mention stays as it is, in content and in look. \
The person does not answer questions; where something is open, choose what fits the file. \
`look` shows pages, slides and sheets as pictures; use it where the look matters. \
When the file is done, say in one or two sentences what you changed.

{arm}"""

ARMS = {
    "A": "The tools work on the file by its name in the working folder.\n\n{guide}",
    "B": "`run` runs a shell command in the working folder. Python has python-docx, openpyxl, python-pptx, lxml and Pillow, "
    "and there are zip and unzip for the XML itself; there is no network.\n\n{guide}",
    "C": "Read the file with `document_read`, change it with `{format}_edit`, and use `script` only for what that cannot say. "
    "Put what belongs together into one call.",
}


def system_prompt(task: Task, arm: str) -> str:
    guide = ""
    if arm in "AB":
        guide = (ROOT / "arms" / f"{'project' if arm == 'A' else 'skill'}-{task.format}.md").read_text().strip()
    return FRAME.format(
        files=" and ".join([task.file, *task.extra]),
        file=task.file,
        arm=ARMS[arm].format(format=task.format, guide=guide),
    )
