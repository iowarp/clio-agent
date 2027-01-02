# fix(docx): a line of Indic text takes two steps of the line grid

On a line grid, a line's height is rounded up to whole steps. Fonts of the Indic scripts are so tall that body text needs two, and a page becomes almost two.

## Example

`example.docx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

Five lines of Devanagari at 10.5 pt on a grid of 15 pt are 30 pt apart. Give the export a Devanagari font 1.68 em high, as Mangal is, under the name `Tall Devanagari`.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Word sets them 17.65 pt apart, the font's own height (measured in PDFs that Microsoft Office 16 exported of public documents).

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (20 changed lines) is against commit `e85f8b8d5` after the diffs of `05`, `10`, `11`, `17`, whose lines it builds on. It leaves out tests.

```diff
diff --git a/src/core/docx/layout/line-metrics.ts b/src/core/docx/layout/line-metrics.ts
index 81165a0..244d6ff 100644
--- a/src/core/docx/layout/line-metrics.ts
+++ b/src/core/docx/layout/line-metrics.ts
@@ -6,6 +6,9 @@ import { DEFAULT_FONT_SIZE_PT, ptToPx, twipsToPx } from './units';
 import { fontOf, type PlacedToken } from './paragraph-tokens';
 import { contentControlTagMetrics } from './content-control-tag-metrics';
 
+/** A letter of the Indic scripts, whose fonts are much taller than Latin ones. */
+const INDIC = /[\u0900-\u0dff]/u;
+
 /** How far superscript text is raised and subscript lowered, as a share of the run's size. */
 const SUPER_RAISE = 0.33;
 const SUB_DROP = 0.14;
@@ -265,6 +268,10 @@ export function lineMetrics(
 	// add nothing to the paragraph's height (#427): the lift is returned as `uncountedPx`, and the
 	// paragraph takes it off its last line, not off the line that holds the tag (#434).
 	let countedAbove = above;
+	// The same without the Indic text, which a line grid does not count.
+	let griddedAbove = above;
+	let griddedBelow = below;
+	let indic = false;
 	let objectAscent = 0;
 	let objectDescent = 0;
 	let pictureFontHeight = 0;
@@ -331,6 +338,11 @@ export function lineMetrics(
 		above = Math.max(above, extent.above);
 		below = Math.max(below, extent.below);
 		if (!run?.contentControlTagUncounted) countedAbove = Math.max(countedAbove, extent.above);
+		if (run && INDIC.test(run.text)) indic = true;
+		else {
+			griddedAbove = Math.max(griddedAbove, extent.above);
+			griddedBelow = Math.max(griddedBelow, extent.below);
+		}
 	}
 	countedAbove = Math.min(countedAbove, above);
 	// A list label adds room above the text without increasing its descent, whatever its size or
@@ -354,7 +366,13 @@ export function lineMetrics(
 	const multiple = (spacingTwips ?? 240) / 240;
 	const lineGrid = paragraph.lineGridPitchPx;
 	if (lineGrid && rule !== 'exact') {
-		const naturalOnGrid = Math.max(1, Math.ceil(natural / lineGrid - 1e-9)) * lineGrid;
+		// Word gives a line as many steps of the grid as its text needs, but Indic text only its own
+		// height: lines of Mangal 10.5 pt are 17.65 pt apart on a grid of 15 pt, not 30.
+		const gridded = indic ? griddedAbove + griddedBelow : natural;
+		const naturalOnGrid = Math.max(
+			natural,
+			Math.max(1, Math.ceil(gridded / lineGrid - 1e-9)) * lineGrid,
+		);
 		const minimum =
 			rule === 'atLeast'
 				? spacingTwips === undefined
```
