# fix(docx): a text box that follows its text loses the space after its last paragraph

The height of a text box with `a:spAutoFit` leaves out the spacing after the last paragraph. Everything below it on the page is too high.

## Example

`example.docx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

With 20 pt after the paragraph, the text under the box is 20 pt higher than it should be.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Word includes that space in the box (measured in PDFs that Microsoft Office 16 exported of public documents).

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportDocxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (9 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/docx/layout/text-box-layout.ts b/src/core/docx/layout/text-box-layout.ts
index 41e80b3..8592842 100644
--- a/src/core/docx/layout/text-box-layout.ts
+++ b/src/core/docx/layout/text-box-layout.ts
@@ -203,7 +203,14 @@ export function layoutTextBoxChain(
 	);
 	return geometry.map((item, index): TextBoxLayout => {
 		const blocksIn = placed[index] ?? [];
-		const used = Math.max(0, ...blocksIn.filter(inFlow).map((block) => block.yPx + block.heightPx));
+		const bottom = Math.max(0, ...blocksIn.filter(inFlow).map((block) => block.yPx + block.heightPx));
+		const final = flowing.at(-1);
+		// A box that follows its text keeps the space after its last paragraph, as Word prints it.
+		const after =
+			item.last && item.content.autofit === 'shape' && final?.kind === 'paragraph'
+				? (final.spacingAfterTwips ?? 0) / 15
+				: 0;
+		const used = bottom + after;
 		// `spAutoFit`: the shape's height (its width for vertical text) follows its text, as Word draws it.
 		const depthPx = single && item.content.autofit === 'shape' ? used : item.depthPx;
 		const free = depthPx - used;
```
