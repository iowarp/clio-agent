# Old formats: read them, write only the modern one

Study OLD1, 2 January 2027. clio-agent `plugin-platform` at `295baceff`, marketplace `59cab0b`, `ooxml-core` 3.11.0 with all our
patches. **[ran]** run here; **[read]** read in code; **[assumed]** not checked. Converted files were opened by the
core, by `python-docx`, `openpyxl`, `python-pptx` and by LibreOffice. **Nobody opened one in Microsoft Office**, and no schema check was made.

## The answer

**Yes: the engine we already ship turns all seven formats into `.docx`, `.xlsx` or `.pptx`, in under a second a file.** It
does so today each time it reads an old Word file or deck: it builds a modern package in memory and draws that. We throw that
package away and keep only the PDF. No new program and no new library is needed.

- **Word and slides:** the new file's pages are the old file's pages, with no visible difference at 50 dpi (40 files).
- **Excel:** one of our own files fails to convert and text boxes come out empty. Both are gaps of patches 08, 14 and 25: they taught
  the library to *draw* these things and not to *save* them. An eight-line change fixes the first and half of the second [ran].
- **One serious fault, already there today:** a `.doc` with tracked changes shows its **deleted words as ordinary text**, in the
  PDF and in the new file, with no notice that this file has any. To be fixed before conversion ships.
- **The app shows no page of a `.doc`, `.xls`, `.ppt` or `.rtf` today.** The editor plan says it does. Only the agent can render them.

## 1. The calls, and where they work

| Old | Read with | Written with | Files converted [ran] |
| --- | --- | --- | --- |
| `.doc` | `loadDocument(bytes)` | `loaded.saveDocx(loaded.model)`. **Never `loaded.save()`**: it writes a `.doc` [read] | 18 of 18 |
| `.rtf`, `.odt` | the same | `loaded.saveDocx(...)`, which is `save` | 4 of 4, 4 of 4 |
| `.xls` | `loadWorkbook(bytes, {fileName})` | `saveWorkbook(book, 'xlsx')`. Never `'xls'` or `'ods'` | 14 of 15; 15 of 15 with the change below |
| `.ods` | the same | the same | 4 of 4 |
| `.ppt`, `.odp` | `new PptxHandler().load(buffer)` | `handler.save(data.slides)`. Never `outputFormat: 'ppt'` | 10 of 10, 4 of 4 |

- Files: the helper's tests, the fidelity corpus, the upstream examples, the library's own fixtures, and 13 written by
  LibreOffice from files whose contents I know. Each new package is sound: no dangling relationship, every part typed, all XML
  parses, opened again by the core (all 59) and by the Python library.
- **Refused, correctly:** password-protected `.ppt` and `.xls` (4 files). The `.ppt` reader takes a password; the `.xls` one does not.
- **The one failure:** `public-roads.xls`, "Cannot save the missing image xl/media/legacy1-141.png". Patch 08 puts the pictures of an
  `.xls` in `importedMedia`, and the writer looks only in a source package. Unpatched, the library leaves the pictures out.
- Time in the engine: 0.07 to 0.9 s on this loaded machine; 0.9 s for a whole process with a 19-slide deck.

## 2. How faithful it is

Old and new file both rendered by the helper; pages, text, pictures and pixels compared, 59 pairs [ran]. Pixels: the first 8 pages of each.

- **Same number of pages in all 59**, same number of pictures on every page.
- Word and slides: same text on every page, no pixel difference.
- Excel: columns move by up to about 1 point. Words missing in 4 files: text boxes. In one fixture wide numbers print in another rounding.
- LibreOffice draws the 13 new files I gave it with the page counts it gives the old ones.

**This only shows that *saving* loses little.** What the *reader* never took from the old file is missing from today's PDF as well.
To find that, I compared with what LibreOffice finds in the same old file:

| Lost | Format | Does the engine say so? | Seen in |
| --- | --- | --- | --- |
| **Tracked changes: deleted words become normal text** | `.doc` | Only in a general notice every `.doc` gets | `rich.doc` |
| Tracked deletions dropped, insertions kept as plain text | `.odt` | No | `rich.odt` |
| Where a comment starts and ends (the comment itself stays) | `.doc` | Yes | `rich.doc`, `structure-notes.doc` |
| Contents list and form field become plain text (date and page stay live in both) | `.odt`; form field also `.rtf` | "Some blocks were skipped"; "saved result" | `rich.odt`, `rich.rtf` |
| Title and author of the document | all but `.xls`, `.ods` | No | `rich.*` |
| **Text boxes: the box stays, its words are gone** | `.xls` | **No** | `area.xls`, `text-box.xls` |
| **Labels laid over a chart** ("Lane Miles") | `.xls` | **No** | `road-mileage-chart.xls`, `travel-density-chart.xls` |
| Conditional formatting, drop-down lists | `.xls` | **No** | `rich.xls`, `macros.xls` |
| Filters; colours inside one cell; named styles | `.xls` (named styles also `.ods`, silently) | Yes | `rich.xls`, `rich.ods` |
| Buttons on a sheet | `.xls` | No | `macros.xls` |
| **Speaker notes** | `.ppt` **silently**, `.odp` said | see left | `rich.ppt`, `rich.odp` |
| Transitions | `.ppt` silently, `.odp` as "animations" | see left | the same |
| Links on words; title boxes become plain boxes | `.odp` | No | `rich.odp` |
| Macros | `.xls`, `.ppt` | Yes. Wrongly for `.ppt`: it warns of macros in decks that have none | `macros.xls`, `deck.ppt` |

- **Kept [ran]:** tables and merged cells, pictures, lists, headers and footers, notes at the foot, page breaks and sections, named
  styles in Word formats (Heading 1, Caption, List Bullet, with their levels), comments, formulas with values, native charts
  in `.xls`, `.ods` and `.odp`, hidden sheets, names, print areas, links in `.doc`, `.xls`, `.ppt`. `.rtf` keeps tracked changes.
- **In `.ppt`,** LibreOffice stores charts as embedded objects, which stay so (a picture that can be opened, not a chart), and a table is a
  group of boxes. I had no deck from real PowerPoint with a native chart. Word embedded objects stay (`objects.doc`).
- **Style clutter:** Word formats carry more direct formatting (about 600 font sizes in the Nepali `.doc`), from the old file.
- **Macros [read, not run]:** when the engine can carry an `.xls` or `.doc` project, the copy must be `.xlsm` or `.docm`. The only file I
  had, from LibreOffice, could not be carried.

## 3. The other routes

- **Python libraries CLIO ships [ran]:** `python-docx`, `openpyxl`, `python-pptx`, `pandas` and `pymupdf` all refuse `.doc`, `.xls`, `.ppt`
  and `.rtf` (`pandas` wants `xlrd`, not shipped). `odfpy`, `pandas` and `pymupdf` read OpenDocument as data or text, not as a document to convert.
  So the skill is right that none reads `.doc`.
- **LibreOffice** keeps nearly everything in the table of section 2, but it is not ours to ship and CLIO does not use it.
- **Writing a new document from the content** stays as the fallback for a file the engine refuses.

## 4. Can CLIO write an old format today? Yes, everywhere

| Route | Today |
| --- | --- |
| `fs_write_file` and `fs_edit_file`, `a.doc` or `a.xls` with text in it | **Written**, no complaint [ran] |
| `create_artifact(content=..., name="x.doc")` | Same writer, so written [read] |
| A script: `Document().save("b.doc")`, `Workbook().save("b.xls")`, `Presentation().save("b.ppt")` | **Written: a modern file with the wrong name** [ran] |
| A plugin page's save | Same writer, no check [read] |
| `prepare_document` | Cannot: it makes PDF and pictures, and recalculates only `.xlsx` and `.xlsm` [read] |
| pandas in the CLIO Kit server, to `.xls` | `pandas` refuses by accident: no engine installed [ran on CLIO's pandas] |
| The helper | Cannot: it writes only PDF, `.xlsx`, `.xlsm` [read] |

The three skills now state the rule (marketplace `9210aee`, today; the text the task quoted is gone). Nothing enforces it.
A script's `.doc` leaves no version either, because the type is not in `ARTIFACT_SUFFIXES`.

## Decisions for the plan

**A person opens an old file.** They see its pages, read-only, as with a PDF. That needs `.doc`, `.xls`, `.ppt` and `.rtf` added to
`documents/profiles.py` and to the app's list of types. Above the pages is one line and one button:

> This is an older Word file. CLIO can read it, not change it. **Make a Word copy to edit**

- The copy is `Report.docx` beside `Report.doc`; when that name is taken, `Report (2).docx`. It opens in the editor at once.
- The old file is never written, renamed or deleted. The copy's history says "Made from Report.doc".
- The copy opens with what did not come over, for *this* file: "Not carried over: speaker notes on 3 slides."
  Only things found in the file are listed, never the engine's general notices. When nothing was lost, nothing is said.
- A password-protected file says so and offers no button.

**The agent is asked to change an old file.** It makes the same copy, edits that, and says so in its answer. One new action,
`prepare_document(path, action="modernize")`, returns the new path and what was not carried over. It asks nothing first: a
new file beside the old one harms nothing. Once both exist, a later request goes to the modern one.

**Where the rule lives.** One table, old suffix to modern suffix, and one check in `FileAccessPolicy.validate_write`, which
every CLIO writer passes. The refusal: code `old_format`, "CLIO reads .doc files and writes .docx", next step "Write Report.docx".
- It covers `.doc`, `.xls` and `.ppt` with their templates and shows (`.dot`, `.xlt`, `.pot`, `.pps`). Not OpenDocument and
  `.rtf`, as this said first: they are living formats that CLIO writes. A modern copy can be made of them all.
- Undo may still put an old file's earlier bytes back. Uploads and copies of existing files are not writing.
- **Scripts cannot be stopped there.** `change_tracking.finish_call` sees their files: an old-format file a call made or changed is named in that
  call's result with the same reason, and `create_artifact` refuses to present it. CLIO does not delete or rename it.

**What the skills say.** Keep today's paragraph; replace "no tool here carries the old file's styles and objects over" by the new
action, and by "read what was not carried over, and tell the person when it matters".

**Patches.** Keep 08, 14 and 25 whole: conversion reads through the same readers, so each now serves the copy too. Needed beyond them:

| Work | Where | Size |
| --- | --- | --- |
| Save `.xls` pictures and sheet text boxes | Completes patches 08 and 14; tested here: `public-roads.xls` converts, both text boxes keep their words | 8 lines |
| Save the labels over a chart | New writer for a part the library only reads; completes 14 and 25 | S, about 80 lines [assumed] |
| `.doc` tracked changes: written as tracked changes | New patch and issue. The library's own dependency lists them with author, date and place [ran on `rich.doc`] | M |
| Until then: accept them on a copy in memory before reading, and say how many | Helper only; [ran]: deleted words gone, inserted kept. That reader refused `report.doc`, so then say "could not be checked" | S |
| `.ppt` speaker notes; `.xls` conditional formatting and drop-down lists | New patches and issues; until then the helper must **name** the loss | M each |
| `modernize` in the helper: old in, modern out, list of losses | `tools/document-helper/src/` | S |

**Order:** the helper action with the eight lines and the tracked-changes step; the write rule; the button. Each loss
the engine is silent about must be named by the helper before the button ships; writers for them can follow.

## Not shown

Microsoft Office opening any of these. Old files with native PowerPoint charts, animations, real macros, or right-to-left text. Very large
files. `.rtf` and `.odt` from programs other than LibreOffice. Scripts, the eight-line change and a few files:
kept with the package that builds this (OF1).
