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
	const engine = createCalcEngine(book, { now: () => request.now, random: fixedRandom() });
	engine.recalculateAll();
	return {
		data: await saveWorkbook(book, 'xlsx'),
		result: { pages: null, replaced_fonts: [], omitted: [], missing_characters: [], notes: [] },
	};
}
