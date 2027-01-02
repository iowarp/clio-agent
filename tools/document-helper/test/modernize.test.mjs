/** An old file as a modern one, what is said to be missing from it, and its tracked changes. */
import assert from 'node:assert/strict';
import { copyFileSync, readFileSync, writeFileSync } from 'node:fs';
import { extname, join } from 'node:path';
import { test } from 'node:test';
import { XlsDocument } from '@christophervr/ole2/xls-document';
import { unzipSync, strFromU8 } from 'fflate';
import { NOW, file, folder, helperWithout, office, pages, run } from './support.mjs';

const modernize = (source, { helper } = {}) =>
	run({ action: 'modernize', source, output_dir: folder(), now: NOW }, { helper }).answer;
const parts = (path) =>
	Object.fromEntries(Object.entries(unzipSync(readFileSync(path))).map(([name, data]) => [name, strFromU8(data)]));
const said = (answer) => answer.not_carried_over.map(({ kind, count, places }) => [kind, count, ...places]);
const words = (drawn) => drawn.map(({ text }) => text).join(' ');

test('each old format becomes a modern file, with what this file lost and where', async () => {
	for (const [name, modern, lost] of [
		['everything.doc', '.docx', [['tracked_changes', 2], ['comment_ranges', 1], ['form_fields', 1]]],
		['everything.rtf', '.docx', [['form_fields', 1]]],
		['everything.odt', '.docx', [['tracked_changes', 2], ['form_fields', 1], ['contents_lists', 1]]],
		[
			'everything.xls',
			'.xlsx',
			[
				['conditional_formats', 1, 'Data'],
				['drop_down_lists', 1, 'Data'],
				['filters', 1, 'Data'],
				['mixed_cell_text', 1, 'Data'],
				['named_styles', 1],
			],
		],
		['everything.ods', '.xlsx', [['named_styles', 1]]],
		['everything.ppt', '.pptx', [['speaker_notes', 1, '1'], ['transitions', 1, '2']]],
		[
			'everything.odp',
			'.pptx',
			[
				['speaker_notes', 1, '1'],
				['transitions', 1, '2'],
				['links', 1, '2'],
				['title_boxes', 3, '1', '2'],
				['document_properties', 1],
			],
		],
	]) {
		const before = readFileSync(file(name));
		const answer = modernize(file(name));
		assert.equal(answer.ok, true, `${name}: ${answer.message}`);
		assert.equal(extname(answer.output), modern);
		assert.deepEqual(said(answer), lost, name);
		assert.deepEqual(readFileSync(file(name)), before, name);
		// The same words on as many pages as the old file's own.
		const [old, made] = [await pages(name), await pages(answer.output)];
		assert.equal(made.length, old.length, name);
		assert.equal(words(made), words(old), name);
		if (modern === '.docx' || name.endsWith('.ppt')) {
			const properties = parts(answer.output)['docProps/core.xml'];
			assert.match(properties, /<dc:title>Everything<.*<dc:creator>Ana</su, name);
		}
	}
});

test('nothing is said of a file that lost nothing, and a template is the document it is', () => {
	for (const [name, template] of [['book.xls', '.xlt'], ['book.ods', ''], ['deck.ppt', '.pps'], ['report.odt', ''], ['report.doc', '.dot']]) {
		const source = template ? join(folder(), `old${template}`) : file(name);
		if (template) copyFileSync(file(name), source);
		assert.deepEqual(modernize(source).not_carried_over, [], name);
	}
	assert.equal(modernize(file('password.xls')).reason, 'password_protected');
	assert.equal(modernize(file('password.ppt')).reason, 'password_protected');
	assert.equal(modernize(file('report.docx')).reason, 'unsupported_format');
});

test('words a .doc had deleted are in neither its pages nor its copy, and the pages say so', async () => {
	const drawn = await pages('everything.doc');
	assert.match(words(drawn), /INSERTED/u);
	assert.doesNotMatch(words(drawn), /DELETED/u);
	assert.deepEqual(drawn.answer.omitted.map(({ kind, reason }) => [kind, reason.slice(0, 33)]), [
		['tracked_changes', '2 tracked changes were accepted: '],
	]);
	const document = parts(modernize(file('everything.doc')).output)['word/document.xml'];
	assert.match(document, /INSERTED/u);
	assert.doesNotMatch(document, /DELETED/u);
	// A file the reader of tracked changes refuses is drawn all the same, and says that much.
	assert.equal((await pages('refused.doc')).answer.omitted[0].kind, 'tracked_changes_unchecked');
	assert.deepEqual(said(modernize(file('refused.doc'))), [['tracked_changes_unchecked', 1]]);
});

test('macros an .xls can keep are in an .xlsm', () => {
	const book = new XlsDocument(new Uint8Array(readFileSync(file('book.xls'))));
	book.vba.create();
	book.vba.addModule({ name: 'Module1', code: 'Sub Hello()\r\nEnd Sub\r\n' });
	const source = join(folder(), 'macros.xls');
	writeFileSync(source, book.serialize());
	const answer = modernize(source);
	assert.equal(extname(answer.output), '.xlsm');
	assert.deepEqual(answer.not_carried_over, []);
});

test('the pictures and the text boxes of an .xls are in its copy', async () => {
	const pictures = office('public-roads.xls');
	const copy = modernize(pictures);
	assert.equal(Object.keys(parts(copy.output)).filter((name) => name.startsWith('xl/media/')).length, 2);
	// One box is from the records of Excel 97, the other from those newer versions write.
	const [old, newer] = [file('area.xls'), office('travel-density-chart.xls')];
	const drawing = (answer) => parts(answer.output)['xl/drawings/drawing1.xml'];
	assert.match(drawing(modernize(old)), /Text in a box/u);
	assert.match(drawing(modernize(newer)), /TRAVEL DENSITY/u);
	assert.ok(said(modernize(newer)).some(([kind]) => kind === 'chart_labels'));

	const helper = await helperWithout('36');
	assert.match(modernize(pictures, { helper }).message, /missing image/u);
	assert.deepEqual(said(modernize(old, { helper })), [['text_boxes', 1, 'Sheet']]);
	assert.ok(said(modernize(newer, { helper })).some(([kind]) => kind === 'text_boxes'));
});
