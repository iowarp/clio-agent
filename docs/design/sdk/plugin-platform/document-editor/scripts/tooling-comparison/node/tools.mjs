/** The tool definitions of arm C, and the project's own of arm A. */
import { z } from 'zod';
import { docxTools, xlsxTools } from 'ooxml-core/automation';
import { registerAutomationTools } from 'ooxml-core/automation/node';
import { pptxTools } from 'ooxml-core/pptx/automation';

/** Arm A: every tool of the format, registered as the project's MCP server registers it. */
export function projectTools(format, rootDir) {
	const handlers = new Map();
	const tools = [];
	registerAutomationTools({ registerTool(name, config, handler) {
		const shape = z.object(config.inputSchema);
		const { $schema: _s, ...input_schema } = z.toJSONSchema(shape, { io: 'input' });
		tools.push({ name, description: config.description, input_schema });
		handlers.set(name, async (args) => {
			const parsed = shape.strict().safeParse(args);
			if (!parsed.success) return { error: `Invalid arguments: ${z.prettifyError(parsed.error)}` };
			const result = await handler(parsed.data);
			const text = result.content.map((c) => c.text).join('\n');
			return result.isError ? { error: text } : { text };
		});
	} }, { docx: docxTools, xlsx: xlsxTools, pptx: pptxTools }[format], { rootDir });
	return { tools, handlers };
}

const text = (description) => ({ type: 'string', description });
const number = (description) => ({ type: 'number', description });
const whole = (description) => ({ type: 'integer', description });
const flag = (description) => ({ type: 'boolean', ...(description && { description }) });
const list = (items, description) => ({ type: 'array', items, ...(description && { description }) });
const table = (description) => list(list({ type: ['string', 'number', 'boolean', 'null'] }), description);
const path = text('The file in the working folder');
const run = { type: 'object', properties: { text: { type: 'string' }, bold: flag(), italic: flag(), underline: flag(), color: { type: 'string' } }, required: ['text'], additionalProperties: false };
const editTool = (name, description, ops, properties) => ({
	name, description,
	input_schema: { type: 'object', properties: { path, edits: { type: 'array', minItems: 1, description: 'The edits, in order', items: { type: 'object', properties: { op: { type: 'string', enum: ops }, ...properties }, required: ['op'], additionalProperties: false } } }, required: ['path', 'edits'], additionalProperties: false },
});

const docx = editTool('docx_edit', `Changes a Word document in place: one call, one save, any number of edits. Names of blocks (p3, t9, and cells t9.r2.c3) are those of document_read, and all of them mean the document as it was before the call. An edit that is refused does not stop the others; the answer says for each whether it was done and how the words stand now.
- replace_words {find, with, at?, all?}: exact words, wherever they stand in the block, keeping their look. Without at, the whole document.
- set_text {at, text | runs | content}: new text in the look of the old; runs for mixed bold and plain; content replaces the block.
- insert {after | before, content}: paragraphs, headings, lists, tables and pictures, in the document's own styles.
- delete {at, to?}, move {at, to?, after | before}: a block, or all from at to to.
- table {at, add_rows, row? | remove_row | add_column}: rows after row; a column at the right, one text per row.
- format {at, find?, bold, italic, underline, size, color, font, style, align}: a block, or only the words of find.`,
['replace_words', 'set_text', 'insert', 'delete', 'move', 'table', 'format'], {
	at: text('The block or cell'), to: text('The last block of a range'), after: text('Put it after this block'), before: text('Put it before this block'),
	find: text('Exact words'), with: text('The words in their place'), all: flag('Every place, when there are several'), text: text('The new text'), runs: list(run),
	content: list({ type: 'object', properties: {
		type: { type: 'string', enum: ['paragraph', 'heading', 'list', 'table', 'picture'] }, text: { type: 'string' }, runs: list(run), level: whole('Of a heading, from 1'), items: list({ type: 'string' }, 'Of a list'), ordered: flag('Numbered'),
		rows: table('Of a table; the first is the header'), like: text('A block to take the look from; a table takes that of the first table'), style: text('A paragraph style of the document'), path: text('Of a PNG or JPEG in the working folder'), width_cm: number('Of a picture; by default as wide as the text'), alt: text('What the picture shows'),
	}, required: ['type'], additionalProperties: false }),
	add_rows: table(), row: whole('From 1'), remove_row: whole('From 1'), add_column: list({ type: ['string', 'number'] }),
	bold: flag(), italic: flag(), underline: flag(), size: number('In points'), color: text('RRGGBB'), font: { type: 'string' }, style: text('A paragraph style of the document'), align: { type: 'string', enum: ['left', 'center', 'right', 'justify'] },
});

const xlsx = editTool('xlsx_edit', `Changes an Excel workbook in place: one call, one save, any number of edits, in order, each on what the ones before it left. All or nothing: if one is refused nothing is saved, and the answer says which and why. Formulas are calculated. Sheets go by name.
- set_cells {sheet, at, rows}: values and formulas (=...) from the cell at, row by row.
- fill_formula {sheet, range, formula}: the formula of the first cell, filled over the range as Excel does, with each cell's look kept.
- replace_words {find, with, sheet?, all?}: in the text of cells.
- clear {sheet, range}, merge {sheet, range}, freeze {sheet, at}.
- insert_rows, delete_rows {sheet, row, count?}; insert_columns, delete_columns {sheet, column, count?}: before that row or column.
- format {sheet, range, like?, number_format, bold, italic, size, color, fill, align, width}: like copies the look of another range first.
- add_sheet {name, position?}, rename_sheet {sheet, name}, move_sheet {sheet, position}, delete_sheet {sheet}. Formulas follow a new name.`,
['set_cells', 'fill_formula', 'replace_words', 'clear', 'merge', 'freeze', 'insert_rows', 'delete_rows', 'insert_columns', 'delete_columns', 'format', 'add_sheet', 'rename_sheet', 'move_sheet', 'delete_sheet'], {
	sheet: { type: 'string' }, at: text('A cell, as B15'), range: text('As B15:D20'), rows: table(), formula: { type: 'string' }, find: text('Exact words'), with: text('The words in their place'), all: flag('Every cell, when there are several'),
	row: whole('From 1'), column: text('A letter'), count: whole('By default 1'), like: text("A range, as H12:H66 or 'Other sheet'!A1:B9"), number_format: text('As 0.0%'), bold: flag(), italic: flag(), size: number('In points'), color: text('RRGGBB'), fill: text('RRGGBB'), align: { type: 'string', enum: ['left', 'center', 'right'] }, width: number('Of the columns, in characters'),
	name: text('Of the sheet'), position: whole('From 1'),
});

const pptx = editTool('pptx_edit', `Changes a PowerPoint deck in place: one call, one save, any number of edits, in order. Names of slides (s3) and shapes (s3.e2) are those of document_read and stay the same within the call; as gives a name to what an edit adds, and the shapes of a copied slide are NAME.e1, NAME.e2 and so on, as in its source. Places and sizes are in pixels of the slide. An edit that is refused does not stop the others; the answer says for each whether it was done.
- replace_words {find, with, at?, all?}: exact words in a shape, a slide or the deck, tables included, keeping their look.
- set_text {at, text}: new text in the look of the old, one paragraph per line.
- cells {at, cells}: text of table cells. chart_data {at, series}: new values of named series.
- add_text {slide, text, like | x, y, width, height, size, color, bold, font}: like copies another text box, with its place unless given.
- add_picture {slide, path, x, y, width, height, alt}: fitted into the box in its own proportions. add_table {slide, rows, x, y, width, height, like?}. add_chart {slide, chart, categories, series, x, y, width, height, title?}.
- place {at, x, y, width, height}, format {at, size, color, bold, italic, font}, delete {at}: a shape.
- slide_copy {at, after?, as?}, slide_add {after?, layout?, as?}, slide_move {at, after}, slide_delete {at}: after is a slide or start. notes {at, text}.`,
['replace_words', 'set_text', 'cells', 'chart_data', 'add_text', 'add_picture', 'add_table', 'add_chart', 'place', 'format', 'delete', 'slide_copy', 'slide_add', 'slide_move', 'slide_delete', 'notes'], {
	at: text('The slide or shape'), slide: text('The slide to add to'), after: text('A slide, or start'), as: text('A name for what is added'), find: text('Exact words'), with: text('The words in their place'), all: flag('Every place, when there are several'), text: { type: 'string' },
	cells: list({ type: 'object', properties: { row: whole('From 1'), column: whole('From 1'), text: { type: 'string' } }, required: ['row', 'column', 'text'], additionalProperties: false }),
	x: { type: 'number' }, y: { type: 'number' }, width: { type: 'number' }, height: { type: 'number' }, like: text('A shape to take the look from'), size: number('In points'), color: text('RRGGBB'), bold: flag(), italic: flag(), font: { type: 'string' },
	path: text('Of a PNG or JPEG in the working folder'), alt: text('What the picture shows'), rows: table(), layout: text('Of the deck; by default that of the slide before'), background: text('RRGGBB'),
	chart: { type: 'string', enum: ['bar', 'line', 'pie', 'scatter', 'area', 'doughnut'] }, title: { type: 'string' }, categories: list({ type: 'string' }), series: list({ type: 'object', properties: { name: { type: 'string' }, values: list({ type: 'number' }), color: { type: 'string' } }, required: ['name', 'values'], additionalProperties: false }),
});

const PART = { docx: 'a heading (that section whole), a table or a paragraph, as p8', xlsx: "a sheet, or a range with the looks of its cells, as 'Sheet 1'!A1:H20", pptx: 'a slide whole, as s3' };
const GIVES = { docx: 'blocks with their names, styles and words', xlsx: 'sheets with their used ranges, values and formulas', pptx: 'slides with their shapes, places, words, tables, charts and notes' };
const OBJECTS = {
	docx: '`model` (blocks of type paragraph with runs, or table with rows of cells; sections; styles) and `media`',
	xlsx: '`workbook` (sheets, their rows as maps of cells) and `session` (setCellInput, applyStyle, setColumnWidth, insertRows, createTable, addConditionalFormat and the like, with indexes from 0)',
	pptx: '`deck` (slides, their elements with x, y, width, height, text, textSegments) and `tools` (functions of ({pptxData: deck}, params), as tools.applyLayout)',
};
export function batchTools(format) {
	return [
		{ name: 'document_read', description: `Reads a file as ${GIVES[format]}. With part, only ${PART[format]}.`, input_schema: { type: 'object', properties: { path, part: text('What to read whole') }, required: ['path'], additionalProperties: false } },
		{ docx, xlsx, pptx }[format],
		{ name: 'script', description: `For what ${format}_edit cannot say: runs JavaScript (the body of an async function) on the open file's object model in the ooxml-core library, then saves the file. It has ${OBJECTS[format]}, and \`core\`, the library's module for the format. What it returns or logs comes back. If it throws, nothing is saved.`, input_schema: { type: 'object', properties: { path, code: { type: 'string' } }, required: ['path', 'code'], additionalProperties: false } },
	];
}
