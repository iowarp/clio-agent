# feat(xlsx): draw slicers and timelines in a PDF

Slicers and timelines are left out of the PDF and reported as an unsupported drawing type. The editor already has their layout, items and styles.

## Example

`example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The table is drawn, and the report says `slicer` was omitted.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Excel prints them where they stand on the sheet.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (200 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
