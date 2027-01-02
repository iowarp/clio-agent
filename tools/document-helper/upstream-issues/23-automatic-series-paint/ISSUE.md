# fix(xlsx): automatic series take the theme's line style and c:idx in Excel

A line without a colour of its own is drawn in the plain accent colour. The first line style of the theme, which Excel applies, is ignored.

## Example

`example.xlsx`. The example was written for this issue and has not been opened in Office itself: what is said of Office below comes from PDFs that Office 16 exported of other documents, or from the file format.

## What the library does

The first series is 4F81BD, the second C0504D.

| Today | With the suggestion |
| --- | --- |
| ![today](library.png) | ![suggested](suggested.png) |

The suggested picture was drawn with the suggestions for charts in this series together, so it also has the chart title, frame and legend of `06`.

## What Office does

Excel prints 4A7EBB and BE4B48, which is what the Office 2007 theme's first line style makes of the accents (measured in PDFs that Microsoft Office 16 exported of public documents).

## Related, with the same suggestion

- The automatic colour comes from `c:idx`, not from the order in the file.
- A cell with text is plotted as zero, not as a gap.

## Versions

Found while rendering with `ooxml-core` 3.11.0 (commit `e85f8b8d5`) in Node.js 22, through `exportXlsxPdf` with Liberation fonts as `fonts`.

## Suggestion

`suggestion.diff` (114 changed lines) is against commit `e85f8b8d5` after the diffs of `06`, `09`, `13`, `22`, whose lines it builds on. It leaves out tests.

```diff
diff --git a/src/core/chart/built-in-text-style.ts b/src/core/chart/built-in-text-style.ts
index a8aace5..dcb90a8 100644
--- a/src/core/chart/built-in-text-style.ts
+++ b/src/core/chart/built-in-text-style.ts
@@ -1,4 +1,6 @@
 import { NS, children, first, type XmlElement } from '../xml';
+import type { ThemeFormatScheme } from '../drawingml/format-scheme';
+import type { DrawingColor } from '../drawingml/types';
 import type { ChartStyleDefinition, ChartStyleEntry, ChartStylePart } from './style-definition';
 
 const C14 = NS.c14;
@@ -86,6 +88,8 @@ export function builtInChartTextStyle(
  */
 export function builtInChartPaint(
 	id: number | undefined,
+	/** What the theme's first line does to a colour. */
+	themeLine: DrawingColor['transforms'] = [],
 ): Partial<Record<ChartStylePart, ChartStyleEntry>> {
 	const style = (id ?? 2) % 100;
 	if (!Number.isInteger(style) || style < 1 || style > 32) return {};
@@ -96,7 +100,7 @@ export function builtInChartPaint(
 			color: {
 				kind: 'scheme' as const,
 				value: 'tx1',
-				transforms: [{ name: 'tint', value: tint }],
+				transforms: [{ name: 'tint', value: tint }, ...themeLine],
 			},
 		},
 	});
@@ -114,6 +118,23 @@ export function builtInChartPaint(
 	};
 }
 
+/** The third row of the style gallery, whose lines and markers are darker than the accents. */
+export const darkensLines = (id: number | undefined): boolean =>
+	Math.ceil(((id ?? 2) % 100) / 8) === 3;
+
+/**
+ * What Office does to the automatic colour of a line: the first line of the theme changes it, and
+ * the third row of the style gallery darkens it once more (measured in a PDF of Excel).
+ */
+export function automaticLineTransforms(
+	id: number | undefined,
+	theme: ThemeFormatScheme | undefined,
+): DrawingColor['transforms'] {
+	const fill = theme?.lineStyles[0]?.fill;
+	const own = fill?.kind === 'solid' ? fill.color.transforms : [];
+	return darkensLines(id) ? [{ name: 'shade', value: '76000' }, ...own] : own;
+}
+
 /** The points an automatic line of a series is wide, by the row of the style gallery. */
 export function builtInSeriesLineWidth(id: number | undefined): number {
 	const style = (id ?? 2) % 100;
diff --git a/src/core/chart/render/chart-appearance.ts b/src/core/chart/render/chart-appearance.ts
index 629fe72..c0bac2f 100644
--- a/src/core/chart/render/chart-appearance.ts
+++ b/src/core/chart/render/chart-appearance.ts
@@ -12,7 +12,7 @@ import type { ChartSummary, ChartThemePalette } from './summary';
 import { chartColorScheme } from './chart-colors';
 import { resolveChartGradient, type ChartGradientFill } from '../gradient-definition';
 import { resolveDrawingShadowXml, type DrawingSvgShadow } from '../../drawingml/drawing-shadow';
-import { builtInChartPaint, builtInChartTextStyle, effectiveBuiltInChartStyle } from '../built-in-text-style';
+import { automaticLineTransforms, builtInChartPaint, builtInChartTextStyle, effectiveBuiltInChartStyle } from '../built-in-text-style';
 import { inheritChartText } from '../text-inheritance';
 import type { DrawingFill } from '../../drawingml/types';
 import type { ChartPicturePaint } from './chart-picture-paint';
@@ -57,7 +57,9 @@ export function chartAppearance(
 	const builtIn = effectiveBuiltInChartStyle(chart.formatting);
 	const defaults = builtInChartTextStyle(builtIn);
 	if (chart.automaticPaint)
-		for (const [part, paint] of Object.entries(builtInChartPaint(builtIn)))
+		for (const [part, paint] of Object.entries(
+			builtInChartPaint(builtIn, automaticLineTransforms(undefined, theme.formatScheme)),
+		))
 			defaults[part as ChartStylePart] = { ...paint, ...defaults[part as ChartStylePart] };
 	const entries: Record<string, ChartStyleEntry> = {};
 	for (const part of CHART_STYLE_PARTS) {
diff --git a/src/core/chart/render/chart-scale.ts b/src/core/chart/render/chart-scale.ts
index 4c30214..af42010 100644
--- a/src/core/chart/render/chart-scale.ts
+++ b/src/core/chart/render/chart-scale.ts
@@ -119,7 +119,12 @@ export function boundedScale(
 	const top = bounds.max !== undefined || hi === 0 ? hi : hi + range * 0.05;
 	const bottom = bounds.min !== undefined || lo === 0 ? lo : lo - range * 0.05;
 	for (const unit of units(range / maxIntervals)) {
-		const min = bounds.min ?? Math.floor(clean(bottom / unit)) * unit;
+		// A greatest value set by hand is a tick, and the others are whole steps under it.
+		const min =
+			bounds.min ??
+			(bounds.max === undefined
+				? Math.floor(clean(bottom / unit)) * unit
+				: bounds.max - Math.ceil(clean((bounds.max - bottom) / unit)) * unit);
 		const max = bounds.max ?? Math.ceil(clean(top / unit)) * unit;
 		if (clean((max - min) / unit) <= maxIntervals)
 			return { min: clean(min), max: clean(max), majorUnit: unit };
diff --git a/src/core/chart/render/chart-svg-cartesian.ts b/src/core/chart/render/chart-svg-cartesian.ts
index f6901f3..e532f5d 100644
--- a/src/core/chart/render/chart-svg-cartesian.ts
+++ b/src/core/chart/render/chart-svg-cartesian.ts
@@ -140,7 +140,7 @@ export function cartesianAxes(
 	);
 	const levelRows = levels ? (levels.length - 1) * categoryLevelRow(categorySize) : 0;
 	const turnLabels = !options?.calcPrint && !options?.powerpointPrint;
-	const excel = options?.excelAxes === true;
+	const excel = options?.excelPrint === true;
 	const valueGap = excel ? valueSize * EXCEL_LABEL_GAP : 4;
 	const categoryGap = excel ? categorySize * EXCEL_LABEL_GAP : 4;
 	const turnedValueGap = excel ? valueSize * EXCEL_TURNED_GAP : TURNED_LABEL_GAP;
diff --git a/src/core/chart/render/chart-svg-date-axis.ts b/src/core/chart/render/chart-svg-date-axis.ts
index 23a42f6..31d22e5 100644
--- a/src/core/chart/render/chart-svg-date-axis.ts
+++ b/src/core/chart/render/chart-svg-date-axis.ts
@@ -158,7 +158,7 @@ export function chartDateAxis(
 				`<line x1="${position(serial)}" y1="${y + start}" x2="${position(serial)}" y2="${y + end}" ${strokeAttributes(stroke)} data-chart-part="dateTick"/>`,
 			);
 	};
-	const excel = options.excelAxes === true;
+	const excel = options.excelPrint === true;
 	const turnedGap = excel ? size * EXCEL_TURNED_GAP : TURNED_LABEL_GAP;
 	let lastTurned = -Infinity;
 	ticks.forEach((serial, index) => {
diff --git a/src/core/chart/render/chart-svg-line.ts b/src/core/chart/render/chart-svg-line.ts
index 98f7f41..280da49 100644
--- a/src/core/chart/render/chart-svg-line.ts
+++ b/src/core/chart/render/chart-svg-line.ts
@@ -9,7 +9,7 @@ export function chartLineSvg(points: LinePoint[], series: ChartSeriesView): stri
 	const stroke = series.stroke;
 	const attrs = strokeAttributes(
 		stroke
-			? { ...stroke, color: stroke.color === 'none' ? 'none' : series.color }
+			? { ...stroke, color: stroke.color === 'none' ? 'none' : (series.lineColor ?? series.color) }
 			: { color: series.color, width: 2.25 },
 	);
 	const filter = series.shadowFilter ? ` filter="${series.shadowFilter}"` : '';
diff --git a/src/core/chart/render/chart-svg-text-metrics.ts b/src/core/chart/render/chart-svg-text-metrics.ts
index cb09d20..d8571ea 100644
--- a/src/core/chart/render/chart-svg-text-metrics.ts
+++ b/src/core/chart/render/chart-svg-text-metrics.ts
@@ -19,7 +19,7 @@ export interface ChartSvgOptions {
 	/** Draw markers at their size in points, as Excel prints them, and not at a screen size. */
 	physicalMarkers?: boolean;
 	/** Set the labels of an axis as far from it as Excel prints them, and draw its marks. */
-	excelAxes?: boolean;
+	excelPrint?: boolean;
 	/** Use PowerPoint's print spacing and paint defaults for supported chart layouts. */
 	powerpointPrint?: { measureText?: MeasureChartText };
 	/** Use Word's automatic axis-title margins. */
diff --git a/src/core/chart/render/chart-svg-xy.ts b/src/core/chart/render/chart-svg-xy.ts
index abc4f47..2041faa 100644
--- a/src/core/chart/render/chart-svg-xy.ts
+++ b/src/core/chart/render/chart-svg-xy.ts
@@ -63,7 +63,7 @@ export function scatter(
 		model.appearance?.categoryAxis?.labelsVisible !== false;
 	const xLabels = xs.ticks.map((t) => axisTickText(t, model.axes?.category));
 	const turnLabels = !options?.calcPrint && !options?.powerpointPrint;
-	const excel = options?.excelAxes === true;
+	const excel = options?.excelPrint === true;
 	const valueGap = excel ? valueSize * EXCEL_LABEL_GAP : 4;
 	const turnedValueGap = excel ? valueSize * EXCEL_TURNED_GAP : TURNED_LABEL_GAP;
 	const turnedCategoryGap = excel ? categorySize * EXCEL_TURNED_GAP : TURNED_LABEL_GAP;
diff --git a/src/core/chart/render/chart-view-axes.ts b/src/core/chart/render/chart-view-axes.ts
index a577ca3..d1cc696 100644
--- a/src/core/chart/render/chart-view-axes.ts
+++ b/src/core/chart/render/chart-view-axes.ts
@@ -180,7 +180,13 @@ export function applyChartAxes(
 			// automatic major unit. Preserve the bounds and take only the computed unit.
 			if (xy && !range.logScale && range.majorUnit === undefined && opts.majorUnit === undefined)
 				range.majorUnit = niceScale(range.min, range.max, { noZero: true }).majorUnit;
-			scale.ticks = generateAxisTicks(range, opts, 5);
+			// Excel counts the ticks from the least value, wherever a bound set by hand puts it.
+			scale.ticks = bounded
+				? Array.from(
+						{ length: Math.floor((range.span / bounded.majorUnit) * (1 + 1e-12)) + 1 },
+						(_, at) => Number((range.min + at * bounded.majorUnit).toPrecision(12)),
+					)
+				: generateAxisTicks(range, opts, 5);
 		}
 		const title = chartAxisTitleText(axis.title, chart, theme);
 		const unitTitle = chartAxisTitleText(axisUnitTitle(axis), chart, theme);
diff --git a/src/core/chart/render/chart-view-series.ts b/src/core/chart/render/chart-view-series.ts
index 8a2a339..59db5fc 100644
--- a/src/core/chart/render/chart-view-series.ts
+++ b/src/core/chart/render/chart-view-series.ts
@@ -3,7 +3,12 @@ import { seriesMarkerViews } from './chart-view-markers';
 // colour chosen from its DrawingML paint, the host colour, the colour style or the theme. Shared by
 // the first chart group and the groups a combination chart layers over it.
 import { chartPaletteSeriesColor, findChartColorPalette } from '../color-palettes';
-import { builtInSeriesLineWidth, effectiveBuiltInChartStyle } from '../built-in-text-style';
+import {
+	automaticLineTransforms,
+	builtInSeriesLineWidth,
+	darkensLines,
+	effectiveBuiltInChartStyle,
+} from '../built-in-text-style';
 import { getChartStylePalette } from '../style-palette';
 import { resolveDrawingColor } from '../../drawingml/drawing-color';
 import { drawingColorCss } from '../../drawingml/drawing-color-css';
@@ -55,6 +60,10 @@ export function toText(value: ChartRefValue): string {
 export const toNumber = (value: ChartRefValue): number | null =>
 	typeof value === 'number' && Number.isFinite(value) ? value : null;
 
+/** Excel draws a cell with text, an empty one included, at zero. */
+const cellNumber = (value: ChartRefValue): number | null =>
+	typeof value === 'string' ? 0 : toNumber(value);
+
 export function resolveRef(
 	ref: string | undefined,
 	evaluateRef: EvaluateRef,
@@ -77,6 +86,8 @@ function seriesName(series: ChartSummarySeries, index: number, evaluateRef: Eval
 }
 
 /** What resolving a chart's series needs: the theme, colour style and reference evaluator. */
+/** The outline of a marker that has none of its own, in pixels. */
+const AUTOMATIC_MARKER_LINE = 1;
 const LINE_CHARTS: ReadonlySet<string> = new Set(['line', 'scatter', 'radar']);
 
 export interface SeriesContext<S extends ChartSummarySeries> {
@@ -89,6 +100,10 @@ export interface SeriesContext<S extends ChartSummarySeries> {
 	styleColor: (index: number) => string | undefined;
 	/** The width in points of a line that names none; undefined to leave it to the painter. */
 	automaticLine: number | undefined;
+	/** What the theme makes of a colour for a line that has none of its own. */
+	lineColor: (color: string) => string | undefined;
+	/** Whether the style darkens markers with their line. */
+	darkMarkers: boolean;
 	drawingColor: (color: ChartSummarySeries['drawingColor']) => string | undefined;
 	gradient: (fill: ChartSummarySeries['fill']) => ChartGradientFill | undefined;
 	picture: (
@@ -148,6 +163,9 @@ export function seriesContext<S extends ChartSummarySeries>(
 	const resolver = {
 		scheme: (name: string) => (Object.hasOwn(scheme, name) ? scheme[name] : undefined),
 	};
+	const transforms = chart.automaticPaint
+		? automaticLineTransforms(effectiveBuiltInChartStyle(chart.formatting), theme.formatScheme)
+		: [];
 	return {
 		theme,
 		scheme,
@@ -160,6 +178,17 @@ export function seriesContext<S extends ChartSummarySeries>(
 			chart.automaticPaint && LINE_CHARTS.has(chart.chartType)
 				? builtInSeriesLineWidth(effectiveBuiltInChartStyle(chart.formatting))
 				: undefined,
+		lineColor: (color) =>
+			/^#[0-9a-f]{6}$/iu.test(color) && transforms.length
+				? drawingColorCss(
+						resolveDrawingColor(
+							{ kind: 'srgb', value: color.slice(1), transforms },
+							resolver,
+							{ transformOrder: 'document' },
+						),
+					)
+				: undefined,
+		darkMarkers: darkensLines(effectiveBuiltInChartStyle(chart.formatting)),
 		drawingColor: (color) =>
 			color &&
 			drawingColorCss(resolveDrawingColor(color, resolver, { transformOrder: 'document' })),
@@ -185,11 +214,13 @@ export function seriesView<S extends ChartSummarySeries>(
 	categoriesOf: (cats: ChartRefValue[]) => void,
 ): ChartSeriesView {
 	const { theme, scheme, palette, evaluateRef } = ctx;
-	const values = (resolveRef(s.valuesRef, evaluateRef)?.map(toNumber) ??
+	const values = (resolveRef(s.valuesRef, evaluateRef)?.map(cellNumber) ??
 		s.values.map(toNumber)) as (number | null)[];
 	const categoryValues = resolveRef(s.categoriesRef, evaluateRef) ?? s.categories;
 	categoriesOf(categoryValues);
-	const paletteColor = palette && chartPaletteSeriesColor(palette, index, total, scheme);
+	const number = s.formatIndex ?? index;
+	const paletteColor =
+		palette && chartPaletteSeriesColor(palette, number, Math.max(total, number + 1), scheme);
 	const color =
 		s.fill?.kind === 'none'
 			? 'none'
@@ -197,8 +228,8 @@ export function seriesView<S extends ChartSummarySeries>(
 				patternColor(ctx, s.fill) ??
 				ctx.seriesColor?.(s as S, index) ??
 				paletteColor ??
-				ctx.styleColor(index) ??
-				autoSeriesColor(theme, index));
+				ctx.styleColor(number) ??
+				autoSeriesColor(theme, number));
 	const view: ChartSeriesView = {
 		name: seriesName(s, index, evaluateRef),
 		values,
@@ -217,11 +248,13 @@ export function seriesView<S extends ChartSummarySeries>(
 	if (s.explosion !== undefined) view.explosion = s.explosion;
 	if (s.pointExplosions !== undefined) view.pointExplosions = s.pointExplosions;
 	if (s.line)
-		view.stroke = strokeOf(s.line, { color, width: 2.25 }, ctx.drawingColor) ?? {
+		view.stroke = strokeOf(s.line, { color, width: ctx.automaticLine ?? 2.25 }, ctx.drawingColor) ?? {
 			color: 'none',
 			width: 0,
 		};
 	else if (ctx.automaticLine) view.stroke = { color, width: ctx.automaticLine };
+	const open = ctx.automaticLine && !s.drawingColor && !s.fill && ctx.lineColor(color);
+	if (open) view.lineColor = open;
 	if (s.pointLines) {
 		const inherited = view.stroke?.width ? view.stroke : { color, width: 1 };
 		view.pointStrokes = Object.fromEntries(
@@ -259,5 +292,12 @@ export function seriesView<S extends ChartSummarySeries>(
 		analysisView(s, color, ctx.drawingColor),
 		seriesMarkerViews(s, ctx.drawingColor),
 	);
+	if (open && view.marker && !s.marker?.spPr?.line)
+		view.marker = {
+			...(ctx.darkMarkers && { fill: open }),
+			...view.marker,
+			stroke: open,
+			strokeWidth: AUTOMATIC_MARKER_LINE,
+		};
 	return view;
 }
diff --git a/src/core/chart/render/chart-view.ts b/src/core/chart/render/chart-view.ts
index 7b32f26..4d0db2e 100644
--- a/src/core/chart/render/chart-view.ts
+++ b/src/core/chart/render/chart-view.ts
@@ -58,6 +58,8 @@ export interface ChartSeriesView extends ChartMarkerSeriesView {
 	smooth?: boolean;
 	showLine?: boolean;
 	stroke?: import('./chart-view-analysis').ChartStrokeView;
+	/** The colour of its line, where that is not `color`. */
+	lineColor?: string;
 	pointStrokes?: Record<number, import('./chart-view-analysis').ChartStrokeView>;
 	/** Document-order position, retained when combination groups are painted together. */
 	sourceIndex?: number;
diff --git a/src/core/chart/render/summary-from-space.ts b/src/core/chart/render/summary-from-space.ts
index fc8eed6..4863025 100644
--- a/src/core/chart/render/summary-from-space.ts
+++ b/src/core/chart/render/summary-from-space.ts
@@ -88,6 +88,7 @@ export function chartSummarySeries(
 			: chartSourceValues(categories),
 		values: data,
 	};
+	if (source.index !== undefined) out.formatIndex = source.index;
 	const smooth = source.smooth ?? groupSmooth;
 	if (smooth !== undefined) out.smooth = smooth;
 	if (source.spPr?.line) out.line = source.spPr.line;
diff --git a/src/core/chart/render/summary.ts b/src/core/chart/render/summary.ts
index f86a632..c366f4f 100644
--- a/src/core/chart/render/summary.ts
+++ b/src/core/chart/render/summary.ts
@@ -87,6 +87,8 @@ export interface Chart3DSurfacesSummary {
 }
 
 export interface ChartSummarySeries extends ChartMarkerSummary {
+	/** `c:idx`: which of the automatic colours the series has, whatever its place among the others. */
+	formatIndex?: number;
 	regionMap?: import('../region-map/types').RegionMapOptions;
 	boxWhisker?: import('../ex/model').ChartExLayoutProperties;
 	hidden?: boolean;
@@ -278,4 +280,5 @@ export interface ChartThemePalette {
 	colors: string[];
 	majorFont: string;
 	minorFont: string;
+	formatScheme?: import('../../drawingml/format-scheme').ThemeFormatScheme;
 }
diff --git a/src/core/xlsx/pdf-export/paint-drawing.ts b/src/core/xlsx/pdf-export/paint-drawing.ts
index 48f4cb5..370eeeb 100644
--- a/src/core/xlsx/pdf-export/paint-drawing.ts
+++ b/src/core/xlsx/pdf-export/paint-drawing.ts
@@ -210,7 +210,7 @@ export async function prepareDrawings(
 			omit('chart', `The Calc print profile displays a placeholder for the ${view.type} series.`);
 		const chartSvg = renderChartSvg(view, box.w, box.h, {
 			measureText: pdfCssTextWidth(fonts),
-			...(!calcPrint && { physicalMarkers: true, excelAxes: true, measureFont: pdfCssFontMetrics(fonts) }),
+			...(!calcPrint && { physicalMarkers: true, excelPrint: true, measureFont: pdfCssFontMetrics(fonts) }),
 			...(calcPrint
 				? {
 						calcPrint,
```
