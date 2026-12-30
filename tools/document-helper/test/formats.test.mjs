/** Every format CLIO opens becomes a PDF with the pages and the words of the file. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { pages } from './support.mjs';

const REPORT = [/Quarterly report.*Region.*Sales.*North.*4711/u, /Second page/u];
const BOOK = [/Region.*Sales.*North.*3.*Total.*10.*Mean.*3\.33.*Best.*South/u, /Second page/u];
const DECK = [/Quarterly slides.*Region.*Sales.*North.*4711/u, /Visits/u];
const CASES = {
	'report.docx': REPORT,
	'report.doc': REPORT,
	'report.rtf': REPORT,
	'report.odt': REPORT,
	'book.xlsx': BOOK,
	'book.xls': BOOK,
	'book.ods': BOOK,
	'book.csv': [/Region.*Sales.*North.*3.*South.*5/u],
	'deck.pptx': DECK,
	'deck.ppt': DECK,
	'deck.odp': DECK,
};

for (const [name, expected] of Object.entries(CASES))
	test(`${name} becomes ${expected.length} page(s) with its text`, async () => {
		const drawn = await pages(name);
		assert.equal(drawn.length, expected.length);
		assert.equal(drawn.answer.pages, expected.length);
		for (const [index, words] of expected.entries()) assert.match(drawn[index].text, words);
		assert.deepEqual(drawn.answer.omitted, []);
		assert.deepEqual(drawn.answer.missing_characters, []);
	});
