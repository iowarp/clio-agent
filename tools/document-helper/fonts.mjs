/**
 * The fonts that ship beside the helper: free fonts with the widths of Microsoft Office's own, so
 * that lines and columns break where Office breaks them. `fonts.json` pins every file by its
 * address and SHA-256, and names its licence.
 *
 *     node fonts.mjs [--output FOLDER]
 *
 * Writes the fonts, their licences and `pack.json`, which `document_fonts.py` reads. `node
 * build.mjs` does the same for `dist/fonts`. What was downloaded once is kept in `.fonts/`.
 */
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { gunzipSync } from 'node:zlib';
import { HERE } from './upstream.mjs';

const KEPT = join(HERE, '.fonts');
const sha256 = (data) => createHash('sha256').update(data).digest('hex');

/** The file a pin names, from `.fonts/` or the first of its addresses that has it. */
async function pinned({ sha256: wanted, url, urls = [url] }) {
	const kept = join(KEPT, wanted);
	if (existsSync(kept) && sha256(readFileSync(kept)) === wanted) return readFileSync(kept);
	const failures = [];
	for (const address of urls) {
		try {
			const response = await fetch(address, { signal: AbortSignal.timeout(120_000) });
			if (!response.ok) throw new Error(`HTTP ${response.status}`);
			const data = Buffer.from(await response.arrayBuffer());
			if (sha256(data) !== wanted) throw new Error('another SHA-256 than fonts.json names');
			mkdirSync(KEPT, { recursive: true });
			writeFileSync(`${kept}.part`, data);
			renameSync(`${kept}.part`, kept);
			return data;
		} catch (error) {
			failures.push(`${address}: ${error.cause?.message ?? error.message}`);
		}
	}
	throw new Error(`A font could not be downloaded.\n${failures.join('\n')}`);
}

/** One file of a `.tar.gz`. */
function member(archive, name) {
	const tar = gunzipSync(archive);
	const field = (at, length) => tar.toString('latin1', at, at + length).split('\0')[0].trim();
	for (let at = 0; at + 512 <= tar.length && tar[at]; ) {
		const size = Number.parseInt(field(at + 124, 12), 8);
		if (field(at, 100) === name) return tar.subarray(at + 512, at + 512 + size);
		at += 512 + Math.ceil(size / 512) * 512;
	}
	throw new Error(`${name} is not in the archive.`);
}

/** @param {string} output The folder of the pack, which is made again. */
export async function packFonts(output) {
	const { version, fonts } = JSON.parse(readFileSync(join(HERE, 'fonts.json'), 'utf8'));
	rmSync(output, { recursive: true, force: true });
	mkdirSync(output, { recursive: true });
	const files = [];
	for (const { archive, licence, licence_file: text, files: own } of fonts) {
		const packed = archive && (await pinned(archive));
		const write = async (pin) => {
			const data = packed ? member(packed, pin.member) : await pinned(pin);
			if (sha256(data) !== pin.sha256) throw new Error(`${pin.file} has another SHA-256.`);
			writeFileSync(join(output, pin.file), data);
		};
		await write(text);
		for (const pin of own) {
			await write(pin);
			const { file, family, bold, italic, bytes, sha256: sum } = pin;
			files.push({ file, family, bold, italic, bytes, sha256: sum, licence, licence_file: text.file });
		}
	}
	writeFileSync(join(output, 'pack.json'), `${JSON.stringify({ version, files }, null, '\t')}\n`);
	return { files: files.length, bytes: files.reduce((sum, { bytes }) => sum + bytes, 0) };
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	const { values } = parseArgs({ options: { output: { type: 'string', default: join(HERE, 'dist', 'fonts') } } });
	console.log(JSON.stringify(await packFonts(resolve(values.output)), null, 2));
}
