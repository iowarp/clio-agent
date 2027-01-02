# feat(xls): use the print area and read text boxes of an .xls file

The print area of an .xls workbook is read but not used, so the whole sheet is printed. Text boxes and shapes on the sheet are left out without a word in the report.

## Example

`example.xls`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The column "Out 1" to "Out 4" lies outside the print area and is printed; the text box is missing.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Excel prints only A1:E18, with the text box.

## Related, with the same suggestion

- Charts of an .xls file lose fonts, titles, line colours and display units.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (386 changed lines) is against commit `e85f8b8d5` after the diffs of `08`, whose lines it builds on. It leaves out tests.
