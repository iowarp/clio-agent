/** What holds for every run: the same bytes, no network, typed failures. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import { copyFileSync, existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import JSZip from 'jszip';
import { FONTS, HELPER, NOW, convert, file, folder, run } from './support.mjs';

const hash = (path) => createHash('sha256').update(readFileSync(path)).digest('hex');
const request = (source, more = {}) => ({
	action: 'convert',
	source: file(source),
	output_dir: folder(),
	target: 'pdf',
	paper: 'letter',
	now: NOW,
	fonts: FONTS,
	...more,
});

test('the same request gives the same bytes', () => {
	for (const name of ['report.docx', 'book.xlsx', 'deck.pptx', 'deck.odp', 'deck.ppt', 'book.xls'])
		assert.equal(hash(convert(name).output), hash(convert(name).output), name);
	const again = () => run({ action: 'recalculate', source: file('book.xlsx'), output_dir: folder(), now: NOW }).answer.output;
	assert.equal(hash(again()), hash(again()));
});

test('nothing is opened but the source and the fonts, and nothing is started', () => {
	const guard = ['--import', new URL('./no-network.mjs', import.meta.url).href];
	const here = fileURLToPath(new URL('..', import.meta.url));
	for (const name of ['report.docx', 'book.xlsx', 'deck.pptx', 'report.odt', 'deck.ppt', 'deck.odp']) {
		const output = folder();
		// Node.js's own permissions refuse any other file, every child process and every worker.
		const allowed = ['--permission', `--allow-fs-read=${here}`, `--allow-fs-read=${output}`, `--allow-fs-write=${output}`];
		const { status, stderr, answer } = run(request(name, { output_dir: output }), { node: [...allowed, ...guard] });
		assert.equal(status, 0, stderr);
		assert.equal(answer.ok, true, `${name}: ${answer.message}`);
	}
});

test('a picture a slide only links to is not fetched', async () => {
	let asked = 0;
	const server = createServer((_, response) => {
		asked++;
		response.end();
	});
	await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
	try {
		const deck = await JSZip.loadAsync(readFileSync(file('deck.pptx')));
		const path = 'ppt/slides/_rels/slide2.xml.rels';
		const linked = (await deck.file(path).async('string')).replace(
			/Target="[^"]+\.png"/u,
			`Target="http://127.0.0.1:${server.address().port}/picture.png" TargetMode="External"`,
		);
		assert.match(linked, /TargetMode="External"/u);
		deck.file(path, linked);
		const source = join(folder(), 'linked.pptx');
		writeFileSync(source, await deck.generateAsync({ type: 'nodebuffer' }));
		// Not `spawnSync`, which would keep this process from answering.
		const child = spawn(process.execPath, [HELPER], { stdio: ['pipe', 'pipe', 'inherit'] });
		let output = '';
		child.stdout.setEncoding('utf8').on('data', (text) => (output += text));
		child.stdin.end(JSON.stringify(request('deck.pptx', { source })));
		await new Promise((resolve) => child.on('close', resolve));
		assert.equal(JSON.parse(output).ok, true);
		assert.equal(asked, 0);
	} finally {
		server.close();
	}
});

test('what cannot be converted gives its reason and no file', async () => {
	const bad = folder();
	const made = (name, data) => {
		writeFileSync(join(bad, name), data);
		return join(bad, name);
	};
	const whole = readFileSync(file('report.docx'));
	const cases = {
		damaged_file: [
			made('half.docx', whole.subarray(0, whole.length / 2)),
			made('noise.pptx', 'not a deck'),
			made('noise.xlsx', 'not a workbook'),
			made('noise.doc', Buffer.alloc(2000, 7)),
			made('noise.odt', whole.subarray(0, 100)),
		],
		unsupported_format: [made('page.pages', whole)],
		password_protected: ['docx', 'xlsx', 'xls', 'ppt'].map((extension) => file(`password.${extension}`)),
		empty: [file('macros.xlsm')],
		invalid_request: [join(bad, 'absent.docx')],
	};
	for (const [reason, sources] of Object.entries(cases))
		for (const source of sources) {
			const output = folder();
			const answer = convert(source, { output_dir: output });
			assert.deepEqual([answer.ok, answer.reason], [false, reason], `${source}: ${answer.message}`);
			assert.deepEqual(readdirSync(output), []);
		}
	assert.equal(run('{').answer.reason, 'invalid_request');
});

test('a file that is there is not replaced', () => {
	const output = folder();
	copyFileSync(file('book.csv'), join(output, 'report.pdf'));
	assert.equal(convert('report.docx', { output_dir: output }).reason, 'invalid_request');
	assert.equal(hash(join(output, 'report.pdf')), hash(file('book.csv')));
	assert.equal(existsSync(join(output, 'report.pdf.part')), false);
});
