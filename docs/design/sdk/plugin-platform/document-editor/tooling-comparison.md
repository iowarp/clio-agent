# Three ways for an agent to change an Office file, measured

2 January 2027. The harness, the tasks, the checks and every run's record are in
[scripts/tooling-comparison/](scripts/tooling-comparison/); the table below is
`results/report.txt` there. What was read before it was run is in [agent-tooling.md](agent-tooling.md).

## What was run

Twelve requests, worded as a person would and naming no tool, on four real files (a report, two decks, a workbook):
a wording change, a corrected number, an addition and a restructuring, for each format. Each was given to a real model three
times in each of three ways, with the same request, the same starting file and the same system prompt frame:

- **A, the engine's own tools** as shipped: 24 for Word, 9 for Excel, 81 for PowerPoint, all offered.
- **B, scripts**, as CLIO does today: a shell with `python-docx`, `openpyxl`, `python-pptx` and raw XML, and CLIO's skill text.
- **C, a few tools**: one read, one edit per format that carries a list of edits as one save, a script as the way out.

All three had the same tool to look at a rendered page. 216 runs: Claude Sonnet 5.6 and Claude Haiku 5.5, effort medium,
through the Messages API. A check per task reads the resulting file: it opens and renders, the asked change is there, and
what should be untouched is untouched.

## Result

| | A, the engine's tools | B, scripts | C, a few tools |
| --- | --- | --- | --- |
| Passed, Haiku 5.5 (36 runs each) | 27 (75%) | 35 (97%) | 35 (97%) |
| Passed, Sonnet 5.6 (36 runs each) | 22 (61%) | 23 (63%) | 29 (80%) |
| Sonnet 5.6 without tasks 4 and 6 (30 runs each; see below) | 21 (70%) | 23 (77%) | 26 (87%) |
| Runs that damaged something not asked about (Haiku, Sonnet) | 0, 1 | 0, 6 | 0, 2 |
| Input tokens for a task (Haiku, Sonnet) | 284,000, 220,000 | 70,000, 34,000 | 26,000, 26,000 |
| Tokens of the tool definitions alone | 10,640 | 532 | 2,365 |
| Model turns for a task | 5 to 8 | 4 to 7 | 4 |
| Seconds for a task | 26 to 30 | 21 to 24 | 12 to 14 |

## What the failures were

- **A fails three tasks every time, on both models.** It has no tool that puts a table into an existing Word file; it takes a
  picture only in a form a model cannot produce, and reports success without one; a column it fills does not take the look of
  its neighbour. It also costs five to ten times the tokens of the others.
- **B damaged a picture in the report every time Sonnet corrected a number** (3 of 3): in `python-docx`, rewriting the text of
  a run that holds a picture deletes the picture, silently. It also lost the speaker notes when reordering slides (2 of 3)
  and changed a cell's look (2 of 3).
- **C lost the speaker notes when reordering slides (2 of 3) and changed a cell's look (2 of 3).** Both are faults in the
  trial's own edit tool, which is ours to correct.
- **Two checks were wrong for a careful model, and they explain why Sonnet scores below Haiku.** In task 4 Sonnet numbered
  the headings with Word's automatic numbering; the check wanted the numbers typed into the heading text. In task 6 Sonnet
  left one "2.6" alone because the slide's notes show it is a different figure, and said so; the check wanted it changed.
  In way C it did change it: the trial's read tool did not show the notes. That is a finding for the read tool, not a pass.

## What it decides

The engine's 114 tools are not used as the agent's tools. CLIO builds the few-tools surface on the engine's library: one read
tool, one edit tool for each format that carries a list of edits as one guarded save, the existing render to look, and
scripts for new documents and large rework. Between scripts and the few tools the correctness is close on this sample; the
few tools use about half the time and a third of the tokens of scripts, do not destroy a picture on the way, and are the
shape a live, guarded edit needs.

## What it does not show

- The person who built the harness also wrote way C, the tasks and the checks; two checks were wrong, as above.
- Nobody edits the file at the same time, so the guard that is the main reason for way C is not measured.
- Two models from one maker. No small local model was run.
- Way B had the skill's main text and not its reference files, so it is a little weaker than CLIO is today. Way A had every
  tool loaded and none deferred.
- Three repeats separate A from the others; they do not separate B from C on correctness.
- The checks do not judge how a page looks. Three contact sheets are kept as examples:
  `images/tooling-sonnet-5-6-C07-1.jpg` (a slide added by way C), `images/tooling-sonnet-5-6-B02-1.jpg` (the picture lost by
  a script), `images/tooling-sonnet-5-6-A03-1.jpg` (the table the engine's tools could not add).

## For the edit and read tools

- The read must show speaker notes, or say that a slide has them.
- Moving a slide must take its notes with it.
- Setting cells must not change the look of cells it did not name.
- The engine's own "set text" on a deck made with `pptxgenjs` adds the new text behind the old in 38 of 42 boxes; its sizes are
  described in points and applied in pixels. Both are in the harness's notes and go to the engine's author with the patches.
