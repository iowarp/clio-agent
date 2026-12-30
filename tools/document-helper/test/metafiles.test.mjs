/** Fault 3: transparent parts of Windows metafiles. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { helperWithout, near, pages } from './support.mjs';

const YELLOW = near(255, 255, 153);
const BLACK = near(0, 0, 0, 40);

test('a metafile shows the page through its transparent parts, however it records them', async () => {
	const drawn = await pages('metafiles.pptx');
	assert.equal(drawn.length, 8);
	for (const [index, { pixels }] of drawn.entries()) {
		// Each slide is yellow with one red disc in the middle of a transparent picture.
		assert.ok(pixels.share(near(200, 40, 40, 30)) > 0.05, `slide ${index + 1} has no disc`);
		assert.ok(pixels.share(BLACK) < 0.002, `slide ${index + 1} is black`);
		assert.ok(pixels.share(YELLOW) > 0.7, `slide ${index + 1} is not yellow`);
	}
});

test('without patch 03 those parts are black', async () => {
	const drawn = await pages('metafiles.pptx', { helper: await helperWithout('03') });
	assert.ok(drawn.some(({ pixels }) => pixels.share(BLACK) > 0.05));
});
