# fix(chart): data labels placed by hand, with their own text and fonts

A data label is placed by its first letter and its typed text has one font. Excel places it as a text box with insets, centred lines and a font per run.

## Example

`example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The label moved by `c:manualLayout` has both lines at 7.5 pt, aligned left.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

The suggested picture was drawn with the suggestions for charts in this series together, so it also has the chart title, frame and legend of `06`.

## What Office does

Excel draws "Moved" in bold 14 pt over the second line in 9 pt, centred, and moves the box and not the first letter (measured in PDFs that Microsoft Office 16 exported of public documents).

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (188 changed lines) is against commit `e85f8b8d5` after the diffs of `06`, `09`, `13`, `22`, whose lines it builds on. It leaves out tests.
