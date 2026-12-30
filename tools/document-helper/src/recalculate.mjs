/** A copy of a workbook with every formula calculated again. */
import { createCalcEngine } from 'ooxml-core/xlsx';
import { loadWorkbook, saveWorkbook } from 'ooxml-core/xlsx/load';
import { HelperFailure, failureOf } from './failure.mjs';

/** A formula's random numbers are the same on every run, as `now` is. */
function fixedRandom() {
	let state = 0x9e3779b9;
	return () => {
		state = (state + 0x6d2b79f5) | 0;
		let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
		mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
		return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
	};
}

/** Calculates every formula of `book` in place. */
export function calculate(book, now) {
	createCalcEngine(book, { now: () => now, random: fixedRandom() }).recalculateAll();
}

/** Whether a formula has no stored value, as in a workbook a program wrote and nothing opened. */
export function hasUncalculated(book) {
	for (const sheet of book.sheets)
		for (const row of sheet.rows.values())
			for (const cell of row.values())
				if (cell.formula !== undefined && (cell.value ?? null) === null) return true;
	return false;
}

/** The recalculated workbook's bytes, in the format it came in. */
export async function recalculate(bytes, request) {
	let book;
	try {
		book = await loadWorkbook(bytes, { fileName: request.name });
	} catch (error) {
		throw failureOf(error, 'damaged_file');
	}
	// Values from other workbooks are known only as the last ones stored.
	if ([...(book.source?.parts.keys() ?? [])].some((part) => /(^|\/)xl\/externalLinks\//u.test(part)))
		throw new HelperFailure(
			'external_links',
			'The workbook takes values from other workbooks, which are not here to calculate with.',
		);
	calculate(book, request.now);
	return {
		data: await saveWorkbook(book, 'xlsx'),
		result: { pages: null, sheets: [], replaced_fonts: [], omitted: [], missing_characters: [], notes: [] },
	};
}
