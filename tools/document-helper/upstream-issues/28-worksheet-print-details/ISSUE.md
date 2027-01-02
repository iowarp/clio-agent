# fix(xlsx): an object under a hidden column is printed

A picture anchored to a column or row that is hidden is still drawn in the PDF, squeezed to a few points.

## Example

`example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

A purple bar is left of the picture on the hidden column D.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

## What Office does

Excel does not print it.

## Related, with the same suggestion

- An anchor offset larger than its cell should end at the cell's edge.
- A border of automatic colour takes the sheet's own gridline colour.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (105 changed lines) is against commit `e85f8b8d5` after the diffs of `12`, whose lines it builds on. It leaves out tests.

```diff
diff --git a/src/core/xlsx/layout/anchors.ts b/src/core/xlsx/layout/anchors.ts
index 757c986..94abfe8 100644
--- a/src/core/xlsx/layout/anchors.ts
+++ b/src/core/xlsx/layout/anchors.ts
@@ -36,13 +36,56 @@ export function anchorKind(anchor: DrawingAnchor): AnchorKind {
 
 const zoomFactor = (metrics: GridMetrics): number => metrics.zoom / 100;
 
-function markerPoint(metrics: GridMetrics, marker: Marker, f: number): { x: number; y: number } {
+function markerPoint(
+	metrics: GridMetrics,
+	marker: Marker,
+	f: number,
+	/** Keep the point in its cell, which can have become narrower or hidden since it was saved. */
+	within = false,
+): { x: number; y: number } {
+	const limit = (offset: number, size: number) => (within ? Math.min(offset, size) : offset);
 	return {
-		x: metrics.colLeft(marker.col) + (marker.colOffset / EMU_PER_PIXEL) * f,
-		y: metrics.rowTop(marker.row) + (marker.rowOffset / EMU_PER_PIXEL) * f,
+		x:
+			metrics.colLeft(marker.col) +
+			limit((marker.colOffset / EMU_PER_PIXEL) * f, metrics.colWidth(marker.col)),
+		y:
+			metrics.rowTop(marker.row) +
+			limit((marker.rowOffset / EMU_PER_PIXEL) * f, metrics.rowHeight(marker.row)),
 	};
 }
 
+/**
+ * Where a two-cell anchor's end lies past its cell, which has become narrower or lower since: the
+ * object ends with the cell, and Excel still prints the column or row after it. One pixel of each.
+ */
+export function anchorOverrun(metrics: GridMetrics, { to }: DrawingAnchor): PixelBox[] {
+	if (!to) return [];
+	const right = to.colOffset / EMU_PER_PIXEL > metrics.colWidth(to.col) + 0.5;
+	const below = to.rowOffset / EMU_PER_PIXEL > metrics.rowHeight(to.row) + 0.5;
+	const x = metrics.colLeft(to.col);
+	const y = metrics.rowTop(to.row);
+	return [
+		...(right ? [{ x: x + metrics.colWidth(to.col), y, w: 1, h: 1 }] : []),
+		...(below ? [{ x, y: y + metrics.rowHeight(to.row), w: 1, h: 1 }] : []),
+	];
+}
+
+/** Whether every column or every row under an anchor is hidden, which hides what it holds. */
+export function anchorIsHidden(metrics: GridMetrics, { from, to }: DrawingAnchor): boolean {
+	if (!to) return false;
+	const hidden = (first: number, last: number, isHidden: (at: number) => boolean) => {
+		for (let at = first; at <= last; at++) if (!isHidden(at)) return false;
+		return true;
+	};
+	// An object that ends where a cell begins is not on that cell.
+	const last = (first: number, end: number, offset: number) =>
+		offset <= 0 && end > first ? end - 1 : end;
+	return (
+		hidden(from.col, last(from.col, to.col, to.colOffset), metrics.isColHidden) ||
+		hidden(from.row, last(from.row, to.row, to.rowOffset), metrics.isRowHidden)
+	);
+}
+
 /**
  * The plane rectangle of an anchor. Two-cell anchors span their markers (at least
  * `minEdge` pixels per edge); one-cell and absolute anchors start at their marker and take
@@ -56,9 +99,9 @@ export function anchorToPixelBox(
 	minEdge = MIN_TWO_CELL_PIXELS,
 ): PixelBox {
 	const f = zoomFactor(metrics);
-	const from = markerPoint(metrics, anchor.from, f);
+	const from = markerPoint(metrics, anchor.from, f, anchor.to !== undefined);
 	if (anchor.to) {
-		const to = markerPoint(metrics, anchor.to, f);
+		const to = markerPoint(metrics, anchor.to, f, true);
 		return planeBox(metrics, {
 			x: from.x,
 			y: from.y,
diff --git a/src/core/xlsx/model.ts b/src/core/xlsx/model.ts
index ba8bc03..032175d 100644
--- a/src/core/xlsx/model.ts
+++ b/src/core/xlsx/model.ts
@@ -1094,6 +1094,8 @@ export interface SheetView {
 	/** Top-left visible cell of the scrollable (bottom-right) pane. */
 	topLeft?: CellAddress;
 	selection?: { active: CellAddress; ranges: CellRange[] };
+	/** The palette index of a gridline colour chosen by hand (`colorId`); read-only. */
+	gridColor?: number;
 	/** Show formula text instead of results (`showFormulas`, Ctrl+`). */
 	showFormulas?: boolean;
 }
diff --git a/src/core/xlsx/pdf-export/automatic-borders.ts b/src/core/xlsx/pdf-export/automatic-borders.ts
new file mode 100644
index 0000000..9fd8ed5
--- /dev/null
+++ b/src/core/xlsx/pdf-export/automatic-borders.ts
@@ -0,0 +1,32 @@
+import type { Border, BorderEdge, Workbook, Worksheet } from '../model';
+
+const EDGES = ['left', 'right', 'top', 'bottom', 'diagonal'] as const;
+/** The system's foreground, which is what a border of no chosen colour names. */
+const AUTOMATIC = 64;
+
+const isAutomatic = ({ color }: BorderEdge) =>
+	!color || (color.rgb === undefined && color.theme === undefined &&
+		(color.indexed === undefined || color.indexed === AUTOMATIC));
+
+/**
+ * The workbook as `sheet` prints it: on a sheet whose gridlines have a colour of their own, Excel
+ * draws the borders of automatic colour in that colour too, whether it shows the gridlines or not.
+ */
+export function withAutomaticBorders(workbook: Workbook, sheet: Worksheet): Workbook {
+	const { gridColor } = sheet.view;
+	if (gridColor === undefined) return workbook;
+	const recolour = (border: Border): Border => {
+		const out = { ...border };
+		for (const name of EDGES) {
+			const edge = border[name];
+			if (edge && isAutomatic(edge)) out[name] = { ...edge, color: { indexed: gridColor } };
+		}
+		return out;
+	};
+	return {
+		...workbook,
+		styles: workbook.styles.map((style) =>
+			style.border ? { ...style, border: recolour(style.border) } : style,
+		),
+	};
+}
diff --git a/src/core/xlsx/pdf-export/index.ts b/src/core/xlsx/pdf-export/index.ts
index e3b2c8d..2a40df8 100644
--- a/src/core/xlsx/pdf-export/index.ts
+++ b/src/core/xlsx/pdf-export/index.ts
@@ -67,6 +67,8 @@ import { paintMergedBorders } from './paint-merged-borders';
 import { pdfGridMetrics } from './print-metrics';
 import { printIndentUnit } from './print-wrap';
 import { excelPrintPages } from './print-pages';
+import { anchorIsHidden, anchorOverrun } from '../layout/anchors';
+import { withAutomaticBorders } from './automatic-borders';
 import { mirroredText } from '../layout/right-to-left';
 import { rightToLeftPage } from './right-to-left';
 import { centredAcross, nearestCellLeftOf, overflowEndColumn, overflowPrintEnd } from './print-overflow';
@@ -233,10 +235,10 @@ export async function exportXlsxPdf(input: Workbook, options: XlsxPdfOptions = {
 	const date = options.now ?? new Date();
 	const numberLocale = options.locale ? numberFormatLocale(options.locale) : undefined;
 	const calcCaption = calcProfile ? calcFormulaCaptions(workbook, calcSource) : undefined;
-	const printValues = calcCaption
+	const bookValues = calcCaption
 		? calcOperatorValues(calcDataTablePrintValues(workbook), date, calcCaption)
 		: workbook;
-	const calc = createCalcEngine(printValues, { now: () => date });
+	const calc = createCalcEngine(bookValues, { now: () => date });
 	const title = options.fileName ?? workbook.properties.title ?? '';
 	const warnFor = (name: string) => (message: string) => notes.add(`${name}: ${message}`);
 	// Excel's `&N` counts the pages of every printed sheet, known once all of them are laid out: a
@@ -283,6 +285,7 @@ export async function exportXlsxPdf(input: Workbook, options: XlsxPdfOptions = {
 	let nextPage = 1;
 	for (const { index, name } of selected) {
 		const sheet = workbook.sheets[index]!;
+		const printValues = calcProfile ? bookValues : withAutomaticBorders(bookValues, sheet);
 		const warn = warnFor(name);
 		const omit = (kind: string, reason: string) =>
 			omitted.set(`${index}\u0000${kind}\u0000${reason}`, { sheet: index, kind, reason });
@@ -330,7 +333,11 @@ export async function exportXlsxPdf(input: Workbook, options: XlsxPdfOptions = {
 		const printBounds = [
 			...sparklineBounds,
 			...drawings.map(({ bounds }) => bounds),
-			...(calcProfile ? hiddenDrawingBounds(sheet, metrics) : []),
+			...(calcProfile
+				? hiddenDrawingBounds(sheet, metrics)
+				: sheet.drawings.flatMap(({ anchor }) =>
+						anchorIsHidden(metrics, anchor) ? [] : anchorOverrun(metrics, anchor),
+					)),
 		];
 		const explicitPrintArea =
 			sheet.pageSetup?.printArea ||
diff --git a/src/core/xlsx/pdf-export/paint-drawing.ts b/src/core/xlsx/pdf-export/paint-drawing.ts
index 370eeeb..b03dfa5 100644
--- a/src/core/xlsx/pdf-export/paint-drawing.ts
+++ b/src/core/xlsx/pdf-export/paint-drawing.ts
@@ -1,3 +1,4 @@
+import { anchorIsHidden } from '../layout/anchors';
 import { calcDrawingCoordinate } from '../../drawingml/print-font-size';
 import { rotateDelta } from '../../geometry/element-transform';
 import { EMU_PER_PIXEL, EMU_PER_POINT, TWIPS_PER_POINT } from '../../units/constants';
@@ -234,6 +235,7 @@ export async function prepareDrawings(
 	for (const drawing of sheet.drawings) {
 		if (drawingIsHidden(drawing)) continue;
 		if (drawing.kind === 'formControl' && drawing.printObject === false) continue;
+		if (!calcPrint && anchorIsHidden(metrics, drawing.anchor)) continue;
 		const shape = drawing.kind === 'unsupported' ? drawing.shape : undefined;
 		const chart =
 			drawing.kind === 'chart'
diff --git a/src/core/xlsx/read/sheet-props.ts b/src/core/xlsx/read/sheet-props.ts
index 43f87a5..29e8167 100644
--- a/src/core/xlsx/read/sheet-props.ts
+++ b/src/core/xlsx/read/sheet-props.ts
@@ -95,6 +95,9 @@ export function readSheetViewElement(node: XmlElement | undefined): SheetView {
 	const view = defaultSheetView();
 	if (!node) return view;
 	view.showGridLines = boolAttr(node, 'showGridLines', true);
+	const gridColor = Number(node.getAttribute('colorId') ?? Number.NaN);
+	if (!boolAttr(node, 'defaultGridColor', true) && gridColor >= 0 && gridColor < 64)
+		view.gridColor = gridColor;
 	view.showHeaders = boolAttr(node, 'showRowColHeaders', true);
 	view.showZeros = boolAttr(node, 'showZeros', true);
 	view.rightToLeft = boolAttr(node, 'rightToLeft', false);
```
