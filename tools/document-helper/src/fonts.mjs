/**
 * Which of the offered fonts one document needs: the families it names, what stands in for the
 * ones that are not on this computer, and for characters none of those has, the first offered
 * font that has them. Only those files are read.
 */
import { readFileSync } from 'node:fs';
import { parseTrueType, symbolCharToUnicode } from 'ooxml-core/text';
import { loadOpenTypeReader } from 'ooxml-core/pdf/write';
import { fontFace } from './collection.mjs';
import { eastAsian, fontKey as key, forCharacter, PLAIN, standIns } from './replacements.mjs';

const FAMILY_KEY = /font|typeface|famil|latin|ascii|hansi|eastasia|^ea$|^cs$/iu;
/** What Office draws a new document with, for text that names no font. */
const DEFAULTS = ['Calibri', 'Aptos', 'Aptos Narrow', 'Arial', 'Cambria', 'Times New Roman'];
/** Fonts of pictures: the library has the Unicode character of each. */
const SYMBOL = /^(?:symbol|wingdings(?: [23])?|webdings|marlett|zapf ?dingbats|monotype sorts|mt extra)$/u;
/** Families whose plain weight is a heavy one. */
const HEAVY = /(?:^|\s)(?:black|heavy|extrabold|ultrabold|semibold|demibold|demi|bold)$/u;
const MAX_STRINGS = 5_000_000;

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
	// A bullet or an inserted symbol is one character of a font of pictures, and is drawn as the
	// Unicode character that looks like it.
	for (const family of families.values())
		if (SYMBOL.test(key(family)))
			for (const string of strings) {
				if ([...string].length !== 1) continue;
				const drawn = symbolCharToUnicode(family, string);
				if (drawn) characters.add(drawn);
			}
	return { characters, families };
}

/**
 * The fonts to draw `model` with.
 *
 * @param {unknown} model The loaded document.
 * @param {{family: string, path: string, bold: boolean, italic: boolean, face: number}[]} offered
 *   The fonts of this computer and the ones CLIO ships, the preferred first.
 * @param {{plain?: boolean}} options Whether a family whose name says nothing is drawn in a plain
 *   face. Word has a rule of its own for those, which the library follows.
 */
export async function chooseFonts(model, offered, { plain = true } = {}) {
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
	const take = (font, source = font) => {
		if (chosen.some((taken) => taken.source === source)) return;
		const face = read(font);
		if (!face) return;
		chosen.push({ source, family: font.family, bold: font.bold, italic: font.italic, data: face.data });
		if (!face.parsed.symbolEncoded)
			for (const character of missing)
				if (face.parsed.glyphFor(character.codePointAt(0))) missing.delete(character);
	};
	const substitutions = {};
	for (const family of new Set([...families.values(), ...DEFAULTS])) {
		let used = family;
		if (!byFamily.has(key(family))) {
			// A theme's `+mn-lt` names a role, not a font.
			if (family.startsWith('+') || SYMBOL.test(key(family))) continue;
			used = [...standIns(family), ...(plain ? PLAIN : [])].find((name) => byFamily.has(key(name)));
			if (!used) continue;
			const own = byFamily.get(key(used));
			const heavy = HEAVY.test(key(family)) && own.filter(({ bold }) => bold);
			if (heavy?.length) {
				// Its plain weight is as dark as the bold of what replaces it.
				const alias = `${own[0].family} Bold`;
				substitutions[family] = alias;
				for (const font of heavy)
					for (const bold of [false, true]) take({ ...font, family: alias, bold }, `${alias} ${font.italic} ${bold}`);
				continue;
			}
			substitutions[family] = own[0].family;
		}
		for (const font of byFamily.get(key(used)) ?? []) take(font);
	}
	const asian = [...families.values()].map(eastAsian).filter(Boolean);
	const kana = [...characters].some((character) => /[\p{Script=Hiragana}\p{Script=Katakana}]/u.test(character));
	/** Takes every face of a family that has a character still missing. */
	const takeFor = (font) => {
		const face = read(font);
		if (!face || face.parsed.symbolEncoded) return;
		if (![...missing].some((character) => face.parsed.glyphFor(character.codePointAt(0)))) return;
		for (const own of byFamily.get(key(font.family))) take(own);
	};
	// The fonts made for a script come before any other that happens to have its letters.
	for (const character of [...missing]) {
		if (!missing.has(character)) continue;
		for (const family of forCharacter(character, asian, kana)) {
			for (const font of byFamily.get(key(family)) ?? []) takeFor(font);
			if (!missing.has(character)) break;
		}
	}
	for (const font of offered) {
		if (!missing.size) break;
		takeFor(font);
	}
	return {
		openType,
		fonts: chosen.map(({ source: _source, ...font }) => font),
		fontSubstitutions: substitutions,
	};
}
