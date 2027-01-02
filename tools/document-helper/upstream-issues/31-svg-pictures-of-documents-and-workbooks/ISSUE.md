# feat(docx, xlsx): draw an SVG picture that has no PNG beside it

A picture stored only as SVG is left out of a Word document's PDF, and a worksheet with nothing else is reported as empty.

## Example

`example.docx`, `example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

`example.docx`: the picture is omitted ("could not be read"). `example.xlsx`: nothing to print.

| Today | With the suggestion |
| --- | --- |
| ![today](example-docx-library.png) | ![suggested](example-docx-suggested.png) |

## What Office does

Word and Excel draw the SVG.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` and the export functions of the other formats, with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (227 changed lines) is against commit `e85f8b8d5` after the diffs of `15`, whose lines it builds on. It leaves out tests.
