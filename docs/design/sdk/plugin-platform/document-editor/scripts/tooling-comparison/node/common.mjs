export const clip = (text, n) => (text.length > n ? `${text.slice(0, n)}…` : text);
export class Refused extends Error {}
export function fail(n, message) {
	throw new Refused(message.endsWith('.') ? message : `${message}.`);
}
export function need(n, op, ...names) {
	for (const name of names) if (op[name] === undefined || op[name] === '') fail(n, `${op.op ?? op.type} needs ${name}`);
}
/** Pixel size and type of a PNG or JPEG. */
export function imageSize(b) {
	const view = new DataView(b.buffer, b.byteOffset, b.byteLength);
	if (b[0] === 0x89 && b[1] === 0x50) return { width: view.getUint32(16), height: view.getUint32(20), type: 'image/png' };
	if (b[0] !== 0xff || b[1] !== 0xd8) return undefined;
	for (let at = 2; at < b.length - 9; ) {
		const marker = b[at + 1];
		if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) return { height: view.getUint16(at + 5), width: view.getUint16(at + 7), type: 'image/jpeg' };
		at += 2 + view.getUint16(at + 2);
	}
	return undefined;
}

/**
 * Runs edits one by one for Word and PowerPoint: one that is refused does not stop the others.
 * `apply` returns the line that says what it did.
 */
export function eachEdit(edits, apply) {
	const lines = [];
	let refused = 0;
	edits.forEach((edit, i) => {
		try {
			lines.push(`${i + 1}. done: ${apply(edit, i + 1)}`);
		} catch (error) {
			if (!(error instanceof Refused)) throw error;
			refused++;
			lines.push(`${i + 1}. refused: ${error.message}`);
		}
	});
	return { lines, refused };
}
