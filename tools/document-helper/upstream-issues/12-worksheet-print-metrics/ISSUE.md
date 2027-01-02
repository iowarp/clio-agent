# fix(xlsx): column widths follow the substitute font, and text centred across a selection is cut off

Columns are measured with the digits of whatever font stands in for the Normal style's font, so a sheet comes out too wide and may run onto more pages. Text centred across several cells is centred on the first cell, and its start is cut off.

## Example

`example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

With a Normal font that does not exist (8 pt), columns of 24 characters are 126 pt wide. The heading begins at "tred across three columns".

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Windows draws an unknown font as Arial, so Excel prints 106.6 pt. Excel centres `centerContinuous` text over all the cells (measured in PDFs that Microsoft Office 16 exported of public documents: a column of 30.86 characters at 6 pt is 103.7 pt wide).

## Related, with the same suggestion

- Row heights of a sheet saved at another screen resolution are read for 96 dpi.
- MS Gothic and similar fixed-width fonts are half a square per digit.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (165 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
