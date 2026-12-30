# Brief: prove on Windows and macOS that CLIO installs, updates and leaves without LibreOffice

Work in a clio-agent checkout of the branch `plugin-platform`, with its submodules. Linux is
proven for a release install, a source install over it, a conversion and an uninstall, all from
`install.sh`. This brief is for one Windows (x64) and one macOS 15 or later (Apple Silicon)
computer, with no LibreOffice of the person's own if possible. Make no live model call: leave
CLIO without a signed-in provider, or use `scripts/scripted_model_server.py`.

## What was built

- The documents helper is part of CLIO: the wheel carries the program, its fonts and licences as
  `clio_agent/_document_helper/` (21.5 MB), and the runtime of every bundle installs that wheel.
  `hatch_build.py` puts it there and fails when `tools/document-helper` was not built. Nothing
  is downloaded for it. A source install has no build: the installer and the first preview say
  what to run.
- `install.ps1` and `install.sh` fetch nothing of LibreOffice, and skip an `office` line in an
  older release's plan. `install/prepare-tools.ps1` is the old `prepare-office.ps1`.
- An update deletes `document-office`, `document-office-profiles`, `lo` and
  `office-fontconfig` in CLIO's cache folder: the installer's package step does it, and the
  server in the background after its first chat or first idle minutes. The uninstallers delete
  them too. A LibreOffice in `Program Files` or `/Applications` is never touched.

The cache folder (`<cache>` below) is `%LOCALAPPDATA%\clio-agent\cache` or
`~/Library/Caches/clio-agent`; for the Windows Desktop it is `data\clio-agent\cache` in the
install folder.

## 0. Get the pieces

```sh
gh workflow run document-helper.yml --ref plugin-platform      # artifact: document-helper
gh workflow run desktop-bundle-smoke.yml --ref plugin-platform # Windows: development-desktop-windows-latest
gh workflow run macos-bundle-smoke.yml --ref plugin-platform   # macOS: macos-source-dmg
```

Download the artifacts with `gh run download`. Or build here: `npm ci --ignore-scripts` and
`node build.mjs` in `tools/document-helper`, then `install/build-gact-runtime.ps1 -Out <folder>
-Source <checkout>` or `CLIO_AGENT_SOURCE=<checkout> bash install/build-gact-runtime.sh <folder>`,
and the steps after it in the workflow. The build must end with "portable runtime ready" and have
the folder `clio_agent/_document_helper` in the runtime's `site-packages`. A runtime build with
`tools/document-helper/dist` moved away must fail, with what to run.

```sh
uv build --wheel
uv run --no-project --python 3.14 --with pytest pytest -q -c install/tests/pytest.ini install/tests
python scripts/check_no_libreoffice.py
```

All three must pass. On Windows also parse the scripts in Windows PowerShell 5.1, not only in `pwsh`:
`[void][ScriptBlock]::Create((Get-Content -Raw install\install.ps1))`, and the same for
`uninstall.ps1`, `prepare-tools.ps1` and `build-gact-runtime.ps1`.

## 1. A fresh Desktop install

Windows: run the setup with `/S /D=<a new folder>`, with `CLIO_INSTALL_DOWNLOADS` naming the
folder with the runtime archive the workflow made. macOS:
`bash install/install.sh --desktop-package <dmg>`, with `CLIO_DESKTOP_DIR` a new folder.

- `clio_agent/_document_helper/document-helper.mjs` is in the installed runtime, and nothing
  named `document-helper` is in `<cache>`.
- There is no `<cache>/document-office`, no download from `documentfoundation.org` or of an
  `office-*` or `LibreOffice*` file in the log, and no `soffice` process at any time
  (`Get-Process soffice*`, `pgrep -l soffice`).
- `GET /v1/health`: the `managed_packages` row becomes ready, and its `progress.components` has
  neither `office` nor `helper`.
- macOS: `codesign --verify --deep --strict` still passes after the first document preview, and
  `uv run --no-project --python 3.14 scripts/smoke_macos_bundle.py "<app>" --bundled --exercise`
  passes. Its last stage converts a Word file and calculates a workbook.
- Note the size of the download beside that of the last release (v0.9.7.8), and the seconds to
  the first ready window.

## 2. The first document preview

Put `tests/fixtures/documents/corpus` (any `.docx`, `.pptx` and `.xlsx` of it) in a workspace and
open each from the file tree. The pages must appear, with the text of the file, and with letters
of the right width where the file asks for Calibri or Cambria. Close CLIO and open one again: it
opens at once.

For the installed environment without the app, run its Python on
`scripts/qualification/document_runtime/verify_install.py <workspace>`. Each line
`render of ...: document-helper 1.0.0, sandbox {...}` must have `reads_limited: True` and
`network_closed: True`. If one is false, the log has `document_helper_not_confined`: write down
the reason, and see [the brief on reads](reads.md).

## 3. An update from the last release

Install v0.9.7.8 with its Desktop setup or image (published), start it, open a Word file, and wait
until `<cache>/document-office` is there (on macOS also `document-office-profiles`). Then install
the new build over it, with the app closed, and once more with it open.

- The conversation and its files are there, and the Word file opens.
- After the first chat, or five idle minutes, the four folders above are gone from `<cache>`. On
  Windows a file still in use may stay until the next start; after a second start nothing is left.
- `Get-Process soffice*` / `pgrep soffice` finds nothing: an old process must not outlive the
  update.
- A LibreOffice the person installed still starts.

Do the same with the script: `install.ps1 -Version 0.9.7.8`, then
`install.ps1 -Source -Ref plugin-platform`; `install.sh` likewise.

## 4. The source install

`install.ps1 -Source -Ref plugin-platform` and `install.sh --source --ref plugin-platform`, with
`CLIO_PREFIX`, `CLIO_BIN_DIR` and `CLIO_AGENT_HOME` new folders. It ends with a warning that names
the folder and the two commands that build the helper. Before them a Word file answers
`helper_missing` with the same commands; after them it opens, without a restart. On Windows the output has "Managed-tool preparation completed in ... s (setup
... s, ... packages ... s ...)", and the later package step says that it reuses those packages. Run it
again: nothing is downloaded a second time.

## 5. Uninstall

Make the four folders by hand in `<cache>`, each with a file in it, then run `clio uninstall`
(`-Yes`, `--yes`) without a purge option: they are gone, the rest of the cache is not, and the
command does not fail. With `-PurgeCaches` / `--purge-caches` the whole cache folder is gone. Remove
the Windows Desktop from Settings > Apps, and on macOS run `uninstall.sh --desktop`: no process of
CLIO is left.

## Report

For each system: its version and build, the commands as run, the last line of each check in step 0,
the two download sizes, the seconds of steps 1 and 3, the `sandbox` part of one conversion, each
file you changed and why, and what you could not check. Remove what you created.
