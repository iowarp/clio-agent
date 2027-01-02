# fix(pptx): an empty table cell does not hold its row open, and thin lines have invisible arrow heads

A row whose only tall content is an empty cell with a large `a:endParaRPr` size keeps its stored height. The head of an arrow on a line under 2 pt is scaled with the line until it cannot be seen.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The row with the empty 44 pt cell is 22 pt high; the 0.5 pt arrow shows no head.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint makes the row 60 pt high and gives a thin line the head of a 2 pt line (measured in PDFs that Microsoft Office 16 exported of public documents).

## Related, with the same suggestion

- Space before a paragraph in percent is a share of the level's own text size.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (37 changed lines) is against commit `e85f8b8d5` after the diffs of `27`, whose lines it builds on. It leaves out tests.

```diff
diff --git a/src/core/pptx/converter/SvgExporter.ts b/src/core/pptx/converter/SvgExporter.ts
index bc90bcc..3672151 100644
--- a/src/core/pptx/converter/SvgExporter.ts
+++ b/src/core/pptx/converter/SvgExporter.ts
@@ -1750,7 +1750,18 @@ function renderTable(
 	if (defaults.physicalTextSize) {
 		const lastRow = ({ row, rows: count }: CellSpan) => row + count - 1;
 		for (const { cell, span, width } of [...cells].sort((a, b) => a.span.rows - b.span.rows)) {
-			if (!cell.text && !cell.textSegments?.length) continue;
+			if (!cell.text && !cell.textSegments?.length) {
+				// An empty cell holds its row open by one line of its own size.
+				if (cell.style?.fontSize === undefined || cell.style.textDirection) continue;
+				const { marginTop = 4.8, marginBottom = 4.8 } = cell.style;
+				const least =
+					cellFontSize(cell.style, undefined, defaults) * POWERPOINT_SINGLE_LINE_PITCH +
+					marginTop +
+					marginBottom;
+				const height = spanHeight(span);
+				if (least > height) heights[lastRow(span)]! += least - height;
+				continue;
+			}
 			const height = spanHeight(span);
 			let needed = 0;
 			let line = 0;
diff --git a/src/core/pptx/converter/svg-line-ends.ts b/src/core/pptx/converter/svg-line-ends.ts
index cead032..e4467d8 100644
--- a/src/core/pptx/converter/svg-line-ends.ts
+++ b/src/core/pptx/converter/svg-line-ends.ts
@@ -13,6 +13,8 @@ const SIZE: ReadonlyMap<string, number> = new Map([
 	['med', 3],
 	['lg', 5],
 ]);
+/** PowerPoint gives a line under 2 points the ends of a 2 point line. */
+const LEAST_WIDTH = 8 / 3;
 const lineWidths = (size: EndSize | undefined) => SIZE.get(size ?? 'med') ?? 3;
 
 /**
@@ -25,7 +27,7 @@ export function svgLineEndMarker(
 	size: { width?: EndSize | undefined; length?: EndSize | undefined },
 	line: { color: string; width: number; opacity?: number | undefined },
 ): string {
-	const scale = Math.max(line.width, 0.01);
+	const scale = Math.max(line.width, LEAST_WIDTH);
 	const length = lineWidths(size.length) * scale;
 	const width = lineWidths(size.width) * scale;
 	const middle = width / 2;
@@ -50,7 +52,7 @@ export function svgLineEndMarker(
 				d: `M${length * 0.1} ${width * 0.1} L${refX} ${middle} L${length * 0.1} ${width * 0.9}`,
 				fill: 'none',
 				stroke: line.color,
-				'stroke-width': scale,
+				'stroke-width': line.width,
 				'stroke-opacity': line.opacity,
 			})} />`;
 			break;
diff --git a/src/core/pptx/converter/svg-text-paragraphs.ts b/src/core/pptx/converter/svg-text-paragraphs.ts
index 8c5f6bb..5bed0ce 100644
--- a/src/core/pptx/converter/svg-text-paragraphs.ts
+++ b/src/core/pptx/converter/svg-text-paragraphs.ts
@@ -124,7 +124,8 @@ export function layoutSvgParagraphs(options: Options): SvgPhysicalTextLine[] {
 		const indent = own?.paragraphIndent ?? measured?.indent ?? body?.paragraphIndent ?? 0;
 		const rtl = own?.rtl ?? carrier?.style.rtl ?? body?.rtl ?? false;
 		const align = equationAlignment(paragraph) ?? own?.align ?? carrier?.style.align ?? body?.align;
-		let start = margin + indent;
+		// A first line that would begin before the box begins at its edge.
+		let start = Math.max(margin + indent, carrier && isRenderedBulletMarker(carrier) ? -Infinity : 0);
 		// Right-to-left text measures its margin and indent from the right edge of the box.
 		const trailing = own?.paragraphMarginRight ?? body?.paragraphMarginRight ?? 0;
 		const fromEdge = (offset: number) => (rtl ? right - offset : left + offset);
diff --git a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeLoadSession.ts b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeLoadSession.ts
index 29b6d74..fcc4816 100644
--- a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeLoadSession.ts
+++ b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeLoadSession.ts
@@ -584,6 +584,7 @@ export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 				this.currentSlideClrMapOverride = override;
 			},
 			setActiveMasterForSlide: (slidePath) => this.setActiveMasterForSlide(slidePath),
+			getActiveMinorFont: () => this.themeFontMap['mn-lt'] || undefined,
 			findLayoutPathForSlide: (slidePath) => this.findLayoutPathForSlide(slidePath),
 			loadThemeOverride: (partBasePath) => this.loadThemeOverride(partBasePath),
 			applyThemeOverrideState: (override) => this.applyThemeOverrideState(override),
diff --git a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts
index 735f8e8..4c6ad02 100644
--- a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts
+++ b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts
@@ -221,8 +221,13 @@ export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 						defaults,
 						inheritedParagraph?.['a:pPr'] as XmlObject,
 					);
+					// A share of the line is one of the level's own text size, where the list style says it.
+					const levelSize = Number(xmlPath(inherited, 'a:defRPr')?.['@_sz']) / 75;
 					spacing =
-						this.extractParagraphOwnProperties({ 'a:pPr': inherited }, textStyle.fontSize) ?? {};
+						this.extractParagraphOwnProperties(
+							{ 'a:pPr': inherited },
+							levelSize > 0 ? levelSize : textStyle.fontSize,
+						) ?? {};
 				} else {
 					spacing = {};
 				}
diff --git a/src/core/pptx/core/services/PptxSlideLoaderService.ts b/src/core/pptx/core/services/PptxSlideLoaderService.ts
index 818632a..b56dad3 100644
--- a/src/core/pptx/core/services/PptxSlideLoaderService.ts
+++ b/src/core/pptx/core/services/PptxSlideLoaderService.ts
@@ -161,6 +161,7 @@ export class PptxSlideLoaderService implements IPptxSlideLoaderService {
 		// decks resolve scheme colours against this slide's own master.
 		// Phase 2 Stream B / C-H4.
 		await params.setActiveMasterForSlide?.(path);
+		const minorFont = params.getActiveMinorFont?.();
 
 		// Use try/finally to ensure theme override state is always restored.
 		// Restores run in reverse order of application (slide first, then
@@ -420,6 +421,7 @@ export class PptxSlideLoaderService implements IPptxSlideLoaderService {
 				slideId: slideId || undefined,
 				slideNumber: slideIndex + 1,
 				layoutPath: layoutPathForOverride,
+				...(minorFont && { minorFont }),
 				name: readCommonSlideDataName(slideXmlObj),
 				hidden,
 				sectionId: sectionMeta?.sectionId,
diff --git a/src/core/pptx/core/services/slide-loader-types.ts b/src/core/pptx/core/services/slide-loader-types.ts
index d3a597e..6199636 100644
--- a/src/core/pptx/core/services/slide-loader-types.ts
+++ b/src/core/pptx/core/services/slide-loader-types.ts
@@ -124,6 +124,8 @@ export interface PptxSlideLoaderParams {
 	 * theme state. Called once per slide load. Phase 2 Stream B / C-H4.
 	 */
 	setActiveMasterForSlide?: (slidePath: string) => void | Promise<void>;
+	/** The minor Latin font of the theme of the slide being parsed. */
+	getActiveMinorFont?: () => string | undefined;
 	/** Resolve the layout file path associated with a given slide path. */
 	findLayoutPathForSlide: (slidePath: string) => string | undefined;
 	/** Load theme override data from a layout or slide part. */
diff --git a/src/core/pptx/core/types/collaboration-field-schema.ts b/src/core/pptx/core/types/collaboration-field-schema.ts
index 6657f4c..f4ef257 100644
--- a/src/core/pptx/core/types/collaboration-field-schema.ts
+++ b/src/core/pptx/core/types/collaboration-field-schema.ts
@@ -247,6 +247,7 @@ export const SLIDE_FIELD_KIND: Record<keyof PptxSlide, CollabFieldKind> = {
 	sourceSlideId: 'scalar',
 	name: 'scalar',
 	layoutPath: 'scalar',
+	minorFont: 'scalar',
 	layoutName: 'scalar',
 	slideNumber: 'scalar',
 	hidden: 'scalar',
diff --git a/src/core/pptx/core/types/presentation.ts b/src/core/pptx/core/types/presentation.ts
index 2a144f0..8ccef39 100644
--- a/src/core/pptx/core/types/presentation.ts
+++ b/src/core/pptx/core/types/presentation.ts
@@ -206,6 +206,8 @@ export interface PptxSlide {
 	 */
 	name?: string | undefined;
 	layoutPath?: string | undefined;
+	/** The minor Latin font of the slide's own master: text that names no font has it. */
+	minorFont?: string | undefined;
 	layoutName?: string;
 	slideNumber: number;
 	hidden?: boolean; // Hidden slides are skipped in presentation mode
```
