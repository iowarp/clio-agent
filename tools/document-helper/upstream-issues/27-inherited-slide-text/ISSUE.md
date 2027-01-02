# fix(pptx): a link with a colour of its own is not underlined

A hyperlink whose run names a colour loses its underline. Only links in the theme's link colour have one.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The green link has no line under it.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint underlines every link.

## Related, with the same suggestion

- A placeholder without a type takes the title's style.
- A paragraph takes the indent of the first paragraph that names one, and a bullet misses the colour it inherits.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (72 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/pptx/converter/SvgExporter.ts b/src/core/pptx/converter/SvgExporter.ts
index 1911766..bc90bcc 100644
--- a/src/core/pptx/converter/SvgExporter.ts
+++ b/src/core/pptx/converter/SvgExporter.ts
@@ -964,7 +964,7 @@ function renderText(
 			if (link && linkColor(segStyle)) {
 				segAttrs.fill = defaults.hyperlinkColor;
 				underline = !(seg as SvgTextSegment).cells;
-			}
+			} else if (link && !(seg as SvgTextSegment).cells) underline = true; // in its own colour
 		}
 		const singleStrike = segStyle.strikethrough === true && segStyle.strikeType !== 'dblStrike';
 		if (underline)
diff --git a/src/core/pptx/converter/svg-bullet-markers.ts b/src/core/pptx/converter/svg-bullet-markers.ts
index 3998225..f577101 100644
--- a/src/core/pptx/converter/svg-bullet-markers.ts
+++ b/src/core/pptx/converter/svg-bullet-markers.ts
@@ -38,7 +38,7 @@ export function svgBulletSegments(segments: readonly TextSegment[]): TextSegment
 		const style = { ...segment.style };
 		const size = bulletMarkerFontSize(bullet, run?.style.fontSize ?? style.fontSize);
 		if (size !== undefined) style.fontSize = size;
-		const color = bullet.colorInherit ? undefined : bullet.color;
+		const color = bullet.colorInherit ? undefined : (bullet.color ?? bullet.inheritedColor);
 		if (color ?? run?.style.color) style.color = color ?? run?.style.color;
 		const family = bullet.fontInherit ? undefined : bullet.fontFamily;
 		if (family ?? run?.style.fontFamily) style.fontFamily = family ?? run?.style.fontFamily;
diff --git a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeBulletParsing.ts b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeBulletParsing.ts
index 8e627d5..08e551f 100644
--- a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeBulletParsing.ts
+++ b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeBulletParsing.ts
@@ -11,6 +11,12 @@ import { inlinePictureTarget } from '../../utils/inline-picture-target';
 
 type LevelStyleMap = Record<number, PlaceholderTextLevelStyle>;
 
+interface InheritedBulletSources {
+	txBody: XmlObject | undefined;
+	inheritedTxBody: XmlObject | undefined;
+	effectiveLevelStyles?: LevelStyleMap | undefined;
+}
+
 export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 	protected resolveParagraphBulletInfo(
 		paragraph: XmlObject | undefined,
@@ -264,6 +270,30 @@ export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 		return null;
 	}
 
+	/**
+	 * The colour of a bullet whose paragraph names its character and not its colour: that of the
+	 * nearest list style with one, unless a nearer one gives it the colour of the text. It is for
+	 * drawing only, so that a save does not write it to the paragraph.
+	 */
+	protected inheritedBulletColor(
+		paragraph: XmlObject | undefined,
+		{ txBody, inheritedTxBody, effectiveLevelStyles }: InheritedBulletSources,
+	): string | undefined {
+		const properties = xmlChild(paragraph, 'a:pPr');
+		const level = Math.min(8, Math.max(0, Number(properties?.['@_lvl'] ?? 0) || 0));
+		const key = `a:lvl${level + 1}pPr`;
+		for (const candidate of [
+			properties,
+			xmlChild(xmlChild(txBody, 'a:lstStyle'), key),
+			xmlChild(xmlChild(inheritedTxBody, 'a:lstStyle'), key),
+		]) {
+			if (candidate?.['a:buClrTx'] !== undefined) return undefined;
+			const own = candidate?.['a:buClr'] as XmlObject | undefined;
+			if (own) return this.parseColor(own);
+		}
+		return effectiveLevelStyles?.[level]?.bulletColor;
+	}
+
 	protected createBulletInfoFromLevelStyle(
 		levelStyle: PlaceholderTextLevelStyle | undefined,
 		paragraphIndex: number,
diff --git a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeElementParsing.ts b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeElementParsing.ts
index 2afffe0..4584d24 100644
--- a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeElementParsing.ts
+++ b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeElementParsing.ts
@@ -437,6 +437,13 @@ export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 			return false;
 		}
 
+		// A placeholder without a type is one for content (`obj` is the default), and one that lost its
+		// layout has no idx either: the title is not where it takes its size and anchor from.
+		const isTitle = (type: string | undefined) => type === 'title' || type === 'ctrtitle';
+		if ((isTitle(source.type) && !target.type) || (isTitle(target.type) && !source.type)) {
+			return false;
+		}
+
 		// When only one side has an explicit idx we relied on the default-0
 		// above; keep the stricter heuristic that a typed source (e.g. a title)
 		// must not bind to an untyped generic placeholder, so it does not swallow
diff --git a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeParagraphContentParsing.ts b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeParagraphContentParsing.ts
index 37843b6..a6a365a 100644
--- a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeParagraphContentParsing.ts
+++ b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeParagraphContentParsing.ts
@@ -186,13 +186,16 @@ export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 				delete bulletStyle.colorRef;
 				Object.assign(bulletStyle, { color }, colorXml && { colorXml }, colorRef && { colorRef });
 			}
+			const inherited = paragraphBulletInfo.color ? undefined : this.inheritedBulletColor(p, ctx);
 			if (bulletText) {
 				parts.push(bulletText);
 			}
 			segments.push({
 				text: bulletText,
 				style: bulletStyle,
-				bulletInfo: paragraphBulletInfo,
+				bulletInfo: inherited
+					? { ...paragraphBulletInfo, inheritedColor: inherited }
+					: paragraphBulletInfo,
 			});
 			// The marker itself authored no `a:rPr`, and this is also what seeds
 			// `element.textStyle` on a bulleted shape, which the writer falls back
diff --git a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts
index 353dbd1..735f8e8 100644
--- a/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts
+++ b/src/core/pptx/core/core/runtime/PptxHandlerRuntimeShapeTextParsing.ts
@@ -8,6 +8,7 @@ import {
 	parseTabStops,
 	resolveParagraphAlignment,
 } from '../../utils/paragraph-properties-parser';
+import { xmlPath } from '../../utils/xml-access';
 import { PptxHandlerRuntime as PptxHandlerRuntimeBase } from './PptxHandlerRuntimeShapeBodyParsing';
 import type { ShapeTextParsingContext, ParagraphStyleResult } from './PptxHandlerRuntimeTypes';
 
@@ -128,6 +129,24 @@ export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 		return Object.keys(pp).length > 0 ? pp : undefined;
 	}
 
+	/**
+	 * A paragraph's own place where it names none: its level's in the shape's list style or in what
+	 * the shape inherits, else the edge. Not that of the first paragraph that names one, which is
+	 * what `textStyle` has.
+	 */
+	protected listStyleOffset(
+		pPr: XmlObject | undefined,
+		{ txBody, effectiveLevelStyles }: ShapeTextParsingContext,
+		attribute: 'marL' | 'indent',
+		field: 'marginLeft' | 'indent',
+	): number {
+		const level = Math.min(8, Math.max(0, Number(pPr?.['@_lvl'] ?? 0) || 0));
+		const own = xmlPath(txBody, 'a:lstStyle', `a:lvl${level + 1}pPr`)?.[`@_${attribute}`];
+		const emu = Number.parseInt(String(own ?? ''), 10);
+		if (Number.isFinite(emu)) return emu / PptxHandlerRuntime.EMU_PER_PX;
+		return effectiveLevelStyles?.[level]?.[field] ?? effectiveLevelStyles?.[-1]?.[field] ?? 0;
+	}
+
 	/**
 	 * Resolve paragraph-level styles (alignment, spacing, margins, tabs,
 	 * level styles) for a single paragraph.  Modifies `textStyle` in place
@@ -433,7 +452,10 @@ export class PptxHandlerRuntime extends PptxHandlerRuntimeBase {
 		return {
 			paraAlign,
 			mergedDefaultRunStyle,
-			indent: { marginLeft: effectiveMarginLeft, indent: effectiveIndent },
+			indent: {
+				marginLeft: effectiveMarginLeft ?? this.listStyleOffset(pPr, ctx, 'marL', 'marginLeft'),
+				indent: effectiveIndent ?? this.listStyleOffset(pPr, ctx, 'indent', 'indent'),
+			},
 		};
 	}
 }
diff --git a/src/core/pptx/core/types/text.ts b/src/core/pptx/core/types/text.ts
index d9049ee..91f94e7 100644
--- a/src/core/pptx/core/types/text.ts
+++ b/src/core/pptx/core/types/text.ts
@@ -818,6 +818,8 @@ export interface TextStyle {
  * ```
  */
 export interface BulletInfo {
+	/** The colour a list style gives the bullet, for drawing it; never written to the paragraph. */
+	inheritedColor?: string;
 	/** Bullet character (e.g. "•", "-", "»") from `a:buChar`. */
 	char?: string;
 	/** Auto-numbering type (e.g. "arabicPeriod", "romanUcPeriod") from `a:buAutoNum`. */
```
