/** The title, the author and the like of an old file, which the library reads for workbooks only. */
import { readLegacyOfficeMetadata } from '@christophervr/ole2/legacy-office-metadata';
import { strFromU8, unzipSync } from 'fflate';

const kept = (values) => Object.fromEntries(Object.entries(values).filter(([, value]) => value));

function binary(bytes) {
	const found = readLegacyOfficeMetadata(bytes);
	return {
		title: found?.title,
		subject: found?.subject,
		creator: found?.author,
		keywords: found?.keywords,
		description: found?.comments,
		lastModifiedBy: found?.lastAuthor,
	};
}

const ENTITIES = { '&lt;': '<', '&gt;': '>', '&quot;': '"', '&apos;': "'", '&amp;': '&' };

function openDocument(bytes) {
	const files = unzipSync(bytes, { filter: ({ name }) => name === 'meta.xml' });
	const text = files['meta.xml'] ? strFromU8(files['meta.xml']) : '';
	const values = (name) =>
		[...text.matchAll(new RegExp(`<${name}>([^<]*)</${name}>`, 'gu'))]
			.map(([, value]) => value.replace(/&(?:lt|gt|quot|apos|amp);/gu, (entity) => ENTITIES[entity]).trim())
			.join(', ');
	return {
		title: values('dc:title'),
		subject: values('dc:subject'),
		creator: values('meta:initial-creator') || values('dc:creator'),
		keywords: values('meta:keyword'),
		description: values('dc:description'),
		lastModifiedBy: values('dc:creator'),
	};
}

function richText(bytes) {
	const text = strFromU8(bytes, true);
	const page = /\\ansicpg(\d+)/u.exec(text)?.[1] ?? '1252';
	let decoder;
	try {
		decoder = new TextDecoder(`windows-${page}`);
	} catch {
		decoder = new TextDecoder('windows-1252');
	}
	const value = (word) => {
		const raw = new RegExp(`\\{\\\\${word} ((?:[^{}\\\\]|\\\\.)*)\\}`, 'su').exec(text)?.[1] ?? '';
		// A letter outside the code page is `\uN` and one letter for readers that do not know it.
		return raw
			.replace(/\\u(-?\d+) ?(?:\\'[0-9a-f]{2}|[^\\])?/giu, (_, code) => String.fromCharCode(Number(code) & 0xffff))
			.replace(/(?:\\'[0-9a-f]{2})+/giu, (run) => decoder.decode(Uint8Array.from(run.match(/[0-9a-f]{2}/giu), (byte) => Number.parseInt(byte, 16))))
			.replace(/\\([{}\\])/gu, '$1')
			.trim();
	};
	return {
		title: value('title'),
		subject: value('subject'),
		creator: value('author'),
		keywords: value('keywords'),
		description: value('doccomm'),
		lastModifiedBy: value('operator'),
	};
}

/**
 * @param {Uint8Array} bytes An old file.
 * @param {string} extension What it is.
 * @returns {Record<string, string>} The properties it has, by the names the library writes them from.
 */
export function describedAs(bytes, extension) {
	if (extension === '.rtf') return kept(richText(bytes));
	return kept(/^\.od[tsp]$/u.test(extension) ? openDocument(bytes) : binary(bytes));
}
