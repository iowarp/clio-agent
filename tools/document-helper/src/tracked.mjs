/**
 * The tracked changes of a file whose reader knows nothing of them.
 *
 * A `.doc` keeps the words a tracked change deletes in its text, and the library reads them as
 * ordinary words. So they are accepted on a copy in memory before it reads the file. Every caller is
 * told how many there were, or that it could not be seen whether there are any.
 */
import { DocDocument } from '@christophervr/ole2/doc-document';
import { readFkpRuns } from '@christophervr/ole2/doc-fkp-runs';
import { parseGrpprl } from '@christophervr/ole2/doc-sprm';
import { readDocFib } from '@christophervr/ole2/ole-document-doc-fib';

/** The Word format whose tracked changes the library does not read. */
const BINARY_WORD = new Set(['.doc', '.dot']);

/** The bit of a file whose last saves were only added to it, with their formatting elsewhere. */
const FAST_SAVED = 0x0004;
/** The marks of deleted and of inserted characters. */
const MARKS = new Set([0x0800, 0x0801]);

/** Whether some text may be marked as deleted or inserted: what every run of characters says. */
function mayHaveMarks(document) {
	try {
		const text = document.getStream('WordDocument');
		const fib = readDocFib(text);
		if (fib.flags1 & FAST_SAVED) return true;
		const limits = { maxPages: 1 << 16, maxRuns: 1 << 20 };
		return readFkpRuns(text, document.getStream(fib.tableStreamName), fib.plcfbteChpx, 'chpx', limits).some(
			({ grpprl }) => parseGrpprl(grpprl, { remaining: 1 << 16 }).some(({ opcode }) => MARKS.has(opcode)),
		);
	} catch {
		return true;
	}
}

/**
 * @param {Uint8Array} bytes The file as it is.
 * @param {string} extension What the file is.
 * @returns {{bytes: Uint8Array, kind?: string, count?: number}} What to read in its place, and what
 *   was found: a kind of `losses.mjs`, or nothing when the file has no tracked change.
 */
export function acceptTrackedChanges(bytes, extension) {
	if (!BINARY_WORD.has(extension)) return { bytes };
	let count;
	let document;
	try {
		document = new DocDocument(bytes.slice());
		count = document.revisions.length;
		if (!count) return { bytes };
		document.acceptAllRevisions();
		return { bytes: document.serialize(), kind: 'tracked_changes', count };
	} catch {
		// This reader is stricter than the one that draws: a file it refuses may still be drawn.
		if (!count && document && !mayHaveMarks(document)) return { bytes };
		return count
			? { bytes, kind: 'tracked_changes_kept', count }
			: { bytes, kind: 'tracked_changes_unchecked', count: 1 };
	}
}
