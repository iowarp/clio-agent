# Plugin plan: the `documents` family

The document plugins let an agent read, produce and review documents: PDF, Word, spreadsheets, presentations, OpenDocument and LaTeX, with the toolchain that renders them. Rules and the plugin surface are in [00-architecture.md](00-architecture.md) and [sdk.md](sdk.md).

Comments on documents are specified in `plans/latex-and-document-comments-plan.md` and `plans/comments-and-visual-feedback-plan.md` with their addenda. This plan is where the code lives and what it is built on.

It also replaces LibreOffice, which is the one place in the rework where a part is exchanged and not only moved. The replacement is the renderer chosen in `plans/live-documents-plan.md`. Editing a Word, Excel or PowerPoint document in CLIO, by a person and the agent together and live, is built now on the same engine: [document-editor-plan.md](document-editor-plan.md). Only the cloud sync server of that plan is later work.

## Today

The marketplace already has the family: `documents` is a pack that lists its members, `document-runtime` holds the toolchain, `document-production` the practice, and `pdf`, `docx`, `pptx`, `xlsx`, `opendocument` and `latex` one format each. Their tools are claims on clio-agent: `prepare_document_runtime` and `prepare_document` from `document-runtime`, `view_pdf` from `pdf`, and `latex_build`, `latex_outline` and `latex_locate` from `latex`.

The ledger assigns 62 files and 15,055 lines to the family:

- **The document stack**, `runtime/document_stack/` (17 files, 4,568 lines). Eight of its files, with `document_office.py` and `sandbox_office_seatbelt.py`, exist only for a private LibreOffice that CLIO downloads, prunes and runs: 3,136 lines. CLIO uses it for two things: the PDF rendition of an Office or OpenDocument file, and recalculating a workbook for the agent.
- **The document runtime**, six `runtime/document_*.py` files (2,160 lines): the locked Python and Node packages and their install.
- **Reviews, working copies and renditions**, `gact/documents/` (16 files, 3,858 lines). `DocumentStore` is 559 lines and 28 methods.
- **LaTeX**, `gact/documents/latex/` (12 files, 3,183 lines): the one Tectonic build, diagnostics, SyncTeX, outline, venue checks.
- It imports `artifacts` 36 times, and the script and browser code import it for their own package installs.

## Where comments went

Comments were in this code and served everything a person can point at. They are now the kernel's: `composer` owns the sessions, threads and replies ([composer.md](composer.md)), and a kind of thing becomes commentable when a plugin supplies a `MarkResolver` for it. This family supplies the resolvers for its formats and nothing else of comments.

## Parts

| Plugin | Part | What it is |
| --- | --- | --- |
| `document-runtime` | Tools | `prepare_document_runtime`, `prepare_document`. |
| `document-runtime` | Renditions | A document to PDF, deterministic and local, run on untrusted bytes inside the fence with no network. Office formats are rendered by the documents helper. |
| `document-runtime` | Recalculation | A workbook's formulas recalculated for the agent, by the documents helper. |
| `document-runtime` | Documents helper | One Node.js process that renders and recalculates. It is described below. |
| `document-runtime` | Working copies | `DocumentStore`: a confined, watched copy of a document under review, and the durable record of the review. |
| `document-runtime` | Package inspector and health source | The document packages for the `code` plugin's package tool, and a finding with its remedy when the toolchain is missing. |
| `document-runtime` | Previews and viewer routing | A PDF preview of any workspace file, and which viewer a format opens in, as a declared viewer per format. |
| `pdf` | Tool and resolver | `view_pdf`. The resolver for text quotes, selected quads and regions on rendered pages, which Office formats use through their rendition. |
| `docx`, `pptx`, `xlsx`, `opendocument` | Resolvers | A mark on the rendition mapped back to the source file's own structure, the pictures a region covers, and the comments already in the file, read without running document code. |
| `latex` | Tools | `latex_build`, `latex_outline`, `latex_locate`, each with its own presentation. |
| `latex` | Build and checks | Tectonic on a staged project with typed diagnostics, SyncTeX click-through, venue rules read from a template a plugin ships. |
| `latex` | Resolver | A mark on the PDF mapped to the source line. |
| `document-production` | Skill and fragments | As today. |

HTML, text and image resolvers stay with `document-runtime`, since every format falls back to them.

## Replacing LibreOffice

**What replaces it.** `ooxml-core` (Apache-2.0), run in a small Node.js program the plugin ships, the documents helper. It uses the Node.js CLIO already installs for its document tools. It runs in the fence the document worker uses today, with no network and no files but its program and its data folder, and it receives a file's bytes and returns the result. A damaged or hostile file can at worst end the helper, which is started again.

| Today with LibreOffice | With the helper | Compared on 2026-12-25 in the live documents plan |
| --- | --- | --- |
| PDF of `.xlsx` | `exportXlsxPdf` | Same pages and layout on the financial model, in 0.2 s. 84 pages against 79 on the largest workbook |
| PDF of `.docx` | `exportDocxPdf` | Close: 16 pages against 17 on the report. Lines break elsewhere where a font is replaced |
| PDF of `.pptx` | `exportPptxFilePdf` | Good on four of five decks, in 0.2 to 1.3 s |
| PDF of `.doc`, `.xls`, `.ppt`, `.rtf` and OpenDocument | The readers in `docx/load`, `xlsx/load` and `pptx/pdf-export` | Most open |
| Recalculating a workbook (`recalculate` in `document_stack/cli.py`) | `createCalcEngine` | 1,014 of 1,015 results equal; the other was a formula only the new engine calculated |

**What has to be fixed for the output to hold.** The comparison found nine faults in `ooxml-core`. Each is reported to the project as an issue, and carried as a patch of the helper until CLIO moves to a release that corrects it. The issues are written and none is filed yet; `tools/document-helper/patches/README.md` has the list, which has grown to 33 patches:

1. A character no given font has removes the whole table, chart or title around it.
2. Font collections (`.ttc`) are not used, and Windows and macOS keep most Asian fonts in them.
3. Pictures in Windows metafile format get a black background where they are transparent.
4. Some titles that shrink to fit their box shrink to nothing.
5. Several sizes of text in one table cell are drawn in one size, and some table shading is too dark.
6. Charts: some bars are black, line charts lose their markers, a chart with one series loses its title, some axis titles are missing.
7. Glow around shapes and pictures.
8. `.odt` and `.rtf` files with a section that ends in a table are refused, `.odp` files with more than simple text frames are refused, and an `.xls` workbook gave 21 pages where its `.xlsx` gives 8.
9. Slicers and timelines in a worksheet's PDF.

**Fonts.** The helper gives the exporter the computer's own fonts, the free replacements CLIO ships (Carlito, Caladea, Liberation), and for each script in a file a font that has it. On a computer without one, the view names the characters it cannot show.

**What is deleted, in the same change.**

| Where | Files |
| --- | --- |
| `runtime/` | `document_office.py`, `sandbox_office_seatbelt.py` |
| `runtime/document_stack/` | `office.py`, `office_compat.py`, `office_deb.py`, `office_fetch.py`, `office_mounts.py`, `office_prune.py`, `office_tree.py`, `windows_msi.py`, `office_userland.lock.json` |
| `install/`, `scripts/` | `lay_office.py`, `prepare-office.ps1`, `build_office_tree.py`, `office_userland_lock.py` |

- **Moved first**, because other code borrows it: the installer download functions in `office_fetch.py`, which the browser install, pnpm and the document wheels use, go to a module named for what they do. `document_stack/process.py` keeps running and stopping the other document tools and loses `office_convert`.
- **Taken out of files that stay:** the render, recalculate and readiness paths in `document_runtime.py`, `document_install.py`, `document_install_receipt.py`, `managed_packages_bg.py`, `document_stack/cli.py`, `inventory.py` and `renditions.py`; the `office` argument and profile in `sandbox.py` and `sandbox_diagnosis.py`; the `CLIO_DOCUMENT_SOFFICE`, `CLIO_DOCUMENT_OFFICE_ROOT` and `CLIO_DOCUMENT_OFFICE_PROFILES` settings; the LibreOffice steps of the installers, the uninstallers and the bundle builds.
- **In gact-tui:** `installer_runtime_stop.rs`, `runtime_pack.rs` and the texts that name it. This is the one edit to the interface this activity makes.
- **On computers that have it,** an update deletes everything in the document tools' folder that the new release does not list. A LibreOffice the person installed is not touched.

There is no switch to bring it back and no use of a copy the person installed.

**How we know.**

- The PDF of every test file, in every format CLIO opens, is compared page by page with one exported once from Microsoft Office and kept with the test files: no missing text, table, chart or picture, no black background, and the same number of pages within one in twenty. The files include one for each fault above. No test needs LibreOffice.
- A workbook recalculated by the helper gives the values Microsoft Office stored for it.
- On a new install and on an update, on each system, LibreOffice is never downloaded or started, the old private copy is gone, and the download is smaller than the last release by at least its size.
- A search for `libreoffice`, `soffice`, `office_convert`, `office_tree` and the three settings finds nothing in clio-agent or the marketplace outside the changelog and past release notes, and a check in CI fails when one comes back.

## PluginHost capabilities

`processes` (the helper, converters and Tectonic, fenced, without network), `artifacts` (versions and renditions), `surfaces` (viewers), `records` (reviews), `paths`, `settings`, and mark resolvers as declared parts.

## Tests

With `clio.testing.FakeHost`, in each plugin's folder:

- A rendition of the same bytes is the same PDF, and a file that makes the converter crash is reported with a typed reason and leaves the fence intact.
- For each format, a mark resolves to its text and a crop, and on a new version resolves to the same content or is reported as detached.
- A comment already in a Word file is listed with its author and place, and nothing in it reaches the agent as an instruction.
- A LaTeX build with an error returns the diagnostic with file and line; a clean one registers the PDF as a version.
- A venue rule a paper breaks is named with the rule's own wording.
- A working copy changed outside CLIO is noticed and the change is recorded with its source.

Boundary: the acceptance cases of the two comment plans, and the four checks under "How we know".

## Absorbs

Everything the ledger lists under `plugin:documents`. The six `native_tool` claims are deleted and each tool moves to its plugin. The LibreOffice files are deleted in the change that brings the helper, as the section above lists. `native_presenters_latex.py` becomes the presentation each LaTeX tool declares. The imports from the script and browser code are replaced by each plugin's own package inspector.
