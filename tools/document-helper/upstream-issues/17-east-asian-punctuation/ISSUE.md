# feat(docx): squeeze full-width punctuation as Word does

With `w:characterSpacingControl` set to `compressPunctuation`, Word takes the blank half out of one of two neighbouring full-width marks. The layout here keeps both blanks, so lines break a character early and pages run over.

## Example

`example.docx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The eleven characters take two lines in a text width of 212 pt at 20 pt.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Word sets them on one line, 210 pt wide.

## Related, with the same suggestion

- The room a line grid leaves under the last line may pass the bottom margin.
- The Japanese and Chinese names of the Office fonts are not matched to their line heights.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (138 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
