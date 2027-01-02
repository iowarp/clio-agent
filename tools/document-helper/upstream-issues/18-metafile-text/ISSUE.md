# fix(drawingml): metafile text stored as glyph numbers is drawn as other letters

An EMF text record with `ETO_GLYPH_INDEX` holds glyph numbers of its font, not characters. They are drawn as if they were characters.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The word "Glyphs" in Arial becomes `* O\ SKV`.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Office draws "Glyphs". The numbers of Arial and the fonts built like it can be mapped back: glyph 3 is the space, 4 is `!`, and so on.

## Related, with the same suggestion

- A metafile with text that also clips by a path or combines bitmaps is reported as unreadable without a canvas.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (182 changed lines) is against commit `e85f8b8d5` after the diffs of `03`, whose lines it builds on. It leaves out tests.
