/** Fault 4: text that shrinks to fit. Fault 5: sizes in a table cell. Fault 7: glow. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { helperWithout, near, pages } from './support.mjs';

const sizes = (page) =>
	new Map(page.items.map(({ str, transform }) => [str.trim(), Math.hypot(transform[2], transform[3])]));

test('a title in a box its line does not fit stays readable', async () => {
	const [page] = await pages('fitted.pptx');
	assert.ok(sizes(page).get('Quarterly results') >= 9.9);
});

test('without patch 04 it shrinks to nothing', async () => {
	const [page] = await pages('fitted.pptx', { helper: await helperWithout('04') });
	assert.ok(!(sizes(page).get('Quarterly results') >= 5));
});

test('every size and colour in a table cell is drawn as it is', async () => {
	const page = (await pages('fitted.pptx'))[1];
	const found = sizes(page);
	assert.deepEqual(
		['Big', 'small', 'mid'].map((word) => Math.round(found.get(word))),
		[32, 8, 16],
	);
	for (const [name, colour] of Object.entries({ Big: [0, 0, 200], small: [0, 160, 80], mid: [200, 0, 0] }))
		assert.ok(page.pixels.share(near(...colour, 40)) > 0, name);
});

test('without patch 05 the cell has one size', async () => {
	const page = (await pages('fitted.pptx', { helper: await helperWithout('05') }))[1];
	assert.equal(new Set([...sizes(page).entries()].filter(([text]) => /Big|small|mid/u.test(text)).map(([, size]) => size)).size, 1);
});

test('shapes and pictures glow (fault 7, which 3.8.1 has fixed: no patch)', async () => {
	const [{ pixels }] = await pages('glow.pptx');
	// Beside the white square on the left and the white picture on the right, both a fifth down.
	for (const x of [0.32, 0.82]) {
		const [red, green, blue] = pixels.at(x, 0.4);
		assert.ok(red > 200 && green < 230 && blue < 230, `no glow at ${x}: ${[red, green, blue]}`);
	}
});
