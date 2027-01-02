/** Arm C for PowerPoint: `read` and `edit`. The deck is loaded once, the project's own tool functions run on it, and it is saved once. */
import { readFileSync } from 'node:fs';
import { PptxHandler } from 'ooxml-core/pptx';
import * as P from 'ooxml-core/pptx/automation';
import { clip, eachEdit, fail, imageSize, need } from './common.mjs';

const load = async (bytes) => new PptxHandler().load(P.arrayBufferOf(bytes));
const save = (pptxData, bytes) => P.saveDeckBytes({ pptxData }, bytes);
const box = (e) => `at ${Math.round(e.x)},${Math.round(e.y)} size ${Math.round(e.width)}x${Math.round(e.height)}`;
const given = (values) => Object.fromEntries(Object.entries(values).filter(([, v]) => v !== undefined));

/** `s3.e2` is the second shape from the back of the third slide, as the last read showed it. */
function names(deck) {
	const map = new Map();
	deck.slides.forEach((slide, s) => {
		map.set(`s${s + 1}`, { slide });
		slide.elements.forEach((element, e) => map.set(`s${s + 1}.e${e + 1}`, { slide, element }));
	});
	return map;
}

function describe(e, id, full) {
	const head = `  ${id} ${e.type}${e.placeholderType ? ` (${e.placeholderType})` : ''} "${e.name ?? ''}" ${box(e)}`;
	if (e.type === 'table') return [head, ...e.tableData.rows.map((row, r) => `    row ${r + 1}: ${row.cells.map((c) => clip(c.text ?? '', full ? 500 : 60)).join(' | ')}`)].join('\n');
	if (e.type === 'chart') {
		const d = e.chartData ?? {};
		const count = d.categories?.length ?? 0;
		return `${head} ${d.chartType ?? ''}, ${count} categories${count ? ` (${clip(String(d.categories[0]), 20)} to ${clip(String(d.categories[count - 1]), 20)})` : ''}, series ${(d.series ?? []).map((s) => (full ? `${s.name}: ${s.values.join(', ')}` : s.name)).join('; ')}`;
	}
	if (['image', 'picture'].includes(e.type)) return `${head}${e.altText ? ` alt "${e.altText}"` : ''}`;
	if (!e.text) return `${head} no text`;
	const run = e.textSegments?.find((s) => s.text.trim())?.style ?? {};
	return `${head} ${Math.round((run.fontSize ?? 24) * 0.75)} pt${run.bold ? ' bold' : ''} ${run.color ?? ''}: ${JSON.stringify(full ? e.text : clip(e.text, 300))}`;
}

export async function read(bytes, { part } = {}) {
	const deck = await load(bytes);
	const only = part ? /^s(\d+)/.exec(part) : undefined;
	if (part && !deck.slides[only?.[1] - 1]) throw new Error(`There is no slide ${part}; there are s1 to s${deck.slides.length}`);
	const layouts = deck.layoutOptions ?? [];
	const out = part ? [] : [`${deck.slides.length} slides of ${deck.width}x${deck.height} px. Layouts: ${layouts.map((l) => l.name).join(', ')}`];
	deck.slides.forEach((slide, s) => {
		if (only && s !== only[1] - 1) return;
		out.push(`s${s + 1}${slide.hidden ? ' (hidden)' : ''} layout ${layouts.find((l) => l.path === slide.layoutPath)?.name ?? slide.layoutPath ?? 'none'}`);
		slide.elements.forEach((e, i) => out.push(describe(e, `s${s + 1}.e${i + 1}`, Boolean(part))));
		if (slide.notes) out.push(`  notes: ${part ? slide.notes : clip(slide.notes, 120)}`);
	});
	return out.join('\n');
}

const isBreak = (s) => s.isParagraphBreak || (s.text === '\n' && !s.isLineBreak);
// A paragraph that says it has no bullet marks its own text this way too; the project's tools take that text
// for a bullet, leave it, and put new text behind it.
const isBullet = (s) => s.bulletInfo?.ownedByParagraph && !s.bulletInfo.none;
/** New text in a shape: every paragraph keeps the formatting of the one in its place, or of the last. */
function setText(element, text) {
	const old = [[]];
	const breaks = [];
	for (const segment of element.textSegments ?? []) if (isBreak(segment)) { breaks.push(segment); old.push([]); } else old.at(-1).push(segment);
	const filled = old.filter((p) => p.some((s) => !isBullet(s)));
	if (!filled.length) filled.push([{ text: '', style: structuredClone(element.textStyle ?? {}) }]);
	const lines = text.split('\n').map((line, at) => {
		const own = structuredClone(filled.includes(old[at]) ? old[at] : filled.at(-1));
		const runs = own.filter((s) => !isBullet(s));
		const before = runs.map((s) => s.text).join('');
		if (before === line) return own;
		let start = 0;
		while (start < before.length && start < line.length && before[start] === line[start]) start++;
		let end = 0;
		while (end < before.length - start && end < line.length - start && before.at(-1 - end) === line.at(-1 - end)) end++;
		const stop = before.length - end;
		let offset = 0;
		let placed = false;
		for (const run of runs) {
			const t = run.text;
			const a = Math.min(Math.max(0, start - offset), t.length);
			const b = Math.min(Math.max(0, stop - offset), t.length);
			const here = !placed && start >= offset && start <= offset + t.length;
			run.text = t.slice(0, a) + (here ? line.slice(start, line.length - end) : '') + t.slice(Math.max(a, b));
			placed ||= here;
			offset += t.length;
		}
		const kept = runs.filter((s) => s.text);
		return [...own.filter(isBullet), ...(kept.length ? kept : [{ ...runs[0], text: '' }])];
	});
	const gap = breaks[0] ?? { text: '\n', style: {} };
	element.textSegments = lines.flatMap((line, i) => [...(i ? [structuredClone(breaks[i - 1] ?? gap)] : []), ...line]);
	const indents = element.paragraphIndents;
	if (indents?.length) element.paragraphIndents = lines.map((_, i) => structuredClone(indents[Math.min(i, indents.length - 1)]));
	element.text = element.textSegments.map((s) => s.text).join('');
}

export async function edit(bytes, edits) {
	const deck = await load(bytes);
	const ctx = { pptxData: deck };
	const known = names(deck);
	const slideOf = (n, id) => { const k = known.get(id); const at = k && !k.element ? deck.slides.indexOf(k.slide) : -1; return at >= 0 ? at : fail(n, `there is no slide ${id}`); };
	const live = (k) => k?.element && deck.slides.includes(k.slide) && k.slide.elements.includes(k.element);
	const shapeOf = (n, id) => { const k = known.get(id); return live(k) ? { slideIndex: deck.slides.indexOf(k.slide), ...k } : fail(n, `there is no shape ${id}`); };
	const own = (n, run) => { try { return run().result; } catch (error) { return fail(n, error.message); } };
	const place = ({ x, y, width, height }) => given({ x, y, width, height });
	const last = (slideIndex) => deck.slides[slideIndex].elements.at(-1);
	const nameSlide = (n, op, slide) => { const id = op.as ?? `new${n}`; known.set(id, { slide }); slide.elements.forEach((element, e) => known.set(`${id}.e${e + 1}`, { slide, element })); return id; };
	const nameShape = (n, op, slideIndex) => { const id = op.as ?? `new${n}`; known.set(id, { slide: deck.slides[slideIndex], element: last(slideIndex) }); return id; };
	const reorder = (n, slides) => own(n, () => P.reorderSlides(ctx, { newOrder: slides.map((s) => deck.slides.indexOf(s)) }));
	const putAfter = (n, slide, after) => {
		const rest = deck.slides.filter((s) => s !== slide);
		rest.splice(after === 'start' ? 0 : rest.indexOf(deck.slides[slideOf(n, after)]) + 1, 0, slide);
		reorder(n, rest);
	};
	const { lines, refused } = eachEdit(edits, (op, n) => {
		if (op.after && op.after !== 'start') slideOf(n, op.after);
		switch (op.op) {
			case 'slide_add': {
				own(n, () => P.addSlide(ctx, given({ backgroundColor: op.background })));
				const slide = deck.slides.at(-1);
				if (op.after) putAfter(n, slide, op.after);
				// Without this the writer binds a new slide to the first layout, whatever its neighbours use.
				if (!op.layout) { const at = deck.slides.indexOf(slide); slide.layoutPath = (deck.slides[at - 1] ?? deck.slides[at + 1])?.layoutPath; }
				if (op.layout) own(n, () => P.applyLayout(ctx, { slideIndex: deck.slides.indexOf(slide), layoutName: op.layout }));
				return `slide ${deck.slides.indexOf(slide) + 1} added, named ${nameSlide(n, op, slide)} in this call`;
			}
			case 'slide_copy': {
				need(n, op, 'at');
				const source = slideOf(n, op.at);
				const before = new Set(deck.slides);
				own(n, () => P.duplicateSlide(ctx, { slideIndex: source }));
				const copy = deck.slides.find((s) => !before.has(s));
				if (op.after) putAfter(n, copy, op.after);
				const id = nameSlide(n, op, copy);
				return `${op.at} copied to slide ${deck.slides.indexOf(copy) + 1}, named ${id} in this call; its shapes are ${id}.e1 to ${id}.e${copy.elements.length}, as in ${op.at}`;
			}
			case 'slide_move': need(n, op, 'at', 'after'); putAfter(n, deck.slides[slideOf(n, op.at)], op.after); return `${op.at} is now slide ${slideOf(n, op.at) + 1}`;
			case 'slide_delete': need(n, op, 'at'); own(n, () => { const slides = deck.slides; const r = P.deleteSlides(ctx, { slideIndexes: [slideOf(n, op.at)] }); return slides && r; }); return `deleted ${op.at}`;
			case 'notes': need(n, op, 'at'); own(n, () => P.updateSlideProperties(ctx, { slideIndex: slideOf(n, op.at), notes: op.text ?? '' })); return `set the notes of ${op.at}`;
			case 'set_text': {
				need(n, op, 'at');
				if (typeof op.text !== 'string') fail(n, 'set_text needs text');
				const { element } = shapeOf(n, op.at);
				if (['table', 'chart', 'image', 'picture', 'group'].includes(element.type)) fail(n, `${op.at} is a ${element.type}`);
				setText(element, op.text);
				return `${op.at} now reads ${JSON.stringify(clip(element.text, 160))}`;
			}
			case 'replace_words': {
				need(n, op, 'find');
				if (typeof op.with !== 'string') fail(n, 'replace_words needs with (it may be empty)');
				const whole = op.at && !op.at.includes('.') && !known.get(op.at)?.element ? slideOf(n, op.at) : undefined;
				const where = op.at && whole === undefined ? [[op.at, shapeOf(n, op.at)]] : [...known].filter(([, k]) => live(k) && (whole === undefined || k.slide === deck.slides[whole]));
				const hits = [];
				for (const [id, { element, slide }] of where) {
					if (element.type === 'table') element.tableData.rows.forEach((row, r) => row.cells.forEach((c, col) => {
						if (c.text?.includes(op.find)) hits.push([`${id} row ${r + 1} column ${col + 1}`, c.text.split(op.find).length - 1, () => P.updateTableCells(ctx, { slideIndex: deck.slides.indexOf(slide), elementId: element.id, cells: [{ row: r, col, text: c.text.replaceAll(op.find, op.with) }] })]);
					}));
					else if (element.text?.includes(op.find)) hits.push([id, element.text.split(op.find).length - 1, () => setText(element, element.text.replaceAll(op.find, op.with))]);
				}
				const count = hits.reduce((sum, [, c]) => sum + c, 0);
				if (!count) fail(n, `"${clip(op.find, 60)}" is not there`);
				if (count > 1 && !op.all) fail(n, `"${clip(op.find, 60)}" is there ${count} times (${hits.map(([id]) => id).join(', ')}); name the shape, quote more, or set all`);
				for (const [, , apply] of hits) apply();
				return `${count} replaced in ${hits.map(([id]) => id).join(', ')}`;
			}
			case 'cells': {
				need(n, op, 'at', 'cells');
				const { element, slideIndex } = shapeOf(n, op.at);
				if (element.type !== 'table') fail(n, `${op.at} is not a table`);
				own(n, () => P.updateTableCells(ctx, { slideIndex, elementId: element.id, cells: op.cells.map((c) => ({ row: c.row - 1, col: c.column - 1, text: String(c.text) })) }));
				return `set ${op.cells.length} cell(s) of ${op.at}`;
			}
			case 'add_text': {
				need(n, op, 'slide', 'text');
				const slideIndex = slideOf(n, op.slide);
				if (op.like) {
					const from = shapeOf(n, op.like);
					own(n, () => P.cloneElement(ctx, { slideIndex: from.slideIndex, elementId: from.element.id, targetSlideIndexes: [slideIndex], offsetX: 0, offsetY: 0 }));
					setText(last(slideIndex), op.text);
					if (Object.keys(place(op)).length) own(n, () => P.updateElement(ctx, { slideIndex, elementId: last(slideIndex).id, ...place(op) }));
				} else {
					need(n, op, 'x', 'y', 'width', 'height');
					own(n, () => P.addElement(ctx, given({ slideIndex, type: 'text', text: '', ...place(op), fontSize: (op.size ?? 18) / 0.75, fontColor: op.color, bold: op.bold, fontFamily: op.font })));
					setText(last(slideIndex), op.text);
				}
				return `text added to ${op.slide} ${box(last(slideIndex))}, named ${nameShape(n, op, slideIndex)} in this call`;
			}
			case 'add_picture': {
				need(n, op, 'slide', 'path', 'x', 'y');
				const slideIndex = slideOf(n, op.slide);
				let data;
				try { data = readFileSync(op.path); } catch { fail(n, `there is no file ${op.path}`); }
				const size = imageSize(new Uint8Array(data)) ?? fail(n, `${op.path} is not a PNG or JPEG`);
				// Inside the box asked for, in the picture's own proportions.
				const scale = op.width || op.height ? Math.min((op.width ?? Infinity) / size.width, (op.height ?? Infinity) / size.height) : 1;
				const width = size.width * scale;
				own(n, () => P.addElement(ctx, given({ slideIndex, type: 'image', x: op.x + (op.width ? (op.width - width) / 2 : 0), y: op.y, width, height: size.height * scale, imageData: `data:${size.type};base64,${data.toString('base64')}`, altText: op.alt })));
				return `picture added to ${op.slide} ${box(last(slideIndex))}, named ${nameShape(n, op, slideIndex)} in this call`;
			}
			case 'add_table': {
				need(n, op, 'slide', 'rows', 'x', 'y', 'width', 'height');
				const slideIndex = slideOf(n, op.slide);
				const columns = op.rows[0]?.length;
				if (!columns || op.rows.some((r) => r.length !== columns)) fail(n, 'every row needs the same number of cells');
				const look = op.like && (shapeOf(n, op.like).element.tableData ?? fail(n, `${op.like} is not a table`));
				own(n, () => P.addElement(ctx, { slideIndex, type: 'table', ...place(op), rows: op.rows.length, columns, cellData: op.rows.map((r) => r.map(String)), headerRow: true }));
				if (look) last(slideIndex).tableData.rows.forEach((row, r) => row.cells.forEach((cell, c) => { const source = look.rows[Math.min(r, look.rows.length - 1)].cells; cell.style = structuredClone(source[Math.min(c, source.length - 1)].style); }));
				return `table added to ${op.slide}, named ${nameShape(n, op, slideIndex)} in this call`;
			}
			case 'add_chart': {
				need(n, op, 'slide', 'chart', 'categories', 'series', 'x', 'y', 'width', 'height');
				const slideIndex = slideOf(n, op.slide);
				own(n, () => P.createChart(ctx, given({ slideIndex, chartType: op.chart, ...place(op), title: op.title, categories: op.categories.map(String), series: op.series, legend: { show: op.series.length > 1, position: 'b' } })));
				return `chart added to ${op.slide}, named ${nameShape(n, op, slideIndex)} in this call`;
			}
			case 'chart_data': {
				need(n, op, 'at', 'series');
				const { element, slideIndex } = shapeOf(n, op.at);
				if (element.type !== 'chart') fail(n, `${op.at} is not a chart`);
				for (const s of op.series) {
					const seriesIndex = (element.chartData?.series ?? []).findIndex((x) => x.name === s.name);
					if (seriesIndex < 0) fail(n, `${op.at} has no series "${s.name}"`);
					own(n, () => P.updateChartSeriesData(ctx, { slideIndex, elementId: element.id, seriesIndex, values: s.values }));
				}
				return `set ${op.series.length} series of ${op.at}`;
			}
			case 'place': {
				need(n, op, 'at');
				const { element, slideIndex } = shapeOf(n, op.at);
				own(n, () => P.updateElement(ctx, { slideIndex, elementId: element.id, ...place(op) }));
				return `${op.at} is ${box(element)}`;
			}
			case 'format': {
				need(n, op, 'at');
				const { element, slideIndex } = shapeOf(n, op.at);
				own(n, () => P.updateElement(ctx, given({ slideIndex, elementId: element.id, fontSize: op.size && op.size / 0.75, fontColor: op.color, bold: op.bold, italic: op.italic, fontFamily: op.font })));
				return `formatted ${op.at}`;
			}
			case 'delete': {
				need(n, op, 'at');
				const { element, slideIndex } = shapeOf(n, op.at);
				own(n, () => P.deleteElements(ctx, { slideIndex, elementIds: [element.id] }));
				return `deleted ${op.at}`;
			}
			default: return fail(n, `unknown edit ${op.op}`);
		}
	});
	if (refused === edits.length) return { refused, text: lines.join('\n') };
	const saved = await save(ctx.pptxData, bytes);
	if (edits.some((op) => /^slide_|^delete$|^add_/.test(op.op))) lines.push('Slides and shapes are numbered anew: read again before naming them.');
	return { bytes: saved, refused, text: lines.join('\n') };
}

export async function scriptGlobals(bytes) {
	const deck = await load(bytes);
	return { globals: { deck, tools: P }, save: () => save(deck, bytes) };
}
