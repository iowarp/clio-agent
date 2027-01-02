# feat(text): shape Arabic, Indic and other joined scripts

In a PDF, letters of Arabic, Devanagari and other scripts that join, stack or move are drawn one by one from the character map. Words in those scripts cannot be read.

## Example

`example.docx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The four letters of the Arabic word stand apart, and the Devanagari word shows its virama instead of the joined form.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Word joins them. The suggestion shapes text with HarfBuzz (`harfbuzzjs`, WebAssembly), measures with the shaped widths, and keeps the reading order with `ActualText`.

## Related, with the same suggestion

- This adds a dependency, so you may prefer another way; `wordGlyphs`/`shapedSpanOf` already carry glyph clusters, which the suggestion uses.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (359 changed lines) is against commit `e85f8b8d5` after the diffs of `05`, whose lines it builds on. It leaves out tests.
