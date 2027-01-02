# fix(docx): a frame with a height of its own is not shaded down to it

A paragraph in a frame (`w:framePr`) with `w:hRule="exact"` has its shading and borders around the text only. The frame's own height is ignored.

## Example

`example.docx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The blue area is one line high.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Word fills the whole frame, 200 by 200 pt.

## Related, with the same suggestion

- A shape filled with a picture shows the theme's colour.
- What a header or footer holds is drawn over the body text.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (69 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/docx/drawing.ts b/src/core/docx/drawing.ts
index de58353..5498513 100644
--- a/src/core/docx/drawing.ts
+++ b/src/core/docx/drawing.ts
@@ -439,6 +439,14 @@ function parseModernDrawing(node: XmlElement, context: DrawingContext): InlineIm
 					{ widthPx, heightPx },
 				)
 			: undefined;
+	if (isShapeGraphic && shape?.fill?.kind === 'picture' && blip?.parentNode && relId) {
+		const filling = resolvePicture(relId, context);
+		if (filling)
+			shape.fillPicture = {
+				...filling,
+				pictureFill: parseDrawingPictureFill(blip.parentNode as XmlElement),
+			};
+	}
 	// A text box (`txBox="1"`) is drawn through its frame like any shape and edited as a text box.
 	const textBox =
 		isShapeGraphic && (!shape || isTextBoxShape(graphicData))
diff --git a/src/core/docx/layout/flow-table.ts b/src/core/docx/layout/flow-table.ts
index 380a5c5..c9171e1 100644
--- a/src/core/docx/layout/flow-table.ts
+++ b/src/core/docx/layout/flow-table.ts
@@ -914,7 +914,9 @@ export function placeTable(
 						nextIndex === firstBodyRow &&
 						!nextRow.cantSplit &&
 						nextRow.heightRule !== 'exact' &&
-						!rowKeeps[nextIndex] &&
+						// A chain inside the row's cells does not link the row itself.
+						!rowKeeps[nextIndex]?.wholeRow &&
+						!rowKeeps[nextIndex]?.trailsRow &&
 						nextLayout.heightPx > roomForNext &&
 						roomForNext > 0 &&
 						(nextLayout.minimumHeightPx ?? 0) <= roomForNext &&
diff --git a/src/core/docx/layout/flow-text-frame.ts b/src/core/docx/layout/flow-text-frame.ts
index bffcbd1..207476e 100644
--- a/src/core/docx/layout/flow-text-frame.ts
+++ b/src/core/docx/layout/flow-text-frame.ts
@@ -164,9 +164,17 @@ export function placeTextFrame(
 						),
 					}
 				: undefined;
+		// A frame with a height of its own is bordered and shaded down to it.
+		const filledFrame =
+			shade?.borders && !next && frame.heightRule !== undefined && frame.heightRule !== 'auto'
+				? {
+						...shade,
+						heightPx: Math.max(shade.heightPx ?? box.heightPx, frameHeightPx - box.yPx),
+					}
+				: undefined;
 		const placed: LayoutParagraphBox = {
 			...box,
-			...(framedShading ? { frame: framedShading } : {}),
+			...(framedShading ? { frame: framedShading } : filledFrame ? { frame: filledFrame } : {}),
 			xPx: boxLeftPx,
 			widthPx,
 			floating: {
diff --git a/src/core/docx/layout/section-flow.ts b/src/core/docx/layout/section-flow.ts
index 004be36..aa0dfe9 100644
--- a/src/core/docx/layout/section-flow.ts
+++ b/src/core/docx/layout/section-flow.ts
@@ -50,6 +50,9 @@ export interface SectionFlowResume {
 	afterBlock(index: number, cursor: PageCursor): boolean;
 }
 
+const isFramed = (block: LayoutBlock | undefined) =>
+	block?.kind === 'paragraph' && block.textFrame !== undefined;
+
 export class SectionFlow {
 	readonly cursor: PageCursor;
 	balanceValid = true;
@@ -300,26 +303,29 @@ export class SectionFlow {
 		)
 			return 0;
 		const layout = this.paragraphLayout(index);
-		const previous = index > 0 ? this.blocks[index - 1] : undefined;
+		// A frame is out of the flow: the paragraphs around it are spaced as if it were not there.
+		let before = index - 1;
+		while (before >= 0 && isFramed(this.blocks[before])) before--;
+		const previous = this.blocks[before];
 		if (index === 0 && !this.section.addParagraphSpacing)
 			return Math.max(0, layout.spacingBeforePx - (this.section.leadingSpacingAfterPx ?? 0));
 		// Contextual spacing compares a paragraph after a table with the last paragraph of its
 		// last cell (Word 16, R-espacement-contextuel-tableau.docx).
 		if (previous?.kind === 'table' && !previous.floating)
 			return suppressesSpacing(block, lastTableParagraph(previous)) ? 0 : layout.spacingBeforePx;
-		if (previous?.kind !== 'paragraph' || previous.textFrame) return layout.spacingBeforePx;
+		if (previous?.kind !== 'paragraph') return layout.spacingBeforePx;
 		if (suppressesSpacing(block, previous)) return 0;
-		const before =
+		const own =
 			block.autoSpacing?.before && sameList(previous, block) ? 0 : layout.spacingBeforePx;
 		// Unless the document sets doNotUseHTMLParagraphAutoSpacing, Word leaves the larger of the space
 		// after the first paragraph and the space before the second (measured, spacing-probe.json), not
 		// their sum: the first already took its own. It subtracts that space after even when contextual
 		// spacing drops it from the first paragraph (#359). Tables and sections are handled by callers.
-		if (this.section.addParagraphSpacing) return before;
+		if (this.section.addParagraphSpacing) return own;
 		const after = dropsAutoAfter(previous, block)
 			? 0
-			: this.paragraphLayout(index - 1).spacingAfterPx;
-		return Math.max(0, before - after);
+			: this.paragraphLayout(before).spacingAfterPx;
+		return Math.max(0, own - after);
 	}
 
 	/** Contextual spacing: no space after a flagged paragraph followed by one of its own style. */
diff --git a/src/core/docx/pdf-export/export-pdf.ts b/src/core/docx/pdf-export/export-pdf.ts
index 3e71e2a..f587212 100644
--- a/src/core/docx/pdf-export/export-pdf.ts
+++ b/src/core/docx/pdf-export/export-pdf.ts
@@ -282,13 +282,17 @@ function paintPage(
 					paintBlock(painter, block, story.x, story.y, story.blocks[index + 1]);
 				hooks?.story(undefined);
 			}
-		paintStoryFloats(painter, graphics, kind, false);
 	};
 	const artifact = (paint: () => void, subtype: 'Header' | 'Footer') =>
 		hooks && stories.some((story) => story.kind === subtype.toLowerCase())
 			? hooks.tagger.asArtifact(paint, subtype)
 			: paint();
-	artifact(() => paintStories('header'), 'Header');
+	// What a header or footer holds is under the body, also when it is in front of its own text.
+	artifact(() => {
+		paintStories('header');
+		paintStoryFloats(painter, graphics, 'header', false);
+	}, 'Header');
+	artifact(() => paintStoryFloats(painter, graphics, 'footer', false), 'Footer');
 	const footerWithHeader =
 		page.columns.length > 1 && stories.some((story) => story.kind === 'header');
 	if (footerWithHeader) artifact(() => paintStories('footer'), 'Footer');
diff --git a/src/core/docx/picture-part-names.ts b/src/core/docx/picture-part-names.ts
index 1fdde41..744fc5e 100644
--- a/src/core/docx/picture-part-names.ts
+++ b/src/core/docx/picture-part-names.ts
@@ -15,6 +15,7 @@ export function picturePartNames(blocks: readonly Block[]): Set<string> {
 					image.partName,
 					image.svgPartName,
 					image.pictureFill?.layer?.partName,
+					image.shape?.fillPicture?.partName,
 					...Object.values(image.diagram?.drawing?.pictureParts ?? {}),
 					...Object.values(image.diagram?.layoutSource?.pictureParts ?? {}),
 				])
diff --git a/src/core/docx/shape-model.ts b/src/core/docx/shape-model.ts
index 6ea530a..ccc1fc0 100644
--- a/src/core/docx/shape-model.ts
+++ b/src/core/docx/shape-model.ts
@@ -99,6 +99,8 @@ export interface ShapeSpec {
 	adjustments?: Record<string, number>;
 	/** `spPr` fill. Undefined takes the shape style's fill (`fillRef`, or the default accent). */
 	fill?: DrawingFill;
+	/** The picture that fills the shape, when `fill` is one and its part is known. */
+	fillPicture?: GroupPicture;
 	/** The one-based style matrix fill reference (`wps:style/a:fillRef`), resolved at paint time. */
 	fillRef?: { index: number; color?: DrawingColor };
 	/** Explicit outline overrides from `spPr/a:ln`. */
diff --git a/src/core/docx/shape-svg.ts b/src/core/docx/shape-svg.ts
index 7810573..7860721 100644
--- a/src/core/docx/shape-svg.ts
+++ b/src/core/docx/shape-svg.ts
@@ -348,10 +348,26 @@ function appendShapeContent(
 		const groupedRectangle = grouped && rectangle;
 		const filled = !geometry.fillNone && path.fill !== 'none';
 		if (filled) field?.clip?.(group, path.d, !!spec.vmlPaths);
+		if (filled && spec.fillPicture)
+			appendGroupPicture(
+				group,
+				{
+					...spec.fillPicture,
+					geometry: {
+						preset: spec.preset,
+						...(spec.adjustments && { adjustments: spec.adjustments }),
+					},
+				},
+				w,
+				h,
+				defs,
+				`${idPrefix}-fill`,
+				theme,
+			);
 		appendSvg(group, groupedRectangle ? 'rect' : 'path', {
 			...(groupedRectangle ? { width: w, height: h } : { d: path.d }),
 			...(rectangle && !grouped && !field && !outline && { 'data-word-rectangle': `${w} ${h}` }),
-			fill: filled ? (field?.paint ?? look.fill) : 'none',
+			fill: filled && !spec.fillPicture ? (field?.paint ?? look.fill) : 'none',
 			stroke: path.stroke === false ? 'none' : (outline?.paint ?? look.stroke),
 			'stroke-width': look.strokeWidthPx,
 			'stroke-linejoin': look.strokeJoin,
```
