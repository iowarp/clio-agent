# fix(pptx): fitted text shrinks to a tenth of its size when shrinking cannot help

Text in a shape with `normAutofit` and no saved scale is scaled down until it fits, to a minimum of 10 percent. When the line spacing is in points the height does not change with the scale, so the search ends at the minimum and the text cannot be read.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

A 44 pt title with a line spacing of 44 pt in a box 32 pt high is drawn at 4.4 pt.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint does not go below a quarter of the size, and leaves the text at its size where shrinking does not make it shorter (measured in PDFs that Microsoft Office 16 exported of public documents). The suggestion draws the title at 44 pt.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (16 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/pptx/converter/svg-text-lines.ts b/src/core/pptx/converter/svg-text-lines.ts
index 84c780b..4745fff 100644
--- a/src/core/pptx/converter/svg-text-lines.ts
+++ b/src/core/pptx/converter/svg-text-lines.ts
@@ -192,6 +192,9 @@ export const svgTextBaselines = (lines: readonly SvgLine[], geometry: SvgTextGeo
 export const svgTextHeight = (lines: readonly SvgLine[], geometry: SvgTextGeometry): number =>
 	lineMetrics(lines, geometry).reduce((sum, { height }) => sum + height, 0);
 
+/** The smallest font scale PowerPoint's autofit goes to. */
+const MINIMUM_FIT = 0.25;
+
 /** Fit a text body whose normal autofit has no saved font scale. */
 export function fitSvgText(
 	geometry: SvgTextGeometry,
@@ -200,18 +203,21 @@ export function fitSvgText(
 	const { boxHeight, bodyStyle, defaultFontSize, columns = 1 } = geometry;
 	const room = boxHeight - (bodyStyle?.bodyInsetTop ?? 0) - (bodyStyle?.bodyInsetBottom ?? 0);
 	if (room <= 0) return 1;
-	const fits = (scale: number) =>
+	const tallest = (scale: number) =>
 		flowLines(
 			lineMetrics(layout(scale), { ...geometry, defaultFontSize: defaultFontSize * scale }),
 			room,
 			columns,
-		).tallest <= room;
-	if (fits(1)) return 1;
-	let minimum = 0.1;
+		).tallest;
+	if (tallest(1) <= room) return 1;
+	// Text PowerPoint cannot fit by shrinking runs over the box. A lower scale is then no use once
+	// it no longer makes the text shorter, as with line spacing in points.
+	const least = Math.max(room, tallest(MINIMUM_FIT) + 0.01);
+	let minimum = MINIMUM_FIT;
 	let maximum = 1;
 	for (let step = 0; step < 10; step++) {
 		const next = (minimum + maximum) / 2;
-		if (fits(next)) minimum = next;
+		if (tallest(next) <= least) minimum = next;
 		else maximum = next;
 	}
 	return minimum;
```
