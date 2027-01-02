/** Arm C for Word: `read` and `edit` on ooxml-core's document model (loadDocx, model, save). */
import { readFileSync } from 'node:fs';
import { loadDocx, ensureListDefinition, headingLevel } from 'ooxml-core/docx';
import { applyDocxEdits, formattingOf } from 'ooxml-core/automation';
import { Refused, clip, eachEdit, fail, imageSize, need } from './common.mjs';

const textOf = (p) => p.runs.map((r) => r.text ?? '').join('');
const isHeading = (model, p) => headingLevel(p, model.paragraphStyles);
const styleName = (model, p) => model.paragraphStyles?.styles?.[p.style]?.name ?? p.style ?? 'Normal';

function runMarks(p) {
	const runs = p.runs.filter((r) => r.text);
	if (runs.length < 2) return '';
	const mark = (r) => [r.bold && 'bold', r.italic && 'italic', r.underline && 'underline'].filter(Boolean).join('+');
	const parts = [];
	for (const r of runs) {
		const m = mark(r);
		if (parts.length && parts.at(-1).m === m) parts.at(-1).t += r.text;
		else parts.push({ m, t: r.text });
	}
	const marked = parts.filter((x) => x.m);
	return marked.length && parts.length > 1 ? ` {${marked.map((x) => `${x.m}: "${clip(x.t, 40)}"`).join('; ')}}` : '';
}

function line(model, block, limit) {
	if (block.type === 'table') {
		const rows = block.rows.map((row, r) => `  ${block.id}.r${r + 1}: ${row.map((c) => clip(c.paragraphs.map(textOf).join(' / '), limit)).join(' | ')}`);
		return [`${block.id} [table ${block.rows.length} rows x ${block.rows[0]?.length ?? 0} columns, style ${block.style ?? 'none'}]`, ...rows].join('\n');
	}
	const pictures = block.runs.filter((r) => r.image).map((r) => `picture ${Math.round(r.image.widthPx)}x${Math.round(r.image.heightPx)} px${r.image.altText ? ` "${r.image.altText}"` : ''}`);
	return `${block.id} [${styleName(model, block)}] ${pictures.map((x) => `<${x}> `).join('')}${clip(textOf(block), limit)}${runMarks(block)}`;
}

export async function read(bytes, { part } = {}) {
	const { model } = await loadDocx(bytes);
	const stories = [];
	const seen = new Set();
	for (const section of model.sections ?? [])
		for (const kind of ['headers', 'footers'])
			for (const content of Object.values(section[kind] ?? {}))
				if (content && !seen.has(content.partName)) {
					seen.add(content.partName);
					stories.push(`${kind.slice(0, -1)}:`, ...content.blocks.filter((b) => b.type !== 'paragraph' || textOf(b)).map((b) => line(model, b, 200)));
				}
	if (part) {
		const block = model.blocks.find((b) => b.id === part);
		if (block && block.type === 'paragraph' && isHeading(model, block) === undefined) return line(model, block, Infinity);
		if (block?.type === 'table') return line(model, block, Infinity);
		if (block) {
			const from = model.blocks.indexOf(block);
			let to = from + 1;
			while (to < model.blocks.length && !(model.blocks[to].type === 'paragraph' && isHeading(model, model.blocks[to]) !== undefined && isHeading(model, model.blocks[to]) <= isHeading(model, block))) to++;
			return model.blocks.slice(from, to).map((b) => line(model, b, Infinity)).join('\n');
		}
		throw new Error(`There is no block ${part}. Read without part for the ids.`);
	}
	const long = model.blocks.length > 120 ? 120 : 1500;
	return [...model.blocks.map((b) => line(model, b, long)), ...stories].join('\n');
}

/** The paragraph's own text run that new text should look like: the one with the most text. */
const mainRun = (p) => p.runs.filter((r) => r.text && !r.image && !r.fieldCode && !r.fieldChar).sort((a, b) => b.text.length - a.text.length)[0];
const plain = (run) => {
	const { image: _i, break: _b, fieldInstanceId: _f, revision: _r, equation: _e, hyperlink: _h, ...rest } = structuredClone(run ?? {});
	return rest;
};
const editable = (r) => !r.image && !r.fieldChar && !r.fieldCode && !r.fieldInstanceId && !r.equation && !r.revision && !r.break;

function makeRuns(n, spec, base) {
	const look = plain(base);
	if (spec.runs) return spec.runs.map((r) => {
		const run = { ...look, text: r.text };
		for (const key of ['bold', 'italic', 'underline']) if (r[key] !== undefined) run[key] = r[key]; else if (key !== 'underline' || look[key]) delete run[key];
		if (r.color) run.color = r.color.startsWith('#') ? r.color : `#${r.color}`;
		return run;
	});
	need(n, spec, 'text');
	return [{ ...look, text: spec.text }];
}

/** Replaces words in a paragraph, across runs: the words keep the look of the run they begin in. */
function replaceIn(n, p, find, replace, all) {
	let count = 0;
	let from = 0;
	for (;;) {
		const at = textOf(p).indexOf(find, from);
		if (at < 0) return count;
		const pieces = [];
		let offset = 0;
		for (const run of p.runs) {
			const text = run.text ?? '';
			const start = Math.max(0, at - offset);
			const end = Math.min(text.length, at + find.length - offset);
			if (end > start) {
				if (!editable(run)) fail(n, `"${clip(find, 40)}" in ${p.id} runs through a field, picture or tracked change`);
				pieces.push([run, text.slice(0, start), text.slice(end)]);
			}
			offset += text.length;
		}
		pieces.forEach(([run, before, after], i) => { run.text = before + (i ? '' : replace) + after; });
		count++;
		if (!all) return count;
		from = at + replace.length;
	}
}

function storiesOf(model) {
	const stories = new Map();
	for (const section of model.sections ?? [])
		for (const kind of ['headers', 'footers'])
			for (const content of Object.values(section[kind] ?? {}))
				for (const b of content?.blocks ?? []) if (b.type === 'paragraph') stories.set(b.id, [...(stories.get(b.id) ?? []), b]);
	return stories;
}
const everyParagraph = (model) => [...model.blocks.flatMap((b) => (b.type === 'table' ? b.rows.flatMap((r) => r.flatMap((c) => c.paragraphs)) : [b])), ...[...storiesOf(model).values()].flat()];

/** What an address names: a block, a cell `t9.r2.c3`, a row, a whole table, or a footer's paragraph. */
function finder(model, byId = new Map(model.blocks.map((b) => [b.id, b]))) {
	const stories = storiesOf(model);
	const block = (n, id) => (byId.get(id) && model.blocks.includes(byId.get(id)) ? byId.get(id) : fail(n, `there is no block ${id}`));
	const paragraphs = (n, id) => {
		const cell = /^(.+?)\.r(\d+)(?:\.c(\d+))?$/.exec(id);
		if (cell) {
			const table = block(n, cell[1]);
			const row = table.rows?.[cell[2] - 1] ?? fail(n, `${cell[1]} has no row ${cell[2]}`);
			return (cell[3] ? [row[cell[3] - 1] ?? fail(n, `${cell[1]} has no column ${cell[3]}`)] : row).flatMap((c) => c.paragraphs);
		}
		if (stories.has(id)) return stories.get(id);
		const b = block(n, id);
		return b.type === 'table' ? b.rows.flatMap((r) => r.flatMap((c) => c.paragraphs)) : [b];
	};
	const nameOf = (b) => [...byId].find(([, x]) => x === b)?.[0] ?? b.id;
	/** The ids from `at` to `to`. */
	const span = (n, op) => {
		need(n, op, 'at');
		const from = model.blocks.indexOf(block(n, op.at));
		const to = op.to ? model.blocks.indexOf(block(n, op.to)) : from;
		if (to < from) fail(n, `${op.to} stands before ${op.at}`);
		return model.blocks.slice(from, to + 1).map(nameOf);
	};
	const now = (n, id) => `${id} now reads "${clip(paragraphs(n, id).map(textOf).join(' | '), 200)}"`;
	return { block, paragraphs, stories, byId, nameOf, span, now };
}

/** One edit that `applyDocxEdits` can carry: run text in `work`, or a structure edit pushed to `core`. */
function coreEdit(n, op, find, core, work) {
	switch (op.op) {
		case 'replace_words': {
			need(n, op, 'find');
			if (typeof op.with !== 'string') fail(n, 'replace_words needs with (it may be empty)');
			const places = op.at ? find.paragraphs(n, op.at) : everyParagraph(work);
			const hits = places.reduce((sum, p) => sum + textOf(p).split(op.find).length - 1, 0);
			if (!hits) fail(n, `"${clip(op.find, 60)}" is not in ${op.at ? `${op.at}; ${find.now(n, op.at)}` : 'the document'}`);
			if (hits > 1 && !op.all) fail(n, `"${clip(op.find, 60)}" is there ${hits} times; quote more of the text, name the block, or set all`);
			const touched = places.filter((p) => replaceIn(n, p, op.find, op.with, op.all));
			return `${op.all ? hits : 1} replaced in ${[...new Set(touched.map((p) => p.id))].join(', ')}${touched.length === 1 ? `, which now reads "${clip(textOf(touched[0]), 200)}"` : ''}`;
		}
		case 'set_text': {
			need(n, op, 'at');
			const places = find.paragraphs(n, op.at);
			if (places.length > 1 && !find.stories.has(op.at)) fail(n, `${op.at} holds several paragraphs; name one cell`);
			if (!places[0].runs.every(editable)) fail(n, `${op.at} holds a picture, field or tracked change; use replace_words`);
			for (const p of places) {
				const main = mainRun(p) ?? p.runs[0] ?? fail(n, `${op.at} has no text to replace; insert a paragraph`);
				for (const run of p.runs) run.text = run === main ? op.text : '';
			}
			return find.now(n, op.at);
		}
		case 'insert': {
			need(n, op, 'content');
			const anchor = op.after ?? op.before ?? fail(n, 'say where: after or before a block');
			find.block(n, anchor);
			const items = op.content.map((c) => ({ text: c.text ?? fail(n, `${c.type} needs text`), ...(c.type === 'heading' && { heading: c.level ?? 1 }) }));
			core.push({ n, edit: { op: 'insertParagraphs', paragraphId: anchor, position: op.after ? 'after' : 'before', paragraphs: items } });
			return `${items.length} paragraph(s) ${op.after ? 'after' : 'before'} ${anchor}`;
		}
		default: {
			const ids = find.span(n, op);
			for (const id of ids) core.push({ n, edit: { op: 'deleteParagraph', paragraphId: id } });
			return `deleted ${ids.join(', ')}`;
		}
	}
}

/**
 * Word edits in one save. What `applyDocxEdits` can say goes through it: the text of runs, plain
 * paragraphs beside a paragraph, deleted paragraphs. What it cannot is done on the model it gives
 * back: tables, pictures, new text of mixed formatting, moves, styles, parts of runs. All ids are
 * those of the document as it was given. A refused edit does not stop the others.
 */
export async function edit(bytes, edits) {
	const work = (await loadDocx(bytes)).model;
	const original = work.blocks.map((b) => b.id);
	// It inserts beside paragraphs only, and deletes neither a table nor a paragraph with a picture.
	const isTable = new Set(work.blocks.filter((b) => b.type === 'table').map((b) => b.id));
	const kept = work.blocks.filter((b) => b.type === 'table' || b.runs.some((r) => r.image || r.equation)).map((b) => b.id);
	const structural = (e) => ['insert', 'delete', 'move'].includes(e.op) || (e.op === 'set_text' && e.content);
	// Its lists get a numbering of their own, not the document's list style, so lists are not for it.
	const plain = (c) => !c.runs && !c.like && !c.style && ['heading', 'paragraph'].includes(c.type);
	const simple = (e) => (e.op === 'insert' ? (e.content ?? []).every(plain) && !isTable.has(e.after ?? e.before) : e.op === 'delete' && !kept.some((t) => original.indexOf(t) >= original.indexOf(e.at) && original.indexOf(t) <= original.indexOf(e.to ?? e.at)));
	// Structure edits keep their order only within one route, so one that needs the model takes all there.
	const plainStructure = edits.filter(structural).every(simple);
	const inCore = (e) => (structural(e) ? plainStructure : e.op === 'replace_words' || (e.op === 'set_text' && e.text !== undefined));
	const done = new Map();
	let refused = 0;
	const texts = new Map(everyParagraph(work).map((p) => [p, p.runs.map((r) => r.text)]));
	const find = finder(work);
	const core = [];
	edits.forEach((e, i) => {
		if (!inCore(e)) return;
		try { done.set(i + 1, `done: ${coreEdit(i + 1, e, find, core, work)}`); } catch (error) {
			if (!(error instanceof Refused)) throw error;
			refused++; done.set(i + 1, `refused: ${error.message}`);
		}
	});
	const runs = new Map();
	for (const [p, old] of texts) p.runs.forEach((r, runIndex) => { if (r.text !== old[runIndex]) runs.set(`${p.id}/${runIndex}`, { edit: { op: 'setRunText', paragraphId: p.id, runIndex, text: r.text } }); });
	let list = [...runs.values(), ...core];
	let current = bytes;
	while (list.length) {
		try { current = (await applyDocxEdits(bytes, list.map((x) => x.edit))).bytes; break; } catch (error) {
			// The batch is all or nothing: the edit it names is refused and the others go again.
			const at = /^Edit (\d+): (.*)$/s.exec(error.message);
			const bad = at && list[at[1] - 1];
			if (!bad?.n) throw error;
			refused++; done.set(bad.n, `refused: ${at[2]}.`);
			list = list.filter((x) => x.n !== bad.n);
		}
	}
	// The names of the blocks after it, by position, since every save numbers them anew.
	let names = [...original];
	const last = new Map();
	for (const { edit: e, n } of list) {
		if (e.op !== 'insertParagraphs') continue;
		const added = e.paragraphs.map((_, k) => `new${n}-${k}`);
		if (e.position === 'before') names.splice(names.indexOf(e.paragraphId), 0, ...added);
		else { names.splice(names.indexOf(last.get(e.paragraphId) ?? e.paragraphId) + 1, 0, ...added); last.set(e.paragraphId, added.at(-1)); }
	}
	const gone = new Set(list.filter((x) => x.edit.op === 'deleteParagraph').map((x) => x.edit.paragraphId));
	names = names.filter((id) => !gone.has(id));
	const rest = edits.map((e, i) => [e, i + 1]).filter(([e]) => !inCore(e));
	if (rest.length) {
		const r = await onModel(current, rest, names, done);
		refused += r.refused; current = r.bytes ?? current; names = r.names ?? names;
	}
	const text = edits.map((_, i) => `${i + 1}. ${done.get(i + 1)}`);
	if (refused === edits.length) return { refused, text: text.join('\n') };
	const after = (await loadDocx(current)).model.blocks.map((b) => b.id);
	const fresh = after.filter((_, i) => names[i]?.startsWith('new'));
	if (fresh.length) text.push(`The added blocks are now ${fresh.join(', ')}.`);
	if (after.join() !== original.join()) text.push('Blocks are numbered anew: read again before naming one.');
	return { bytes: current, refused, text: text.join('\n') };
}

async function onModel(bytes, edits, names, done) {
	const loaded = await loadDocx(bytes);
	const { model } = loaded;
	const media = new Map();
	const find = finder(model, new Map(model.blocks.map((b, i) => [names[i], b])));
	const { block, paragraphs, stories, byId } = find;
	let serial = 0;
	const fresh = (kind) => `new-${kind}${++serial}`;
	const body = () => model.blocks.find((b) => b.type === 'paragraph' && (!b.style || b.style === 'Normal') && mainRun(b)?.text.length > 80);
	const styleId = (n, name) => {
		const styles = model.paragraphStyles?.styles ?? {};
		const id = Object.keys(styles).find((k) => k === name || styles[k].name?.toLowerCase() === name.toLowerCase());
		return id ?? fail(n, `the document has no paragraph style "${name}"; it has ${Object.values(styles).map((s) => s.name).slice(0, 30).join(', ')}`);
	};
	const like = (n, id) => { const b = block(n, id); return b.type === 'table' ? fail(n, `${id} is a table`) : b; };
	function picture(n, spec) {
		need(n, spec, 'path');
		const data = new Uint8Array(readFileSync(spec.path));
		const size = imageSize(data) ?? fail(n, `${spec.path} is not a PNG or JPEG`);
		const text = model.page.width - model.page.marginLeft - model.page.marginRight;
		const width = Math.min(spec.width_cm ? (spec.width_cm / 2.54) * 96 : Math.min(text, size.width), text);
		const partName = `word/media/added${media.size + 1}-${Date.now()}.${size.type === 'image/png' ? 'png' : 'jpeg'}`;
		media.set(partName, { bytes: data, contentType: size.type });
		return { type: 'paragraph', id: fresh('p'), align: 'center', justification: 'center', runs: [{ text: '', image: { relId: '', partName, contentType: size.type, widthPx: width, heightPx: (width * size.height) / size.width, ...(spec.alt && { altText: spec.alt }) } }] };
	}
	function table(n, spec) {
		need(n, spec, 'rows');
		const columns = spec.rows[0]?.length;
		if (!columns || spec.rows.some((r) => r.length !== columns)) fail(n, 'every row needs the same number of cells');
		const model0 = spec.like ? block(n, spec.like) : model.blocks.find((b) => b.type === 'table');
		const id = fresh('t');
		if (model0?.type === 'table') {
			// The look of a table already there: its style, borders, header row and cell formatting.
			const { rows: _rows, rowProperties, grid, contentControl: _c, ...rest } = structuredClone(model0);
			const total = (grid ?? []).reduce((a, b) => a + b, 0) || 9360;
			const widths = Array(columns).fill(Math.floor(total / columns));
			return { ...rest, id, grid: widths, ...(rowProperties && { rowProperties: spec.rows.map((_, r) => structuredClone(rowProperties[Math.min(r, rowProperties.length - 1)] ?? {})) }),
				rows: spec.rows.map((row, r) => row.map((value, c) => {
					const source = model0.rows[Math.min(r, model0.rows.length - 1)];
					const cell = source[c === 0 ? 0 : Math.min(c, source.length - 1)];
					const p = cell.paragraphs[0];
					const { id: _id, runs: _runs, ...format } = structuredClone(p);
					return { ...structuredClone({ ...cell, paragraphs: undefined, gridSpan: undefined, verticalMerge: undefined }), widthTwips: widths[c], paragraphs: [{ ...format, id: `${id}-r${r}c${c}p0`, runs: [{ ...plain(mainRun(p)), text: String(value) }] }] };
				})) };
		}
		return { type: 'table', id, rowProperties: [{ header: true }], rows: spec.rows.map((row, r) => row.map((value, c) => ({ paragraphs: [{ type: 'paragraph', id: `${id}-r${r}c${c}p0`, runs: [{ text: String(value), ...(r === 0 && { bold: true }) }] }] }))) };
	}
	/** One item of `content` as blocks of the model. */
	function made(n, spec, beside) {
		switch (spec.type) {
			case 'table': return [table(n, spec)];
			case 'picture': return [picture(n, spec)];
			case 'heading': {
				const level = spec.level ?? 1;
				const sample = model.blocks.find((b) => b.type === 'paragraph' && isHeading(model, b) === level);
				const style = sample?.style ?? styleId(n, `heading ${level}`);
				return [{ type: 'paragraph', ...(sample ? formattingOf(sample) : {}), style, id: fresh('p'), runs: makeRuns(n, spec, mainRun(sample ?? { runs: [] })) }];
			}
			case 'list': {
				need(n, spec, 'items');
				const wanted = spec.ordered ? /^list number$/i : /^list bullet$/i;
				const sample = [beside, ...model.blocks].find((b) => b?.type === 'paragraph' && wanted.test(styleName(model, b)));
				let format;
				if (sample) format = { ...formattingOf(sample), style: sample.style };
				else {
					const made = ensureListDefinition(model.numberingCatalog, spec.ordered ? 'decimal' : 'bullet');
					model.numberingCatalog = made.catalog;
					format = { numbering: { numId: made.numId, level: 0 } };
				}
				const look = mainRun(sample ?? body() ?? { runs: [] });
				return spec.items.map((item) => ({ type: 'paragraph', ...structuredClone(format), id: fresh('p'), runs: makeRuns(n, typeof item === 'string' ? { text: item } : item, { ...look, bold: undefined, italic: undefined }) }));
			}
			case 'paragraph': {
				const sample = spec.like ? like(n, spec.like) : spec.style ? model.blocks.find((b) => b.type === 'paragraph' && b.style === styleId(n, spec.style)) : body();
				const format = sample ? { ...formattingOf(sample), ...(sample.style && { style: sample.style }) } : spec.style ? { style: styleId(n, spec.style) } : {};
				return [{ type: 'paragraph', ...format, id: fresh('p'), runs: makeRuns(n, spec, mainRun(sample ?? { runs: [] })) }];
			}
			default: return fail(n, `unknown content type ${spec.type}`);
		}
	}
	const { lines, refused } = eachEdit(edits, ([op, n]) => {
		switch (op.op) {
			case 'set_text': {
				need(n, op, 'at');
				if (op.content) {
					const old = block(n, op.at);
					const added = op.content.flatMap((spec) => made(n, spec, old));
					model.blocks.splice(model.blocks.indexOf(old), 1, ...added);
					for (const b of added) byId.set(b.id, b);
					return `${op.at} replaced with ${added.length} block(s)`;
				}
				const [p, ...others] = paragraphs(n, op.at);
				if (others.length && !stories.has(op.at)) fail(n, `${op.at} holds several paragraphs; name one cell`);
				if (!p.runs.every(editable)) fail(n, `${op.at} holds a picture, field or tracked change; use replace_words`);
				const runs = makeRuns(n, op, mainRun(p));
				for (const copy of [p, ...others]) copy.runs = structuredClone(runs);
				return find.now(n, op.at);
			}
			case 'insert': {
				need(n, op, 'content');
				const goal = op.after ?? op.before ?? fail(n, 'say where: after or before a block');
				const beside = block(n, goal);
				const added = op.content.flatMap((spec) => made(n, spec, beside));
				model.blocks.splice(model.blocks.indexOf(beside) + (op.after ? 1 : 0), 0, ...added);
				for (const b of added) byId.set(b.id, b);
				// The next edit that inserts after the same block follows this one.
				return `${added.length} block(s) ${op.after ? 'after' : 'before'} ${goal}`;
			}
			case 'delete': case 'move': {
				const ids = find.span(n, op);
				const moved = ids.map((id) => block(n, id));
				const goal = op.op === 'move' ? (op.after ?? op.before ?? fail(n, 'say where: after or before a block')) : undefined;
				if (goal && moved.includes(block(n, goal))) fail(n, 'the target is one of the moved blocks');
				if (!goal && model.blocks.length === moved.length) fail(n, 'the document would be empty');
				model.blocks = model.blocks.filter((b) => !moved.includes(b));
				if (!goal) return `deleted ${ids.join(', ')}`;
				model.blocks.splice(model.blocks.indexOf(block(n, goal)) + (op.after ? 1 : 0), 0, ...moved);
				return `moved ${ids.join(', ')} ${op.after ? 'after' : 'before'} ${goal}`;
			}
			case 'table': {
				need(n, op, 'at');
				const t = block(n, op.at);
				if (t.type !== 'table') fail(n, `${op.at} is not a table`);
				if (t.rows.some((row) => row.some((c) => c.gridSpan > 1 || c.verticalMerge))) fail(n, `${op.at} has merged cells`);
				const copy = (cell, text) => { const c = structuredClone(cell); const p = c.paragraphs[0]; p.id = fresh('c'); p.runs = [{ ...plain(mainRun(p)), text: String(text) }]; c.paragraphs = [p]; return c; };
				if (op.add_rows) {
					if (op.add_rows.some((r) => r.length !== t.rows[0].length)) fail(n, `a row of ${op.at} has ${t.rows[0].length} cells`);
					const at = Math.min(op.row ?? t.rows.length, t.rows.length);
					const from = Math.min(Math.max(at - 1, 1), t.rows.length - 1);
					const source = t.rows[from];
					t.rows.splice(at, 0, ...op.add_rows.map((r) => r.map((text, c) => copy(source[c], text))));
					t.rowProperties?.splice(at, 0, ...op.add_rows.map(() => structuredClone(t.rowProperties[from] ?? {})));
					return `${op.add_rows.length} row(s) after row ${at} of ${op.at}`;
				}
				if (op.remove_row) {
					if (!t.rows[op.remove_row - 1] || t.rows.length === 1) fail(n, `row ${op.remove_row} of ${op.at} cannot be removed`);
					t.rows.splice(op.remove_row - 1, 1); t.rowProperties?.splice(op.remove_row - 1, 1);
					return `removed row ${op.remove_row} of ${op.at}`;
				}
				if (op.add_column) {
					if (op.add_column.length !== t.rows.length) fail(n, `${op.at} has ${t.rows.length} rows; give one text for each`);
					const count = t.rows[0].length;
					const total = (t.grid ?? []).reduce((a, b) => a + b, 0);
					t.rows.forEach((row, r) => row.push(copy(row.at(-1), op.add_column[r])));
					if (total) { t.grid = [...t.grid.map((w) => Math.round((w * count) / (count + 1))), Math.round(total / (count + 1))]; t.rows.forEach((row) => row.forEach((c, k) => { c.widthTwips = t.grid[k]; })); }
					return `a column at the right of ${op.at}`;
				}
				return fail(n, 'table needs add_rows, remove_row or add_column; for the words of a cell use set_text at t1.r2.c3');
			}
			case 'format': {
				need(n, op, 'at');
				const places = paragraphs(n, op.at);
				for (const p of places) {
					let runs = p.runs.filter(editable);
					if (op.find) {
						const at = textOf(p).indexOf(op.find);
						if (at < 0) { if (places.length === 1) fail(n, `"${clip(op.find, 60)}" is not in ${op.at}`); continue; }
						const split = []; let offset = 0; runs = [];
						for (const run of p.runs) {
							const t = run.text ?? ''; const a = Math.max(0, at - offset); const b = Math.min(t.length, at + op.find.length - offset);
							if (b > a && editable(run)) for (const [s, e, hit] of [[0, a], [a, b, true], [b, t.length]]) { if (e > s) { const piece = { ...structuredClone(run), text: t.slice(s, e) }; split.push(piece); if (hit) runs.push(piece); } }
							else split.push(run);
							offset += t.length;
						}
						p.runs = split;
					}
					for (const run of runs) {
						for (const key of ['bold', 'italic', 'underline']) if (op[key] !== undefined) run[key] = op[key];
						if (op.size) run.fontSize = op.size;
						if (op.color) run.color = op.color.startsWith('#') ? op.color : `#${op.color}`;
						if (op.font) run.fontFamily = op.font;
					}
					if (op.style) p.style = styleId(n, op.style);
					if (op.align) { p.align = op.align; p.justification = op.align === 'justify' ? 'both' : op.align; }
				}
				return `formatted ${op.at}`;
			}
			default: return fail(n, `unknown edit ${op.op}`);
		}
	});
	edits.forEach(([, n], i) => done.set(n, lines[i].replace(/^\d+\. /, '')));
	if (refused === edits.length) return { refused };
	return { refused, names: model.blocks.map(find.nameOf), bytes: await loaded.save(model, media) };
}

export async function scriptGlobals(bytes) {
	const loaded = await loadDocx(bytes);
	const media = new Map();
	return { globals: { model: loaded.model, media }, save: () => loaded.save(loaded.model, media) };
}
