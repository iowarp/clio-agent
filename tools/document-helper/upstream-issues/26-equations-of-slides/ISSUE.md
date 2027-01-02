# fix(math): brackets, colours and order of an equation on a slide

Attributes with a namespace, such as `m:val`, are missed when an equation on a slide is read, so every property has its default. All runs also take the colour of the first.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

`[xy]` with a red x and a blue y is drawn as `(xy)`, all red.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint draws square brackets, and each run in its own colour.

## Related, with the same suggestion

- The parts of an equation can be read out of their order.
- An accent does not stand over its letter.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (210 changed lines) is against commit `e85f8b8d5` after the diffs of `21`, whose lines it builds on. It leaves out tests.
