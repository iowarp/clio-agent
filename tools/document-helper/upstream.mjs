/**
 * The pinned source of `ooxml-core` with CLIO's patches on it, in `.upstream/`.
 *
 * The source is fetched by its commit, whose hash Git checks, and compared with the SHA-256 in
 * `upstream.json`. Then every patch is checked and applied, in the order of its number. A
 * patch that no longer applies fails the build. The published package holds only compiled
 * chunks with hashed names, so patches are written against this source.
 */
import { execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

export const HERE = fileURLToPath(new URL('.', import.meta.url));
export const UPSTREAM = JSON.parse(readFileSync(join(HERE, 'upstream.json'), 'utf8'));
const PATCHES = join(HERE, 'patches');
/** Tests and their files are three quarters of the source, and nothing here reads them. */
const UNREAD = ['__fixtures__/', 'fixtures/', '__tests__/', 'test-support/', '*.test.ts'];

const git = (folder, ...args) =>
	execFileSync('git', ['-c', 'core.autocrlf=false', '-c', 'gc.auto=0', '-C', folder, ...args], {
		encoding: 'utf8',
		stdio: ['ignore', 'pipe', 'inherit'],
		maxBuffer: 64 * 1024 * 1024,
	}).trim();

/** Every patch's file name, in the order they are applied. */
export const patches = () =>
	existsSync(PATCHES) ? readdirSync(PATCHES).filter((name) => name.endsWith('.patch')).sort() : [];

/**
 * Changes to the library's own dependencies, which are published as minified files: each names
 * the text it replaces and how often it is there, and fails the build when that is not so.
 */
export function dependencyEdits(without = []) {
	const edits = JSON.parse(readFileSync(join(PATCHES, 'dependencies.json'), 'utf8'));
	return edits.filter(({ number }) => !without.includes(number));
}

function fetchSource(folder) {
	rmSync(folder, { recursive: true, force: true });
	mkdirSync(folder, { recursive: true });
	git(folder, 'init', '--quiet');
	git(folder, 'remote', 'add', 'origin', UPSTREAM.repository);
	git(folder, 'sparse-checkout', 'set', '--no-cone', `/${UPSTREAM.folder}/`, ...UNREAD.map((path) => `!${path}`));
	git(folder, 'fetch', '--quiet', '--depth', '1', '--filter=blob:none', 'origin', UPSTREAM.commit);
	git(folder, 'checkout', '--quiet', '--detach', UPSTREAM.commit);
}

/** One SHA-256 over the name and the bytes of every source file. */
function sourceHash(folder) {
	const root = join(folder, UPSTREAM.folder);
	const names = readdirSync(root, { recursive: true, withFileTypes: true })
		.filter((entry) => entry.isFile())
		.map((entry) => relative(root, join(entry.parentPath, entry.name)).split(sep).join('/'))
		.sort();
	const hash = createHash('sha256');
	for (const name of names)
		hash.update(`${name}\0${createHash('sha256').update(readFileSync(join(root, name))).digest('hex')}\n`);
	return hash.digest('hex');
}

/** The numbers a patch's header says it is written on top of (`Needs: 05, 06`). */
const needs = (patch) =>
	/^Needs: (.+)$/mu.exec(readFileSync(join(PATCHES, patch), 'utf8').split('\n---\n', 1)[0])?.[1].split(', ') ??
	[];

/**
 * The folder of the library's source, patched.
 *
 * @param {{without?: string[]}} options Numbers of patches to leave out, which a patch's own test
 *   does to show the fault it fixes. The patches that need one of them are left out with it.
 *   Such a tree has its own folder.
 */
export function preparedSource({ without = [] } = {}) {
	const skipped = new Set(without);
	const name = [UPSTREAM.version, ...without.map((number) => `without-${number}`)].join('-');
	const folder = join(HERE, '.upstream', name);
	if (!existsSync(join(folder, '.git'))) fetchSource(folder);
	git(folder, 'reset', '--quiet', '--hard', UPSTREAM.commit);
	git(folder, 'clean', '--quiet', '-fd');
	const found = sourceHash(folder);
	if (found !== UPSTREAM.sha256)
		throw new Error(`The source of ${UPSTREAM.tag} has SHA-256 ${found}, not ${UPSTREAM.sha256}.`);
	for (const patch of patches()) {
		if (needs(patch).some((number) => skipped.has(number))) skipped.add(patch.slice(0, 2));
		if (skipped.has(patch.slice(0, 2))) continue;
		git(folder, 'apply', '--check', join(PATCHES, patch));
		git(folder, 'apply', join(PATCHES, patch));
	}
	return join(folder, UPSTREAM.folder);
}
