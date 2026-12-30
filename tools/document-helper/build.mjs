/**
 * Builds the helper: one JavaScript file that needs Node.js and nothing else.
 *
 *     npm ci --ignore-scripts
 *     node build.mjs [--output FOLDER] [--source FOLDER] [--without NN]
 *
 * Writes `document-helper.mjs`, `document-helper.json` (its size, SHA-256 and versions),
 * `licenses/`, and `fonts/` with the pack of `fonts.json`. `--source` builds a source tree as it is, for work on a patch; `--without` leaves
 * one patch out, for that patch's test.
 */
import { createHash } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { build } from 'esbuild';
import { packFonts } from './fonts.mjs';
import { HERE, UPSTREAM, dependencyEdits, patches, preparedSource } from './upstream.mjs';

const PACKAGE = JSON.parse(readFileSync(join(HERE, 'package.json'), 'utf8'));
/** Where a package has a choice of licences, the one CLIO takes. */
const CHOSEN = { jszip: 'MIT', '(MIT OR GPL-3.0-or-later)': 'MIT' };

/** `ooxml-core/area` and the library's own `#name` imports, as files of its source. */
function librarySource(root) {
	const names = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8')).imports;
	return {
		name: 'library-source',
		setup(setup) {
			setup.onResolve({ filter: /^ooxml-core\// }, ({ path }) => {
				const area = join(root, path.slice('ooxml-core/'.length));
				return { path: existsSync(`${area}.ts`) ? `${area}.ts` : join(area, 'index.ts') };
			});
			// `package.json` names the compiled file; its types name the source it comes from.
			setup.onResolve({ filter: /^#/ }, ({ path }) => ({
				path: join(root, names[path].types.replace('./dist/', '').replace(/\.d\.ts$/u, '.ts')),
			}));
			// Its dependencies are this folder's locked ones, wherever the source is.
			setup.onResolve({ filter: /^[^.#/]/ }, ({ path, importer, kind, pluginData }) =>
				pluginData?.ours || !importer.startsWith(root) || path.startsWith('ooxml-core/')
					? undefined
					: setup.resolve(path, { resolveDir: HERE, kind, pluginData: { ours: true } }),
			);
			// Only draws SVG pictures into a saved .ppt, which the helper never writes.
			setup.onResolve({ filter: /^@napi-rs\/canvas$/ }, () => ({ path: 'canvas', namespace: 'absent' }));
			setup.onLoad({ filter: /^canvas$/, namespace: 'absent' }, () => ({
				contents: 'throw new Error("There is no canvas in the documents helper.");',
			}));
		},
	};
}

/** The edits of `patches/dependencies.json`, made while their files are read. */
function dependencyPatches(without) {
	return {
		name: 'dependency-patches',
		setup(setup) {
			for (const edit of dependencyEdits(without)) {
				const home = join(HERE, 'node_modules', edit.package);
				const { version } = JSON.parse(readFileSync(join(home, 'package.json'), 'utf8'));
				const path = join(home, edit.file);
				const parts = readFileSync(path, 'utf8').split(edit.find);
				if (version !== edit.version || parts.length !== edit.count + 1)
					throw new Error(`Patch ${edit.number} no longer applies to ${edit.package} ${version}.`);
				const contents = parts.join(edit.replace);
				// The filter is a coarse one: the file's own path decides.
				setup.onLoad({ filter: /\.m?js$/ }, (file) =>
					file.path === path ? { contents, loader: 'js' } : undefined,
				);
			}
		},
	};
}

/** HarfBuzz looks for its WebAssembly file beside itself; here it is part of the program. */
const shapingEngine = {
	name: 'shaping-engine',
	setup(setup) {
		const path = join(HERE, 'node_modules/harfbuzzjs/dist/index.mjs');
		const start = 'await createHarfBuzz()';
		const parts = readFileSync(path, 'utf8').split(start);
		if (parts.length !== 2) throw new Error('harfbuzzjs starts its engine in another way.');
		const contents = `import wasmBinary from './harfbuzz.wasm';\n${parts.join('await createHarfBuzz({ wasmBinary })')}`;
		setup.onLoad({ filter: /\.m?js$/ }, (file) =>
			file.path === path ? { contents, loader: 'js', resolveDir: dirname(path) } : undefined,
		);
	},
};

/** The package of an input path, or nothing for the helper's and the library's own files. */
const packageOf = (path) => /(?:^|\/)node_modules\/((?:@[^/]+\/)?[^/]+)\//u.exec(path)?.[1];

function writeLicences(folder, root, inputs) {
	mkdirSync(folder, { recursive: true });
	for (const file of ['LICENSE', 'NOTICE', 'THIRD-PARTY-LICENSES'])
		copyFileSync(join(root, file), join(folder, `ooxml-core-${file}.txt`));
	// The engine inside harfbuzzjs, which that package gives no notice of.
	copyFileSync(join(HERE, 'notices/harfbuzz.txt'), join(folder, 'harfbuzz-LICENSE.txt'));
	const names = [...new Set(inputs.map(packageOf).filter(Boolean))].sort();
	const parts = [
		`This program contains ${UPSTREAM.name} ${UPSTREAM.version} (Apache-2.0), changed by CLIO.`,
		`Its source: ${UPSTREAM.repository}, commit ${UPSTREAM.commit}.`,
		`CLIO's changes are the patches in tools/document-helper/patches of`,
		`https://github.com/iowarp/clio-agent:`,
		...patches().map((name) => `  ${name}`),
		...dependencyEdits().map((edit) => `  dependencies.json (${edit.package} ${edit.version}, which is changed too)`),
		'',
		'mtx-decompressor is under the Mozilla Public License 2.0. It is not changed, and its source is',
		`the npm package mtx-decompressor ${PACKAGE.devDependencies['mtx-decompressor']}:`,
		'https://registry.npmjs.org/mtx-decompressor.',
		'jszip is used under the MIT licence.',
	];
	for (const name of names) {
		const home = join(HERE, 'node_modules', name);
		const { version, license } = JSON.parse(readFileSync(join(home, 'package.json'), 'utf8'));
		const file = readdirSync(home).find((entry) => /^licen[cs]e/iu.test(entry));
		parts.push('', '='.repeat(80), `${name} ${version}: ${CHOSEN[name] ?? CHOSEN[license] ?? license}`, '');
		if (file) parts.push(readFileSync(join(home, file), 'utf8').trim());
	}
	writeFileSync(join(folder, 'LICENSES.txt'), `${parts.join('\n')}\n`);
}

/**
 * @param {{output: string, source?: string, without?: string[]}} options
 * @returns {Promise<{file: string, bytes: number, sha256: string, version: string}>}
 */
export async function buildHelper({ output, source, without }) {
	const root = source ? resolve(source) : preparedSource({ without });
	rmSync(output, { recursive: true, force: true });
	const file = join(output, 'document-helper.mjs');
	const { metafile } = await build({
		absWorkingDir: HERE,
		entryPoints: ['src/main.mjs'],
		outfile: file,
		bundle: true,
		platform: 'node',
		format: 'esm',
		target: 'node22',
		minify: true,
		legalComments: 'none',
		metafile: true,
		logLevel: 'error',
		define: {
			HELPER_VERSION: JSON.stringify(PACKAGE.version),
			LIBRARY_VERSION: JSON.stringify(UPSTREAM.version),
		},
		// Some dependencies are CommonJS and ask for Node.js's own modules by `require`.
		banner: {
			js: "import { createRequire as __createRequire } from 'node:module'; const require = __createRequire(import.meta.url);",
		},
		// Not the source's own tsconfig.json, which esbuild reads for a file or not by who asks first.
		tsconfigRaw: { compilerOptions: { strict: true, useDefineForClassFields: true } },
		plugins: [librarySource(root), dependencyPatches(without), shapingEngine],
		loader: { '.wasm': 'binary' },
	});
	writeLicences(join(output, 'licenses'), root, Object.keys(metafile.inputs));
	const data = readFileSync(file);
	const manifest = {
		asset: 'document-helper.mjs',
		version: PACKAGE.version,
		library: `${UPSTREAM.name}@${UPSTREAM.version}`,
		bytes: data.length,
		sha256: createHash('sha256').update(data).digest('hex'),
	};
	writeFileSync(join(output, 'document-helper.json'), `${JSON.stringify(manifest, null, 2)}\n`);
	return { file, ...manifest };
}

if (process.argv[1] && existsSync(process.argv[1]) && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	const { values } = parseArgs({
		options: {
			output: { type: 'string', default: join(HERE, 'dist') },
			source: { type: 'string' },
			without: { type: 'string', multiple: true },
		},
	});
	const built = await buildHelper(values);
	const fonts = await packFonts(join(values.output, 'fonts'));
	console.log(JSON.stringify({ ...built, fonts }, null, 2));
}
