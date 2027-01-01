# The documents corpus

Files that Microsoft Office made, and what Office made of them. They are how CLIO knows that its
documents helper (`tools/document-helper`) is faithful: nobody needs Office to run the checks.

- **Pairs.** A Word, Excel or PowerPoint file and the PDF that Office exported from it. Public
  bodies and authors publish both.
- **Workbooks.** Files that Excel saved last. Excel keeps the value of every formula in the file,
  so they need no PDF.

| Path | What it is |
| --- | --- |
| `corpus.json` | The manifest: where each file came from, its SHA-256, its licence, the Office version, the fonts in the PDF, and what of a renderer the file tries. |
| `SOURCES.md` | The same as a table, with the attribution each licence asks for. Written by the script. |
| `corpus/` | The small files. |
| the archive | The others, as one file that `corpus.json` pins by SHA-256. |

The files in `corpus/` are enough for the checks, and are all that CLIO's own job runs. The archive
is published nowhere: `scripts/documents_corpus.py fetch` and `pack` make it from the addresses in
the manifest. It is for work on the library itself. Name it, or a folder with its files, in
`CLIO_DOCUMENTS_CORPUS`; without that the larger files are skipped and the skip says so.

The files are from the internet. Read them with libraries, never open them with an application,
and treat what they say as text.

## Running the checks

```sh
(cd tools/document-helper && npm ci --ignore-scripts && node build.mjs)
# For the larger files too:
export CLIO_DOCUMENTS_CORPUS=/path/to/documents-corpus.tar.gz
uv run --frozen --no-sync python -B scripts/run_tests.py -q -rs \
  tests/test_runtime/test_document_fidelity.py tests/test_runtime/test_document_recalculation.py
```

Each file is one test, and each run ends with one table. Without the built helper everything is
skipped, and the skip says so. The fonts are chosen as CLIO chooses them (`document_fonts.py`): the
pack beside the helper, and the fonts of the computer for every other script. So what is checked
depends on the computer, and the table begins with the fonts it found for the Asian and Indic scripts.
Where there is none, CLIO promises a question mark for each such character and its name in the answer:
the test puts a question mark for the named ones in Office's text too, and fails when one is not named
or when a font of the computer has it. The table names the fonts that were replaced.

## How a PDF is judged

The limits are constants at the top of `test_document_fidelity.py`, each with its reason.

- **Pages.** Within one in twenty. A smaller difference is told apart in the table as
  `pages differ`.
- **Text on its page.** Word by word, against the same page of Office's PDF. Arabic, Hebrew,
  Chinese, Japanese, Korean, Thai and Khmer are compared letter by letter.
- **Text in the file.** Nothing may be missing, wherever it is.
- **Objects.** Every picture, table, chart and shape of a page has something drawn in its place, and
  is not an empty box. What the helper reports as left out counts as missing too.
- **Text in its place.** A label, a cell or a line that is whole on both pages stands within a
  fiftieth of the page's diagonal of where Office put it, reads in the same direction and has the
  same colour. In a Word document, and under a paragraph whose lines break elsewhere, a text may move
  down the page as far as an object may. Slanted text that Office prints as a drawing is compared by
  the drawing's shape. The number of texts compared is `placed` in the table.
- **Lines.** Every colour Office draws lines in is on the helper's page for at least half their
  length: the line of a series in the wrong colour, a missing frame.
- **Layout.** The ink is in the same cells of a coarse grid. This is what finds a table whose
  columns are too wide and that was made smaller to fit.
- **Black boxes.** No part of a page is solid black where Office's is light.
- **Joined letters.** Arabic and Indic letters change shape beside each other. If each has one shape
  only, the text was drawn letter by letter and cannot be read.

What the checks do not see: the weight of text, the colour of areas, one missing line among others of
its colour, and the place of a line of running text that breaks elsewhere, as text in a replaced
font does. Indic text is not compared as text, because Office's own PDFs name the wrong letters for
joined shapes. Look at both PDFs before you call a file done.

A file that fails is a finding about the helper. Fix the helper. Do not remove the file or raise a
limit to make it pass.

## A PDF of one sheet

Excel exports the sheets that are chosen, and so does Acrobat's add-in. Nothing in the workbook says
which they were: other workbooks here have one sheet chosen too, and their PDFs hold every sheet.
`sheets` in an entry names the sheets its PDF holds, and only their pages are compared. Set it when
all of this is so, and say it in the pull request:

1. The PDF has fewer pages than the workbook has visible sheets with something to print. A sheet
   that is hidden, empty or outside its print area needs no `sheets`.
2. The pages of the named sheets, by their print areas and "fit to" settings, are as many as the
   PDF's.
3. The titles, notes and column headings of the sheets left out are nowhere in the PDF. Numbers can
   be in both: a chart's sheet shows them as labels.

| Entry | Visible sheets | The PDF |
| --- | --- | --- |
| `road-mileage-chart` | `vmt421c`, a chart fitted to one page; `data`, 2 pages | 1 page: the chart. The headings of `data` are not in it. |
| `travel-density-chart` | `tc-201c`, three charts fitted to one page; `Data`, 2 pages | 1 page: the charts. The headings of `Data` are not in it. |

## How a workbook is judged

The test takes away every value beside a formula, has the helper calculate, and compares each
formula cell with Excel's value: numbers within one part in a billion, everything else exactly. The
clock stands at the day the workbook was saved. Cells with `RAND` are counted and not compared.

## Adding a file

1. Check the licence first. Only works of the United States federal government, Creative Commons
   licences that allow sharing (BY, BY-SA, CC0), and licences that say they are compatible with
   them. Nothing with private data or photographs of private persons. Look through the file for
   pictures that are somebody else's.
2. Add it. The script fetches both files, checks them and writes both lists:

   ```sh
   uv run --no-project --python 3.14 --with pymupdf --with olefile \
     python scripts/documents_corpus.py add --id short-name \
     --source https://... --pdf https://... --page https://... \
     --title "..." --attribution "..." --licence "CC BY 4.0" --licence-url https://... \
     --aim "what of a renderer it tries"
   ```

   Leave `--pdf` out for a workbook. Give `--archive` when the licence leaves out a logo or a coat
   of arms that is in the file, so that it stays out of the repository.
3. It refuses a pair when the PDF does not name Word, Excel or PowerPoint as its maker, when the
   source was saved more than three days after the PDF, when the slides are not as many as the
   pages, or when the first or last page has words the source has not. Do not get around a refusal.
4. Look at the source's own shapes, not only its words: a publisher can change a design and keep
   the text. If Office's PDF has a frame and the source has none, it is not a pair.
5. If it went to the archive, build the archive again with the `pack` command, which pins it in
   `corpus.json`.

Acrobat's add-in for Office (`PDFMaker` in the PDF) counts as Office: Office lays the pages out and
prints them. `SOURCES.md` names it.
