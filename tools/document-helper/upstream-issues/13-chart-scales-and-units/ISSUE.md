# fix(chart): display units and a hand-set bound of a value axis are ignored in a PDF

`c:dispUnits` is not applied to a chart in the PDF, so the labels have all their digits and the unit is not named. With a minimum or maximum set by hand, the automatic unit differs from Excel's.

## Example

`example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The axis runs from 0.0 to 10000000.0 in steps of two million, without the word "Millions".

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

The suggested picture was drawn with the suggestions for charts in this series together, so it also has the chart title, frame and legend of `06`.

## What Office does

Excel labels it 0.0 to 10.0 in steps of 1.0 with "Millions" beside it (measured in PDFs that Microsoft Office 16 exported of public documents).

## Related, with the same suggestion

- Series over several ranges, `(A1:A3,A9:A12)`, have no values.
- The series of a scatter chart's second axes are not drawn.
- A line that leaves a hand-set bound is not cut at the plot.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (464 changed lines) is against commit `e85f8b8d5` after the diffs of `06`, `09`, whose lines it builds on. It leaves out tests.
