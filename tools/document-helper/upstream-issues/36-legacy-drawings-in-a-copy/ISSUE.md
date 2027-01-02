# fix(xls): pictures and text boxes of an .xls file are lost in its .xlsx copy

An .xls file opens with its pictures and its text boxes, and `saveWorkbook(workbook, 'xlsx')` cannot write them. A workbook with a picture is not saved at all: "Cannot save the missing image xl/media/legacy1-1.png." A text box is saved as an empty box, without a warning.

## Example

`example.xls` has a text box and `example-picture.xls` a picture. The examples were written for this issue by LibreOffice and have not been opened in Office itself.

## What the library does

The pages of the .xlsx copy of `example.xls`:

| Without the suggestion | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

The bytes of a picture are looked for in the source package, which an .xls file does not have: the reader keeps them in `importedMedia`. The text of a shape is written from `sourceShapeXml`, which the .xls reader does not set.

(Both are drawn with the suggestions in `08` and `14` applied, without which the picture and the text box are not read.)

## What Office does

Save As in Excel keeps both.

## Not in the suggestion

- The shapes laid over a chart (`userShapes`) are read from an .xls file and are in no copy, as there is no writer for that part.

## Versions

Found while saving with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `loadWorkbook` and `saveWorkbook`.

## Suggestion

`suggestion.diff` (16 changed lines) is against commit `e85f8b8d5` after the diffs of `06`, `08`, `09`, `12`, `13`, `14`, `22`, `23`, `24`, `25`, whose lines it builds on. It leaves out tests.
