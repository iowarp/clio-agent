# fix: table cells: text under the next row, missing bullets, and missing pattern shading

In a slide's table, text higher than its row is painted over by the row below, bullets set on a cell's paragraphs are not drawn, and a run without a size takes that of the first run. In a Word table, `w:shd` with `solid` or a stripe pattern is not painted at all.

## Example

`example.docx`, `example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

In `example.pptx` the word "tiny" and the lower half of "Large" are hidden, the second row has no bullets and its second paragraph is covered, and "no size of its own" is 10 pt instead of 18 pt. In `example.docx` both cells stay white. (3.11.0 already draws different sizes in one cell, thank you; this is what is left.)

| Today | With the suggestion |
| --- | --- |
| ![today](example-docx-library.png) | ![suggested](example-docx-suggested.png) |

| Today | With the suggestion |
| --- | --- |
| ![today](example-pptx-library.png) | ![suggested](example-pptx-suggested.png) |

## What Office does

PowerPoint draws the text of a cell over the rows below and keeps bullets and sizes. Word paints `solid` in the pattern colour and a stripe pattern as a mix of both colours.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` and the export functions of the other formats, with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (216 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
