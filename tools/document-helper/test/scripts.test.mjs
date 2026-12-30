/** Patches 10, 11 and 17: letters that join, the fonts of a script, and full-width punctuation. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { FONTS, file, helperWithout, pages } from './support.mjs';

/** Boxes for letters: full-width marks, and Arabic ones that only shaping joins (`layouts.py`). */
const fonts = [...FONTS, { family: 'Shape Test', path: file('shapes.ttf'), bold: false, italic: false }];
const draw = async (helper) => (await pages('scripts.docx', { fonts, helper }))[0];

/** How often ink starts from left to right in a band of the page, given in points. */
function strokes({ width, data }, top, bottom) {
	let count = 0;
	let before = false;
	for (let x = 0; x < width; x++) {
		let ink = false;
		for (let y = top; y < bottom; y++) ink ||= data[4 * (y * width + x)] < 128;
		if (ink && !before) count++;
		before = ink;
	}
	return count;
}
/** The sizes of the words in Arabic and Devanagari, down the page. */
const sizes = ({ items }) =>
	items.filter(({ str }) => /محد|\u0915/u.test(str)).map(({ transform }) => Math.round(Math.hypot(transform[2], transform[3])));
/** The strokes of the first line, which is the Arabic word. */
const joints = ({ pixels }) => strokes(pixels, 72, 118);
const japanese = ({ items }) =>
	new Set(items.filter(({ str }) => /[あい]/u.test(str)).map(({ transform }) => Math.round(transform[5]))).size;

test('the letters of an Arabic word join, and are copied in the order they are read', async () => {
	const page = await draw();
	assert.equal(joints(page), 1);
	assert.match(page.items.map(({ str }) => str).join(''), /محد/u);
});

test('without patch 10 they stand apart', async () => {
	assert.equal(joints(await draw(await helperWithout('10'))), 3);
});

test('only a run marked as complex script takes the complex-script size', async () => {
	assert.deepEqual(sizes(await draw()), [40, 24, 8]);
	assert.deepEqual(sizes(await draw(await helperWithout('11'))), [40, 24, 24]);
});

test('two marks in a row give up half a square, so eleven squares fit in ten and a half', async () => {
	assert.equal(japanese(await draw()), 1);
	assert.equal(japanese(await draw(await helperWithout('17'))), 2);
});
