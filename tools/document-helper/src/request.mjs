/** Reads and checks the one request a run of the helper answers. */
import { readFileSync, statSync } from 'node:fs';
import { basename, extname, isAbsolute, join } from 'node:path';
import { HelperFailure } from './failure.mjs';

/** What each extension is read with. */
export const FAMILIES = {
	'.docx': 'text',
	'.docm': 'text',
	'.doc': 'text',
	'.rtf': 'text',
	'.odt': 'text',
	'.xlsx': 'workbook',
	'.xlsm': 'workbook',
	'.xls': 'workbook',
	'.ods': 'workbook',
	'.csv': 'workbook',
	'.pptx': 'slides',
	'.pptm': 'slides',
	'.ppt': 'slides',
	'.odp': 'slides',
	// The templates and the shows of the old formats, which are the same files by another name.
	'.dot': 'text',
	'.xlt': 'workbook',
	'.pot': 'slides',
	'.pps': 'slides',
};

/** The formats a recalculated copy is written in: the ones it can be written back to unharmed. */
const RECALCULATED = { '.xlsx': 'xlsx', '.xlsm': 'xlsm' };
/** What a file of an old format becomes, which is the table of `clio_agent/runtime/old_formats.py`. */
const MODERN = {
	'.doc': 'docx',
	'.dot': 'docx',
	'.rtf': 'docx',
	'.odt': 'docx',
	'.xls': 'xlsx',
	'.xlt': 'xlsx',
	'.ods': 'xlsx',
	'.ppt': 'pptx',
	'.pot': 'pptx',
	'.pps': 'pptx',
	'.odp': 'pptx',
};
const TARGETS = {
	convert: { said: 'converted', of: (_, target) => target },
	modernize: { said: 'made into a file of a current format', of: (extension) => MODERN[extension] },
	recalculate: { said: 'recalculated', of: (extension) => RECALCULATED[extension] },
};
const PAPERS = { letter: 1, a4: 9 };
const MAX_INPUT_BYTES = 512 * 1024 * 1024;

const invalid = (message) => new HelperFailure('invalid_request', message);

/** The text of the request: the file named on the command line, or standard input. */
export function requestText(argument) {
	return readFileSync(argument ?? 0, 'utf8');
}

function fontsOf(value) {
	if (!Array.isArray(value)) throw invalid('fonts is not a list.');
	return value.map((font) => {
		if (typeof font?.family !== 'string' || typeof font.path !== 'string' || !isAbsolute(font.path))
			throw invalid('A font needs a family and an absolute path.');
		return {
			family: font.family,
			path: font.path,
			bold: font.bold === true,
			italic: font.italic === true,
			face: Number.isSafeInteger(font.face) && font.face >= 0 ? font.face : 0,
		};
	});
}

/** The first bytes of a ZIP and of an OLE file, which an encrypted Office file is. */
const CONTAINERS = [
	[0x50, 0x4b],
	[0xd0, 0xcf, 0x11, 0xe0],
];

/** Refuses a packaged format that is no package: the library would read its bytes as text. */
export function checkContainer(bytes, { extension }) {
	if (!/^\.(?:docx|docm|xlsx|xlsm|pptx|pptm|odt|ods|odp)$/u.test(extension)) return;
	if (!CONTAINERS.some((first) => first.every((byte, at) => bytes[at] === byte)))
		throw new HelperFailure('damaged_file', `The contents are not those of an ${extension} file.`);
}

/** The request as checked values, with the source's bytes still unread. */
export function parseRequest(text) {
	let raw;
	try {
		raw = JSON.parse(text);
	} catch {
		throw invalid('The request is not JSON.');
	}
	const { action, source, output_dir: outputDir, paper, now } = raw ?? {};
	if (!Object.hasOwn(TARGETS, action)) throw invalid(`Unknown action ${action}.`);
	for (const [name, path] of Object.entries({ source, output_dir: outputDir }))
		if (typeof path !== 'string' || !isAbsolute(path)) throw invalid(`${name} is not an absolute path.`);
	const date = new Date(now);
	if (typeof now !== 'string' || Number.isNaN(date.getTime())) throw invalid('now is not a date and time.');
	const extension = extname(source).toLowerCase();
	const family = FAMILIES[extension];
	const target = TARGETS[action].of(extension, raw.target);
	if (!family || !target)
		throw new HelperFailure('unsupported_format', `${extension || 'This file'} cannot be ${TARGETS[action].said}.`);
	if (action === 'convert' && target !== 'pdf')
		throw new HelperFailure('unsupported_format', `The helper writes PDF, not ${target}.`);
	if (action === 'convert' && !(paper in PAPERS)) throw invalid(`Unknown paper size ${paper}.`);
	let size;
	try {
		size = statSync(source).size;
	} catch {
		throw invalid('The source file cannot be read.');
	}
	if (size > MAX_INPUT_BYTES)
		throw new HelperFailure('too_large', `The file has ${size} bytes; the limit is ${MAX_INPUT_BYTES}.`);
	return {
		action,
		family,
		extension,
		source,
		name: basename(source),
		output: join(outputDir, `${basename(source, extname(source))}.${target}`),
		now: date,
		...(action === 'convert' && { fonts: fontsOf(raw.fonts ?? []), paperSize: PAPERS[paper] }),
	};
}
