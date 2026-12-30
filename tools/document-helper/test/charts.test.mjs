/** Fault 6: what a chart leaves to its defaults. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { helperWithout, near, pages } from './support.mjs';

const count = (text, words) => text.split(words).length - 1;

test('a chart on a slide has its titles, its markers and its pattern', async () => {
	const [{ text, pixels }] = await pages('charts.pptx');
	// The title of a chart is that of its one series; the line chart's legend names it once more.
	assert.ok(count(text, 'Visitors') >= 3, text);
	assert.equal(count(text, 'Across title'), 2);
	assert.equal(count(text, 'Upward title'), 2);
	assert.ok(pixels.share(near(0, 0, 0, 30)) < 0.02);
	assert.ok(pixels.share((r, g, b) => g > r + 40 && g > b + 40) > 0.02, 'the bars are not green');
});

test('a worksheet chart has its axis titles and the title of its one series', async () => {
	const [{ text }] = await pages('charts.xlsx');
	assert.equal(count(text, 'Across title'), 1);
	assert.equal(count(text, 'Upward title'), 1);
	// The header cell, the first chart's legend, and the second chart's title and legend.
	assert.equal(count(text, 'Visitors'), 4);
});

test('without patch 06 the titles are missing', async () => {
	const helper = await helperWithout('06');
	const [slide] = await pages('charts.pptx', { helper });
	const [sheet] = await pages('charts.xlsx', { helper });
	assert.ok(count(slide.text, 'Across title') < 2 || count(slide.text, 'Visitors') < 3);
	assert.ok(count(sheet.text, 'Visitors') < 4);
});
