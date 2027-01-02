# fix(xlsx): tick marks and the value axis line of a worksheet chart are not drawn in a PDF

A chart on a worksheet has no tick marks in the PDF although `c:majorTickMark` asks for them, and no line for the value axis. Its labels stand closer to the axis than Excel sets them.

## Example

`example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

No marks under the category axis, no vertical axis line.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

The suggested picture was drawn with the suggestions for charts in this series together, so it also has the chart title, frame and legend of `06`.

## What Office does

Excel draws the marks outwards and the line, and sets the labels at a distance that is a share of their size (measured in PDFs that Microsoft Office 16 exported of public documents).

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (195 changed lines) is against commit `e85f8b8d5` after the diffs of `06`, `09`, `13`, whose lines it builds on. It leaves out tests.
