# fix(chart): titles, markers, patterns and colours that a chart leaves to its defaults

The PDF export leaves out parts of a chart that the file does not spell out: the title of a chart with one series, axis titles on slides, default line markers, and the line in a legend key. A pattern fill is drawn as a solid in a wrong colour.

## Example

`example.pptx`, `example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

In `example.pptx` both axis titles, both chart titles and the markers are missing and the blue pattern is a solid accent colour. In `example.xlsx` the chart title is missing and the category axis title stands at the left side.

| Today | With the suggestion |
| --- | --- |
| ![today](example-pptx-library.png) | ![suggested](example-pptx-suggested.png) |

| Today | With the suggestion |
| --- | --- |
| ![today](example-xlsx-library.png) | ![suggested](example-xlsx-suggested.png) |

## What Office does

Office titles a chart of one named series with that name unless `c:autoTitleDeleted` is set, places each axis title at its own axis, and draws default markers (measured in PDFs that Microsoft Office 16 exported of public documents). Without `c:smooth` the schema default (true) applies, which is why the suggested line is curved.

## Related, with the same suggestion

- Automatic colours follow `c:style`; points keep varied colours (`c:varyColors`).

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` and the export functions of the other formats, with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (208 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
