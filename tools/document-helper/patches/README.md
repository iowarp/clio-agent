# The patches of the documents helper

CLIO keeps no changes of its own to [`ooxml-core`](https://github.com/ChristopherVR/ooxml), the library
the helper is built from. A fault we find is reported to the project, and CLIO moves to the release that
corrects it. Until then a patch here corrects it, at the commit in `../upstream.json` (3.11.0).

**A patch is deleted when CLIO moves to the release that corrects its fault.** Its section and its row
below go with it, and its test stays. `../ci.md` ("A newer `ooxml-core`") says how that is found out. A
new patch is added only together with its issue.

Every fault below was checked on 3.11.0 without its patch and is still there. The issues are written, each
with a small example file, pictures and the change as a suggestion, but **none has been filed yet**. They
are in `../upstream-issues/`, one folder for each name in the table; the address takes the name's place
when an issue is filed.

| Patch | Waits on the issue | Severity | The issue's title |
| --- | --- | --- | --- |
| 01 | `01-missing-characters` | high | fix(pdf): one character no supplied font has removes the whole drawing around it |
| 03 | `03-metafile-transparency` | high | fix(drawingml): transparent parts of a Windows metafile are black |
| 03b | `03b-emf-converter-bitmap-alpha` | high | Bitmaps with an alpha channel are opaque without a canvas |
| 04 | `04-shrink-to-fit` | high | fix(pptx): fitted text shrinks to a tenth of its size when shrinking cannot help |
| 05 | `05-table-cells` | medium | fix: table cells: text under the next row, missing bullets, and missing pattern shading |
| 06 | `06-charts` | high | fix(chart): titles, markers, patterns and colours that a chart leaves to its defaults |
| 08 | `08-legacy-and-opendocument` | high | fix: open .odt, .rtf, .odp, .ods, .xls and .ppt files with everything the readers now leave out |
| 09 | `09-slicers-and-timelines` | low | feat(xlsx): draw slicers and timelines in a PDF |
| 10 | `10-text-shaping` | high | feat(text): shape Arabic, Indic and other joined scripts |
| 11 | `11-script-fonts-and-lines` | medium | fix(docx): only runs marked as complex script take the complex-script size |
| 12 | `12-worksheet-print-metrics` | medium | fix(xlsx): column widths follow the substitute font, and text centred across a selection is cut off |
| 13 | `13-chart-scales-and-units` | high | fix(chart): display units and a hand-set bound of a value axis are ignored in a PDF |
| 14 | `14-legacy-worksheet-drawings` | medium | feat(xls): use the print area and read text boxes of an .xls file |
| 15 | `15-svg-pictures` | medium | feat(pptx): draw an SVG picture that has no PNG beside it |
| 16 | `16-hanging-ideographic-spaces` | medium | fix(text): ideographic spaces at the end of a line make empty lines |
| 17 | `17-east-asian-punctuation` | medium | feat(docx): squeeze full-width punctuation as Word does |
| 18 | `18-metafile-text` | medium | fix(drawingml): metafile text stored as glyph numbers is drawn as other letters |
| 19 | `19-frames-and-page-stories` | low | fix(docx): a frame with a height of its own is not shaded down to it |
| 20 | `20-widths-of-the-named-font` | medium | fix(docx): break lines by the widths of the font the document names |
| 21 | `21-equation-baselines` | medium | fix(math): a run with a baseline is not lowered in an equation |
| 22 | `22-excel-axis-labels-and-marks` | medium | fix(xlsx): tick marks and the value axis line of a worksheet chart are not drawn in a PDF |
| 23 | `23-automatic-series-paint` | low | fix(xlsx): automatic series take the theme's line style and c:idx in Excel |
| 24 | `24-chart-label-boxes` | medium | fix(chart): data labels placed by hand, with their own text and fonts |
| 25 | `25-legacy-charts-of-newer-excel` | low | feat(xls): read what Excel 2007 and later add to a chart of an .xls file |
| 26 | `26-equations-of-slides` | high | fix(math): brackets, colours and order of an equation on a slide |
| 27 | `27-inherited-slide-text` | low | fix(pptx): a link with a colour of its own is not underlined |
| 28 | `28-worksheet-print-details` | low | fix(xlsx): an object under a hidden column is printed |
| 29 | `29-charts-on-slides` | medium | fix(pptx): charts on slides miss the axis lines, marks and the look of a trendline's equation |
| 30 | `30-slide-text-and-line-details` | low | fix(pptx): an empty table cell does not hold its row open, and thin lines have invisible arrow heads |
| 31 | `31-svg-pictures-of-documents-and-workbooks` | medium | feat(docx, xlsx): draw an SVG picture that has no PNG beside it |
| 32 | `32-justified-lines-on-slides` | low | feat(pptx): stretch the lines of a justified paragraph |
| 33 | `33-word-text-boxes` | low | fix(docx): a text box that follows its text loses the space after its last paragraph |
| 34 | `34-space-of-fitted-paragraphs` | medium | fix(pptx): space between paragraphs is not scaled with fitted text |
| 35 | `35-indic-lines-on-a-grid` | medium | fix(docx): a line of Indic text takes two steps of the line grid |
| 36 | `36-legacy-drawings-in-a-copy` | medium | fix(xls): pictures and text boxes of an .xls file are lost in its .xlsx copy |

03b is the edit in `dependencies.json`, and its issue is for
[`emf-converter`](https://github.com/ChristopherVR/emf-converter). 09, 10, 14, 15, 17, 25, 31 and 32 ask for
something the library does not have; 10 brings it a new dependency, `harfbuzzjs`, so its maintainer may
well solve it in another way.

The sections say what each patch corrects and which test shows it. Each test builds the helper with and
without the patch. The files of the corpus have their address and licence in
`tests/fixtures/documents/SOURCES.md`.

## Known differences

These seven pairs of the corpus (all in the archive, none in the repository) still differ from Office's
PDF with every patch below. They are the list for the next work on the library.

| Pair | What differs | Likely cause |
| --- | --- | --- |
| `freeze-drying-talk` | Slide 5 has a line colour missing, slide 33 a blank drawing; five texts moved (4, 30, 38, 43) | WordArt with an outline is drawn without it; the equation of a trendline with a layout of its own is a line's height off; lines of equations have other heights |
| `identifiers-talk` | Two line colours missing on slide 2 | WordArt with an outline is drawn without it |
| `research-data-training` | One link on slide 29 moved | Not looked into |
| `root-growth-figures` | 26 labels on slides 3 and 4 moved | The figures of the `.ppt` space their letters out, which is not read |
| `open-data-overview-ja` | Four texts moved | The Japanese font of the computer has other widths than Meiryo UI, and no bold |
| `families-guide-hindi` | One fragment moved | Office's PDF cuts a joined letter in another place |
| `wealth-transfers` | 63 of 8,267 texts moved | Mostly parts of equations: Cambria Math is replaced, and scripts and fractions are set by other measures |

## 01: `fix(pdf): draw text beside a character no font has`

A character that none of the given fonts has made the whole drawing around it throw, so a
table, a chart, a title or a slide was left out. The text is now split by font, the character
is drawn as a question mark, and the report names it and every font that was replaced.

- **Shown by** `characters.test.mjs`, "without patch 01 the drawing around such a character is lost", with characters.docx, characters.pptx, characters.xlsx of `test/files/`.
- **Tests of the library that expect the old drawing**: `pptx/pdf-export/right-to-left.test.ts` (text no font has is left out).

## 03: `fix(drawingml): keep the transparent parts of a Windows metafile`

A metafile was replayed on a black canvas and saved as a picture without transparency. It is
now replayed over white and over black, and the difference is its transparency. The converter
it goes through, `emf-converter`, drops the alpha of 32-bit pictures: `dependencies.json`
holds that part, and waits on an issue of that project.

- **Shown by** `metafiles.test.mjs`, "without patch 03 those parts are black", with metafiles.pptx of `test/files/`.

## 04: `fix(pptx): never shrink fitted text to nothing`

Text in a box that shrinks to fit was scaled until it fitted, down to nothing for a box less
than a line high. It stops at a quarter of its size, and stays as it is where shrinking does
not help, which is what PowerPoint does.

- **Shown by** `slides.test.mjs`, "without patch 04 it shrinks to nothing", with fitted.pptx of `test/files/`.

## 05: `fix: table cells: text under the next row, missing bullets, and missing pattern shading`

3.11.0 draws each run of a slide's table cell at its own size. What is left: text
higher than its row is covered by the row below, bullets of a cell's paragraphs are missing, and a
run without a size takes that of the first run. In Word tables a solid or a lined shading is left
out. (Shading that is too dark is in .ppt tables: patch 08.)

- **Shown by** `documents.test.mjs`, "without patch 05 both have the ground alone"; `slides.test.mjs`, "without patch 05 the row under a cell covers its text", with fitted.pptx, shading.docx of `test/files/`.

## 06: `fix(chart): draw markers, titles and colours that a chart leaves to its defaults`

Charts on slides are drawn from their own part, not from a shorter model of it. A line has its
default markers and its legend shows them, a chart with one series is titled by it, titles of
all axes are placed and given room, points keep their varied colours, pattern fills are not
black, and the built-in chart styles give their colours.

- **Shown by** `charts.test.mjs`, "without patch 06 the titles are missing", with charts.pptx, charts.xlsx of `test/files/`.
- **Tests of the library that expect the old drawing**, together with 13: one each in `chart/edit/series-type`, `chart/render/chart-plot-layout`, `render-combo` and `render-labels`, two in `chart/render/chart-line-render`, three in `xlsx/layout/chart` (`.test.ts` each; markers and axis places). Which of the two patches each one is about was not taken apart.

## 08: `fix: open .odt, .rtf, .odp, .ods, .xls and .ppt files as they are`

.odt and .rtf: a section that ends in a table no longer refuses the file, and tables have their
borders, shading and widths. .odp: shapes, pictures, tables, charts and masters are
read, where all but plain text frames refused the file (`odp.ts` is replaced by `odp-import/`;
drop its test `odp.test.ts`, which expects the refusals). .xls: page setup, breaks, headers,
charts and pictures are read, so the pages are those of the .xlsx. .ods: charts have their
axes and colours. .ppt: transparency, cropped pictures, freeforms, hanging indents and
superscript are read; table shading was too dark without the first.

- **Shown by** `legacy.test.mjs`, "without patch 08 they are refused or incomplete", with report.odt, report.rtf, deck.odp, deck.ppt, book.xls, book.ods, tints.ppt of `test/files/`.

## 09: `feat(xlsx): draw slicers and timelines in a PDF`

They were left out and reported. They are drawn from the workbook with the layout, the items and
the style colours the editor uses.

- **Shown by** `workbooks.test.mjs`, "without patch 09 they are left out", with slicers.xlsx, timeline.xlsx (of the library itself) of `test/files/`.

## 10: `feat(text): shape Arabic, Indic and other joined scripts with HarfBuzz`

Letters of Arabic, Devanagari, Gurmukhi and the other scripts whose letters join, move or stack
were drawn one by one from the character map, so words were unreadable. They are now shaped by
HarfBuzz (`harfbuzzjs`, WebAssembly) with the font that draws them, and measured by the shaped
widths. The text of the PDF stays in reading order: `ActualText` says what a glyph stands for
where the font cannot.

- **Shown by** `scripts.test.mjs`, "without patch 10 they stand apart", with scripts.docx, shapes.ttf of `test/files/`.

## 11: `fix(docx): use the fonts, sizes and line grid Word uses for each script`

Text in a run marked as right-to-left or complex script takes that script's font, size and
weight, and no other text does. A .doc section keeps its line grid and vertical alignment. A line
keeps the height of the font the document names when another draws it.

- **Shown by** `scripts.test.mjs`, "only a run marked as complex script takes the complex-script size", with scripts.docx of `test/files/`.

## 12: `fix(xlsx): print columns and rows as wide and as high as Excel does`

Columns were as wide as the digits of whatever font stood in for the workbook's own, so a table
was a tenth too wide, ran onto more pages or shrank. A font Windows lacks is measured as Arial,
which Windows draws it with, the fixed-width Japanese and Chinese fonts as half a square, and the
heights of a sheet saved on a screen of another resolution are read for that resolution. A text
centred across cells is centred across all of them, where its start was cut off.

- **Shown by** `workbooks.test.mjs`, "without patch 12 the columns have the width of a standard font", with columns.xlsx of `test/files/`.
- **Tests of the library that expect the old drawing**: `xlsx/pdf-export/print-standard-row.test.ts` (the height of a standard row).

## 13: `fix(chart): scale, label and unit chart axes as Excel does`

An axis with a bound set by hand has round steps, its labels keep their distance and turn, and
its display units are applied and named. A line that leaves such an axis is cut at the plot. The
series of a scatter chart's second axes are drawn. A series over several ranges, `(A1:A3,A9:A12)`,
has its values. Titles keep raised and lowered letters and stand beside a plot area placed by
hand. A series without formatting has the colour, line and marker of its chart's style.

- **Shown by** `charts.test.mjs`, "an axis from zero has round steps, in the units it names", with axis.xlsx of `test/files/`.
- **Tests of the library that expect the old drawing**, see 06.

## 14: `feat(xls): read print areas, text boxes and the looks of charts`

A print area was read but not used, so the whole sheet was printed. Text boxes and shapes, on the
sheet and over its charts, were left out. The charts of an .xls file have their fonts, titles,
places, line colours, label steps and display units.

- **Shown by** `legacy.test.mjs`, "an .xls prints its print area alone, with the text box on it", with area.xls of `test/files/`.
- **Tests of the library that expect the old drawing**: `xlsx/load/legacy-xls.test.ts` (the defined names of an .xls, which now have the print areas).

## 15: `feat(pptx): draw an SVG picture that has no PNG beside it`

PowerPoint saves some icons as SVG alone. They were grey boxes in a PDF, and are drawn as vectors.

- **Shown by** `slides.test.mjs`, "an icon that is an SVG alone is drawn, with the colours of its classes", with layouts.pptx of `test/files/`.

## 16: `fix(text): let ideographic spaces hang past the end of a line`

A run of full-width spaces at the end of a line made empty lines of its own and pushed the text
after it off the slide, with nothing in the report. Office leaves the spaces past the margin.

- **Shown by** `slides.test.mjs`, "full-width spaces at the end of a line hang there and start no line", with layouts.pptx of `test/files/`.

## 17: `feat(docx): squeeze full-width punctuation and end pages on the line grid as Word does`

With `characterSpacingControl`, Word takes the blank half out of two marks in a row, and part of
it elsewhere to keep one more character on the line. Lines broke a character early and pages ran
over. The line heights of the Japanese and Chinese fonts are found by their own names too, the
room a line grid leaves below the last line may pass the margin, and the number of a note gets no
space for another script.

- **Shown by** `scripts.test.mjs`, "two marks in a row give up half a square, so eleven squares fit in ten and a half", with scripts.docx of `test/files/`.

## 18: `fix(drawingml): draw metafiles whose text or clipping the pixel replay cannot`

An EMF with text that also combines bitmaps, or clips by a path, needed a canvas, which Node.js
lacks: the picture was reported as unreadable. It is drawn as vectors. Text kept as glyph numbers
of Arial and the like is read, also in a metafile inside a metafile, a character of two UTF-16
units stays whole, the frame of the metafile fits the picture as in Office, and a picture may
have 100,000 records.

- **Shown by** `metafiles.test.mjs`, "text a metafile keeps as the glyph numbers of Arial is read", with layouts.pptx of `test/files/`.

## 19: `fix(docx): draw text frames, picture-filled shapes and headers as Word does`

A frame with a height of its own is shaded and bordered down to it. A shape filled with a picture
showed the theme's colour instead. What a header or footer holds is under the body text, which it
hid. The space around a frame is that of the paragraphs beside it, and a row that a header row
keeps with it may split although paragraphs inside it stay together.

- **Shown by** `documents.test.mjs`, "a frame is shaded down to its own height", with frames.docx of `test/files/`.

## 20: `fix(docx): measure text in the font the document names`

A font of other widths that stands in for an Office font moved the line breaks. Where the widths
of the named font are known (Aptos, Segoe UI, and now Arial Black) the lines break by them, and
the letters are spread to fill them.

- **Shown by** `documents.test.mjs`, "a line in Arial Black breaks where that font does, whatever draws it", with widths.docx of `test/files/`.

## 21: `fix(math): keep raised and lowered text in an equation`

PowerPoint writes some subscripts as ordinary text with a baseline, not as a script: `R` and `S`
were drawn side by side at full size.

- **Shown by** `slides.test.mjs`, "a subscript of an equation is lowered and small", with layouts.pptx of `test/files/`.

## 22: `fix(xlsx): place axis labels, turned labels and tick marks where Excel prints them`

The PDF of a workbook put the labels of an axis closer to it than Excel does, drew labels level that
Excel turns by 45 degrees, and left out the tick marks and the line of a value axis. The distances are
shares of the font's size, measured in PDFs that Excel made.

- **Shown by** `charts.test.mjs`, "a value axis has its line and its marks", with marks.xlsx of `test/files/`.

## 23: `fix(xlsx): paint a chart's automatic series as Excel does`

A series without a colour of its own takes it from `c:idx`, not from its place in the file, and a line
takes the first line style of the theme: Excel draws accent 1 as 4A7EBB and not as 4F81BD. Widths and the
outlines of markers follow the built-in style, a text cell is a zero, and the ticks of an axis with a
bound set by hand are counted from its least value.

- **Shown by** `charts.test.mjs`, "a line without a colour has the one of the theme's line style", with marks.xlsx of `test/files/`.
- **Tests of the library that expect the old drawing**: `xlsx/layout/chart.test.ts` (a text cell is a gap, where Excel plots zero) and `xlsx/edit/chart-gradient-presets.test.ts` (24 cases that give two series one `c:idx`).

## 24: `fix(chart): lay data labels out as boxes`

A data label is a text box with Office's insets. Its lines are centred, its own typed text keeps its runs,
and its place is that of the box and not of the first letter, so a label moved by hand is where Office
has it.

- **Shown by** `charts.test.mjs`, "a label moved by hand is where Excel prints it", with fuel-gallons-chart.xlsx of the corpus.

## 25: `feat(xls): read what newer versions of Excel add to a chart of an .xls file`

Excel 2007 and later write the DrawingML of a chart and of the shapes over it into records beside the old
ones. Display units with their place, turn and font, turned axis labels, titles of several runs, the
colours of series, the workbook's theme, and text boxes over a chart come from there. Without them the
labels of such a chart stood in other places and in other colours.

- **Shown by** `legacy.test.mjs`, "an .xls of a newer Excel has the text boxes and the display units of its chart", with road-mileage-chart.xls of the corpus.

## 26: `fix(math): keep the order, the colours and the values of an equation`

The parts of an equation were read out of their order, and attributes with a namespace were missed, so
that `m:val` was always the default: a square bracket was a round one. Every run had the first run's
colour. Colours of the theme are resolved, an accent stands over its letter, and the runs of an equation
in a Word document keep their `w:color`.

- **Shown by** `slides.test.mjs`, "an equation has its own brackets and the colour of each run", with talk.pptx of `test/files/`.
- **Tests of the library that expect the old drawing**: `pptx/converter/deck-svg.test.ts` (the colour is on the equation's runs now, not on the group around it).

## 27: `fix(pptx): inherit bullets, indents and links from the paragraph's own level`

A placeholder that names no type took the title's style, a paragraph took the indent of the first one
that names any, a bullet did not have the inherited colour, and a link with a colour of its own was not
underlined.

- **Shown by** `slides.test.mjs`, "a link with a colour of its own is underlined", with talk.pptx of `test/files/`.

## 28: `fix(xlsx): print anchors, overruns and automatic borders as Excel does`

An offset of an anchor that is larger than its cell ends at the cell's edge, an object under a hidden
column or row is not printed, an object at the last column that runs past it prints the next column too,
and a border of the automatic colour has the sheet's own gridline colour.

- **Shown by** `workbooks.test.mjs`, "a picture on a hidden column is not printed", with hidden.xlsx of `test/files/`.

## 29: `fix(pptx): draw charts on slides as PowerPoint prints them`

Charts on slides had grey text, no axis lines or tick marks, a right axis title that read downwards and
steps of their own. They now follow the same rules as charts on worksheets. A chart pasted with its own
look has the theme it brought (`themeOverride`), the shapes over it are drawn (`chartUserShapes`), an axis
with a bound or a unit set by hand has the steps Office gives it, and the equation of a trendline stands
where the file puts it, in its own colour, with Office's digits and raised exponents.

- **Shown by** `charts.test.mjs`, "a trendline has its equation in its own colour, with raised exponents", with talk.pptx of `test/files/`.
- **Tests of the library that expect the old drawing**: `chart/trendline-equation.test.ts` (six cases of four digits, where PDFs of PowerPoint have five and at most four decimals).

## 30: `fix(pptx): size line ends, empty table rows and paragraph spacing as PowerPoint does`

A line under 2 points has the arrow heads of a 2 point line. An empty table cell holds its row open by one
line of its own size. Space before a paragraph that is a share of the line is one of the level's own
text size. Text without a font has the font of its slide's own master, and a first line that would
begin before its box begins at its edge.

- **Shown by** `slides.test.mjs`, "an empty cell holds its row open, and a thin line has an arrow head one can see", with talk.pptx of `test/files/`.
- **Tests of the library that expect the old drawing**: `pptx/converter/svg-line-ends.test.ts` (the size of the ends of a thin line).

## 31: `feat(docx, xlsx): draw an SVG picture as vectors, with or without a PNG beside it`

Pictures saved as SVG alone were left out of Word documents and workbooks. Word prints the SVG itself, so
one with a PNG beside it is drawn as vectors too, and its text stays text.

- **Shown by** `documents.test.mjs`, "a picture that is an SVG alone is drawn in a document and on a sheet", with icon.docx, icon.xlsx of `test/files/`.

## 32: `feat(pptx): stretch justified lines`

A justified paragraph on a slide was set flush left. The spaces of every line but the last, and of none
that ends at a break by hand, are widened to the edge of the box.

- **Shown by** `slides.test.mjs`, "a justified paragraph ends at the edge of its box, but for its last line", with talk.pptx of `test/files/`.

## 33: `fix(docx): keep the last space in a text box that follows its text`

Word sizes a text box that follows its text (`a:spAutoFit`) with the space after the last paragraph in
it. The box was as much too low, and all that is under it on the page too high.

- **Shown by** `documents.test.mjs`, "a text box that follows its text has the space after its last paragraph", with mark-scheme.docx of the corpus.

## 34: `fix(pptx): shrink the space between paragraphs with text that is fitted to its box`

A box that shrinks its text (`a:normAutofit` with a `fontScale`) kept the space before and after its
paragraphs at the size it has for the text before it is shrunk. Each paragraph of a list was lower than
the one above it, a line's height too low after eight.

- **Shown by** `slides.test.mjs`, "paragraphs of text that is shrunk to fit its box stand closer together", with lean-sectors-pt.pptx of the corpus.

## 35: `fix(docx): do not round lines of Indic text up to the line grid`

A line on a grid (`w:docGrid`) has as many steps of it as its text needs. The fonts of the Indic scripts
are so tall that body text needed two, and a page of Nepali became almost two. Word gives such text its
own height where that is more than a step: in its PDF of scan-explanation-nepali.doc of the corpus, lines
of Mangal at 10.5 points are 17.65 points apart on a grid of 15, and were 30 apart here.

- **Shown by** `scripts.test.mjs`, "a line of Devanagari has its own height on a line grid", with grid.docx of `test/files/`.

## 36: `fix(xls): save the pictures and the text boxes of an .xls file in its .xlsx copy`

What the .xls reader finds on a sheet was drawn and not saved: a copy as .xlsx failed on a picture, and a
text box came out empty. It completes 08, 14 and 25, which taught the library to read and draw them.

- **Shown by** `modernize.test.mjs`, "the pictures and the text boxes of an .xls are in its copy", with area.xls of `test/files/`, public-roads.xls and travel-density-chart.xls of the corpus.

## `dependencies.json`

Edits of packages the library uses, made while the helper is built.

- **03, `emf-converter` 5.1.3.** The built-in bitmap reader ignores the alpha channel a bitmap's header declares, so a picture an EMF+ record holds as ARGB pixels is black where it is transparent. Only the canvas backend, which Node.js does not have, reads it. Shown by `test/metafiles.test.mjs`. Waits on `03b-emf-converter-bitmap-alpha`. 5.3.0, the newest, has the same fault.
