# fix(pdf): one character no supplied font has removes the whole drawing around it

When none of the fonts given to the PDF export has a character, the title, table, chart or slide that contains it is left out. The report then lists the drawing as omitted ("text outside the WinAnsi character set"), and the rest of its text is lost with it.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The slide has a title and a table, and each holds one Chinese character. The PDF page is empty and the report says `drawing` was omitted on slide 1.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Office always draws the other text, and a substitute glyph for what it has no font for. The suggestion draws `?` for the character, keeps everything else, and adds `missingCharacters` and `replacedFonts` to the report so that the caller can tell the reader.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (290 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.
