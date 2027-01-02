# fix(text): ideographic spaces at the end of a line make empty lines

A run of full-width spaces (U+3000) at the end of a line is wrapped like text. It makes empty lines of its own and pushes the following paragraphs down or off the slide.

## Example

`example.pptx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The word is followed by 80 full-width spaces; the next paragraph begins 131 pt lower instead of 23 pt.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

PowerPoint and Word let the spaces hang past the edge, and the next paragraph follows directly.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportPptxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (12 changed lines) is against commit `e85f8b8d5`, and applies to it alone. It leaves out tests.

```diff
diff --git a/src/core/text/wrap-styled-runs.ts b/src/core/text/wrap-styled-runs.ts
index 3723904..6d45a95 100644
--- a/src/core/text/wrap-styled-runs.ts
+++ b/src/core/text/wrap-styled-runs.ts
@@ -99,6 +99,7 @@ function* wordGraphemes<T>(pieces: Piece<T>[]): Generator<Piece<T>[]> {
 /**
  * Format-neutral horizontal flow, retaining run properties and explicit empty lines.
  * A word can span formatting runs; automatic line edges discard separating spaces.
+ * Ideographic spaces past the end of a line hang there, as Office leaves them, and start no line.
  * Nonbreaking spaces remain inside words. The host owns font measurement and units.
  */
 export function wrapStyledRuns<T extends { text: string }>(
@@ -148,8 +149,11 @@ export function wrapStyledRuns<T extends { text: string }>(
 	const lineWidth = () => (result.length ? maxWidth : (options.firstLineWidth ?? maxWidth));
 	const line = new StyledLine(measure);
 	let spaces: Piece<T>[] = [];
+	/** Spaces hang past the end of this line, so nothing else fits on it. */
+	let full = false;
 	const flush = () => {
 		result.push(line.take());
+		full = false;
 		spaces = [];
 	};
 	if (!wraps) {
@@ -173,10 +177,16 @@ export function wrapStyledRuns<T extends { text: string }>(
 			spaces = group.pieces;
 			continue;
 		}
+		const blank = group.pieces.every(({ text }) => /^\u3000+$/u.test(text));
+		if (full && blank) continue;
 		let next = line.empty ? group.pieces : [...spaces, ...group.pieces];
 		let widths = line.with(next);
 		spaces = [];
-		if (!line.empty && widths.total > lineWidth()) {
+		if (blank && !line.empty && widths.total > lineWidth()) {
+			full = true;
+			continue;
+		}
+		if (!line.empty && (full || widths.total > lineWidth())) {
 			flush();
 			next = group.pieces;
 			widths = line.with(next);
```
