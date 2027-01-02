# Three ways for an agent to edit Office files, measured

| Arm | What the model gets |
| --- | --- |
| A | Every tool the `ooxml` project ships for the format (24 Word, 9 Excel, 81 PowerPoint), registered and run by its own code, with its own editing guide in the prompt |
| B | `run`: a shell with python-docx, openpyxl, python-pptx, lxml, zip; CLIO's skill text in the prompt |
| C | `document_read`, one of `docx_edit` / `xlsx_edit` / `pptx_edit` (`path`, `edits[]`), and `script` |

All arms also have `look` (pages as pictures, by CLIO's helper). Twelve tasks, four per format; same frame, same request, same file.

## Start the live run

From this folder, with the key set for this command only:

```sh
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
# one cheap run first, to see that the live path works
venv/bin/python run.py --arm C --task 9 --model claude-haiku-5-5
# everything, one run after the other
nice venv/bin/python run_all.py --models claude-sonnet-5-6 claude-haiku-5-5 --repeat 1 2>&1 | tee -a results/live.log
venv/bin/python report.py --models claude-sonnet-5-6 claude-haiku-5-5
```

The live path (`harness/live.py`) has not been run: it was written from the current SDK guide and its arguments were compared with
SDK 2.25.0. So do the one cheap run first.

- **Stop:** Ctrl-C (the run in hand is dropped), or `touch results/STOP` from elsewhere (stops after the run in hand).
- **Go on:** the same command. What is in `results/*.jsonl` is not done again. To repeat one, use `run.py`; the report takes the latest.
- **Repeats:** `--repeat 3` adds the second and third to what is there. One repeat shows only large differences.
- `--effort` is `medium`, both models' default. `--arms AC` and `--tasks 3 7` narrow a pass.

## How much it is

One pass is 36 runs for each model. The scripted runs need 3 to 12 turns each, 170 in all for 36 runs. A real model reads more and
corrects itself: expect roughly **200 to 450 model calls for each model, 400 to 900 for both**, and at most 1,440 for each (40 turns
a run). Token counting adds 18 small calls for each model, once. These are estimates, not measurements.

The harness's own part is 1 to 13 s a run for the tools and 2 to 10 s for the check, on this loaded machine.

## What comes out

- `results/MODEL.jsonl`: one line per run: every check with what it saw, turns, calls, failed calls, refused edits, tokens (input, output,
  cached, tool definitions alone), seconds, changed bytes in and outside the parts the task is about.
- `results/sheets/*.png`: the pages before and after, for each run. Look at these for tasks 3, 4, 7, 8 and 12: the checks see text, fonts,
  lines and places, not beauty.
- `results/runs/MODEL/ARMTASK-REPEAT/`: the file as the run left it, and `transcript.jsonl`.
- `report.py [--runs]`: the tables.

An API error is no result: it is printed, not recorded, and tried again by the next start. Three in a row stop the pass. A refusal or a cut
answer is recorded as it is (`ended`). Fallback to another model is off on purpose.

## The proof without a model

```sh
venv/bin/python run_all.py --fake                      # 36 scripted runs
venv/bin/python run.py --fake --wrong --arm C --task 7 # a plausible mistake, which must fail
```

`results/fake.jsonl`, `results/fake-wrong.jsonl` and `results/wrong-runs.txt` hold the last of both. They prove the plumbing and the
checks, and say nothing about the arms. 35 of 36 pass; the other is arm A, task 3, which its tools cannot do.

## The files

| File | From | Why |
| --- | --- | --- |
| `report.docx` | `films/word-1` | CLIO's own report: a figure, a formatted table, captions, bullets, page fields |
| `talk.pptx` | `(the repository)` | Made with python-pptx: native charts, a table, cards, notes, typed page numbers |
| `co2-talk.pptx` (task 5) | `(the repository)` | The same talk made with pptxgenjs, as CLIO's skill also does. The project's text tools behave differently on it |
| `road-finance.xlsx` | the documents corpus | A published workbook: two linked sheets, 106 formulas, typed totals, print areas |

The workbook has no chart, and no number that stands both in text and in cells; task 10 uses a number that goes into typed totals and into formulas.

## Safety

Each run works in a `bwrap` fence: no network, an empty environment, its own process space (so it cannot read the key from the parent), and
of the disk only its working folder. The harness never prints the environment. `harness/live.py` is the only file that uses the SDK.

See `NOTES.md` for what building this showed.
