/**
 * The tracked changes of a file whose reader knows nothing of them.
 *
 * A `.doc` keeps the words a tracked change deletes in its text, and the library reads them as
 * ordinary words. So they are accepted on a copy in memory before it reads the file. Every caller is
 * told how many there were, or that it could not be seen whether there are any.
 */
import { DocDocument } from '@christophervr/ole2/doc-document';

/** The Word format whose tracked changes the library does not read. */
const BINARY_WORD = new Set(['.doc', '.dot']);

/**
 * @param {Uint8Array} bytes The file as it is.
 * @param {string} extension What the file is.
 * @returns {{bytes: Uint8Array, kind?: string, count?: number}} What to read in its place, and what
 *   was found: a kind of `losses.mjs`, or nothing when the file has no tracked change.
 */
export function acceptTrackedChanges(bytes, extension) {
	if (!BINARY_WORD.has(extension)) return { bytes };
	let count;
	try {
		const document = new DocDocument(bytes.slice());
		count = document.revisions.length;
		if (!count) return { bytes };
		document.acceptAllRevisions();
		return { bytes: document.serialize(), kind: 'tracked_changes', count };
	} catch {
		// This reader is stricter than the one that draws: a file it refuses may still be drawn.
		return count
			? { bytes, kind: 'tracked_changes_kept', count }
			: { bytes, kind: 'tracked_changes_unchecked', count: 1 };
	}
}
