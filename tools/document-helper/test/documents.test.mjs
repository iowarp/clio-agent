/** Fault 5, in Word: shading by a pattern. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { helperWithout, near, pages } from './support.mjs';

test('a cell shaded solid is black and one shaded with lines is grey', async () => {
	const [{ pixels }] = await pages('shading.docx');
	assert.deepEqual(pixels.at(0.3, 0.15), [127, 127, 127]);
	assert.deepEqual(pixels.at(0.7, 0.15), [0, 0, 0]);
});

test('without patch 05 both have the ground alone', async () => {
	const [{ pixels }] = await pages('shading.docx', { helper: await helperWithout('05') });
	assert.deepEqual([pixels.at(0.3, 0.15), pixels.at(0.7, 0.15)], [[255, 255, 255], [255, 255, 255]]);
});

test('a frame is shaded down to its own height', async () => {
	const BLUE = near(0, 0, 200);
	const share = async (helper) => (await pages('frames.docx', { helper }))[0].pixels.share(BLUE);
	// 200 by 300 points of a Letter page.
	assert.ok((await share()) > 0.1);
	assert.ok((await share(await helperWithout('19'))) < 0.02);
});

test('a line in Arial Black breaks where that font does, whatever draws it', async () => {
	const lines = async (helper) => {
		const [{ items }] = await pages('widths.docx', { helper });
		return new Set(items.filter(({ str }) => str.trim()).map(({ transform }) => Math.round(transform[5]))).size;
	};
	assert.equal(await lines(), 2);
	assert.equal(await lines(await helperWithout('20')), 1);
});
