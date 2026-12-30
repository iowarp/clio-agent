Nothing was changed, installed or started. I read the `ooxml-core` package as a stream from the npm registry and did not run it.

- **Ready to build:** the helper, fonts, recalculation, deletions and install changes need none of the missing rework plans. Resolvers, `composer`, `surfaces` and moving `DocumentStore` do.
- **Biggest surprises:**
  - `ooxml-core` is 267 MB unpacked, so it must be bundled.
  - The only Carlito, Caladea and Liberation fonts I found come inside LibreOffice.
  - Markdown and HTML to PDF also falls back to LibreOffice.
  - The "no network" flag on conversions is not enforced today.

Paths are relative to `/home/user/clio-agent`, with `DS` = `src/clio_agent/runtime/document_stack`, `RT` = `src/clio_agent/runtime` and `GD` = `src/clio_agent/gact/documents`. `TUI` = `/home/user/gact-tui` and `MKT` = `/home/user/clio-agent-marketplace/plugins`.

## 1. What exists

**The plan's "Today" numbers**
- Document stack: correct (17 Python files, about 4,568 lines, plus locks and manifests). The LibreOffice-only part is exactly 3,136 lines: 8 stack files (2,753), `RT/document_office.py` (79) and `RT/sandbox_office_seatbelt.py` (304).
- `RT/document_*.py`: 6 files, 2,164 lines (plan: 2,160). LaTeX: 11 files, 3,186 lines (plan: 12 and 3,183).
- `GD/*.py` is now 28 files and 6,620 lines (plan: 16 and 3,858). It holds about a dozen comment modules the plan treats as already moved to the kernel. `store.py` is 690 lines.
- The six `native_tool` claims are confirmed in `MKT/{document-runtime,pdf,latex}/ai.iowarp.clio/tools/builtin.py`.
- The latex-and-document-comments and comments-and-visual-feedback plans, with addenda, **are** in the repository under `docs/design/sdk/`. `live-documents-plan.md` and `plans/rework/`: not found.

**Corrections to the plan's file lists**
- The installer download functions other code borrows are not in `office_fetch.py`. They are in `DS/office.py`: `INSTALLER_DOWNLOADS` :168, `INSTALLER_PLAN_CAPABILITY` :172, `_await_installer_file` :177, `installer_download` :231.
  - Borrowers: `RT/document_runtime.py:458`, `RT/document_venv.py:95`, `gact/browser/driver.py:329`. `scripts/release_install_plan.py:41,69` reads the constants from the source text.
- Missing from the delete and edit lists:
  - Python: `RT/office_bootstrap.py` (60 lines; also CI at `ci.yml:157-163`), `RT/execution_environment.py:95-98`, `RT/package_preparation.py` (texts), `DS/smoke.py`, `DS/inspection.py:306`, `RT/sandbox_net.py:129`.
  - Scripts and lists: `scripts/release_install_plan.py`, `scripts/qualification/document_runtime/*`, `.env.example:482-483`, `RT/server_imports.txt:1631`, `pyproject.toml:54,172,272-281`.
  - Copies: `site/public/install.{sh,ps1}`.

**Callers of the LibreOffice paths**
- Render and recalculate: `DS/cli.py:51,102`, `GD/renditions.py:190-250`. Both end in `office_convert` (`DS/process.py:632`).
- `render_pdf` is reached from `routes/documents.py:86`, `artifacts/designation_tool.py:146`, `documents/latex/paper.py:46` and `comment_sessions.py:184`. File previews (`GD/file_previews.py`) use the same converter.
- Provisioning: `RT/document_office.py:52`, `document_runtime.py:836`, `document_install.py:136-192`, `managed_packages_bg.py:158,338-396`, `document_install_receipt.py:69-100,157-161`.
- Readiness: `DS/inventory.py:40,174-207`, `document_runtime.py:~795`, `office_checked` in `document_install.py:180`.
- Fence: `sandbox.py:592,609,664,683,734-768,789`, `confined_tools.py:47`, `sandbox_diagnosis.py:55,90,235,654`.
- Settings: `CLIO_DOCUMENT_OFFICE_ROOT` and `CLIO_DOCUMENT_OFFICE_PROFILES` are read by name. `CLIO_DOCUMENT_SOFFICE` is built dynamically at `DS/process.py:578`, so a search misses that read.

**Install, bundle, uninstall and CI**
- `install/install.sh`: prefetch :153-407, source and desktop downloads :1294-1381,1962-1989, texts :1841-2179.
- `install/install.ps1`: :75-152, :1059-1065, :1389-1433, :1500-1553, :1847-1949, :2256-2335, :2709-2736, :2846.
- Also `lay_office.py` (67), `prepare-office.ps1` (17), `build-gact-runtime.ps1:47,400-411`, `prune_documents.py:5,21`, `interleave_runtime.py:6`, `uninstall.sh:13,598-603`, `uninstall.ps1:12`.
- The released Windows bundle does not embed LibreOffice: `clio-bundles.yml:298` does not pass `-IncludeDocuments`. The comments claiming it does are stale.
- `.github/workflows`: `clio-bundles.yml:315-346,826-893`, `install-matrix.yml:23-30`, all of `document-runtime.yml`, `ci.yml:157-163`.
- `scripts/`: `build_office_tree.py` (110), `office_userland_lock.py` (382), `release_install_plan.py:90-215`.
- TUI: `installer_runtime_stop.rs:77-78,667`; `runtime_pack.rs:455,517-~575` (`prescan_office`); `execution_install.rs:313,409,697`; `document-workspace.tsx:179`; `use-office-preparation.ts`; `workspace-office-preview.tsx`; `messages.po`.
- Recorded sizes: 298 MB (Mac image), 373 MB (Windows MSI), about 139 MB (prepared Linux tree), about 200 MB (prepared Windows tree), about 600 MB unpacked.

**What needs the rework, and what does not**

| Part | On today's code | How |
| --- | --- | --- |
| Helper, PDFs, recalculation, fonts, deletions, install | Yes | Behind the existing `render_pdf` and `cli.py` |
| Plugins in the new class form, `Runtime.documents`, presentations | Yes, after the files plan | Attribute replaces `PLUGIN_RUNTIMES` (`managed_runtimes.py:51`) |
| `MarkResolver`, `composer`, `surfaces` | No | Keep the working code in `GD/anchor_*.py`, `office_map.py`, `native_comments.py`, `comment_*.py` and `latex/anchor_source_map.py` |
| Moving `DocumentStore`; package inspector; health source | No | No capability for them in the hooks plan's `PluginHost` table |
| Viewer per format | Not needed | The views plan moves only the Science log, 3D and HDF5 |

- **Conflict over tools:** the documents plan deletes the six `native_tool` claims. The hooks plan says `native_tool` stays until the rework.
- **Recommendation:** convert the plugins to the class form, list the existing tools in it, and leave the engines in the server.

## 2. The helper

**`ooxml-core` today**
- 3.8.1, Apache-2.0, Node &gt;= 22.3, published 2026-12-30. It has 154 versions since 2026-10-02 and one listed maintainer. The comparison of 2026-12-25 used about 3.4.1 or 3.5.0, so it must be repeated on the pinned version.
- 64 MB archive, 267 MB unpacked, 15,486 files, 21 runtime dependencies (`emf-converter` alone 7.3 MB). Adding it to `DS/package.json` would undo the lighter install.
- The code the helper can load, unminified and without dependencies, is 12.5 MB (3.2 MB gzipped). Counting everything loaded on demand it is at most 39 MB (10.4 MB gzipped).
- So bundle it once at build time (for example with esbuild) and ship only the result.

**Every name in the plan exists**

| Name | Import from |
| --- | --- |
| `exportXlsxPdf(workbook, options)` | `ooxml-core/xlsx/pdf-export` |
| `exportDocxPdf(model, options)` | `ooxml-core/docx/pdf-export` |
| `exportPptxFilePdf(bytes, options)`: `.pptx`, `.ppt`, `.odp` | `ooxml-core/pptx/pdf-export` |
| `createCalcEngine` | `ooxml-core/xlsx` (there is no `xlsx/formula` import path) |
| `loadDocument`: docx, doc, rtf, odt, fodt | `ooxml-core/docx/load` |
| `loadWorkbook`, `saveWorkbook`: xlsx, xls, ods, csv, xlsb | `ooxml-core/xlsx/load` |

- The Excel and Word exporters take a loaded model; only the PowerPoint one takes bytes. The xlsx report lists `substitutedFonts` and `omitted`, which can drive a notice to the person.
- Set `now` for identical bytes on every run, and `defaultPaperSize`.

**Node.js:** `nodejs-wheel-binaries==24.19.0` in `DS/pyproject.toml`, found by `_managed_node` (`document_runtime.py`) and `DS/inventory.py:_node`. pnpm is pinned at 12.9.1.

**How it runs and is fenced today**
- *Agent path:* `run_document_helper` starts `cli.py` in the shell profile with `NET_ALLOW_RECORD`.
- *Preview path:* `run_confined` starts the converter with `NET_DENY`, and with no fence at all when there is no workspace.
- **`net_policy` is only recorded** (its one use is `sandbox.py:812`), so `NET_DENY` blocks nothing itself. LaTeX uses the working mechanism, `restrict_child_hosts` (`latex/build.py:157`). The helper needs it with an empty list.
- Reads are "anywhere" by default (`read_rules.py:473`), so "no files but its program and data" needs a new narrow profile.
- **Recommendation:** one Node process per conversion through the existing `run()`, which already handles cancelling, killing and stall messages. A `helper_convert(source, output_dir, target, ...)` shaped like `office_convert` fits all three call sites. A long-lived process belongs to the later editing surface.

**Where it ships:** the documents plan says the plugin ships the program. The files plan says CLIO installs runtimes and nothing of a plugin runs. The server also needs it with no plugin loaded (previews, comments). I recommend CLIO owns it as `Runtime.documents`.

**Carrying patches**
- The published chunks have hashed names, and some code repeats across areas. Patch the TypeScript source, not the published files. Tags `ooxml-core@3.4.1` and `@3.8.1` exist in `github.com/ChristopherVR/ooxml`.
- Layout: `tools/document-helper/{package.json,lockfile,upstream.json,patches/NN-name.patch,src/,build.mjs}`. `upstream.json` holds the version, commit and archive checksum. Each patch names its upstream pull request and its test file.
- Build: fetch the pinned commit, check it, `git apply --check`, apply, build, bundle, write a checksum and a licence file.
- CI: a patch that does not apply fails the build. Each patch's test must fail without the patch and pass with it. A scheduled job tries the newest release and reports which patches it makes unnecessary.
- Whether upstream's source builds outside its own CI (it uses bun) is not verified. If it does not, use pnpm's `patchedDependencies`, with larger patches.

**The nine faults:** the changelog since 3.4.1 touches several areas (Windows metafiles, glow, table fills), but none can be called fixed without running the files. Fault 2 is partly fixed: 3.8.1 reads the first font of a `.ttc`, so the helper can hand over the wanted face as a separate font.

## 3. Fonts

- **CLIO ships none of its own.** No tracked font files are in clio-agent or gact-tui. LibreOffice's `share/fonts` is the only source (`DS/office_compat.py:65`), so deleting it removes Carlito, Caladea and Liberation too.
- `DS/inventory.py:_font_inventory` looks only in `/usr/share/fonts`, `/Library/Fonts` and `C:/Windows/Fonts`, and stops at 150. It misses per-user folders and `/System/Library/Fonts`.
- The helper needs:
  - A pinned font pack beside it: Carlito, Caladea and the four-face Liberation Sans, Serif and Mono, as TrueType, with their OFL texts. Total size not measured.
  - An index of installed fonts (family, style, scripts, face within a collection), cached in the helper's data folder. Give the helper read access to the font folders rather than sending large Asian fonts as bytes. This widens the plan's "no files" rule slightly.
  - For each file, only the fonts it names, their replacements, and one per script it uses.
  - Characters with no font reported back, stored on the PDF's record and shown in the view.

## 4. Tests

- **Almost nothing covers this today.** Commit `d9f22b06c` removed 24 document and LibreOffice test files. Files under `tests/` and `e2e/` never name LibreOffice.
- What remains:
  - LaTeX: `tests/test_gact/test_latex_{build,mapping,routes}.py`, `test_scientific_documents.py`. These need Tectonic, not LibreOffice.
  - LibreOffice: only `DS/smoke.py` and `verify_install.py`, run by `document-runtime.yml` on three systems and an old-Linux container.
  - `install/tests/test_desktop_installers.py:701-886` uses a fake LibreOffice image and needs rewriting.
- **Corpus:** `tests/fixtures/documents/` for small files. Larger ones go in a pinned, checksummed release file, as `office-26.2.6.3` does today. My estimate is 30 to 40 files and 15 to 25 MB with PDFs.
- **Checks that can be built here:** page count within one in twenty, text per page, picture count, black-area check, a coarse image comparison (PyMuPDF is in the document environment), and values against those Excel stored (openpyxl).
- **Install check:** extend `install-matrix.yml` to assert that no LibreOffice address is fetched, no `soffice` process starts, `document-office` is gone after an update, and the download is smaller.
- **CI search:** needs an allowlist, because the plan's "finds nothing" cannot hold:
  - `MKT/cua/skills` names LibreOffice as an app to control (13 lines).
  - `docs/design/**` is full of measurement logs.
  - Clean-up code may need old process names.
- **A person must supply:**
  - PDFs exported from Microsoft Office on Windows, with the Office version and fonts noted.
  - Workbooks last saved by Excel, so their values are Excel's.
  - Real `.doc`, `.xls` and `.ppt` files, and one file per fault, all free to publish.
  - The five decks, the report and the two workbooks from the 2026-12-25 comparison. I did not find them.
- `site/public/media/document-reference` has Word and PowerPoint files with PDFs. Their exporter is unknown, so export them again.

## 5. Work packages

| | Goal | Owns | Needs | Size |
| --- | --- | --- | --- | --- |
| **D0** | Names and contracts | New `RT/installer_downloads.py`; the helper's request, result and error types; edits to `DS/office.py`, `document_venv.py`, `browser/driver.py` | Nothing | S |
| **D1** | Helper, build, patches | New `tools/document-helper/**` and its CI job | D0 | L, uncertain |
| **D2** | Fonts | New `RT/document_fonts.py`, font pack manifest | D0 | M |
| **D3** | Corpus and comparison | `tests/fixtures/documents/**`, new comparison tests | Files from a person | M |
| **D4** | Server switch and deletion | Section 1's `RT` and `DS` files, `GD/renditions.py`, `confined_tools.py`, `sandbox*.py`, `legacy_cache_cleanup.py`, `smoke.py` | D1, D2 | L |
| **D5** | Install and bundles | `install/**`, `site/public/install.*`, `scripts/{release_install_plan,build_office_tree,office_userland_lock}.py`, qualification files, the listed workflows | D0's names, D1's file | L |
| **D6** | App | The TUI files in section 1 | D4's status fields | S |
| **D7** | Plugins and skills | The nine document plugins in `MKT`, except `cua`; `agents/native_presenters_latex.py` | Files plan: `Plugin` class, `runtimes` | M |
| **D8** | Search check, docs, changelog | New CI script, `docs/document-runtime.md`, `CHANGELOG.md` with the deletion commit | All | S |

- **Tests per package:**
  - D1: one test per fault, a damaged file, a killed helper, identical bytes twice.
  - D2: chosen font per script on three systems.
  - D4: preview, agent render, recalculation, no network, no reads outside the allowed folders, cancel.
  - D5: install tests and the matrix.
  - D7: `plugin check` and one agent journey per format.
- **Order:** D0 first. Then D1, D2, D3 and D7's texts in parallel. D5 and D6 can be written in parallel with D4 once the names are fixed.
- **One change:** D1, D2, D4 and D5 merge together, so the deletion lands with the helper. Bump the gact-tui and marketplace pins there too.
- **Shared files with the other plans**, one owner each:
  - `managed_runtimes.py` and `agent_runtimes.py`: files plan. D4 supplies only the documents entry.
  - `sandbox.py`: D4 removes `office` before the worker profile is added, or one person does both.
  - `native_tool_registry.py`: files plan.

## 6. Risks and unknowns

- **Markdown and HTML to PDF breaks.** `renditions.py:175-190` uses LibreOffice when `pandoc` is missing, and I found no code that installs `pandoc`. Print through the managed Chromium instead (`GD/html_render.py` already starts one offline). That gives `document-runtime` a Chromium need for those formats. The plan does not mention this.
- **Update on Windows.** The plan removes `soffice.*` from `installer_runtime_stop.rs`, but an old LibreOffice still running during the update could lock files. Keep those names for at least one release, or match by CLIO's own folder.
- **Removing the old copy.** The rule "an update deletes everything the new release does not list" was not found in the code. There is a fixed list, `LEGACY_USER_CACHE_DIRS` (`legacy_cache_cleanup.py:23`), run at start and install. Add `document-office`, `lo` and `clio-agent/office-fontconfig`.
- **Fidelity.** A person would see different line breaks, page counts, missing charts or black pictures. Show the exporter's omissions and replaced fonts in the view, with the original one click away.
- **Existing PDFs stay as LibreOffice made them.** `find_pdf_rendition` matches the source bytes, not the converter. Keep them, since comments are anchored to those pages, and record the helper's version on new ones.
- **Recalculation rewrites the workbook.** `saveWorkbook` writes the whole file, so charts, slicers and macros need a before-and-after check. Workbooks with external links stay refused (`DS/cli.py:98`).
- **Fault size.** Faults 6 to 8 are open-ended and could hold up the whole branch. Agree what happens if one is not fixed, because the plan has no fallback.
- **Upstream pace.** About 150 releases in three months and one listed maintainer. Pin exactly and update only when the corpus passes.
- **Platforms.** The helper bundle should be the same on every system. `PNPM_PACKAGES` has no Windows arm64 or Intel Mac entry, which does not matter if the helper does not use pnpm. The glibc 2.28 container test must stay.
- **Offline.** Put the helper and font pack inside the runtime archives. They should be small enough, which would make the desktop's documents work offline for the first time.
- **Document environment.** Changing `DS/package.json` or `pyproject.toml` changes its fingerprint and rebuilds it on every computer. Keep the helper out of both.
- **Licences.** Ship `ooxml-core`'s LICENSE, NOTICE and THIRD-PARTY-LICENSES with a note that it was modified. `mtx-decompressor` is MPL-2.0, so its source must stay available. `jszip` is MIT or GPL, so choose MIT. Fonts carry the OFL.
- **Existing gap, not part of this work:** crops for comments need `pdftoppm` and `pdftotext` (`GD/anchor_pdf.py:94,131`). I found no code that installs them, and CI adds poppler by hand.

### Critical Files for Implementation
- /home/user/clio-agent/src/clio_agent/gact/documents/renditions.py
- /home/user/clio-agent/src/clio_agent/runtime/document_stack/process.py
- /home/user/clio-agent/src/clio_agent/runtime/document_runtime.py
- /home/user/clio-agent/src/clio_agent/runtime/document_install.py
- /home/user/clio-agent/scripts/release_install_plan.py
