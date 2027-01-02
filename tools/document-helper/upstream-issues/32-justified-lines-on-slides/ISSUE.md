# feat(pptx): stretch the lines of a justified paragraph

A paragraph with `algn="just"` is set flush left in the PDF.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The right edge is ragged.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint widens the spaces of every line but the last to the edge of the box.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (64 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/pptx/converter/SvgExporter.ts b/src/core/pptx/converter/SvgExporter.ts
index 3672151..920cac1 100644
--- a/src/core/pptx/converter/SvgExporter.ts
+++ b/src/core/pptx/converter/SvgExporter.ts
@@ -910,7 +910,13 @@ function renderText(
 	}
 
 	// In right-to-left text the start of a line is its right end.
-	const openText = (x: number | undefined, anchor: string, rtl = false, y?: number) =>
+	const openText = (
+		x: number | undefined,
+		anchor: string,
+		rtl = false,
+		y?: number,
+		wordSpacing?: number,
+	) =>
 		`<text${attrs(
 			{
 				x,
@@ -920,6 +926,7 @@ function renderText(
 				'font-family': fontStack(fontFamily),
 				'font-size': fontSize,
 				fill: color,
+				'word-spacing': wordSpacing,
 			},
 			true,
 		)}>`;
@@ -1098,6 +1105,7 @@ function renderText(
 			anchor: string,
 			baseline: number,
 			rtl: boolean,
+			wordSpacing?: number,
 		) => {
 			let shift = 0;
 			const spans = runs.map((run) => {
@@ -1106,11 +1114,11 @@ function renderText(
 				shift = next;
 				return markup;
 			});
-			return openText(x, anchor, rtl, baseline) + spans.join('') + '</text>';
+			return openText(x, anchor, rtl, baseline, wordSpacing) + spans.join('') + '</text>';
 		};
-		const drawRuns: typeof drawPlainRuns = (runs, x, anchor, baseline, rtl) => {
+		const drawRuns: typeof drawPlainRuns = (runs, x, anchor, baseline, rtl, wordSpacing) => {
 			const draw = (shown: readonly TextSegment[]) =>
-				drawPlainRuns(shown, x, anchor, baseline, rtl);
+				drawPlainRuns(shown, x, anchor, baseline, rtl, wordSpacing);
 			if (!host) return draw(runs);
 			const line = {
 				box: { width, height },
@@ -1134,7 +1142,7 @@ function renderText(
 			return defaults.placedLine &&
 				runs.some((run) => run.style.highlightColor || (run as SvgTextSegment).drawing)
 				? defaults.placedLine(placed, measureRun, drawRuns)
-				: drawRuns(runs, line.x, line.anchor, baseline, line.rtl);
+				: drawRuns(runs, line.x, line.anchor, baseline, line.rtl, line.wordSpacing);
 		};
 		return orient(
 			lines
diff --git a/src/core/pptx/converter/svg-text-paragraphs.ts b/src/core/pptx/converter/svg-text-paragraphs.ts
index 5bed0ce..5c39d84 100644
--- a/src/core/pptx/converter/svg-text-paragraphs.ts
+++ b/src/core/pptx/converter/svg-text-paragraphs.ts
@@ -13,6 +13,37 @@ import {
 	type SvgTextMeasurer,
 } from './svg-text-lines';
 
+/**
+ * What each space of a justified line gets, so that the line ends at the edge. A line that ends at
+ * a break by hand is as long as it is: the first word of the next line would have fitted on it.
+ */
+function justifiedSpace(
+	runs: readonly TextSegment[],
+	next: readonly TextSegment[],
+	room: number,
+	advance: (runs: readonly TextSegment[]) => number,
+): number {
+	const plain = [...runs, ...next].every(
+		(run) => !run.text.includes('\t') && !(run as { drawing?: unknown }).drawing,
+	);
+	if (!plain || !Number.isFinite(room)) return 0;
+	const shown = [...runs];
+	while (shown.length && !shown.at(-1)!.text.trim()) shown.pop();
+	const last = shown.pop();
+	if (!last) return 0;
+	shown.push({ ...last, text: last.text.trimEnd() });
+	const spaces = shown.reduce((sum, { text }) => sum + text.split(' ').length - 1, 0);
+	const left = room - advance(shown);
+	const opening: TextSegment[] = [];
+	for (const run of next) {
+		const text = opening.length ? run.text : ` ${run.text.trimStart()}`;
+		const end = text.indexOf(' ', opening.length ? 0 : 1);
+		opening.push({ ...run, text: end < 0 ? text : text.slice(0, end) });
+		if (end >= 0) break;
+	}
+	return spaces && left > 0 && advance(opening) > left ? left / spaces : 0;
+}
+
 export interface SvgPhysicalTextLine {
 	runs: TextSegment[];
 	spacing: SvgTextLineSpacing;
@@ -20,6 +51,8 @@ export interface SvgPhysicalTextLine {
 	anchor: 'start' | 'middle' | 'end';
 	/** The paragraph runs from right to left (`a:pPr/@rtl`). `anchor` stays the physical side. */
 	rtl: boolean;
+	/** What a justified line adds to each of its spaces. */
+	wordSpacing?: number;
 	/** `x` is the marker's left edge, its right edge in a right-to-left paragraph. */
 	bullet?: { run: TextSegment; x: number } | undefined;
 }
@@ -183,7 +216,7 @@ export function layoutSvgParagraphs(options: Options): SvgPhysicalTextLine[] {
 			const lead = fromEdge(first ? start : margin);
 			const from = rtl ? left + trailing : lead;
 			const end = rtl ? lead : right - trailing;
-			// Justified lines are not stretched; right-to-left ones start at the right all the same.
+			// Right-to-left lines that are justified start at the right all the same.
 			const toEnd = align === 'right' || (rtl && align !== undefined && align !== 'left');
 			const anchor = align === 'center' ? 'middle' : toEnd ? 'end' : 'start';
 			const emptySize = terminator?.style.fontSize ?? carrier?.style.fontSize;
@@ -198,11 +231,22 @@ export function layoutSvgParagraphs(options: Options): SvgPhysicalTextLine[] {
 				const textEdge = x + toward * (anchor === 'middle' ? advance / 2 : advance);
 				bullet = { ...bullet, x: textEdge + bullet.x - lead };
 			}
+			const advanceOf = (shown: readonly TextSegment[]) =>
+				shown.reduce(
+					(sum, run) => sum + measureSvgTextRun(run.text, run, fontSize, fontFamily, measure),
+					0,
+				);
+			const next = lines[index + 1];
+			const wordSpacing =
+				align === 'justify' && next && !options.stacked && body?.textWrap !== 'none'
+					? justifiedSpace(runs, next, first ? width(start) : width(margin), advanceOf)
+					: 0;
 			return {
 				runs,
 				x,
 				anchor,
 				rtl,
+				...(wordSpacing && { wordSpacing }),
 				bullet: first ? bullet : undefined,
 				spacing: {
 					paragraph: props,
```
