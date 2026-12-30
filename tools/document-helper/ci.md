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

3. **The checksum and the pin.** A second build has to give the same file as
   `document-helper.json` names, and the packed build has to be the archive that
   `document_helper_install.py` pins. A change to the program therefore changes `version` in
   `package.json` and the pin with it.

   ```sh
   python scripts/document_helper_pack.py --output DIR --check
   ```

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

- `clio-bundles.yml`, `desktop-bundle-smoke.yml` and `macos-bundle-smoke.yml` put it in
  `tools/document-helper/dist/`, from where `install/build-gact-runtime.*` lays it into the
  runtime (`install/lay_document_helper.py`), as `documents/document-helper/`: 21.5 MB, and 8.8 MB
  in the download, 8.1 MB and 4.0 MB of them the fonts.
- `document-runtime.yml` puts it in the same folder of its checkout. `install-matrix.yml` names it
  in `CLIO_DOCUMENT_HELPER` for the source installs.

A `pip`, `uv` or source install downloads the pinned archive the first time it needs it. It is
published by hand, once for each version, as the only file of the release
`document-helper-<version>`, before the first CLIO that pins it is released:
`scripts/document_helper_pack.py` makes it. The licences and fonts are in it, beside the program.

## A newer `ooxml-core`

Change `version`, `tag` and `commit` in a copy of `upstream.json` to the newest release, build once
for each patch left out, and run that patch's test file. A patch whose test passes without it is
one to delete.
