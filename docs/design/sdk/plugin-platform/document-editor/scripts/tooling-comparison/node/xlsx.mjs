/** Arm C for Excel: `read` and `edit` on ooxml-core's workbook and its edit session. */
import { loadXlsx, createEditSession, parseRange, parseAddress, formatRange, formatAddress, usedRange, getCell, displayText, styleAt } from 'ooxml-core/xlsx';
import { saveWorkbook } from 'ooxml-core/xlsx/load';
import { applyXlsxEdits } from 'ooxml-core/automation';
import { clip, fail, need } from './common.mjs';

const columnName = (c) => formatAddress({ row: 0, col: c }).replace(/\d+$/, '');
const shown = (workbook, cell, full) => {
	if (!cell || (cell.value === null && !cell.formula) || cell.value === undefined && !cell.formula) return '';
	const text = displayText(workbook, cell).trim();
	const raw = typeof cell.value === 'number' ? String(cell.value) : text;
	return cell.formula ? `=${cell.formula.replace(/^=/, '')} -> ${raw}` : clip(raw, full ? 2000 : 90);
};
function rows(workbook, sheet, range, full) {
	const out = [];
	for (let r = range.start.row; r <= range.end.row; r++) {
		const cells = [];
		for (let c = range.start.col; c <= range.end.col; c++) {
			const text = shown(workbook, getCell(sheet, r, c), full);
			if (text) cells.push(`${columnName(c)}: ${text}`);
		}
		if (cells.length) out.push(`${r + 1} | ${cells.join(' | ')}`);
	}
	return out;
}
function where(workbook, part) {
	const at = part.lastIndexOf('!');
	const named = (at >= 0 ? part.slice(0, at) : part).replace(/^'|'$/g, '');
	let sheet = workbook.sheets.find((s) => s.name === named);
	let area = at >= 0 ? part.slice(at + 1) : undefined;
	if (!sheet && at < 0 && parseRange(part)) { sheet = workbook.sheets[0]; area = part; }
	if (!sheet) throw new Error(`There is no sheet "${named}"; there are ${workbook.sheets.map((s) => s.name).join(', ')}`);
	return { sheet, range: area ? parseRange(area) : usedRange(sheet), area };
}

export async function read(bytes, { part } = {}) {
	const workbook = await loadXlsx(bytes);
	if (part) {
		const { sheet, range, area } = where(workbook, part);
		if (!range) return `${sheet.name} is empty`;
		const out = [`'${sheet.name}'!${formatRange(range)}`, ...rows(workbook, sheet, range, true)];
		if (area) {
			// A named range is small enough to say how its cells look: one line per format.
			const formats = new Map();
			for (let r = range.start.row; r <= range.end.row; r++) for (let c = range.start.col; c <= range.end.col; c++) {
				const s = styleAt(workbook, getCell(sheet, r, c)?.styleId);
				const key = `${s.numFmt ?? 'General'}; ${s.font?.name ?? ''} ${s.font?.size ?? ''}${s.font?.bold ? ' bold' : ''}`;
				formats.set(key, [...(formats.get(key) ?? []), formatAddress({ row: r, col: c })]);
			}
			out.push('Formats:', ...[...formats].map(([k, v]) => `  ${k}: ${v.length > 6 ? `${v.slice(0, 3).join(' ')} ... ${v.at(-1)} (${v.length})` : v.join(' ')}`));
		}
		return out.join('\n');
	}
	return workbook.sheets.flatMap((sheet) => {
		const range = usedRange(sheet);
		if (!range) return [`'${sheet.name}' (${sheet.state}) is empty`];
		const all = rows(workbook, sheet, range);
		const head = [`'${sheet.name}' (${sheet.state}), used ${formatRange(range)}${sheet.tables.length ? `, tables ${sheet.tables.map((t) => t.displayName).join(', ')}` : ''}${sheet.charts?.length ? `, ${sheet.charts.length} chart(s)` : ''}`];
		return all.length > 30 ? [...head, ...all.slice(0, 18), `... ${all.length - 24} more rows; read part "'${sheet.name}'!${formatRange(range)}"`, ...all.slice(-6)] : [...head, ...all];
	}).join('\n');
}

export async function edit(bytes, operations) {
	const workbook = await loadXlsx(bytes);
	const results = [];
	const sheetAt = (n, op) => {
		const at = op.sheet === undefined ? (workbook.sheets.length === 1 ? 0 : -1) : workbook.sheets.findIndex((s) => s.name === op.sheet);
		return at >= 0 ? at : fail(n, `there is no sheet "${op.sheet}"; there are ${workbook.sheets.map((s) => s.name).join(', ')}`);
	};
	const rangeOf = (n, text) => (typeof text === 'string' && parseRange(text)) || fail(n, `"${text}" is not a range`);
	/** The project's own checks and edits, for what its typed edits already say. */
	const own = (n, list) => { try { applyXlsxEdits(workbook, list); } catch (error) { fail(n, error.message.replace(/^Edit \d+: /, '')); } };
	const input = (v) => (v === null || v === undefined ? '' : typeof v === 'boolean' ? String(v).toUpperCase() : String(v));
	operations.forEach((given, i) => {
		const n = i + 1;
		const op = { ...given, replace: given.with };
		// A session of its own each time: applyXlsxEdits makes one too, and neither sees the other's cache.
		let made;
		const session = new Proxy({}, { get: (_, key) => { made ??= createEditSession(workbook); return made[key].bind(made); } });
		try {
		switch (op.op) {
			case 'set_cells': {
				need(n, op, 'at', 'rows');
				const sheet = sheetAt(n, op); const at = parseAddress(op.at) ?? fail(n, `"${op.at}" is not a cell`);
				const cells = op.rows.flatMap((row, r) => (Array.isArray(row) ? row : fail(n, 'rows is a list of rows')).map((v, c) => ({ address: formatAddress({ row: at.row + r, col: at.col + c }), input: input(v) })));
				own(n, [{ op: 'setCells', sheet, cells }]);
				results.push(`${n}. set ${cells.length} cell(s) from ${op.at}`); return;
			}
			case 'fill_formula': {
				need(n, op, 'range', 'formula');
				const sheet = sheetAt(n, op); const range = rangeOf(n, op.range);
				const first = { start: range.start, end: range.start };
				own(n, [{ op: 'setCells', sheet, cells: [{ address: formatAddress(range.start), input: op.formula.startsWith('=') ? op.formula : `=${op.formula}` }] }]);
				// "All but the format": each cell keeps its own look.
				const payload = session.copy(sheet, first);
				session.paste(sheet, range, payload, 'formulas');
				results.push(`${n}. filled ${op.range}`); return;
			}
			case 'replace_words': {
				need(n, op, 'find'); if (typeof op.replace !== 'string') fail(n, 'replace_words needs with (it may be empty)');
				const sheets = op.sheet === undefined ? workbook.sheets.map((_, s) => s) : [sheetAt(n, op)];
				const hits = [];
				for (const s of sheets) for (const [r, row] of workbook.sheets[s].rows) for (const [c, cell] of row) if (!cell.formula && typeof cell.value === 'string' && cell.value.includes(op.find)) hits.push([s, r, c, cell.value]);
				if (!hits.length) fail(n, `"${clip(op.find, 60)}" is in no text cell`);
				if (hits.length > 1 && !op.all) fail(n, `"${clip(op.find, 60)}" is in ${hits.length} cells (${hits.slice(0, 5).map(([s, r, c]) => `${workbook.sheets[s].name}!${formatAddress({ row: r, col: c })}`).join(', ')}); name the sheet, quote more, or set all`);
				for (const [s, r, c, v] of hits) session.setCellValue(s, r, c, v.replaceAll(op.find, op.replace));
				results.push(`${n}. replaced in ${hits.map(([s, r, c]) => `'${workbook.sheets[s].name}'!${formatAddress({ row: r, col: c })}`).join(', ')}`); return;
			}
			case 'insert_rows': case 'delete_rows': need(n, op, 'row'); own(n, [{ op: op.op === 'insert_rows' ? 'insertRows' : 'deleteRows', sheet: sheetAt(n, op), row: op.row, count: op.count ?? 1 }]); results.push(`${n}. ${op.op} ${op.count ?? 1} at ${op.row}`); return;
			case 'insert_columns': case 'delete_columns': need(n, op, 'column'); own(n, [{ op: op.op === 'insert_columns' ? 'insertColumns' : 'deleteColumns', sheet: sheetAt(n, op), column: op.column, count: op.count ?? 1 }]); results.push(`${n}. ${op.op} ${op.count ?? 1} at ${op.column}`); return;
			case 'clear': need(n, op, 'range'); own(n, [{ op: 'clear', sheet: sheetAt(n, op), range: op.range, what: 'contents' }]); results.push(`${n}. cleared ${op.range}`); return;
			case 'merge': need(n, op, 'range'); own(n, [{ op: 'merge', sheet: sheetAt(n, op), range: op.range }]); results.push(`${n}. merged ${op.range}`); return;
			case 'format': {
				need(n, op, 'range');
				const sheet = sheetAt(n, op); const range = rangeOf(n, op.range);
				if (op.like) {
					const from = op.like.includes('!') ? where(workbook, op.like) : { sheet: workbook.sheets[sheet], range: rangeOf(n, op.like) };
					session.paste(sheet, range, session.copy(workbook.sheets.indexOf(from.sheet), from.range), 'formats');
				}
				const style = {};
				if (op.number_format) style.numFmt = op.number_format;
				const font = Object.fromEntries(['bold', 'italic', 'size'].filter((k) => op[k] !== undefined).map((k) => [k, op[k]]));
				if (op.color) font.color = { rgb: op.color.replace('#', '') };
				if (Object.keys(font).length) style.font = font;
				if (op.fill) style.fill = { type: 'pattern', pattern: 'solid', fgColor: { rgb: op.fill.replace('#', '') } };
				if (op.align) style.alignment = { horizontal: op.align };
				if (Object.keys(style).length) own(n, [{ op: 'format', sheet, range: op.range, style }]);
				if (op.width) session.setColumnWidth(sheet, Array.from({ length: range.end.col - range.start.col + 1 }, (_, k) => range.start.col + k), op.width);
				results.push(`${n}. formatted ${op.range}`); return;
			}
			case 'add_sheet': need(n, op, 'name'); own(n, [{ op: 'addSheet', name: op.name, ...(op.position && { at: op.position - 1 }) }]); results.push(`${n}. added sheet "${op.name}"`); return;
			case 'rename_sheet': need(n, op, 'name'); own(n, [{ op: 'renameSheet', sheet: sheetAt(n, op), name: op.name }]); results.push(`${n}. renamed "${op.sheet}" to "${op.name}"`); return;
			case 'delete_sheet': own(n, [{ op: 'deleteSheet', sheet: sheetAt(n, op) }]); results.push(`${n}. deleted sheet "${op.sheet}"`); return;
			case 'move_sheet': need(n, op, 'position'); session.moveSheet(sheetAt(n, op), op.position - 1); results.push(`${n}. moved "${op.sheet}" to ${op.position}`); return;
			case 'freeze': { need(n, op, 'at'); const at = parseAddress(op.at); session.setFreeze(sheetAt(n, op), { rows: at.row, cols: at.col }); results.push(`${n}. froze above and left of ${op.at}`); return; }
			default: fail(n, `unknown operation ${op.op}`);
		}
		} catch (error) { throw new Error(`Edit ${n} (${op.op}) is refused: ${error.message} Nothing was saved.`); }
	});
	const errors = [];
	for (const sheet of workbook.sheets) for (const [r, row] of sheet.rows) for (const [c, cell] of row) if (cell.formula && (cell.value?.error ?? (typeof cell.value === 'object' && cell.value))) errors.push(`'${sheet.name}'!${formatAddress({ row: r, col: c })}`);
	if (errors.length) results.push(`Formulas with an error value: ${errors.slice(0, 10).join(', ')}${errors.length > 10 ? ` and ${errors.length - 10} more` : ''}`);
	return { bytes: await saveWorkbook(workbook, 'xlsx'), refused: 0, text: results.join('\n') };
}

export async function scriptGlobals(bytes) {
	const workbook = await loadXlsx(bytes);
	return { globals: { workbook, session: createEditSession(workbook) }, save: () => saveWorkbook(workbook, 'xlsx') };
}
