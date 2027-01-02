/** Fault 8: older and OpenDocument files. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { convert, helperWithout, near, office, pages } from './support.mjs';

test('an .odt and an .rtf whose section ends in a table open, with its shading', async () => {
	for (const name of ['report.odt', 'report.rtf']) {
		const [page] = await pages(name);
		assert.ok(page.pixels.share(near(255, 204, 0)) > 0.002, name);
	}
});

test('an .odp and a .ppt have their table, shapes, chart and picture', async () => {
	for (const name of ['deck.odp', 'deck.ppt']) {
		const [table, slide] = await pages(name);
		assert.match(table.text, /Region.*4711/u);
		for (const [what, colour, share] of [
			['oval', [0, 160, 80], 0.05],
			['picture', [230, 0, 230], 0.05],
			['freeform', [0, 0, 200], 0.02],
		])
			assert.ok(slide.pixels.share(near(...colour)) > share, `${name}: ${what}`);
		// The freeform is a triangle: half of the box around it.
		assert.ok(slide.pixels.share(near(0, 0, 200)) < 0.04, name);
	}
});

test('a cell of a .ppt painted with a quarter of black is grey (fault 5: too dark)', async () => {
	const [{ pixels }] = await pages('tints.ppt');
	assert.ok(pixels.share(near(191, 191, 191)) > 0.4);
});

test('an .xls and an .ods have the pages, the footer and the chart of the .xlsx', async () => {
	const expected = await pages('book.xlsx');
	for (const name of ['book.xls', 'book.ods']) {
		const drawn = await pages(name);
		assert.equal(drawn.length, expected.length, name);
		for (const [index, page] of drawn.entries()) assert.match(page.text, new RegExp(`Page ${index + 1} of 2`, 'u'));
		assert.match(drawn[0].text, /Sales by region.*North.*South.*East/u);
	}
});

test('without patch 08 they are refused or incomplete', async () => {
	const helper = await helperWithout('08');
	for (const name of ['report.odt', 'report.rtf', 'deck.odp']) assert.equal(convert(name, { helper }).ok, false, name);
	const [slide] = (await pages('deck.ppt', { helper })).slice(1);
	assert.ok(slide.pixels.share(near(0, 0, 200)) > 0.04);
	const [cell] = await pages('tints.ppt', { helper });
	assert.ok(cell.pixels.share(near(0, 0, 0)) > 0.4);
	for (const name of ['book.xls', 'book.ods']) assert.equal(convert(name, { helper }).pages, 1, name);
});

test('an .xls prints its print area alone, with the text box on it', async () => {
	const drawn = await pages('area.xls');
	assert.equal(drawn.length, 1);
	assert.match(drawn[0].text, /Inside 1.*Inside 5.*Text in a box/u);
	assert.doesNotMatch(drawn[0].text, /Outside/u);
	assert.deepEqual(drawn.answer.omitted, []);
	const without = await pages('area.xls', { helper: await helperWithout('14') });
	assert.match(without.map(({ text }) => text).join(' '), /Outside/u);
	assert.doesNotMatch(without[0].text, /Text in a box/u);
});

test('an .xls of a newer Excel has the text boxes and the display units of its chart', async () => {
	const at = ([{ items }], text) => items.find(({ str }) => str.trim() === text).transform;
	const chart = office('road-mileage-chart.xls');
	const drawn = await pages(chart);
	// Places of Excel's own PDF of the workbook.
	assert.ok(Math.abs(at(drawn, 'Lane Miles')[4] - 507) < 5);
	assert.ok(Math.abs(at(drawn, 'Trillions')[4] - 688) < 5);
	const turned = ([{ items }]) => items.find(({ str }) => str === '1900').transform[1];
	assert.ok(turned(drawn) > 4);
	const without = await pages(chart, { helper: await helperWithout('25') });
	assert.equal(turned(without), 0);
	assert.ok(Math.abs(at(without, 'Lane Miles')[4] - 507) > 50);
});
