/** What a `.doc`, `.xls` or `.ppt` has, counted as `losses.mjs` compares it with the modern file. */
import { DocDocument } from '@christophervr/ole2/doc-document';
import { PptDocument } from '@christophervr/ole2/ppt-document';
import { XlsDocument } from '@christophervr/ole2/xls-document';

export function binaryDocument(bytes) {
	const document = new DocDocument(bytes.slice());
	return {
		comment_ranges: document.comments.filter(({ cpStart, cpEnd }) => cpEnd > cpStart).length,
		form_fields: document.formFields.length,
		protection: document.formsOnly ? 1 : 0,
		macros: document.vba.exists ? 1 : 0,
	};
}

/** How many names a person gave to styles that cells use. */
function usedStyles(book) {
	const stream = book.getStream('Workbook') ?? book.getStream('Book');
	if (!stream) return 0;
	const view = new DataView(stream.buffer, stream.byteOffset, stream.byteLength);
	const { xfs } = book.workbook;
	const used = new Set(book.sheets.flatMap(({ snapshot }) => snapshot.cells.map(({ xf }) => xfs[xf]?.parent)));
	let found = 0;
	for (let at = 0; at + 6 <= stream.length; at += 4 + view.getUint16(at + 2, true)) {
		// A STYLE record: the index of its format, whose highest bit says that Excel named it.
		if (view.getUint16(at, true) !== 0x0293) continue;
		const index = view.getUint16(at + 4, true);
		if (!(index & 0x8000) && used.has(index & 0x0fff)) found++;
	}
	return found;
}

export function binaryWorkbook(bytes) {
	const book = new XlsDocument(bytes.slice());
	const sheets = book.sheets.filter(({ kind }) => kind === 'worksheet');
	return {
		sheets: sheets.map((sheet) => {
			const { cells } = sheet.snapshot;
			const rules = sheet.dataValidations;
			return {
				place: sheet.name,
				boxes: sheet.shapes.map(({ text }) => text ?? ''),
				labels: sheet.charts.flatMap(({ shapes }) => shapes.map(({ text }) => text ?? '')),
				conditional_formats: sheet.conditionalFormats.length,
				drop_down_lists: rules.filter(({ type }) => type === 'list').length,
				input_rules: rules.filter(({ type }) => type !== 'list' && type !== 'any').length,
				filters: sheet.autoFilter ? 1 : 0,
				mixed_cell_text: cells.filter(({ richText }) => richText?.length).length,
				controls: sheet.controls.length,
				formulas: cells.filter(({ formula, formulaUndecoded }) => formula !== undefined || formulaUndecoded).length,
			};
		}),
		named_styles: usedStyles(book),
		skipped_sheets: book.sheets.filter(({ kind }) => kind !== 'worksheet' && kind !== 'vba').length,
		macros: book.vba.exists ? 1 : 0,
	};
}

/** The words of a slide's notes, without its number, date and header. */
const noted = (slide) => slide.notes?.texts.some(({ role, text }) => role === 'body' && text.trim()) ?? false;

export function binaryDeck(bytes) {
	const deck = new PptDocument(bytes.slice());
	return {
		slides: deck.slides.map((slide, index) => ({
			place: index + 1,
			speaker_notes: noted(slide) ? 1 : 0,
			transitions: slide.transition.effect === 'none' ? 0 : 1,
			animations: slide.animations.length ? 1 : 0,
		})),
		macros: deck.vba.exists ? 1 : 0,
	};
}
