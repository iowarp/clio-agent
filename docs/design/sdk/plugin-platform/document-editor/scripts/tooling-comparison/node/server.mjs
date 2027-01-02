/**
 * The document side of one run: one JSON request per line on standard input, one answer per line on
 * standard output. Started inside the run's own fence (see harness/sandbox.py), with the working
 * folder as its current directory. `node server.mjs FORMAT`, or `--script FORMAT FILE` for one script.
 */
import { spawnSync } from 'node:child_process';
import { readFileSync, renameSync, writeFileSync } from 'node:fs';
import { basename, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';

for (const level of ['info', 'debug', 'warn']) console[level] = console.error;
const say = process.stdout.write.bind(process.stdout);
const bytesOf = (file) => new Uint8Array(readFileSync(file));
function save(file, bytes) { writeFileSync(`${file}.part`, bytes); renameSync(`${file}.part`, file); }

if (process.argv[2] === '--script') {
	const [, , , format, file] = process.argv;
	const out = [];
	console.log = (...args) => out.push(args.map((a) => (typeof a === 'string' ? a : JSON.stringify(a))).join(' '));
	const side = await import(`./${format}.mjs`);
	const core = await import(`ooxml-core/${format}`);
	const { globals, save: saved } = await side.scriptGlobals(bytesOf(file));
	const code = readFileSync(0, 'utf8');
	try {
		const AsyncFunction = (async () => {}).constructor;
		const value = await new AsyncFunction(...Object.keys(globals), 'core', code)(...Object.values(globals), core);
		if (value !== undefined) console.log(value);
		save(file, await saved());
		say(JSON.stringify({ text: `${out.join('\n').slice(0, 20000)}\nSaved.` }));
	} catch (error) {
		say(JSON.stringify({ error: `${out.join('\n').slice(0, 4000)}\n${String(error?.stack ?? error).split('\n').slice(0, 4).join('\n')}\nNothing was saved.` }));
	}
	process.exit(0);
}

const format = process.argv[2];
const { batchTools, projectTools } = await import('./tools.mjs');
const side = await import(`./${format}.mjs`);
const project = projectTools(format, process.cwd());
/** A file of the working folder, and no other. */
function inFolder(path) {
	const full = resolve(String(path));
	if (full !== join(process.cwd(), basename(full))) throw new Error(`There is no file ${path} in the working folder`);
	return full;
}
const actions = {
	tools: ({ arm }) => ({ tools: arm === 'A' ? project.tools : batchTools(format) }),
	project: ({ name, input }) => project.handlers.get(name)(input),
	document_read: async ({ input }) => ({ text: await side.read(bytesOf(inFolder(input.path)), input) }),
	edit: async ({ input }) => {
		const file = inFolder(input.path);
		const { bytes, text, refused } = await side.edit(bytesOf(file), input.edits);
		if (bytes) save(file, bytes);
		return refused === input.edits.length ? { error: `${text}\nNothing was changed.`, refused } : { text, refused };
	},
	script: ({ input }) => {
		const ran = spawnSync(process.execPath, [fileURLToPath(import.meta.url), '--script', format, inFolder(input.path)], { input: input.code, timeout: 60_000, encoding: 'utf8', maxBuffer: 16e6 });
		if (ran.error?.code === 'ETIMEDOUT') return { error: 'The script took longer than 60 seconds. Nothing was saved.' };
		try { return JSON.parse(ran.stdout); } catch { return { error: `The script ended: ${ran.stderr.slice(-1000)}` }; }
	},
};
for await (const line of createInterface({ input: process.stdin })) {
	const request = JSON.parse(line);
	let answer;
	try { answer = await actions[request.action](request); } catch (error) { answer = { error: String(error?.message ?? error) }; }
	say(`${JSON.stringify(answer)}\n`);
}
