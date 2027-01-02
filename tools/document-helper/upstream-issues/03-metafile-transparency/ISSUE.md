# fix(drawingml): transparent parts of a Windows metafile are black

A metafile that is transparent outside its drawing is replayed on a black canvas and saved as an opaque picture. On any page or slide that is not black it gets a black box.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The picture is an EMF with a red disc, drawn with the usual pair of raster operations (SRCAND with a mask, then SRCPAINT). The slide is yellow; the PDF has a black rectangle around the disc.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Office shows the yellow slide around the disc. The suggestion replays the metafile over white and over black, and takes the difference for its transparency.

## Related, with the same suggestion

- The same happens with `AlphaBlend`, `TransparentBlt`, XOR-AND-XOR sequences and EMF+ PNG images.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (172 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
