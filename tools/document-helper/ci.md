# The documents helper in CI and in a release

This is a job description. No workflow file runs it yet.

## Job `document-helper`

Runs on a pull request that changes the helper or its Python side, and on nothing else:

- `tools/document-helper/**`
- `src/clio_agent/runtime/document_helper_contract.py`, `src/clio_agent/runtime/document_fonts.py`
- `tests/test_runtime/test_document_{helper,fonts,fidelity,recalculation}.py`,
  `scripts/documents_corpus.py` and `tests/fixtures/documents/**`

A release does not compare documents with Office again. It takes the program this job built for the
same sources, and runs steps 1 to 3 when there is none. Everywhere else the Python tests of step 4
are skipped, and say that the helper was not built. One Linux runner
(`ubuntu-24.04`) is enough for the build: the program is the same file on every system. The tests of
step 4 also run on `windows-latest` and `macos-latest`, with the file of step 2.

It needs `github.com` (Git, for the pinned commit of `ooxml-core`), `registry.npmjs.org`, and for
the fonts `raw.githubusercontent.com` and one of the addresses of the Liberation archive in
`fonts.json`. Behind a proxy set `NODE_USE_ENV_PROXY=1`. It needs no LibreOffice and no Microsoft
Office.

1. **Node.js and the packages.** The version is the one CLIO installs with
   `nodejs-wheel-binaries`; change both together.

   ```sh
   # actions/setup-node with node-version: 24.19.0
   cd tools/document-helper
   npm ci --ignore-scripts
   ```

2. **The build.** It fetches the commit in `upstream.json`, compares the source with the SHA-256
   there, runs `git apply --check` for every patch before it applies it, checks the edits of
   `patches/dependencies.json`, and bundles. It then downloads the font pack of `fonts.json` (once:
   `.fonts/` keeps it) and compares every file with its SHA-256. Any of these that does not hold
   fails the job.

   ```sh
   node build.mjs
   ```

3. **The checksum.** A second build has to give the same file as `document-helper.json` names.

   ```sh
   node build.mjs --output "$RUNNER_TEMP/again"
   test "$(jq -r .sha256 dist/document-helper.json)" = "$(sha256sum dist/document-helper.mjs | cut -d' ' -f1)"
   cmp dist/document-helper.json "$RUNNER_TEMP/again/document-helper.json"
   ```

4. **The tests**, for the built file. Those of a patch also build the helper without it and expect
   the fault. Allow twenty minutes.

   ```sh
   npm test
   cd ../..
   uv run --frozen --no-sync python -B scripts/run_tests.py \
     tests/test_runtime/test_document_helper.py tests/test_runtime/test_document_fonts.py \
     tests/test_runtime/test_document_fidelity.py \
     tests/test_runtime/test_document_recalculation.py -q -rs
   ```

   The Python tests are skipped where the program was not built, as in the ordinary contract job.
   Here the only skips allowed are those that name `CLIO_DOCUMENTS_CORPUS`: this job has the files
   in the repository and no archive. The larger files are for work on the library. One pair fails
   today and keeps the job red until it is decided: `lean-sectors-pt` names Georgia, which the pack
   has no font of the same widths for.

5. **What the job keeps:** `dist/` as an artifact, for the release job and for the comparison with
   Microsoft Office's PDFs.

## A newer `ooxml-core`

A weekly job changes `version`, `tag` and `commit` in a copy of `upstream.json` to the newest
release, builds once for each patch left out, and runs that patch's test file. A patch whose test
passes without it is one to delete. It opens no pull request itself.

## Proposal: where the program is published

The same way as the prepared Office tree today (`scripts/build_office_tree.py`): one asset of
CLIO's own GitHub release, named by a small manifest that `scripts/release_install_plan.py` turns
into a line of the install plan. It differs in two ways: there is one asset for all systems, and a
release without it fails, because nothing takes its place.

```sh
version="$(jq -r .version dist/document-helper.json)"
name="document-helper-$version.tar.gz"
mkdir -p "$RUNNER_TEMP/pack" && cp -r dist "$RUNNER_TEMP/pack/document-helper"
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
  -C "$RUNNER_TEMP/pack" -cf - document-helper | gzip -9n > "$RUNNER_TEMP/$name"
jq -n --arg asset "$name" \
  --arg sha256 "$(sha256sum "$RUNNER_TEMP/$name" | cut -d' ' -f1)" \
  --argjson archive_bytes "$(stat -c %s "$RUNNER_TEMP/$name")" \
  --arg url "$RELEASE_URL/$name" \
  '{asset: $asset, sha256: $sha256, archive_bytes: $archive_bytes, url: $url}' \
  > "$RUNNER_TEMP/document-helper.pack.json"
```

- The archive has one folder, `document-helper/`, with `document-helper.mjs`,
  `document-helper.json`, `licenses/` and `fonts/` (20 fonts, 7.1 MB, under the SIL Open Font License
  1.1). The licences have to stay beside the program and the fonts.
- `release_install_plan.py` gets `--helper-pack` and writes a `helper` line in place of the `office`
  line, for every target.
- The desktop bundles hold the folder unpacked: it is 21 MB, and 8.4 MB in the download, 7.1 MB and
  3.7 MB of them the fonts.
- The server finds the program in its document tools' folder and compares it with the SHA-256 in
  `document-helper.json` after unpacking. `helper_version` in every answer tells the PDFs of two
  versions apart.
