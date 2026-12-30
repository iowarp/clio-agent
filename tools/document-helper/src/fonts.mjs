/**
 * Which of the offered fonts one document needs: the families it names, what stands in for the
 * ones that are not on this computer, and for characters none of those has, the first offered
 * font that has them. Only those files are read.
 */
import { readFileSync } from 'node:fs';
import {
	getSubstituteFonts,
	METRIC_FONT_SUBSTITUTES,
	parseTrueType,
} from 'ooxml-core/text';
import { loadOpenTypeReader } from 'ooxml-core/pdf/write';
import { fontFace } from './collection.mjs';

const FAMILY_KEY = /font|typeface|famil|latin|ascii|hansi|eastasia|^ea$|^cs$/iu;
/** What Office draws a new document with, for text that names no font. */
const DEFAULTS = ['Calibri', 'Aptos', 'Aptos Narrow', 'Arial', 'Cambria', 'Times New Roman'];
/** The plain face for a family nothing is known about. */
const LAST = ['Arial', 'Liberation Sans', 'Arimo', 'Helvetica', 'DejaVu Sans'];
const MAX_STRINGS = 5_000_000;

const key = (family) => family.trim().replace(/^['"]|['"]$/gu, '').toLowerCase();

/** Every character and every family name in a loaded document. */
export function documentText(model) {
	const characters = new Set();
	const families = new Map();
	const strings = new Set();
	const seen = new Set();
	const waiting = [[model, '']];
	const text = (value, name) => {
		if (FAMILY_KEY.test(name) && value.length < 100)
			for (const family of value.split(',')) if (key(family)) families.set(key(family), family.trim().replace(/^['"]|['"]$/gu, ''));
		if (strings.size >= MAX_STRINGS || strings.has(value)) return;
		if (value.length < 200) strings.add(value);
		// A picture as a data address is not text.
		if (value.startsWith('data:')) return;
		for (const character of value) characters.add(character);
	};
	while (waiting.length) {
		const [value, name] = waiting.pop();
		if (typeof value === 'string') text(value, name);
		else if (value && typeof value === 'object' && !seen.has(value) && !ArrayBuffer.isView(value)) {
			seen.add(value);
			if (value instanceof Map)
				for (const [inner, item] of value) waiting.push([item, typeof inner === 'string' ? inner : name]);
			else if (value instanceof Set || Array.isArray(value)) for (const item of value) waiting.push([item, name]);
			else for (const [inner, item] of Object.entries(value)) waiting.push([item, inner]);
		}
	}
	return { characters, families };
}

/** The offered families that can stand in for `family`, best first. */
function standIns(family, offered) {
	const known = METRIC_FONT_SUBSTITUTES[key(family)]?.fallbacks ?? [];
	return [...known, ...getSubstituteFonts(family), ...LAST].filter((name) => offered.has(key(name)));
}

/**
 * The fonts to draw `model` with.
 *
 * @param {unknown} model The loaded document.
 * @param {{family: string, path: string, bold: boolean, italic: boolean, face: number}[]} offered
 *   The fonts of this computer and the ones CLIO ships, the preferred first.
 */
export async function chooseFonts(model, offered) {
	const { characters, families } = documentText(model);
	const byFamily = new Map();
	for (const font of offered) {
		const list = byFamily.get(key(font.family)) ?? [];
		list.push(font);
		byFamily.set(key(font.family), list);
	}
	const openType = await loadOpenTypeReader();
	const files = new Map();
	const chosen = [];
	const missing = new Set([...characters].filter((character) => !/[\s\p{C}\p{M}]/u.test(character)));
	const read = (font) => {
		if (!files.has(font.path)) {
			let data;
			try {
				data = readFileSync(font.path);
			} catch {
				// Removed since it was listed: the next font takes its place.
			}
			files.set(font.path, data);
		}
		const file = files.get(font.path);
		const data = file && fontFace(file, font.face);
		const parsed = data && parseTrueType(data, { cff: openType.keying });
		return parsed && { data, parsed };
	};
	const take = (font) => {
		if (chosen.some(({ source }) => source === font)) return;
		const face = read(font);
		if (!face) return;
		chosen.push({ source: font, family: font.family, bold: font.bold, italic: font.italic, data: face.data });
		if (!face.parsed.symbolEncoded)
			for (const character of missing)
				if (face.parsed.glyphFor(character.codePointAt(0))) missing.delete(character);
	};
	const substitutions = {};
	for (const family of new Set([...families.values(), ...DEFAULTS])) {
		let used = family;
		if (!byFamily.has(key(family))) {
			// A theme's `+mn-lt` names a role, not a font.
			if (family.startsWith('+')) continue;
			used = standIns(family, byFamily)[0];
			if (!used) continue;
			substitutions[family] = byFamily.get(key(used))[0].family;
		}
		for (const font of byFamily.get(key(used)) ?? []) take(font);
	}
	for (const font of offered) {
		if (!missing.size) break;
		if (chosen.some(({ source }) => source === font)) continue;
		const face = read(font);
		if (!face || face.parsed.symbolEncoded) continue;
		if ([...missing].some((character) => face.parsed.glyphFor(character.codePointAt(0)))) take(font);
	}
	return {
		openType,
		fonts: chosen.map(({ source: _source, ...font }) => font),
		fontSubstitutions: substitutions,
	};
}
