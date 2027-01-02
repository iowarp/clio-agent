# Issues to file with ooxml-core

Each folder is one issue: `ISSUE.md` is the text (its first line is the title), with the example files, the pictures and `suggestion.diff` to attach. All are about `ooxml-core` 3.11.0 at https://github.com/ChristopherVR/ooxml/issues, except `03b`, which is for https://github.com/ChristopherVR/emf-converter/issues. None has been filed.

"After" names the suggestions whose changes a diff builds on. Filing those first helps the maintainers, but every issue can be read by itself.

| Issue | CLIO patch | Severity | Summary | Changed lines | After |
| --- | --- | --- | --- | --- | --- |
| [01-missing-characters](01-missing-characters/ISSUE.md) | 01 | high | fix(pdf): one character no supplied font has removes the whole drawing around it | 290 | none |
| [03-metafile-transparency](03-metafile-transparency/ISSUE.md) | 03 | high | fix(drawingml): transparent parts of a Windows metafile are black | 172 | none |
| [03b-emf-converter-bitmap-alpha](03b-emf-converter-bitmap-alpha/ISSUE.md) | 03, in `dependencies.json` | high | Bitmaps with an alpha channel are opaque without a canvas | 2 | none |
| [04-shrink-to-fit](04-shrink-to-fit/ISSUE.md) | 04 | high | fix(pptx): fitted text shrinks to a tenth of its size when shrinking cannot help | 16 | none |
| [06-charts](06-charts/ISSUE.md) | 06 | high | fix(chart): titles, markers, patterns and colours that a chart leaves to its defaults | 208 | none |
| [08-legacy-and-opendocument](08-legacy-and-opendocument/ISSUE.md) | 08 | high | fix: open .odt, .rtf, .odp, .ods, .xls and .ppt files with everything the readers now leave out | 3249 | none |
| [10-text-shaping](10-text-shaping/ISSUE.md) | 10 | high | feat(text): shape Arabic, Indic and other joined scripts | 359 | 05 |
| [13-chart-scales-and-units](13-chart-scales-and-units/ISSUE.md) | 13 | high | fix(chart): display units and a hand-set bound of a value axis are ignored in a PDF | 464 | 06, 09 |
| [26-equations-of-slides](26-equations-of-slides/ISSUE.md) | 26 | high | fix(math): brackets, colours and order of an equation on a slide | 210 | 21 |
| [05-table-cells](05-table-cells/ISSUE.md) | 05 | medium | fix: table cells: text under the next row, missing bullets, and missing pattern shading | 216 | none |
| [11-script-fonts-and-lines](11-script-fonts-and-lines/ISSUE.md) | 11 | medium | fix(docx): only runs marked as complex script take the complex-script size | 88 | 05, 10 |
| [12-worksheet-print-metrics](12-worksheet-print-metrics/ISSUE.md) | 12 | medium | fix(xlsx): column widths follow the substitute font, and text centred across a selection is cut off | 165 | none |
| [14-legacy-worksheet-drawings](14-legacy-worksheet-drawings/ISSUE.md) | 14 | medium | feat(xls): use the print area and read text boxes of an .xls file | 386 | 08 |
| [36-legacy-drawings-in-a-copy](36-legacy-drawings-in-a-copy/ISSUE.md) | 36 | medium | fix(xls): pictures and text boxes of an .xls file are lost in its .xlsx copy | 16 | 06, 08, 09, 12, 13, 14, 22, 23, 24, 25 |
| [15-svg-pictures](15-svg-pictures/ISSUE.md) | 15 | medium | feat(pptx): draw an SVG picture that has no PNG beside it | 110 | none |
| [16-hanging-ideographic-spaces](16-hanging-ideographic-spaces/ISSUE.md) | 16 | medium | fix(text): ideographic spaces at the end of a line make empty lines | 12 | none |
| [17-east-asian-punctuation](17-east-asian-punctuation/ISSUE.md) | 17 | medium | feat(docx): squeeze full-width punctuation as Word does | 138 | none |
| [18-metafile-text](18-metafile-text/ISSUE.md) | 18 | medium | fix(drawingml): metafile text stored as glyph numbers is drawn as other letters | 182 | 03 |
| [20-widths-of-the-named-font](20-widths-of-the-named-font/ISSUE.md) | 20 | medium | fix(docx): break lines by the widths of the font the document names | 57 | 05, 10, 11 |
| [21-equation-baselines](21-equation-baselines/ISSUE.md) | 21 | medium | fix(math): a run with a baseline is not lowered in an equation | 16 | none |
| [22-excel-axis-labels-and-marks](22-excel-axis-labels-and-marks/ISSUE.md) | 22 | medium | fix(xlsx): tick marks and the value axis line of a worksheet chart are not drawn in a PDF | 195 | 06, 09, 13 |
| [24-chart-label-boxes](24-chart-label-boxes/ISSUE.md) | 24 | medium | fix(chart): data labels placed by hand, with their own text and fonts | 188 | 06, 09, 13, 22 |
| [29-charts-on-slides](29-charts-on-slides/ISSUE.md) | 29 | medium | fix(pptx): charts on slides miss the axis lines, marks and the look of a trendline's equation | 315 | 06, 09, 13, 22, 23, 24 |
| [31-svg-pictures-of-documents-and-workbooks](31-svg-pictures-of-documents-and-workbooks/ISSUE.md) | 31 | medium | feat(docx, xlsx): draw an SVG picture that has no PNG beside it | 227 | 15 |
| [34-space-of-fitted-paragraphs](34-space-of-fitted-paragraphs/ISSUE.md) | 34 | medium | fix(pptx): space between paragraphs is not scaled with fitted text | 5 | 27, 30, 32 |
| [35-indic-lines-on-a-grid](35-indic-lines-on-a-grid/ISSUE.md) | 35 | medium | fix(docx): a line of Indic text takes two steps of the line grid | 20 | 05, 10, 11, 17 |
| [09-slicers-and-timelines](09-slicers-and-timelines/ISSUE.md) | 09 | low | feat(xlsx): draw slicers and timelines in a PDF | 200 | none |
| [19-frames-and-page-stories](19-frames-and-page-stories/ISSUE.md) | 19 | low | fix(docx): a frame with a height of its own is not shaded down to it | 69 | none |
| [23-automatic-series-paint](23-automatic-series-paint/ISSUE.md) | 23 | low | fix(xlsx): automatic series take the theme's line style and c:idx in Excel | 114 | 06, 09, 13, 22 |
| [25-legacy-charts-of-newer-excel](25-legacy-charts-of-newer-excel/ISSUE.md) | 25 | low | feat(xls): read what Excel 2007 and later add to a chart of an .xls file | 742 | 06, 08, 09, 12, 13, 14, 22, 23, 24 |
| [27-inherited-slide-text](27-inherited-slide-text/ISSUE.md) | 27 | low | fix(pptx): a link with a colour of its own is not underlined | 72 | none |
| [28-worksheet-print-details](28-worksheet-print-details/ISSUE.md) | 28 | low | fix(xlsx): an object under a hidden column is printed | 105 | 12 |
| [30-slide-text-and-line-details](30-slide-text-and-line-details/ISSUE.md) | 30 | low | fix(pptx): an empty table cell does not hold its row open, and thin lines have invisible arrow heads | 37 | 27 |
| [32-justified-lines-on-slides](32-justified-lines-on-slides/ISSUE.md) | 32 | low | feat(pptx): stretch the lines of a justified paragraph | 64 | none |
| [33-word-text-boxes](33-word-text-boxes/ISSUE.md) | 33 | low | fix(docx): a text box that follows its text loses the space after its last paragraph | 9 | none |
