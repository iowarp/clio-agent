/** Fault 9: slicers and timelines. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { convert, helperWithout, near, pages } from './support.mjs';

test('slicers and timelines saved by Excel are drawn', async () => {
	const slicers = await pages('slicers.xlsx');
	assert.deepEqual(slicers.answer.omitted, []);
	// The filter hides Veg in the table, so only the slicer has the word.
	assert.match(slicers.map(({ text }) => text).join(' '), /Fruit.*Nuts.*Veg/u);
	const timeline = await pages('timeline.xlsx');
	assert.deepEqual(timeline.answer.omitted, []);
	assert.match(timeline[0].text, /Feb 2025 - Apr 2025.*Feb Mar Apr/u);
});

test('without patch 09 they are left out', async () => {
	const helper = await helperWithout('09');
	assert.deepEqual(convert('slicers.xlsx', { helper }).omitted.map(({ kind }) => kind), ['slicer']);
	assert.deepEqual(convert('timeline.xlsx', { helper }).omitted.map(({ kind }) => kind), ['timeline']);
});

const at = ({ items }, text) => items.find(({ str }) => str.startsWith(text)).transform[4];

test('columns are as wide as in Arial 6 for a Normal font Windows lacks, and a title is whole', async () => {
	const [page] = await pages('columns.xlsx');
	// Thirty characters of 28 units and the margin: 3.4 points each.
	const width = at(page, 'Right') - at(page, 'Left');
	assert.ok(width > 95 && width < 106, `${width}`);
	assert.match(page.text, /Across all three of these columns, from its first letter/u);
	// It starts in the sheet's own margin, not to the left of it.
	assert.ok(at(page, 'Across') > at(page, 'Left'));
});

test('without patch 12 the columns have the width of a standard font', async () => {
	const [page] = await pages('columns.xlsx', { helper: await helperWithout('12') });
	assert.ok(at(page, 'Right') - at(page, 'Left') > 115);
});

test('a picture on a hidden column is not printed', async () => {
	const lime = near(0, 255, 0);
	const [page] = await pages('hidden.xlsx');
	assert.ok(page.pixels.share(near(255, 0, 0)) > 0.004);
	assert.equal(page.pixels.share(lime), 0);
	const [without] = await pages('hidden.xlsx', { helper: await helperWithout('28') });
	assert.ok(without.pixels.share(lime) > 0);
});
