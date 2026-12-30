/** Fault 1: a character no font has. Fault 2: font collections. */
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { FONTS, convert, folder, helperWithout, pages } from './support.mjs';

test('a character no font has leaves the text around it in place and is named', async () => {
	const expected = {
		'characters.pptx': /Title \? here.*Cell \? one.*Cell two/u,
		'characters.xlsx': /Sales \?.*Chart \? title/u,
		'characters.docx': /Words \? around/u,
	};
	for (const [name, words] of Object.entries(expected)) {
		const [page, ...others] = await pages(name).then((drawn) => {
			assert.ok(drawn.answer.missing_characters.includes('汉'), name);
			return drawn;
		});
		assert.equal(others.length, 0);
		assert.match(page.text, words);
	}
});

test('without patch 01 the drawing around such a character is lost', async () => {
	const helper = await helperWithout('01');
	const answer = convert('characters.pptx', { helper });
	const text = answer.ok ? (await pages('characters.pptx', { helper }))[0].text : '';
	assert.doesNotMatch(text, /Cell two/u);
});

test('the wanted font of a collection is drawn with', async () => {
	const collection = join(folder(), 'pair.ttc');
	writeFileSync(collection, collectionOf([FONTS[0].path, FONTS[1].path]));
	const width = async (path, face) => {
		const [page] = await pages('report.docx', {
			fonts: [{ family: 'Liberation Sans', path, bold: false, italic: false, face }],
		});
		return page.items.find(({ str }) => str.startsWith('Quarterly')).width;
	};
	assert.equal(await width(collection, 0), await width(FONTS[0].path, 0));
	assert.equal(await width(collection, 1), await width(FONTS[1].path, 0));
	assert.notEqual(await width(collection, 0), await width(collection, 1));
});

/** A TrueType collection of whole font files, each table's offset moved to its new place. */
function collectionOf(files) {
	const fonts = files.map((path) => readFileSync(path));
	const header = Buffer.alloc(12 + 4 * fonts.length);
	header.write('ttcf', 0, 'latin1');
	header.writeUInt32BE(0x00010000, 4);
	header.writeUInt32BE(fonts.length, 8);
	let at = header.length;
	const placed = fonts.map((font, index) => {
		header.writeUInt32BE(at, 12 + 4 * index);
		const copy = Buffer.concat([font, Buffer.alloc(-font.length & 3)]);
		for (let table = 0; table < copy.readUInt16BE(4); table++) {
			const offset = 12 + 16 * table + 8;
			copy.writeUInt32BE(copy.readUInt32BE(offset) + at, offset);
		}
		at += copy.length;
		return copy;
	});
	return Buffer.concat([header, ...placed]);
}
