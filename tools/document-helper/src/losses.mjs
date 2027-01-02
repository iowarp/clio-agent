/**
 * What an old file has and the modern file made of it has not.
 *
 * Both files are read here, the old one by a reader of its own format and the new one as its XML, and
 * counted thing by thing. So a loss is named for the file at hand only, where it is, and stops being
 * named when the library learns to write it. `src/clio_agent/runtime/document_helper_contract.py` has
 * the same kinds.
 */
import { strFromU8, unzipSync } from 'fflate';
import { binaryDeck, binaryDocument, binaryWorkbook } from './losses-binary.mjs';
import { describedAs } from './properties.mjs';
import { odfDeck, odfDocument, odfWorkbook, richText } from './losses-markup.mjs';

const many = (one, more = `${one}s`) => (count) => `${count} ${count === 1 ? one : more}`;

/** Every kind, and how it is said of a number of them. */
const KINDS = {
	tracked_changes: (count) =>
		`${many('tracked change')(count)} ${count === 1 ? 'was' : 'were'} accepted: deleted words are gone and inserted words are ordinary text`,
	tracked_changes_kept: (count) =>
		`${many('tracked change')(count)} could not be accepted: words they delete are ordinary text here`,
	tracked_changes_unchecked: () =>
		'it could not be checked whether this file has tracked changes: if it has, deleted words are ordinary text here',
	comment_ranges: (count) =>
		`where ${many('comment')(count)} ${count === 1 ? 'starts and ends' : 'start and end'} (the comments are kept)`,
	form_fields: many('form field'),
	contents_lists: many('table of contents or index', 'tables of contents or indexes'),
	protection: () => 'the rule that only form fields can be filled in',
	text_boxes: many('text box', 'text boxes'),
	chart_labels: many('label drawn over a chart', 'labels drawn over charts'),
	conditional_formats: many('conditional format'),
	drop_down_lists: many('drop-down list'),
	input_rules: many('rule for what a cell accepts', 'rules for what cells accept'),
	filters: many('filter'),
	mixed_cell_text: many('cell whose text has more than one look', 'cells whose text has more than one look'),
	named_styles: many('named cell style'),
	controls: many('button or other control', 'buttons or other controls'),
	skipped_sheets: many('sheet that holds no cells, such as a chart sheet', 'sheets that hold no cells, such as chart sheets'),
	formulas: many('formula, of which the last value is kept', 'formulas, of which the last values are kept'),
	speaker_notes: many('slide with speaker notes', 'slides with speaker notes'),
	transitions: many('slide transition'),
	animations: many('slide with animations', 'slides with animations'),
	links: many('link'),
	title_boxes: many('title or outline box that is a plain text box now', 'title and outline boxes that are plain text boxes now'),
	macros: () => 'the macros',
	document_properties: () => 'the title and the author in the properties of the file',
	unchecked: () => 'this file could not be compared with the old one, so there may be more',
};

/**
 * One loss as the wire has it.
 *
 * @param {string} kind One of `KINDS`.
 * @param {number} count How many.
 * @param {string | null} unit `sheet` or `slide` for a loss that has places.
 * @param {(string | number)[]} places The names of the sheets or the numbers of the slides.
 */
export const loss = (kind, count, unit = null, places = []) => ({
	kind,
	count,
	message: KINDS[kind](count),
	unit,
	places: places.map(String),
});

const count = (text, pattern) => text.match(pattern)?.length ?? 0;
const attribute = (tag, name) => new RegExp(`\\s${name}="([^"]*)"`, 'u').exec(tag)?.[1];
const unescaped = (text) =>
	text.replace(/&(?:#x([0-9a-f]+)|#(\d+)|(\w+));/giu, (_, hex, decimal, name) =>
		name
			? { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" }[name] ?? ''
			: String.fromCodePoint(Number.parseInt(hex ?? decimal, hex ? 16 : 10)),
	);
/** Text as it is compared: one file breaks a line where the other has a space. */
export const plain = (text) => text.normalize('NFKC').replace(/\s+/gu, '');
const words = (xml) => plain([...xml.matchAll(/<a:t(?:\s[^>]*)?>([^<]*)/gu)].map(([, text]) => unescaped(text)).join(''));

/** A modern package, as the XML of its parts. */
export class Package {
	constructor(bytes) {
		this.files = unzipSync(bytes, { filter: ({ name }) => /\.(?:xml|rels)$/u.test(name) || name.endsWith('vbaProject.bin') });
	}

	xml(name) {
		const data = this.files[name];
		return data ? strFromU8(data) : '';
	}

	/** The parts `name` points to, each with its type and its name in the package. */
	related(name) {
		const at = name.lastIndexOf('/') + 1;
		const rels = this.xml(`${name.slice(0, at)}_rels/${name.slice(at)}.rels`);
		return [...rels.matchAll(/<Relationship\s[^>]*>/gu)].map(([tag]) => {
			const target = attribute(tag, 'Target') ?? '';
			const path = new URL(target, `file:///${name}`).pathname.slice(1);
			return { id: attribute(tag, 'Id'), type: attribute(tag, 'Type')?.split('/').at(-1), path: decodeURIComponent(path) };
		});
	}

	/** The sheets or slides in their order: the tag in the main part and the XML of each. */
	listed(main, pattern) {
		const parts = new Map(this.related(main).map((part) => [part.id, part.path]));
		return [...this.xml(main).matchAll(pattern)].map(([tag]) => ({ tag, path: parts.get(attribute(tag, 'r:id')) ?? '' }));
	}

	get macros() {
		return Object.keys(this.files).some((name) => name.endsWith('vbaProject.bin')) ? 1 : 0;
	}

	/** Whether it has the title and the author of the old file. */
	says({ title = '', creator = '' }) {
		const said = plain(unescaped(this.xml('docProps/core.xml')));
		return [title, creator].every((value) => said.includes(plain(value)));
	}
}

const modernDocument = (made) => {
	const text = made.xml('word/document.xml');
	return {
		comment_ranges: count(text, /<w:commentRangeStart\s(?:(?!<w:commentRangeEnd\b).)*<w:t[ >]/gsu),
		form_fields: count(text, /<w:ffData\b/gu),
		contents_lists: count(text, /(?:<w:instrText[^>]*>|w:instr=")\s*(?:TOC|INDEX|BIBLIOGRAPHY)\b/gu),
		macros: made.macros,
	};
};

function modernWorkbook(made) {
	const strings = [...made.xml('xl/sharedStrings.xml').matchAll(/<si>.*?<\/si>|<si\/>/gsu)].map(([si]) => si.includes('<r>'));
	const sheets = made.listed('xl/workbook.xml', /<sheet\s[^>]*>/gu).map(({ tag, path }) => {
		const text = made.xml(path);
		const drawings = made.related(path).filter(({ type }) => type === 'drawing').map((part) => part.path);
		const charts = drawings.flatMap((name) => made.related(name)).filter(({ type }) => type === 'chart');
		const over = charts.flatMap((part) => made.related(part.path)).filter(({ type }) => type === 'chartUserShapes');
		const validations = [...text.matchAll(/<dataValidation\s[^>]*>/gu)].map(([found]) => attribute(found, 'type'));
		return {
			place: unescaped(attribute(tag, 'name') ?? ''),
			words: drawings.map((name) => words(made.xml(name))).join(''),
			wordsOverCharts: over.map((part) => words(made.xml(part.path))).join(''),
			conditional_formats: count(text, /<conditionalFormatting\b/gu),
			drop_down_lists: validations.filter((type) => type === 'list').length,
			input_rules: validations.filter((type) => type !== 'list').length,
			filters: count(text, /<autoFilter\b/gu),
			mixed_cell_text:
				[...text.matchAll(/<c\s[^>]*\st="s"[^>]*><v>(\d+)/gu)].filter(([, at]) => strings[at]).length +
				count(text, /<is><r>/gu),
			controls: count(text, /<control\b/gu),
			formulas: count(text, /<f\b/gu),
		};
	});
	const styles = [...made.xml('xl/styles.xml').matchAll(/<cellStyle\s[^>]*>/gu)];
	return { sheets, named_styles: styles.filter(([tag]) => !attribute(tag, 'builtinId')).length, macros: made.macros };
}

function modernDeck(made) {
	const slides = made.listed('ppt/presentation.xml', /<p:sldId\s[^>]*>/gu).map(({ path }, index) => {
		const text = made.xml(path);
		const notes = made.related(path).find(({ type }) => type === 'notesSlide');
		return {
			place: index + 1,
			speaker_notes: notes && words(made.xml(notes.path)) ? 1 : 0,
			transitions: text.includes('<p:transition') ? 1 : 0,
			animations: text.includes('<p:timing') ? 1 : 0,
			links: count(text, /<a:hlinkClick\b/gu),
			title_boxes: count(text, /<p:ph\b/gu),
		};
	});
	return { slides, macros: made.macros };
}

const READERS = {
	'.doc': [binaryDocument, modernDocument],
	'.dot': [binaryDocument, modernDocument],
	'.rtf': [richText, modernDocument],
	'.odt': [odfDocument, modernDocument],
	'.xls': [binaryWorkbook, modernWorkbook],
	'.xlt': [binaryWorkbook, modernWorkbook],
	'.ods': [odfWorkbook, modernWorkbook],
	'.ppt': [binaryDeck, modernDeck],
	'.pot': [binaryDeck, modernDeck],
	'.pps': [binaryDeck, modernDeck],
	'.odp': [odfDeck, modernDeck],
};

/** The places of `old` that have more of `kind` than the same place of the new file. */
function missingIn(kind, unit, old, made) {
	const fewer = old
		.map((entry) => {
			const now = made.find(({ place }) => place === entry.place) ?? {};
			return { place: entry.place, missing: (entry[kind] ?? 0) - (now[kind] ?? 0) };
		})
		.filter(({ missing }) => missing > 0);
	const total = fewer.reduce((sum, { missing }) => sum + missing, 0);
	return total ? [loss(kind, total, unit, fewer.map(({ place }) => place))] : [];
}

/** Texts of a sheet's boxes that are not among the words of its drawings in the new file. */
const unsaid = (texts, said) => texts.filter((text) => plain(text) && !said.includes(plain(text))).length;

/**
 * @param {Uint8Array} old The old file.
 * @param {Package} modern The file made of it.
 * @param {string} extension What the old one is.
 * @returns {ReturnType<typeof loss>[]} In the order of `KINDS`.
 */
export function lostBetween(old, modern, extension) {
	const [readOld, readModern] = READERS[extension];
	let before;
	try {
		before = readOld(old);
	} catch {
		// This reader is stricter than the one the file was made with.
		return [loss('unchecked', 1)];
	}
	const now = readModern(modern);
	before.document_properties = modern.says(describedAs(old, extension)) ? 0 : 1;
	const [unit, was, is] = before.sheets ? ['sheet', before.sheets, now.sheets] : ['slide', before.slides ?? [], now.slides ?? []];
	for (const sheet of before.sheets ?? []) {
		const made = now.sheets.find(({ place }) => place === sheet.place);
		sheet.text_boxes = unsaid(sheet.boxes ?? [], made?.words ?? '');
		sheet.chart_labels = unsaid(sheet.labels ?? [], made?.wordsOverCharts ?? '');
	}
	return Object.keys(KINDS).flatMap((kind) => {
		if (kind in before) {
			const missing = before[kind] - (now[kind] ?? 0);
			return missing > 0 ? [loss(kind, missing)] : [];
		}
		return missingIn(kind, unit, was, is);
	});
}
