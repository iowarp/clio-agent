# The documents helper in CI and in a release

`.github/workflows/document-helper.yml` builds the program, and everything in CI that needs it
takes the build from there.

## The build

One Linux runner is enough: the program is the same file on every system. It needs `github.com`
(Git, for the pinned commit of `ooxml-core`), `registry.npmjs.org`, and for the fonts
`raw.githubusercontent.com` and one of the addresses of the Liberation archive in `fonts.json`.
Behind a proxy set `NODE_USE_ENV_PROXY=1`. It needs no Office suite.

1. **Node.js and the packages.** The version is the one CLIO installs with
   `nodejs-wheel-binaries`; the workflow reads it from `document_stack/pyproject.toml`.

   ```sh
   cd tools/document-helper
   npm ci --ignore-scripts
   ```

2. **The program.** It fetches the commit in `upstream.json`, compares the source with the SHA-256
   there, runs `git apply --check` for every patch before it applies it, checks the edits of
   `patches/dependencies.json`, and bundles. It then downloads the font pack of `fonts.json` (once:
   `.fonts/` keeps it) and compares every file with its SHA-256. Any of these that does not hold
   fails the job.

   ```sh
   node build.mjs
   ```

3. **The checksum.** A second build has to give the same file as `document-helper.json` names. When
   it does not, look for a module that esbuild learns about in two ways: what it knows of a file
   (`sideEffects`, `type`) comes from the first import that reaches it. A plugin that answers for
   a path esbuild also finds itself does that; `librarySource` in `build.mjs` uses aliases.

4. **The artifact** `document-helper`: `dist/` as it is.

## The tests

They run on a pull request that changes the helper or its Python side (the workflow has the
list), and on nothing else.

- `npm test`, for the built file. Those of a patch also build the helper without it and expect the
  fault. Allow twenty minutes.
- On Linux, Windows and macOS, the PDFs against those Microsoft Office made of the same files, and
  the values against those Excel stored, with the files in the repository:

  ```sh
  uv run --frozen --no-sync python -B scripts/run_tests.py \
    tests/test_runtime/test_document_helper.py tests/test_runtime/test_document_fonts.py \
    tests/test_runtime/test_document_fidelity.py \
    tests/test_runtime/test_document_recalculation.py -q -rs
  ```

  Everywhere else these are skipped, as the program is not built there. Here the only skips
  allowed are those that name `CLIO_DOCUMENTS_CORPUS`: the larger files are for work on the
  library.

## Who takes the build

The helper is part of CLIO: its wheel carries `dist/` as `clio_agent/_document_helper/`, and its
source archive as `tools/document-helper/dist/`. `hatch_build.py` puts it there and fails when it
was not built. Nothing is published or downloaded apart from CLIO. It adds 8.8 MB to the wheel
(21.5 MB installed), 4.0 MB of them (8.1 MB) the fonts.

- `release.yml` (the wheel on PyPI), `clio-bundles.yml`, `desktop-bundle-smoke.yml`,
  `macos-bundle-smoke.yml` (the runtimes, which install that wheel) and `ci.yml` (the packaged
  coding agent) put the artifact in `tools/document-helper/dist/` before they build.
- `document-runtime.yml` puts it in the same folder of its checkout. `install-matrix.yml` names it
  in `CLIO_DOCUMENT_HELPER` for the source installs.
- `docker/Dockerfile.clio-api` builds it in a stage of its own, with the same Node.js version.

A source install has no build of it: the installer and the first preview say what to run.

## A newer `ooxml-core`

CLIO follows the library's releases, and each move deletes the patches the release has made unnecessary.

1. Change `version`, `tag`, `commit` and `sha256` in `upstream.json`. When the bundle then names a package
   it cannot find, the library has begun to use it: add it to `package.json` at the version the
   library's own `package.json` has (`zod`, with 3.11.0). Change no other package.
2. Apply the patches in order. One that does not apply is made again against the new source.
3. For each patch, build without it and run its test file. When the whole test passes without the
   patch, the release has corrected the fault: delete the patch, its row and its section in
   `patches/README.md`. When a part of it passes, make the patch and its text what is left.
4. Run `npm test`, the document tests with the archive, and `e2e/test_document_preview.py`, and compare
   every pair with the release before. A pair that got worse is an issue for the library.
