# feat(xls): read what Excel 2007 and later add to a chart of an .xls file

Newer versions of Excel store the DrawingML of a chart in records beside the old ones (`ShapePropsStream`, `YMult`, `Theme` and others). They are not read, so the chart has other colours, no display units and level labels.

## Example

`example.xls`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The bar series has a `ShapePropsStream` record that makes it green; it is drawn blue. (`library.png` is drawn with the suggestions for .xls charts in `08` and `14` applied, since without them the chart is not drawn at all.)

| Without the newer records | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Excel uses the newer record. The example was written by LibreOffice and the record was added to it by hand.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (742 changed lines) is against commit `e85f8b8d5` after the diffs of `06`, `08`, `09`, `12`, `13`, `14`, `22`, `23`, `24`, whose lines it builds on. It leaves out tests.
