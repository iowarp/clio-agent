# fix(docx): break lines by the widths of the font the document names

When another font stands in for the named one, lines break by the widths of the substitute. Where the widths of the named font are known, as for Aptos or Segoe UI, they are not used for breaking.

## Example

`example.docx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

A line in Arial Black at 18 pt is 275 pt wide in the bold face that stands in for it.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Word breaks by the widths of Arial Black, which make this line 318 pt. The suggestion breaks by the named font's widths, spreads the letters to fill them, and adds the widths of Arial Black.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (57 changed lines) is against commit `e85f8b8d5` after the diffs of `05`, `10`, `11`, whose lines it builds on. It leaves out tests.

```diff
diff --git a/src/core/docx/pdf-export/font-measurer.ts b/src/core/docx/pdf-export/font-measurer.ts
index c78e528..8b2792d 100644
--- a/src/core/docx/pdf-export/font-measurer.ts
+++ b/src/core/docx/pdf-export/font-measurer.ts
@@ -14,12 +14,27 @@ import type { PdfPairKerning, PdfSymbolGlyph } from '../../pdf/write/pdf-embedde
 import { pairKerning, type PairKerning } from '../../text/truetype/kerning';
 import { clusterAdvance, shapeWordGlyphs } from './word-glyphs';
 import { wordOfficeVerticalMetrics } from '../../text/font-metrics/vertical-metrics';
+import { designTextWidthEm, hasDesignAdvances } from '../../text/font-metrics/advance-width';
+import { METRIC_FONT_SUBSTITUTES } from '../../text/metric-font-family';
 import { officeAverageCharWidthEm } from '../../text/font-metrics/average-char-width';
 import { smallCapsRuns } from '../caps-display';
 import { DocxPdfFontFiles, type DocxPdfFontMatch, type FontFace } from './font-files';
 
 export { createEstimatedMeasurer } from './estimated-measurer';
 
+/** Listed with a substitute that looks like them and has widths of its own. */
+const LOOK_ALIKE = /^(?:aptos.*|calibri light)$/u;
+
+/** Whether a font was made with the widths and heights of another (Carlito for Calibri). */
+function isClone(family: string, wanted: string): boolean {
+	const name = wanted.trim().toLowerCase();
+	return (
+		Object.hasOwn(METRIC_FONT_SUBSTITUTES, name) &&
+		METRIC_FONT_SUBSTITUTES[name]!.fallbacks.includes(family) &&
+		!LOOK_ALIKE.test(name)
+	);
+}
+
 export interface FontFileMeasurer extends TextMeasurer {
 	readonly files: DocxPdfFontFiles;
 	/**
@@ -159,11 +174,32 @@ export function createFontFileMeasurer(
 			? { em: em + estimate.widthOf(missing, spec) / spec.sizePx, hasMissing: true }
 			: { em, hasMissing: false };
 	};
+	/** The width in the font the document names, where a font of other widths stands in for it. */
+	const ownAdvances = (text: string, spec: LayoutFontSpec, face: FontFace): number | undefined => {
+		const wanted = spec.family.trim().toLowerCase();
+		if (spec.smallCaps || face.family.toLowerCase() === wanted) return undefined;
+		if (isClone(face.family, wanted)) return undefined;
+		let em = designTextWidthEm(text, spec.family, spec.bold);
+		if (em === undefined) {
+			// Text with other characters: each as wide as in the stand-in.
+			em = 0;
+			for (const char of text) {
+				const advance =
+					designTextWidthEm(char, spec.family, spec.bold) ??
+					(hasDesignAdvances(spec.family) ? faceWidth(char, face, spec, false).em : undefined);
+				if (advance === undefined) return undefined;
+				em += advance;
+			}
+		}
+		return em * spec.sizePx;
+	};
 	const measure = (raw: string, spec: LayoutFontSpec): number => {
 		const text =
 			raw.includes('\uFE0F') || raw.includes('\uFE0E') ? raw.replace(/[\uFE0E\uFE0F]/g, '') : raw;
 		const face = faceOf(spec);
 		if (!face) return estimate.widthOf(text, spec);
+		const own = ownAdvances(text, spec, face);
+		if (own !== undefined) return own;
 		const kern = spec.kerning === 'normal';
 		if (!spec.smallCaps) {
 			const emKey = `${spec.family}\u0000${spec.fallback ?? ''}\u0000${spec.bold ? 1 : 0}${spec.italic ? 1 : 0}${kern ? 1 : 0}\u0000${spec.ligatures ?? ''}\u0000${spec.numSpacing ?? ''}\u0000${spec.numForm ?? ''}\u0000${text}`;
@@ -189,7 +225,7 @@ export function createFontFileMeasurer(
 		// Another font in the place of one Office has: the lines keep the height of its own.
 		const wanted = spec.authoredFamily ?? spec.family;
 		const office =
-			face.family.toLowerCase() === wanted.trim().toLowerCase()
+			face.family.toLowerCase() === wanted.trim().toLowerCase() || isClone(face.family, wanted)
 				? undefined
 				: wordOfficeVerticalMetrics(wanted);
 		if (office) {
diff --git a/src/core/text/font-metrics/advance-width.ts b/src/core/text/font-metrics/advance-width.ts
index fe8fec2..511be11 100644
--- a/src/core/text/font-metrics/advance-width.ts
+++ b/src/core/text/font-metrics/advance-width.ts
@@ -3,6 +3,18 @@ import { BROWSER_DESIGN_ADVANCES } from './design-advances-browser.generated';
 import { POWERPOINT_DESIGN_ADVANCES } from './design-advances-powerpoint.generated';
 
 const FIRST = 32;
+/**
+ * Arial Black, which has no bold face of its own: the advances in Word's PDFs of documents that
+ * use it. It is a quarter wider than what usually stands in for it.
+ */
+const ARIAL_BLACK =
+	'333 333 500 660 667 1000 889 278 389 389 556 660 333 333 333 278 667 667 667 667 667 667 667 667 667 667 ' +
+	'333 333 660 660 660 611 740 778 778 778 778 722 667 833 833 389 667 833 667 944 833 833 722 833 778 722 ' +
+	'722 833 778 1000 778 778 722 389 278 389 660 500 333 667 667 667 667 667 389 667 667 333 333 667 333 1000 ' +
+	'667 667 667 667 444 611 444 667 611 944 667 611 556 389 278 389 660';
+const MORE_ADVANCES: typeof DESIGN_ADVANCES = {
+	'arial black': { regular: ARIAL_BLACK, bold: ARIAL_BLACK },
+};
 const decoded = new Map<string, readonly number[]>();
 
 function advances(family: string, bold: boolean): readonly number[] | undefined {
@@ -12,7 +24,12 @@ function advances(family: string, bold: boolean): readonly number[] | undefined
 	if (known) return known;
 	// Visio's measurements first, then the fonts measured through PowerPoint (cloud fonts, and the
 	// fonts PowerPoint draws with a look-alike), then the rest as a browser measures them.
-	const table = [DESIGN_ADVANCES, POWERPOINT_DESIGN_ADVANCES, BROWSER_DESIGN_ADVANCES].find(
+	const table = [
+		DESIGN_ADVANCES,
+		POWERPOINT_DESIGN_ADVANCES,
+		BROWSER_DESIGN_ADVANCES,
+		MORE_ADVANCES,
+	].find(
 		(tables) => Object.hasOwn(tables, name),
 	)?.[name];
 	if (!table) return undefined;
```
