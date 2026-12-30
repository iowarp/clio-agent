/** Fault 5, in Word: shading by a pattern. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { helperWithout, pages } from './support.mjs';

test('a cell shaded solid is black and one shaded with lines is grey', async () => {
	const [{ pixels }] = await pages('shading.docx');
	assert.deepEqual(pixels.at(0.3, 0.15), [127, 127, 127]);
	assert.deepEqual(pixels.at(0.7, 0.15), [0, 0, 0]);
});

test('without patch 05 both have the ground alone', async () => {
	const [{ pixels }] = await pages('shading.docx', { helper: await helperWithout('05') });
	assert.deepEqual([pixels.at(0.3, 0.15), pixels.at(0.7, 0.15)], [[255, 255, 255], [255, 255, 255]]);
});
