# fix(math): a run with a baseline is not lowered in an equation

PowerPoint writes some subscripts in an equation as an ordinary run with `baseline` in `a:rPr`, not as `m:sSub`. Such a run is drawn at full size on the line.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

"V" and "max" stand side by side at 32 pt.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint lowers and shrinks "max" (here to 21.3 pt, 8 pt lower).

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (16 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/math/omml-box-layout.ts b/src/core/math/omml-box-layout.ts
index d2d9706..a9273d8 100644
--- a/src/core/math/omml-box-layout.ts
+++ b/src/core/math/omml-box-layout.ts
@@ -4,6 +4,7 @@ import {
 	glyphEm,
 	isBinary,
 	isRelation,
+	placed,
 	row,
 	round,
 	scriptStyle,
@@ -27,6 +28,19 @@ function lastCharOf(node: OmmlNode): string {
 	return text ? (Array.from(text).at(-1) ?? '') : '';
 }
 
+/** A run raised or lowered with ordinary text formatting (`a:rPr/@baseline`), as on slides. */
+function layoutRaisedRun(
+	node: OmmlNode,
+	style: MathStyle,
+	atStart: boolean,
+	following: string,
+): Box {
+	const baseline = Number(child(node, 'a:rPr')['@_baseline'] ?? 0) / 100_000;
+	if (!baseline || !Number.isFinite(baseline)) return layoutRun(node, style, atStart, following);
+	const run = layoutRun(node, { ...style, size: (style.size * 2) / 3 }, atStart, following);
+	return placed(run, 0, -baseline * style.size);
+}
+
 /** A run of text: letters are italic unless the run asks for upright, operators get spacing. */
 function layoutRun(node: OmmlNode, style: MathStyle, atStart: boolean, following: string): Box {
 	const text = readText(node);
@@ -143,7 +157,7 @@ function layoutElement(
 	atStart: boolean,
 	following: string,
 ): Box {
-	if (tag === 'm:r') return layoutRun(node, style, atStart, following);
+	if (tag === 'm:r') return layoutRaisedRun(node, style, atStart, following);
 	if (tag === 'm:oMath' || tag === 'm:oMathPara') return layoutChildren(node, style);
 	return layoutStructure(tag, node, style, { layout: layoutChildren, script: scriptStyle });
 }
```
