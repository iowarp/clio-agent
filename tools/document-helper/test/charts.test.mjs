/** Fault 6: what a chart leaves to its defaults. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { helperWithout, near, office, pages } from './support.mjs';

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

test('an axis from zero has round steps, in the units it names', async () => {
	const [{ text }] = await pages('axis.xlsx');
	assert.match(text, /0\.0.*1\.0.*2\.0.*6\.0.*7\.0/u);
	assert.match(text, /Millions/u);
	const [without] = await pages('axis.xlsx', { helper: await helperWithout('13') });
	assert.doesNotMatch(without.text, /Millions/u);
	assert.doesNotMatch(without.text, /[ ^]7\.0/u);
});

/** Where a text of a chart saved by Excel is: `[x, y, across]`, `across` being 0 for a turned one. */
const place = ({ items }, text) => {
	const { transform } = items.find(({ str }) => str.trim() === text);
	return [transform[4], transform[5], transform[0]];
};

test('a value axis has its line and its marks', async () => {
	const red = ([{ pixels }]) => pixels.share(near(255, 0, 0));
	const drawn = red(await pages('marks.xlsx'));
	// The line alone is 3 points of a Letter page wide and 150 high.
	assert.ok(drawn > 0.0005, String(drawn));
	assert.equal(red(await pages('marks.xlsx', { helper: await helperWithout('22') })), 0);
});

test("a line without a colour has the one of the theme's line style", async () => {
	// Excel prints accent 1 (4F81BD) as 4A7EBB.
	const line = ([{ pixels }]) => pixels.share(near(0x4a, 0x7e, 0xbb, 1));
	assert.ok(line(await pages('marks.xlsx')) > 0.0001);
	assert.equal(line(await pages('marks.xlsx', { helper: await helperWithout('23') })), 0);
});

test('a label moved by hand is where Excel prints it', async () => {
	// Of Excel's own PDF of the workbook.
	const [x, y] = [210, 371];
	const off = ([page]) => {
		const at = place(page, '111.0 Gal');
		return Math.hypot(at[0] - x, at[1] - y);
	};
	assert.ok(off(await pages(office('fuel-gallons-chart.xlsx'))) < 4);
	assert.ok(off(await pages(office('fuel-gallons-chart.xlsx'), { helper: await helperWithout('24') })) > 10);
});

test('a trendline has its equation in its own colour, with raised exponents', async () => {
	const [, { text, pixels }] = await pages('talk.pptx');
	assert.match(text, /y = 1x 2 \+ 0x \+ 2 R² = 1/u);
	assert.ok(pixels.share(near(255, 0, 0)) > 0.0001);
	const [, without] = await pages('talk.pptx', { helper: await helperWithout('29') });
	assert.match(without.text, /x\^2/u);
});
