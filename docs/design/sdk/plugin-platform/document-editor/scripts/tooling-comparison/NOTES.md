# What building the harness showed

All of this was run with `ooxml-core` 3.11.0 from npm (the pinned version; CLIO's patches are for drawing and are in the helper used by `look`).

## The project's tools (arm A)

**Cannot do, whatever the model:**
- Word: no tool puts a table or a picture into an existing document. Task 3 cannot pass; the nearest thing is lines with tabs.
- Word: nothing moves a paragraph. It is written again elsewhere and deleted, and its mixed bold has to be rebuilt by splitting runs.
- PowerPoint: a picture goes in only as base64 in the arguments, and no tool gives the model the bytes of a file. Task 7 passes in the
  scripted run only because the script reads the file itself. Expect a real model to miss the picture.
- Excel: no read tool tells a cell's font, borders or fill, so "like the column beside it" (task 11) has to be guessed from `look`.

**Wrong, and reported as done:**
- `update_element` with `text`, and `replace_text`, still add the new text *behind* the old one on decks made with pptxgenjs. On
  `co2-talk.pptx` this hit 38 of 42 text boxes; on the python-pptx deck none of 45. `replace_text` answers `replacementCount: 1`.
  Cause: a paragraph with an explicit "no bullet" has its text marked as a bullet, and the writer skips bullets. `textSegments` works.
- `update_element` with more or fewer lines than before loses the paragraph settings of the later lines or leaves empty runs.
- `add_element` with an image that is no data URL (a path, say) answers `saved: true`, and there is no picture in the file.
- The PowerPoint descriptions say positions and font sizes are in points; the values are taken as pixels. Asked for 18 pt at 100,100, the
  file has 13.5 pt at 75,75. `get_slide` gives pixels, so copying its numbers back works.
- `replace_text` also changes the speaker notes and ignores case, and the answer does not say where it replaced.
- `add_slide` uses the first layout (Title Slide) and a white background, whatever the neighbours have.

**Costly:**
- The smallest Word change sends the whole run again: 718 characters to change 23.
- `docx_inspect` gives 33,000 characters for a two-page report; `document_read` gives 5,400. Each Word answer repeats two long fixed warnings.
- `xlsx_propose_edits` then `xlsx_apply_proposal` makes the model write the same edits twice.

Good: the Excel edits are typed, batched, undone as a whole and recalculated. Word edits touch `document.xml` and, apart from the date of the save, nothing else.

## Size of the tool definitions (characters, with `look`; tokens are counted only in the live run)

| | Word | Excel | PowerPoint |
| --- | --- | --- | --- |
| A | 25,754 | 15,287 | 85,083 |
| B | 624 | 761 | 625 |
| C | 5,517 | 4,435 | 5,224 |

At three to four characters a token, A is about 6,000 to 9,000, 4,000 to 5,000 and 21,000 to 28,000 tokens; C about 1,100 to 1,800.
Arm A has all tools loaded, as the task asked. With tool search most would be deferred; that is another arm.

## `docx_edit`, `xlsx_edit`, `pptx_edit` (arm C)

**What the project's batch functions carry.** `applyDocxEdits` does run text, headings and body paragraphs, and deletions. It falls short for:
words across runs (turned into run edits first), lists (it makes a numbering of its own, not the document's List Bullet), tables, pictures, moves,
mixed bold, styles, parts of a run, anything beside a table, and a paragraph that holds a picture. Those are done on the document model. It is
all or nothing, so to let one edit be refused the batch is sent again without it. `applyXlsxEdits` does cells, rows, columns, sheets and formats;
filling a formula down, copying a look, moving a sheet, widths and freezing go through the edit session. Each has its own calculation, so a
mixed batch calculates several times. For decks the project's functions run on one loaded deck before one save. Setting text is our own code,
because of the fault above.

**What it still cannot say:** merged cells in Word tables, notes and comments, headers in new places, sections, tracked changes; charts,
tables, conditional formats and validation in Excel; grouping, animation, shapes other than text boxes, cell borders in a deck. `script` is the way out.

**An order trap:** Word names mean the document before the call, Excel edits each work on what the last one left. The tool descriptions say so.

## Scripts (arm B)

- python-docx: `run.text = run.text` on a run that holds a picture deletes the picture. My own first script did this; the check caught it.
- openpyxl saves no calculated values: all 106 formulas are left empty until Excel opens the file. CLIO recalculates with the helper; the
  harness counts them as `stale` and does not fail a run for it. It also rewrites far more of the package than the core does.
- python-pptx and python-docx touched the fewest parts in the scripted runs. On the pptxgenjs deck python-pptx rewrote 274,000 bytes outside the
  slide (writing style, not content: the checks find all slides the same).

## Limits of this evaluation

- Arm B has SKILL.md only, without CLIO's reference files and `prepare_document`'s inspection, so it is a little weaker than CLIO today.
- Arm A's prompt has the project's own editing guide, without its advice to write to a new file and to wait for approval.
- C's `edit` was written by the person who wrote the tasks and the checks. Tasks 3, 7 and 11 fit its operations well. Other tasks would be fairer.
- No person edits at the same time, so the guarded, shared edit, which is the best argument for C, is not measured.
- One repeat per cell is too few to separate close arms.
