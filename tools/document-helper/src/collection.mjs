/**
 * One font of a collection (`.ttc`, `.otc`) as a font file of its own. The PDF writer reads the
 * first font of a collection only, and most Asian fonts of Windows and macOS are in one.
 */
const COLLECTION = 0x74746366; // 'ttcf'

/**
 * @param {Uint8Array} data A font file.
 * @param {number} face Which font of a collection; ignored for a plain font.
 * @returns {Uint8Array | undefined} The font, or nothing when the collection has no such face.
 */
export function fontFace(data, face) {
	const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
	if (data.length < 16 || view.getUint32(0) !== COLLECTION) return data;
	if (face >= view.getUint32(8)) return undefined;
	const start = view.getUint32(12 + face * 4);
	const count = view.getUint16(start + 4);
	const directory = 12 + count * 16;
	const tables = Array.from({ length: count }, (_, index) => {
		const record = start + 12 + index * 16;
		return { record, offset: view.getUint32(record + 8), length: view.getUint32(record + 12) };
	});
	const size = tables.reduce((total, { length }) => total + ((length + 3) & ~3), directory);
	const out = new Uint8Array(size);
	out.set(data.subarray(start, start + directory));
	const written = new DataView(out.buffer);
	let at = directory;
	for (const [index, { offset, length }] of tables.entries()) {
		out.set(data.subarray(offset, offset + length), at);
		written.setUint32(12 + index * 16 + 8, at);
		at += (length + 3) & ~3;
	}
	return out;
}
