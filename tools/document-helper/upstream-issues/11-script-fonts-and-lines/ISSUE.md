# fix(docx): only runs marked as complex script take the complex-script size

A run whose letters are Devanagari gets `w:szCs`, also when it is not marked with `w:cs` or `w:rtl`. Its text is then drawn in another size than Word uses.

## Example

`example.docx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

Both paragraphs have `w:sz` 10 pt and `w:szCs` 30 pt, and only the first has `w:cs`. Both are drawn at 30 pt.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Word draws the second at 10 pt (measured in PDFs that Microsoft Office 16 exported of public documents). Right-to-left letters are the exception and keep `w:szCs`.

## Related, with the same suggestion

- A .doc section loses its line grid and vertical alignment.
- A line keeps the height of the font the document names when another font draws it.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (88 changed lines) is against commit `e85f8b8d5` after the diffs of `05`, `10`, whose lines it builds on. It leaves out tests.

```diff
diff --git a/src/core/docx/layout/adapter.ts b/src/core/docx/layout/adapter.ts
index 1e4beeb..a11a895 100644
--- a/src/core/docx/layout/adapter.ts
+++ b/src/core/docx/layout/adapter.ts
@@ -6,7 +6,7 @@ import { applyLineGrid } from './line-grid';
 import { applyDocumentGrid } from './document-grid';
 import { wrapsText } from './wrap';
 import { implicitNormalParagraphStyles, implicitNormalRunStyles } from '../default-styles';
-import { scriptFonts, scriptLayoutRuns } from './script-fonts';
+import { isComplexScriptRun, scriptFonts, scriptLayoutRuns } from './script-fonts';
 import type {
 	Block,
 	ContentControl,
@@ -510,7 +510,7 @@ export function adaptDocumentModel(
 			) ?? formatting.fontFamily;
 		const family =
 			(symbolOnly(run) && run.symbol?.font) ||
-			(formatting.forceComplexScript
+			(isComplexScriptRun(run, formatting)
 				? resolveThemeFontReference(theme, formatting.fontTheme?.cs, 'cs') ||
 					formatting.fontFamilyComplexScript ||
 					latin
@@ -554,7 +554,7 @@ export function adaptDocumentModel(
 			dropHyperlinkStyle,
 		);
 		const reviewStyle = reviewMode === 'all' ? inlineRevisionStyle(run.revision) : undefined;
-		const complex = formatting.forceComplexScript;
+		const complex = isComplexScriptRun(run, formatting);
 		const size = complex
 			? (formatting.fontSizeComplexScript ?? formatting.fontSize)
 			: formatting.fontSize;
diff --git a/src/core/docx/layout/script-fonts.ts b/src/core/docx/layout/script-fonts.ts
index 4a47e42..acb4819 100644
--- a/src/core/docx/layout/script-fonts.ts
+++ b/src/core/docx/layout/script-fonts.ts
@@ -120,6 +120,20 @@ function hintedSegments(
 	return pieces;
 }
 
+const RIGHT_TO_LEFT_LETTER =
+	/[\p{Script=Arabic}\p{Script=Hebrew}\p{Script=Syriac}\p{Script=Thaana}]/u;
+
+/**
+ * Whether a run takes the complex script font, size, bold and italic for all of its text: one
+ * marked `w:cs` or `w:rtl`. The letters alone change only the font, and the size where they are
+ * written from right to left: Word draws a Hindi heading at `w:sz` and in the weight of `w:b`, and a
+ * Persian one, whose run is `w:rtl`, at `w:szCs`.
+ */
+export const isComplexScriptRun = (
+	run: { rtl?: boolean | undefined },
+	formatting: RunFormatting,
+): boolean => !!(formatting.forceComplexScript || run.rtl);
+
 /** The font of each script slot of a run whose ASCII font is `latin`. */
 export function scriptFonts(
 	latin: string,
@@ -148,7 +162,7 @@ export function scriptLayoutRuns(
 	theme: ThemeCatalog | undefined,
 ): LayoutRun[] {
 	if (
-		formatting.forceComplexScript ||
+		isComplexScriptRun(run, formatting) ||
 		!run.text ||
 		run.hidden ||
 		run.object ||
@@ -159,6 +173,8 @@ export function scriptLayoutRuns(
 	const latin = run.fontFamily || DEFAULT_FONT_FAMILY;
 	const fonts = scriptFonts(latin, formatting, theme);
 	const complexSize = formatting.fontSizeComplexScript ?? run.fontSizePt;
+	const sizeOf = (text: string) =>
+		RIGHT_TO_LEFT_LETTER.test(text) ? complexSize : run.fontSizePt;
 	// A right-to-left run takes its complex script font, whatever the hint (a `w:cs` run returned
 	// above).
 	const hinted =
@@ -168,7 +184,7 @@ export function scriptLayoutRuns(
 		fonts.hAnsi === latin &&
 		fonts.eastAsia === latin &&
 		fonts.complexScript === latin &&
-		complexSize === run.fontSizePt
+		sizeOf(run.text) === run.fontSizePt
 	)
 		return [run];
 	const { breakAfter, ...style } = run;
@@ -185,7 +201,7 @@ export function scriptLayoutRuns(
 		? hintedSegments(run.text, fonts, eastAsian)
 		: segmentByFontSlot(run.text, fonts)) {
 		const fontFamily = piece.fontFamily;
-		const fontSizePt = piece.script === 'complexScript' ? complexSize : run.fontSizePt;
+		const fontSizePt = sizeOf(piece.text);
 		const previous = pieces.at(-1);
 		if (previous && previous.fontFamily === fontFamily && previous.fontSizePt === fontSizePt) {
 			previous.text += piece.text;
diff --git a/src/core/docx/load/legacy-doc/sections.ts b/src/core/docx/load/legacy-doc/sections.ts
index b62527e..21a840e 100644
--- a/src/core/docx/load/legacy-doc/sections.ts
+++ b/src/core/docx/load/legacy-doc/sections.ts
@@ -32,6 +32,36 @@ const PAGE_NUMBER_FORMATS = {
 } as const;
 const VARIANTS: DocHeaderFooterVariant[] = ['default', 'first', 'even'];
 
+/** Section properties the shared reader hands on as they are stored ([MS-DOC] 2.6.4). */
+const SPRM = {
+	verticalAlignment: 0x301a,
+	grid: 0x5032,
+	linePitch: 0x9031,
+	characterSpace: 0x7030,
+} as const;
+const VERTICAL_ALIGNMENTS = [undefined, 'center', 'both', 'bottom'] as const;
+/** `sprmSClm`. */
+const GRID_TYPES = ['default', 'linesAndChars', 'lines', 'snapToChars'] as const;
+
+/** The number a property is stored as, little endian; undefined without the property. */
+function operand(section: DocModelSection['section'], opcode: number): number | undefined {
+	const bytes = section.sprms.filter((sprm) => sprm.opcode === opcode).at(-1)?.operand;
+	return bytes?.reduceRight((value, byte) => value * 256 + byte, 0);
+}
+
+/** `w:docGrid`: without it lines keep their own height where the page gives them a pitch. */
+function documentGrid(section: DocModelSection['section']): string {
+	const type = GRID_TYPES[operand(section, SPRM.grid) ?? 0];
+	const pitch = operand(section, SPRM.linePitch);
+	if (!type || type === 'default' || !pitch) return '';
+	const space = operand(section, SPRM.characterSpace);
+	return el('w:docGrid', {
+		'w:type': type,
+		'w:linePitch': pitch,
+		'w:charSpace': space === undefined ? undefined : space | 0,
+	});
+}
+
 export class SectionWriter {
 	readonly parts: HeaderFooterPart[] = [];
 	private writer: BlockWriter | undefined;
@@ -122,7 +152,9 @@ export class SectionWriter {
 		if (format || s.pageNumberStart !== undefined)
 			inner += el('w:pgNumType', { 'w:fmt': format, 'w:start': s.pageNumberStart });
 		inner += this.columns(model);
+		inner += el('w:vAlign', { 'w:val': VERTICAL_ALIGNMENTS[operand(s, SPRM.verticalAlignment) ?? 0] });
 		if (s.titlePage) inner += el('w:titlePg');
+		inner += documentGrid(s);
 		return `<w:sectPr>${inner}</w:sectPr>`;
 	}
 
diff --git a/src/core/docx/pdf-export/font-measurer.ts b/src/core/docx/pdf-export/font-measurer.ts
index ffc95e1..c78e528 100644
--- a/src/core/docx/pdf-export/font-measurer.ts
+++ b/src/core/docx/pdf-export/font-measurer.ts
@@ -13,6 +13,7 @@ import { createEstimatedMeasurer, wordEastAsianVerticalEm } from './estimated-me
 import type { PdfPairKerning, PdfSymbolGlyph } from '../../pdf/write/pdf-embedded-font';
 import { pairKerning, type PairKerning } from '../../text/truetype/kerning';
 import { clusterAdvance, shapeWordGlyphs } from './word-glyphs';
+import { wordOfficeVerticalMetrics } from '../../text/font-metrics/vertical-metrics';
 import { officeAverageCharWidthEm } from '../../text/font-metrics/average-char-width';
 import { smallCapsRuns } from '../caps-display';
 import { DocxPdfFontFiles, type DocxPdfFontMatch, type FontFace } from './font-files';
@@ -185,6 +186,19 @@ export function createFontFileMeasurer(
 		if (named) return { height: named.ascent + named.descent, ascent: named.ascent };
 		const face = faceOf(spec);
 		if (!face) return undefined;
+		// Another font in the place of one Office has: the lines keep the height of its own.
+		const wanted = spec.authoredFamily ?? spec.family;
+		const office =
+			face.family.toLowerCase() === wanted.trim().toLowerCase()
+				? undefined
+				: wordOfficeVerticalMetrics(wanted);
+		if (office) {
+			const leading = office.lineGap ?? 0;
+			return {
+				height: office.ascent + office.descent + leading,
+				ascent: office.ascent + leading / 2,
+			};
+		}
 		let cached = verticalCache.get(face);
 		if (!cached) {
 			cached = verticalEm(face);
diff --git a/src/core/text/font-metrics/vertical-metrics.ts b/src/core/text/font-metrics/vertical-metrics.ts
index d42fed4..9896260 100644
--- a/src/core/text/font-metrics/vertical-metrics.ts
+++ b/src/core/text/font-metrics/vertical-metrics.ts
@@ -68,6 +68,16 @@ const CLOUD_FONT_METRICS: ReadonlyMap<string, OfficeFontMetrics> = new Map(
 	]),
 );
 
+/**
+ * Indic fonts of older Windows versions, which newer ones install only on request: measured from the
+ * line pitches of Word's PDFs of documents that name them. The descents are those of the font beside
+ * them on the line and at most a little too large.
+ */
+const OPTIONAL_FONT_METRICS: ReadonlyMap<string, OfficeFontMetrics> = new Map([
+	['mangal', [1.46, 0.216, 0]],
+	['raavi', [1.4855, 0.251, 0]],
+]);
+
 /**
  * The vertical metrics PowerPoint lays `family` out on, when it is one of the
  * fonts that ship with Windows and Office (see `office-font-metrics.generated`),
@@ -78,7 +88,9 @@ const CLOUD_FONT_METRICS: ReadonlyMap<string, OfficeFontMetrics> = new Map(
  */
 export function officeFontVerticalMetrics(family: string | undefined): VerticalMetrics | undefined {
 	const key = family?.trim().toLowerCase();
-	const known = key ? (OFFICE_FONT_METRICS.get(key) ?? CLOUD_FONT_METRICS.get(key)) : undefined;
+	const known = key ? (OFFICE_FONT_METRICS.get(key) ??
+				CLOUD_FONT_METRICS.get(key) ??
+				OPTIONAL_FONT_METRICS.get(key)) : undefined;
 	if (!known) {
 		return undefined;
 	}
```
