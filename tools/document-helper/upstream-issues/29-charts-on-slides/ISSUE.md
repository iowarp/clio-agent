# fix(pptx): charts on slides miss the axis lines, marks and the look of a trendline's equation

A chart on a slide is drawn with faint grid lines, without axis lines and marks, and the equation of a trendline ignores its own colour and size. Exponents are written as `x^2`.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

`y = 2x^2 + 0x + 1` in grey 10 pt, in the corner of the plot, and no chart title.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

The suggested picture also has the chart title and markers of `06`.

## What Office does

PowerPoint draws it in the red 16 pt the file gives, with a raised 2, and has the axis lines and the title (measured in PDFs that Microsoft Office 16 exported of public documents).

## Related, with the same suggestion

- A pasted chart's own theme (`c:themeOverride`) and the shapes over it (`c:userShapes`) are not used.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (315 changed lines) is against commit `e85f8b8d5` after the diffs of `06`, `09`, `13`, `22`, `23`, `24`, whose lines it builds on. It leaves out tests.
