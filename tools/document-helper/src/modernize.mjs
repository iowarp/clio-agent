/**
 * An old file as a new one in today's format: a `.docx`, an `.xlsx` or a `.pptx`, with what was not
 * carried over.
 *
 * The library also writes the old formats. Nothing here asks it to: `saveDocx` and `'xlsx'` name the
 * modern one, where its plain `save` would write the format the file came in.
 */
import { loadDocument } from 'ooxml-core/docx/load';
import { PptxHandler } from 'ooxml-core/pptx';
import { loadWorkbook, saveWorkbook } from 'ooxml-core/xlsx/load';
import { failureOf } from './failure.mjs';
import { Package, lostBetween, loss } from './losses.mjs';
import { describedAs } from './properties.mjs';
import { acceptTrackedChanges } from './tracked.mjs';

async function text(bytes, request) {
	const loaded = await loadDocument(bytes);
	const properties = { ...describedAs(bytes, request.extension), ...loaded.model.properties };
	return loaded.saveDocx
		? loaded.saveDocx({ ...loaded.model, properties })
		: loaded.save({ ...loaded.model, properties });
}

async function workbook(bytes, request) {
	return saveWorkbook(await loadWorkbook(bytes, { fileName: request.name }), 'xlsx');
}

async function slides(bytes, request) {
	const handler = new PptxHandler();
	try {
		const deck = await handler.load(bytes.slice().buffer);
		// The library names itself as the author of a `.ppt` that says none.
		const coreProperties = { ...deck.coreProperties, creator: '', ...describedAs(bytes, request.extension) };
		return await handler.save(deck.slides, { coreProperties });
	} finally {
		handler.dispose();
	}
}

const WRITERS = { text, workbook, slides };

/** The modern file of `bytes`, and the part of the result that says what it lacks. */
export async function modernize(bytes, request) {
	const source = acceptTrackedChanges(bytes, request.extension);
	let data;
	try {
		data = await WRITERS[request.family](source.bytes, request);
	} catch (error) {
		throw failureOf(error, 'damaged_file');
	}
	const made = new Package(data);
	return {
		data,
		// A file with macros opens in Office only by the name of one.
		...(made.macros && { extension: request.family === 'text' ? '.docm' : '.xlsm' }),
		result: {
			pages: null,
			sheets: [],
			replaced_fonts: [],
			omitted: [],
			missing_characters: [],
			notes: [],
			not_carried_over: [
				...(source.kind ? [loss(source.kind, source.count)] : []),
				...lostBetween(source.bytes, made, request.extension),
			],
		},
	};
}
