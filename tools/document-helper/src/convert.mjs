/** One Office or OpenDocument file as a PDF. */
import { exportDocxPdf } from 'ooxml-core/docx/pdf-export';
import { loadDocument } from 'ooxml-core/docx/load';
import { exportPptxPdf } from 'ooxml-core/pptx/pdf-export';
import { PptxHandler } from 'ooxml-core/pptx';
import { exportXlsxPdf } from 'ooxml-core/xlsx/pdf-export';
import { loadWorkbook } from 'ooxml-core/xlsx/load';
import { failureOf } from './failure.mjs';
import { chooseFonts } from './fonts.mjs';

/** Loading fails on a damaged file; what fails after it is the helper's own fault. */
async function loaded(load) {
	try {
		return await load();
	} catch (error) {
		throw failureOf(error, 'damaged_file');
	}
}

async function text(bytes, request) {
	const document = await loaded(() => loadDocument(bytes));
	const { fonts, fontSubstitutions } = await chooseFonts(document.model, request.fonts);
	const { bytes: pdf, report } = await exportDocxPdf(document.model, {
		fonts,
		fontSubstitutions,
		now: request.now,
		...(document.media && { media: document.media }),
	});
	return {
		pdf,
		report,
		replaced: (report.fontMeasurement ?? [])
			.filter(({ family, font }) => font && font.toLowerCase() !== family.toLowerCase())
			.map(({ family, font }) => ({ wanted: family, used: font })),
		unit: 'page',
		places: ({ pages }) => pages.map(String),
	};
}

async function workbook(bytes, request) {
	const book = await loaded(() => loadWorkbook(bytes, { fileName: request.name }));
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
		places: ({ sheet }) => [book.sheets[sheet]?.name ?? String(sheet + 1)],
	};
}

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
			report,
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
	const { pdf, report, replaced, unit, places } = await EXPORTERS[request.family](bytes, request);
	return {
		data: pdf,
		result: {
			pages: report.pages,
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
