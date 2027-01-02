# fix: open .odt, .rtf, .odp, .ods, .xls and .ppt files with everything the readers now leave out

Several files of older and OpenDocument formats are refused or lose content. A section that ends in a table refuses an .odt or .rtf file, and any .odp file with more than plain text frames is refused.

## Example

`pages.ods`, `pages.xls`, `section.odt`, `section.rtf`, `shapes.odp`, `shapes.ppt`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

- `section.odt`, `section.rtf`: refused, "A section break must end on a paragraph, not a table."
- `shapes.odp`: refused, "Only OpenDocument presentations with simple, unambiguous text frames can be imported."
- `shapes.ppt`: a triangle is drawn as a rectangle, and a cell filled with 25 % black is black.
- `pages.xls`: one page instead of two, without its footer and its chart, and nothing in the report says so.
- `pages.ods`: one page instead of two (the row break is lost).

| Today | With the suggestion |
| --- | --- |
| ![today](pages-ods-library.png) | ![suggested](pages-ods-suggested.png) |

| Today | With the suggestion |
| --- | --- |
| ![today](pages-xls-library.png) | ![suggested](pages-xls-suggested.png) |

| Today | With the suggestion |
| --- | --- |
| ![today](shapes-ppt-library.png) | ![suggested](shapes-ppt-suggested.png) |

## What Office does

Office reads all of this in such files: the shapes, the row break, the footer, the chart, and 25 % black as a grey (BFBFBF). The OpenDocument and older files here were written by LibreOffice 24.

## Related, with the same suggestion

- This is the largest suggestion (3,200 changed lines, most of it a new `odp-import/`). It can be split by format.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` and the export functions of the other formats, with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (3249 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
