/** Recalculation keeps a workbook and gives its formulas their values. */
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import JSZip from 'jszip';
import { NOW, file, folder, run } from './support.mjs';

const recalculate = (source) =>
	run({ action: 'recalculate', source, output_dir: folder(), now: NOW }).answer;
const open = (path) => JSZip.loadAsync(readFileSync(path));
const names = (zip, words) => Object.keys(zip.files).filter((name) => words.test(name)).sort();

test('formulas nothing has calculated get their values', async () => {
	const answer = recalculate(file('book.xlsx'));
	assert.equal(answer.ok, true, answer.message);
	const sheet = await (await open(answer.output)).file('xl/worksheets/sheet1.xml').async('string');
	const value = (cell) => new RegExp(`<c r="${cell}"[^>]*>.*?<v>([^<]*)</v>`, 'u').exec(sheet)?.[1];
	assert.equal(value('B6'), '10');
	assert.equal(value('B7'), '3.33');
	assert.equal(value('B8'), 'South');
	assert.match(sheet, /<f>SUM\(B2:B4\)<\/f>/u);
});

test('charts, slicers and macros are the ones of the workbook', async () => {
	for (const [name, parts] of [
		['book.xlsx', /xl\/(charts|drawings)\/[^/]+\.xml$/u],
		['charts.xlsx', /xl\/(charts|drawings)\/[^/]+\.xml$/u],
		['slicers.xlsx', /xl\/(slicers|slicerCaches|tables)\/[^/]+\.xml$/u],
		['macros.xlsm', /xl\/vbaProject\.bin$/u],
	]) {
		const answer = recalculate(file(name));
		assert.equal(answer.ok, true, `${name}: ${answer.message}`);
		const [before, after] = [await open(file(name)), await open(answer.output)];
		assert.ok(names(before, parts).length > 0, name);
		assert.deepEqual(names(after, parts), names(before, parts), name);
		for (const part of names(before, /charts\/chart|vbaProject\.bin$/u))
			assert.deepEqual(await after.file(part).async('uint8array'), await before.file(part).async('uint8array'), part);
		const types = await after.file('[Content_Types].xml').async('string');
		assert.equal(/macroEnabled/u.test(types), name.endsWith('.xlsm'), name);
	}
});

test('a workbook that takes values from others is refused', async () => {
	const zip = await open(file('book.xlsx'));
	zip.file(
		'xl/externalLinks/externalLink1.xml',
		'<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>',
	);
	const source = join(folder(), 'linked.xlsx');
	writeFileSync(source, await zip.generateAsync({ type: 'nodebuffer' }));
	assert.equal(recalculate(source).reason, 'external_links');
});
