/** Fault 9: slicers and timelines. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { convert, helperWithout, pages } from './support.mjs';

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
