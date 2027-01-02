# fix(pptx): space between paragraphs is not scaled with fitted text

With a saved `fontScale`, the text is shrunk but the space before and after its paragraphs keeps its full size. Each item of a list is lower than it should be, by a line after about eight items.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

Nine items at `fontScale="62500"` are 22.7 pt apart.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint scales the space as well: 20.3 pt here, and 20.4 against 22.7 pt in a PDF that PowerPoint exported.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (5 changed lines) is against commit `e85f8b8d5` after the diffs of `27`, `30`, `32`, whose lines it builds on. It leaves out tests.

```diff
diff --git a/src/core/pptx/converter/svg-text-paragraphs.ts b/src/core/pptx/converter/svg-text-paragraphs.ts
index 5c39d84..235a2c3 100644
--- a/src/core/pptx/converter/svg-text-paragraphs.ts
+++ b/src/core/pptx/converter/svg-text-paragraphs.ts
@@ -248,15 +248,16 @@ export function layoutSvgParagraphs(options: Options): SvgPhysicalTextLine[] {
 				rtl,
 				...(wordSpacing && { wordSpacing }),
 				bullet: first ? bullet : undefined,
+				// Text that is shrunk to fit its box has its paragraphs closer together as well.
 				spacing: {
 					paragraph: props,
 					spaceBefore:
 						first && (paragraphIndex > 0 || applyEdgeSpacing)
-							? Math.max(0, props.paragraphSpacingBefore ?? 0)
+							? Math.max(0, props.paragraphSpacingBefore ?? 0) * fontScale
 							: 0,
 					spaceAfter:
 						last && (paragraphIndex < paragraphs.length - 1 || applyEdgeSpacing)
-							? Math.max(0, props.paragraphSpacingAfter ?? 0)
+							? Math.max(0, props.paragraphSpacingAfter ?? 0) * fontScale
 							: 0,
 					emptyLineSize: emptySize === undefined ? undefined : emptySize * fontScale,
 				},
```
