/** What the tests share: running a built helper, and reading and drawing the PDF it wrote. */
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { basename, join } from 'node:path';
import { after } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createCanvas } from '@napi-rs/canvas';
import { getDocument } from 'pdfjs-dist/legacy/build/pdf.mjs';
import { buildHelper } from '../build.mjs';

const HERE = fileURLToPath(new URL('.', import.meta.url));
const STANDARD_FONTS = fileURLToPath(new URL('../node_modules/pdfjs-dist/standard_fonts/', import.meta.url));

/** The helper this folder's build made, which is the one that ships. */
export const HELPER = join(HERE, '..', 'dist', 'document-helper.mjs');
if (!existsSync(HELPER)) throw new Error('Run `node build.mjs` first: the tests are for the built helper.');

export const file = (name) => join(HERE, 'files', name);
/** A file that Microsoft Office made, of the corpus `tests/fixtures/documents`. */
export const office = (name) => join(HERE, '../../../tests/fixtures/documents/corpus', name);

/** A folder that is removed after the test file. */
export function folder() {
	const path = mkdtempSync(join(tmpdir(), 'document-helper-'));
	after(() => rmSync(path, { recursive: true, force: true }));
	return path;
}

const builds = new Map();

/** A helper without the patch of one number, to show the fault it fixes. */
export function helperWithout(number) {
	if (!builds.has(number)) builds.set(number, buildHelper({ output: folder(), without: [number] }));
	return builds.get(number).then(({ file: path }) => path);
}

const face = (name, bold, italic) => ({
	family: 'Liberation Sans',
	path: join(STANDARD_FONTS, `LiberationSans-${name}.ttf`),
	bold,
	italic,
});
export const FONTS = [
	face('Regular', false, false),
	face('Bold', true, false),
	face('Italic', false, true),
	face('BoldItalic', true, true),
];
export const NOW = '2026-01-02T03:04:05.000Z';

/** One run of a helper: its answer, the time it took aside. */
export function run(request, { helper = HELPER, node = [] } = {}) {
	const { status, stdout, stderr } = spawnSync(process.execPath, [...node, helper], {
		input: typeof request === 'string' ? request : JSON.stringify(request),
		encoding: 'utf8',
		maxBuffer: 64 * 1024 * 1024,
	});
	const lines = stdout.trim().split('\n');
	return { status, stderr, lines, answer: status === 0 ? JSON.parse(lines.at(-1)) : undefined };
}

/** The answer for one of `files/`, or any other file, as a PDF in a folder of its own. */
export const convert = (source, { helper, ...request } = {}) =>
	run(
		{
			action: 'convert',
			source: source.includes('/') || source.includes('\\') ? source : file(source),
			output_dir: folder(),
			target: 'pdf',
			paper: 'letter',
			now: NOW,
			fonts: FONTS,
			...request,
		},
		{ helper },
	).answer;

/** The PDF of `source`, read and drawn page by page. */
export async function pages(source, options) {
	const answer = convert(source, options);
	if (!answer.ok) throw new Error(`${basename(source)}: ${answer.reason}: ${answer.message}`);
	const loading = getDocument({ data: new Uint8Array(readFileSync(answer.output)), verbosity: 0, useSystemFonts: false });
	const pdf = await loading.promise;
	const drawn = [];
	for (let number = 1; number <= pdf.numPages; number++) {
		const page = await pdf.getPage(number);
		const viewport = page.getViewport({ scale: 1 });
		const canvas = createCanvas(Math.ceil(viewport.width), Math.ceil(viewport.height));
		const context = canvas.getContext('2d');
		await page.render({ canvas, canvasContext: context, viewport }).promise;
		const { items } = await page.getTextContent();
		drawn.push({
			text: items.map(({ str }) => str).join(' ').replace(/\s+/gu, ' '),
			items,
			pixels: new Pixels(context.getImageData(0, 0, canvas.width, canvas.height)),
		});
	}
	await loading.destroy();
	return Object.assign(drawn, { answer });
}

/** The pixels of a drawn page. */
export class Pixels {
	constructor({ width, height, data }) {
		this.width = width;
		this.height = height;
		this.data = data;
	}

	/** How many pixels `match(red, green, blue)` says yes to, as a share of the page. */
	share(match) {
		let count = 0;
		for (let at = 0; at < this.data.length; at += 4)
			if (match(this.data[at], this.data[at + 1], this.data[at + 2])) count++;
		return count / (this.width * this.height);
	}

	/** The colour at a place, given as fractions of the page. */
	at(x, y) {
		const at = 4 * (Math.floor(y * this.height) * this.width + Math.floor(x * this.width));
		return [...this.data.slice(at, at + 3)];
	}
}

/** Whether a colour is this one, but for the rounding of a drawing. */
export const near =
	(red, green, blue, by = 12) =>
	(r, g, b) =>
		Math.abs(r - red) <= by && Math.abs(g - green) <= by && Math.abs(b - blue) <= by;
