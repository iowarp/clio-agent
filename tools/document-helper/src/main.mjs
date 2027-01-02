/**
 * CLIO's documents helper: one process answers one request and ends.
 *
 * The request is JSON on standard input or in the file named as the only argument; the answer
 * is one line of JSON on standard output. Both are the types of
 * `clio_agent/runtime/document_helper_contract.py`. It reads the source and the font files it
 * needs, writes one file in the output folder, and opens no connection.
 */
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { dirname } from 'node:path';
import { HelperFailure, failureOf } from './failure.mjs';
import { convert } from './convert.mjs';
import { modernize } from './modernize.mjs';
import { recalculate } from './recalculate.mjs';
import { checkContainer, parseRequest, requestText } from './request.mjs';

// Standard output carries the answer and nothing else.
for (const level of ['log', 'info', 'debug']) console[level] = console.error;

const ACTIONS = { convert, modernize, recalculate };

/** `wx` refuses to replace a file: the caller gives each run a folder of its own. */
function write(output, data) {
	mkdirSync(dirname(output), { recursive: true });
	const partial = `${output}.part`;
	try {
		writeFileSync(output, '', { flag: 'wx' });
	} catch (error) {
		throw new HelperFailure('invalid_request', `The output cannot be written: ${error.message}`);
	}
	try {
		writeFileSync(partial, data);
		renameSync(partial, output);
	} catch (error) {
		rmSync(partial, { force: true });
		rmSync(output, { force: true });
		throw error;
	}
}

async function answer() {
	const request = parseRequest(requestText(process.argv[2]));
	const bytes = new Uint8Array(readFileSync(request.source));
	checkContainer(bytes, request);
	const { data, extension, result } = await ACTIONS[request.action](bytes, request);
	const output = extension ? request.output.replace(/\.[^.]+$/u, extension) : request.output;
	write(output, data);
	return { output, ...result };
}

let reply;
try {
	reply = { ok: true, ...(await answer()) };
} catch (error) {
	const failure = failureOf(error, 'helper_failed');
	if (failure.reason === 'helper_failed') console.error(error);
	reply = { ok: false, reason: failure.reason, message: failure.message };
}
process.stdout.write(
	`${JSON.stringify({ ...reply, helper_version: HELPER_VERSION, library_version: LIBRARY_VERSION })}\n`,
);
