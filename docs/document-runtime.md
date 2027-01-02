# Default-agent document workflows

The code-shipped `main` agent declares PDF, Word, PowerPoint and spreadsheet skills.
These are independently authored Clio procedures. Upstream Anthropic and GPT skills
were references; their prompts, scripts and proprietary artifact libraries are not
vendored here.

The default `clio.chat` prompt explains managed Python/uv and Node/pnpm execution.
It directs document creation/editing tasks to load the relevant document skill.
`prepare_execution_runtime` resolves the tools; `prepare_document_runtime` remains
a compatible alias. Preparation binds verified tools to subsequent workspace
shell calls: `python` routes through uv with the prepared interpreter,
and pnpm uses managed Node. POSIX login shells restore these tool paths after
reading host profiles. Returned script argument lists select uv and pnpm
explicitly. Repository dependency environments stay separate.

Preparation provisions an isolated Python environment from Clio's installed
interpreter, including desktop's bundled Python 3.14, using
the shipped `runtime/document_stack/pyproject.toml` and `uv.lock`. Node.js is provided
by the locked `nodejs-wheel-binaries` package. Clio installs a pinned pnpm privately
and prepares JavaScript dependencies from `package.json` and `pnpm-lock.yaml` in a
workspace-owned directory. This works with a desktop bundle or an ordinary Python
installation; uv is a base dependency. Shared Clio dependencies are unchanged.

The tool probes Python imports and versions against the lock, tests CommonJS and
ES module imports, and returns interpreter/executable argument lists, output and
script workspaces, skill paths, installed fonts and native-tool readiness. Existing
Python caches are probed before reuse and repaired with a locked reinstall on a
failed probe. JavaScript import failures get one locked repair attempt. A failed
JavaScript setup is reported independently from a working Python runtime.
The cache identity includes the Python interpreter and host platform, so runtime
upgrades create a compatible environment instead of reusing an older virtualenv.
The private pnpm command is checked against its pinned metadata and executed
version; damaged or mismatched commands receive one bounded repair attempt.

`clio_agent.runtime.document_install` installs the locked packages. The installers run it, or leave it to the app: the first agent that has a document
plugin, or the first document opened, prepares them in the background, and a tool that needs
them waits. New workspaces reuse the package cache. Later preparation repairs missing or
damaged packages.

`prepare_document` provides four operations on active-workspace files:

| Action | Result | Verification boundary |
| --- | --- | --- |
| `inspect` | Bounded format-native JSON for PDF/DOCX/PPTX/XLSX/XLSM/CSV/TSV/text | Content extraction, not layout or recalculation |
| `render` | Separate PDF rendition and selected page PNGs, and what of the document they lack; of an HTML page, pictures of all of it as a screen shows it | Rendering, not model visual inspection |
| `modernize` | A `.docx`, `.xlsx` or `.pptx` beside an old file, with what was not carried over | The same content in a current format, not a check of it |
| `recalculate` | Separate copy of an XLSX or XLSM workbook with formula-cache/error checks | Evaluated formulas, not semantic correctness |

`render` takes each format by the conversion its preview uses (`clio_agent.gact.documents.agent_render`):

| Format | What is drawn | How a part is named |
| --- | --- | --- |
| Word, PowerPoint, OpenDocument, PDF | The pages | `pages="7-12"`, at most 40 in one call |
| Excel (`.xlsx`, `.xlsm`, `.xls`, `.ods`) | The pages it prints; `sheets` says which are whose | `sheet`, and of `.xlsx` and `.xlsm` a `cell_range` such as `A1:D20` |
| LaTeX (`.tex`, the paper's main file) | The pages of a new build of the paper, 1020 by 1320 pixels for Letter at the default `dpi`. Its `problems` are the build's; without a PDF they are the answer (`latex_build_failed`) | `pages` |
| HTML | All of the page, laid out 1280 pixels wide (`width`, 320 to 1920; a phone is 390), in pictures 1500 pixels high of which the first 60 repeat the one before. `page_count` is how many there are, 80 at most; `notes` names what scrolls inside the page or sideways. The `pdf` is its print | `pages`, by picture |
| Markdown | The pages it prints | `pages` |

A `sheet`, `cell_range` or `width` a format has no use for is refused (`sheet_unsupported`,
`cell_range_unsupported`, `width_unsupported`), and so is one that is not there (`sheet_not_found`).

Every managed package is imported once for an installation, by whoever prepares it first, and again
when what is installed changes. Other actions only find the packages and read their versions.

Sources are preserved. Each run gets a new directory and durable manifest with
source/output SHA-256 hashes and explicit failure information. Long PDFs and decks
require a range of at most 40 pages. Workbooks are bounded to 10,000 inspected
cells and may be selected by sheet/range. Render preflight limits each page to
20 million pixels and the selection to 80 million pixels; PNG output is limited
to 128 MiB. Existing file policy and the shell confinement boundary apply.
Agent-facing source documents, generated files, PDFs and page images remain inside
the active workspace, under the requested destination or
`.tmp/clio-documents/output/` for preparation and
`artifacts/document-previews/<source-artifact-id>/` for published PDF previews.
These directories are visible to the existing `@` picker, which excludes CLIO
service storage. Managed JavaScript script workspaces also live under `.tmp`.
Working copies opened in the desktop application live under
`artifacts/document-working-copies/<working-copy-id>/`; their lease/review
manifests stay in canonical state. Existing manifests remain readable.
Backend retention under canonical state is
internal, not an agent file reference. Converter staging uses an already allowed
workspace-local `.tmp/clio-documents/` directory. Each conversion owns and cleans
up its private staging directory. Prepared Python and Node shells receive
`TEMP`, `TMP` and `TMPDIR` pointing at this workspace's scratch directory, also
returned as `scratch_directory`; no additional sandbox grants are introduced. Immutable PDF
custody may be retained in CAS while an addressable workspace copy is restored
without reconversion when necessary.

The native `view_pdf` and `view_image` capability gates remain unchanged. Their
snapshots use workspace-bound references into canonical managed state, so viewing
works when state is outside the authored workspace. Legacy workspace-relative
snapshots remain readable; references cannot escape their bound storage.
A model must actually
receive the relevant PDF or page pixels before claiming visual review. Text-only
models retain extraction and authoring; their review limitation is explicit.
The existing Docling PDF helper remains available for richer optional structured
conversion and the plugins that use it; the prepared local fallback needs no Docling
model download.

Final Office deliverables use `create_artifact(path=..., kind="report")`.
Word, PowerPoint and Excel artifacts receive a PDF preview by default.
`pdf_preview=false` omits it; `pdf_preview=true` also requests one for another
supported document format.
For a batch, an item's boolean `pdf_preview` overrides the call-wide option.
The editable source and its PDF are both immutable artifacts. Preview failures
appear in `pdf_previews` while retaining the accepted source. The UI manifest
advertises `pdf_rendition_artifact_id`, and the document viewer loads that saved
preview on opening the source. Existing UI requests through `/renditions` reuse
the same retained PDF. Every preview binds to a source artifact ID and checksum;
a changed source revision needs a new rendition. Converters receive a verified
snapshot from CAS rather than the current mutable workspace file. Native editing
and downloads continue to use the editable source.

A workspace file opened outside a conversation is previewed without registering
an artifact: `POST /v1/workspaces/{workspace_id}/file-previews` with
`{"path": "...", "format": "pdf"}` converts the current bytes and returns their
`source_sha256` and a `content_url`
(`/v1/workspaces/{workspace_id}/file-previews/{source_sha256}/pdf?pdf_sha256=...`) serving the
PDF. Previews share the prepared-document cache keyed by source checksum, so the
same bytes are converted once whether a preview or a conversation asks first.
The PDF of a Markdown or HTML file is used again only while the pictures, styles and other files it
read are as they were too.
While the converter is still being prepared both `renditions` and `file-previews` answer
503 `managed_packages_preparing` (`Retry-After: 5`, `recoverable: true`, plus preparation
progress fields). `details.reason` says what is prepared: `managed_packages_preparing` for
the documents helper, `browser_runtime_preparing` for the browser that prints Markdown and
HTML. One that cannot be prepared answers 501 `rendition_unavailable`, and a document that
could not be converted 422 `rendition_failed`; both name the cause in `details.reason`
(see "Failures" below).
An unavailable converter (here and on `/renditions`) carries `details.next_action`,
the plain step the person can take from the app, and `details.technical`, the
raw cause and terminal repair command for a folded technical-details view.
Each context's text is defined once in `clio_agent.runtime.package_preparation`:
the viewer answer and the failed `managed_packages` health row both say to
select Retry (`REPAIR_ACTION`, or `PREPARING_ACTION` while installing). The
viewer's Retry provisions the renderer again on use; the health row's
`endpoint` is `POST /v1/runtime/managed-packages/prepare` (`PREPARE_ENDPOINT`),
which starts the background preparation again after a failed or interrupted
run and answers 202 `{status: "preparing"|"ready", reason, already_running?}`
once the new run is visible on the health row. The
`python -m clio_agent.runtime.document_install` command appears only in
the technical text and in `details.repair_command`. Agent tool answers
(`prepare_document_runtime`, `prepare_document`) keep the full command in their
`repair` text (`AGENT_REPAIR_ACTION`), because the agent can run it.
LaTeX sources still need a conversation (422 `rendition_requires_conversation`),
as do comments.

The editable file is the deliverable. A PDF made only for display or review stays
an internal derivative: its producer carries `designation=document-rendition`
and `source_artifact_id`, so the UI omits it from output cards and deliverable
counts while retaining it for preview, downloads and lineage. Publish a separate
PDF only when the user requested that output. An independently registered PDF
without this binding remains a separate artifact; filenames do not establish a
preview relationship.

Each new conversion records source version -> Render PDF preview -> PDF version.
An enclosing `create_artifact` registration cannot claim that conversion's output
as its own. Registration output paths are not consumed inputs: only explicit
`used` references describe its sources. Registry reconstruction also drops older
generic output-path guesses with a `registration_output_refs_not_inputs` note,
retaining explicit source references and the original event log. Preview copying
and original-byte downloads support extended Windows paths under deep workspaces.

## Old formats

CLIO reads the binary formats of before Office 2007 (`.doc`, `.xls`, `.ppt`, with `.dot`, `.xlt`,
`.pot` and `.pps`) and never writes them. OpenDocument and `.rtf` files are written as any other; a
modern copy can be made of them too, for Word, Excel, PowerPoint and CLIO's editor, which opens
neither. `clio_agent/runtime/old_formats.py` has the rule and what each copy becomes.

- **Writing.** `FileAccessPolicy.validate_write`, which every CLIO writer passes, refuses such a file
  with the reason `old_format` and the modern file to write. Undo may put back the bytes an old file
  had; uploads and copies are not writing. A file a command left in an old format is named in that
  call's result (`old_format_files`, the same reason) and stays; `create_artifact` refuses it. Every
  folder of the workspace is looked at for files changed since the call began. What a background
  command left is on the record of the turn it ended in, and is told with the next call's result.
- **The modern copy.** `prepare_document(path, action="modernize")`, and the button above such a file in
  the app (`POST /v1/workspaces/{id}/modern-copies`), make a modern copy beside it: `Report.docx`, or
  `Report (2).docx` when that is taken, and a `.docm` or `.xlsm` when the macros can be kept. The
  file itself is only read. The copy's history says what it was made from.
- **What is not carried over.** The helper counts each thing in the old file and in the new one, and
  `not_carried_over` names what is missing of this file, with its sheets or slides. It is empty when
  nothing is.
- **Tracked changes of a `.doc`** are accepted on a copy in memory before it is read, for its pages and
  its modern copy alike, and their number is said. Where that reader refuses a file that may have
  some, `tracked_changes_unchecked` says so.

## The documents helper

Word, Excel, PowerPoint, OpenDocument, RTF and CSV files become PDF, and workbooks are
calculated again, in one Node.js program: `document-helper.mjs`, built in
`tools/document-helper` on `ooxml-core` with CLIO's patches. It is the same file on every
system and has its fonts beside it. There is no other converter behind it, and an Office
suite on the computer is not used.

**Where it is** (`clio_agent.runtime.document_helper_install`), the first that is there:

1. the file `CLIO_DOCUMENT_HELPER` names, for work on it;
2. `_document_helper/` in the installed `clio_agent` package: the wheel carries the build, and is
   not made without one (`hatch_build.py`), so Desktop, `pip` and `uv` installs have it;
3. `tools/document-helper/dist/` in a source checkout that built it. A checkout that did not
   answers a preview with `helper_missing` and what to run.

Nothing downloads it.

It runs with the Node.js of the document environment (`nodejs-wheel-binaries`), or the one
`CLIO_DOCUMENT_HELPER_NODE` names.

**How it runs** (`clio_agent.runtime.document_helper`). One process converts one file. It
reads a request on standard input and writes one line of JSON; the types of both are in
`document_helper_contract.py`. Its sandbox lets it read the document, the folders of the fonts
offered for it and its own program, write one folder, and reach no host. Where a computer's
sandbox cannot give all of that, the render's manifest says so (`sandbox`), and the log has
`document_helper_not_confined`. It has five minutes. A stop, a closed tab or the end of its
time ends it and everything it started.

**Fonts** (`document_fonts.py`). The installed fonts a document names come first, then the
pack (Carlito, Caladea, Gelasio and Liberation, which have the widths of Calibri, Cambria,
Georgia, Arial, Times New Roman and Courier New), then an installed font for each script the
document uses, whatever that font is. A character none of them has is drawn as a question mark
and named in `missing_characters`; `missing_scripts` has each script they are of, how many
characters, and a free font that has it, and a render's `notes` say so first. The pack has no
Asian or Indic font: one weight of Noto Sans SC is about 11 MB, and the whole pack is 8.

**What a PDF lacks.** `omitted` lists what is in the document and not on its pages: `kind`,
`reason`, and the `places` it is on, counted in `unit`. It is in the answer of a preview, in
the PDF's own document manifest, in `pdf_previews` of `create_artifact` and in a render's
`manifest.json`. PDFs made before stay as they were made, since comments point at their pages.
A font installed later is noticed, not applied: an answer about a PDF then has
`can_render_again`, and the person's Render again (`again: true`, `render_again.py`) makes a
new version of it and re-anchors the document's comments. `fonts_tried` in the record are the
fonts that name the script and lack the characters, so one of those is not offered again.

**The same bytes.** The time in a PDF is the time its source was changed, so one file with the
same fonts gives the same PDF.

## Markdown and HTML

They are printed by the Chromium CLIO manages for web pages
(`clio_agent.gact.documents.browser_pdf`). A short-lived browser loads the file from an address
that exists nowhere: CLIO answers it with the document, and with the pictures, styles, fonts and
scripts the document names in its own workspace. Everything else is refused and listed in
`omitted`, a picture on a web server included. The browser resolves no name and has a closed
proxy, so a script reaches nothing. Scripts run in HTML files and not in Markdown.

## Failures

| `details.reason` | Meaning |
| --- | --- |
| `damaged_file`, `password_protected`, `too_large`, `empty`, `unsupported_format` | The file; its message says what is wrong |
| `external_links` | A workbook that takes values from other workbooks is not calculated again |
| `timed_out` | It took longer than its limit |
| `helper_missing` | This source checkout has not built the helper (the message says what to run), or its Node.js is not on this computer |
| `helper_not_started` | Its sandbox could not be set up, or the system did not start it; the message has the sandbox's or the system's own words for which file it refused |
| `helper_stopped`, `helper_failed` | The helper ended without an answer (the message has what it said last), or failed on the file |
| `browser_runtime_*`, `browser_sandbox_unavailable`, `html_render_launch_failed`, `print_failed` | The browser, for Markdown and HTML |

## Working on it

`node build.mjs` in `tools/document-helper` builds the program; `tools/document-helper/ci.md`
has the whole job. `python -m clio_agent.runtime.document_helper FILE FOLDER` converts one file
as the server does. A change to the program changes `version` in its `package.json`, which PDFs
record.

`tests/test_gact/test_document_conversion.py` drives the routes with the built helper,
`tests/test_runtime/test_document_fidelity.py` compares its PDFs with those Microsoft Office made
of the same files, and `test_document_recalculation.py` its values with those Excel stored. They
are skipped where the helper is not built. `scripts/qualification/document_runtime/verify_install.py`
checks an installed CLIO.
