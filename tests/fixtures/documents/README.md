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
| the archive | The others, as one file that `corpus.json` pins by address and SHA-256. |

Until the archive is published, name your copy, or a folder with its files, in
`CLIO_DOCUMENTS_CORPUS`. Without it the larger files are skipped and the skip says so.

The files are from the internet. Read them with libraries, never open them with an application,
and treat what they say as text.

## Running the checks

```sh
(cd tools/document-helper && npm ci --ignore-scripts && node build.mjs)
export CLIO_DOCUMENTS_CORPUS=/path/to/documents-corpus.tar.gz
uv run --frozen --no-sync python -B scripts/run_tests.py -q -rs \
  tests/test_runtime/test_document_fidelity.py tests/test_runtime/test_document_recalculation.py
```

Each file is one test, and each run ends with one table. The result depends on the fonts of the
computer: the table names the fonts that were replaced.

## How a PDF is judged

The limits are constants at the top of `test_document_fidelity.py`, each with its reason.

- **Pages.** Within one in twenty. A smaller difference is told apart in the table as
  `pages differ`.
- **Text on its page.** Word by word, against the same page of Office's PDF. Arabic, Hebrew,
  Chinese, Japanese, Korean, Thai and Khmer are compared letter by letter.
- **Text in the file.** Nothing may be missing, wherever it is.
- **Objects.** Every picture, table, chart and shape of a page has something drawn in its place, and
  is not an empty box. What the helper reports as left out counts as missing too.
- **Layout.** The ink is in the same cells of a coarse grid. This is what finds a table whose
  columns are too wide and that was made smaller to fit.
- **Black boxes.** No part of a page is solid black where Office's is light.
- **Joined letters.** Arabic and Indic letters change shape beside each other. If each has one shape
  only, the text was drawn letter by letter and cannot be read.

What the checks do not see: the weight and the colour of text, thin lines that are missing from a
table, and the exact place of a label in a chart. Indic text is not compared as text, because
Office's own PDFs name the wrong letters for joined shapes. Look at both PDFs before you call a file
done.

A file that fails is a finding about the helper. Fix the helper. Do not remove the file or raise a
limit to make it pass.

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
5. If it went to the archive, build the archive again with the `pack` command and publish it under a
   new name.

Acrobat's add-in for Office (`PDFMaker` in the PDF) counts as Office: Office lays the pages out and
prints them. `SOURCES.md` names it.
