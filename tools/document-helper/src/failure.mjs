/**
 * What the helper answers when it cannot do its work: a fixed reason and a plain sentence.
 * The reasons are `DocumentHelperReason` in `runtime/document_helper_contract.py`.
 */
export class HelperFailure extends Error {
	/**
	 * @param {string} reason One of the contract's reasons.
	 * @param {string} message What happened, for a person.
	 */
	constructor(reason, message) {
		super(message);
		this.reason = reason;
	}
}

const PASSWORD = new Set([
	'password-required',
	'incorrect-password',
	'PasswordRequiredError',
	'IncorrectPasswordError',
	'EncryptedFileError',
	'EncryptedPptError',
]);
const TOO_LARGE = new Set([
	'page-limit',
	'workbook-too-large',
	'PPTX_LOAD_LIMIT',
	'ZIP_BOMB',
	'ZipBombError',
]);

/**
 * The library's error as a typed failure.
 *
 * @param {unknown} error What was thrown.
 * @param {string} otherwise The reason when the error names none.
 */
export function failureOf(error, otherwise) {
	if (error instanceof HelperFailure) return error;
	const message = error instanceof Error ? error.message : String(error);
	const marks = [error?.code, error?.name, error?.cause?.code, error?.cause?.name];
	if (marks.some((mark) => PASSWORD.has(mark)) || /\bis password protected|^Encrypted\b/iu.test(message))
		return new HelperFailure('password_protected', 'The file is protected with a password.');
	if (marks.some((mark) => TOO_LARGE.has(mark)) || /has more than|exceeds|too (?:many|large)/iu.test(message))
		return new HelperFailure('too_large', message);
	if (/no printable pages/iu.test(message))
		return new HelperFailure('empty', 'The workbook has nothing to print.');
	return new HelperFailure(otherwise, message);
}
