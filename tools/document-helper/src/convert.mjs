/** One Office or OpenDocument file as a PDF. */
import { exportDocxPdf } from 'ooxml-core/docx/pdf-export';
import { loadDocument } from 'ooxml-core/docx/load';
import { exportPptxPdf } from 'ooxml-core/pptx/pdf-export';
import { PptxHandler } from 'ooxml-core/pptx';
import { exportXlsxPdf } from 'ooxml-core/xlsx/pdf-export';
import { loadWorkbook } from 'ooxml-core/xlsx/load';
import { failureOf } from './failure.mjs';
import { chooseFonts } from './fonts.mjs';
import { loss } from './losses.mjs';
import { calculate, hasUncalculated } from './recalculate.mjs';
import { acceptTrackedChanges } from './tracked.mjs';

/** Loading fails on a damaged file; what fails after it is the helper's own fault. */
async function loaded(load) {
	try {
		return await load();
	} catch (error) {
		throw failureOf(error, 'damaged_file');
	}
}

/** The first name of a CSS list of families, which is the one the document asks for. */
const firstFamily = (list) => list.split(',')[0].trim().replace(/^['"]|['"]$/gu, '');

/** Every pair of a wanted and a used font that differ, once. */
function replacedInText(measured) {
	const pairs = new Map();
	for (const { family, font } of measured) {
		const wanted = firstFamily(family);
		if (font && font.toLowerCase() !== wanted.toLowerCase())
			pairs.set(`${wanted}\0${font}`, { wanted, used: font });
	}
	return [...pairs.values()];
}

/** The tracked changes of an old file, as something its pages do not show. */
const trackedChanges = ({ kind, count }) =>
	kind ? [{ kind, reason: sentence(loss(kind, count).message), pages: [] }] : [];

const sentence = (text) => `${text[0].toUpperCase()}${text.slice(1)}.`;

async function text(bytes, request) {
	// What a tracked change deletes would be drawn as if nobody had deleted it.
	const source = acceptTrackedChanges(bytes, request.extension);
	const document = await loaded(() => loadDocument(source.bytes));
	const { fonts, fontSubstitutions } = await chooseFonts(document.model, request.fonts, { plain: false });
	const { bytes: pdf, report } = await exportDocxPdf(document.model, {
		fonts,
		fontSubstitutions,
		now: request.now,
		...(document.media && { media: document.media }),
	});
	return {
		pdf,
		report: { ...report, omitted: [...trackedChanges(source), ...report.omitted] },
		replaced: replacedInText(report.fontMeasurement ?? []),
		unit: 'page',
		places: ({ pages }) => pages.map(String),
	};
}

async function workbook(bytes, request) {
	const book = await loaded(() => loadWorkbook(bytes, { fileName: request.name }));
	if (hasUncalculated(book)) calculate(book, request.now);
	const { bytes: pdf, report } = await exportXlsxPdf(book, {
		...(await chooseFonts(book, request.fonts)),
		now: request.now,
		fileName: request.name,
		defaultPaperSize: request.paperSize,
	});
	return {
		pdf,
		report,
		replaced: report.replacedFonts,
		unit: 'sheet',
		sheets: report.sheets.map(({ name, pages }) => ({ name, pages })),
		places: ({ sheet }) => [book.sheets[sheet]?.name ?? String(sheet + 1)],
	};
}

/** What the conversion of an .odp to slides had no place for. */
const conversionOmissions = (deck) =>
	(deck.warnings ?? [])
		.filter(({ code }) => code === 'ODP_OMITTED')
		.map(({ message }) => ({ kind: message, reason: 'The conversion has no place for it.', slides: [] }));

async function slides(bytes, request) {
	const handler = new PptxHandler();
	try {
		const deck = await loaded(() =>
			handler.load(bytes.slice().buffer, { preferDataUrls: true }),
		);
		const { bytes: pdf, report } = await exportPptxPdf(deck, {
			...(await chooseFonts(deck, request.fonts)),
			now: request.now,
			documentProperties: true,
			tagged: true,
			loadImage: (part) => handler.getMediaArrayBuffer(part),
			loadChart: (part) => handler.getMediaArrayBuffer(part),
		});
		return {
			pdf,
			report: { ...report, omitted: [...conversionOmissions(deck), ...report.omitted] },
			replaced: report.replacedFonts,
			unit: 'slide',
			places: ({ slides: numbers }) => numbers.map(String),
		};
	} finally {
		handler.dispose();
	}
}

const EXPORTERS = { text, workbook, slides };

/** The PDF of `bytes` and the part of the result that describes it. */
export async function convert(bytes, request) {
	const { pdf, report, replaced, unit, places, sheets = [] } = await EXPORTERS[request.family](bytes, request);
	return {
		data: pdf,
		result: {
			pages: report.pages,
			sheets,
			replaced_fonts: replaced,
			omitted: report.omitted.map((entry) => ({
				kind: entry.kind,
				reason: entry.reason,
				unit,
				places: places(entry),
			})),
			missing_characters: report.missingCharacters,
			notes: report.notes,
		},
	};
}
