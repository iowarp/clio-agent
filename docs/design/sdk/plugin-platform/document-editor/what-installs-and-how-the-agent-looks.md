# What installs with CLIO, and how the agent sees each format

2 January 2027. Against `plugin-platform`: clio-agent `637a16fb8`, marketplace `7841e5e`, gact-tui as checked out, and the unmerged
`pp-E1` at `07ec19b21`. Nothing in a repository was changed and no model was called.

Marks: **[read]** in the code; **[ran]** run for this study; **[assumed]**. Paths are in clio-agent `src/clio_agent/` unless named.
Times are from a machine with 4 cores and a load of 15 to 23, so compare them with each other, not with a laptop.

## The answers

- **A. Today the ooxml project is part of CLIO, not of the plugin.** Every wheel carries it, loaded or not, and the server itself
  calls it. `pp-E1` would put the three editors in the same place. What the owner describes is right and can be built with what
  exists: CLIO already moved HDF5 and CAD out this way. **Decision: the engine becomes a Python wheel of data,
  `clio-document-engine`, that the document plugin states in `requirements`; a page may load files of its plugin's packages.**
  E1's build stays; where it is put and served from changes before it merges.
- **B. Word, Excel, PowerPoint and PDF: the agent can look, and its skills say so. LaTeX: it can, with a detour for models that
  do not read PDF. HTML: it can, by two roundabout ways. Markdown: it can, but what it sees is not what the person sees, and
  no skill tells it to look.** In the new editor, `look_at_view` gives a blank white picture for Word today; the cause is found.

# A. What installs

## A1. What is true today

| Part | Where it is | Comes with |
| --- | --- | --- |
| PDF helper (13.3 MB program, 33 patches inside) and 8 MB of fonts | The wheel, as `clio_agent/_document_helper`; no wheel is made without it (`hatch_build.py:33`). Found by `runtime/document_helper_install.py:60` | **CLIO**, always [read] |
| The same in the desktop bundle and Docker | Desktop has it through the wheel; Docker copies `dist/` (`docker/Dockerfile.clio-api:42`) | **CLIO**, always [read] |
| Node.js that runs it (42 to 61 MB to download) | `nodejs-wheel-binaries==24.19.0` in `runtime/document_stack/pyproject.toml:22`, inside the document environment | `Runtime.documents` [read] |
| python-docx, openpyxl, python-pptx, PyMuPDF, docx and pptxgenjs for Node | The same environment: **649 MB on disk** [ran] | `Runtime.documents`; the desktop bundle carries it; `install.sh:2041-2054` also installs it without asking about plugins, unless the release defers it [read] |
| The editors (`pp-E1`) | In the helper's `dist/editor/`, so in the wheel; served to every page at `./@clio/documents/` (`gact/views/kit_files.py` there) | **CLIO**, always [read] |

E1 states the wheel's share as 23.6 MB, 37 MB installed: editors 14.9, program 4.7, fonts 4.0 [read, its `ci.md`]. **`Runtime.documents` does not bring the helper.** It brings Node and the Python packages. "Nothing downloads it", says the module.

**A CLIO with no document plugin loaded** has the helper and no Node. It starts no download by itself (`gact/agent_runtimes.py`).
When a person opens a .docx, the server still calls `_require(Runtime.documents)` (`gact/documents/renditions.py:276`), downloads
the whole environment and shows the PDF. So it previews and converts Office files with no plugin at all [read].

**What in the server calls the helper with no plugin involved** [read]:
`POST /v1/workspaces/{id}/file-previews` and `POST /v1/artifacts/{id}/renditions`; `create_artifact`, which makes a PDF of every
Office file unless told not to (`gact/artifacts/designation_tool.py:122`); Render again; the pictures of a comment on an Office
file. `prepare_document` and its wait are also code of the server; the plugin only claims them by name.

## A2. How a plugin brings something large today

| Way | What it is | For 15 MB of page code |
| --- | --- | --- |
| `runtimes` | Five names in a fixed list (`src/clio/runtime.py`), each with its installer in `runtime/managed_runtimes.py:296`. Pinned by SHA-256 and size in CLIO, kept in the cache, fetched in a process of its own. **Only CLIO can add one** | No: needs a change of CLIO each time, and no page can read a file of a runtime |
| `requirements` | Python packages from the package index, as wheels. Locked with address, size and SHA-256 when the person accepts the plugin; one environment for each plugin; the card shows the size; a desktop bundle can carry them (`install/plugin-packages/`, `hdf5` today). **Any plugin** | Everything but the last step: **no page can load a file from them** |
| Files of the plugin | In Git, or GitHub's archive of a commit, at most 256 MB (`plugins/sources.py:162`) | Works, and stays in Git history for ever. `cad` does it with one 7.6 MB WebAssembly file; the marketplace's Git is 24 MB |
| A host in `network` | The page may load scripts from a host it declared (`gact/views/policy.py:149`) | Not offline, not pinned |

**So: no, there is no way today.** One small general piece is missing: a page reading its plugin's packages.

## A3. The design

**1. The engine is a wheel, `clio-document-engine`** (data only, one file for all systems, about 24 MB). It holds the helper, the editors,
the fonts, the licences, `document-tools.json` and a contract number. It is built where it is built now,
`tools/document-helper`, from the one pin and the one patch set, so the screen and the PDF cannot come from different sources.
It gets its own version and its own release, published to the package index as CLIO is.

**2. `document-runtime` states it:** `requirements = ["clio-document-engine==1.1.0"]`. `document-editor` requires `document-runtime`.
One plugin states it, so there is one copy and one pin. Node stays in `Runtime.documents`: the page needs none, so it opens after 24 MB and not
after the 649 MB environment; PDFs and the agent's edits wait for Node as today.

**3. New and general: `./@packages/<package>/<file>`.** A page may load what a wheel puts in a folder named `page/`, from the
environment of its own plugin or of one it `requires`. Same address as the page, so the content policy does not change. Files ending in
`.gz` are sent as they are (E1's `page_files.py`). `cad` can then take its 7.6 MB out of Git.

**4. New and general: opening waits.** A page whose plugin's packages or runtimes are not there answers "preparing" with how far it is, and
the app draws that in the tab. Today a tool waits this way and a page does not.

**5. New and general: a format program.** A plugin declares "for these file types, this program in my packages converts, calculates,
compares, merges and edits", with the contract number it speaks. CLIO runs it in the narrow fence it has now. Text formats are built into CLIO in Python
([TEXT-FILES.md](TEXT-FILES.md)); every other type asks the program of the installed plugin. At first CLIO takes one only from its own origins,
since the server acts on what it returns. E3's `serve` is this same program.

**What is then where**

| In CLIO | With the document plugin |
| --- | --- |
| The live file: lock, revisions, versions, what the agent has seen, comments, the merge's rules, text formats, the PDF, Markdown, HTML and LaTeX views | Engine, helper, fonts, page, toolbox, format program, the lists of edit tools, the skills |
| The fenced runner and the thin Python beside it (`document_helper*.py`, `document_fonts.py`, 1,180 lines): no dependency, a few KB | Later, if wanted. Moving them buys no byte |

**The PDF helper leaves the wheel too.** It must: it is the same library. What breaks in the server, and the answer:

| Breaks when the plugin is absent | Then |
| --- | --- |
| Opening an Office file | The app says "Install Documents to open this file", as it does for HDF5 and CAD (`VIEWED_BY_PLUGIN`, gact-tui `viewer-registry.ts:48`) |
| `create_artifact` on an Office file | The file is kept; the preview has the reason `format_program_missing`. Nothing else changes |
| A comment on a page of an Office file | It cannot be made, since there is no page; an old thread keeps its text [assumed] |
| `prepare_document` | Not there: the plugin claims it |

*Absent* means not installed in this CLIO. A conversation with an agent that lacks the plugin still opens a .docx, because viewers belong to the person and not to the agent.

**The agent's document tools** stay native tools of the server, because they must hold the live file's lock, and are claimed by the plugin: without it no agent is offered them. Their names and schemas come from the engine's `document-tools.json` or from the plugin, never from a list in CLIO.

**What the person sees the first time.** The plugin's card: "Python packages, 24 MB". Then the tab: "Setting up Word editing, 11 of 24 MB", and the document opens by itself. A failure says why, with Retry. The agent's tool rows wait the same way.

**Offline, desktop, Docker.** The standard agent has `documents`, so the default install should have it at hand:

- *Desktop:* a lock in `install/plugin-packages/document-runtime.pylock.toml`; `build_plugin_wheels.py` puts the wheel in the bundle. It works with no network, and the bundle stays about the same size.
- *pip, uv and `install.sh`:* a download the first time. Offline nothing is lost: without Node such an install cannot convert today either.
- *Docker:* today's image has the helper and no Node, so it too downloads at first use. Drop the build stage. An image for closed networks sets a folder of wheels (next point).
- *Source checkouts and CI:* `CLIO_PLUGIN_WHEELS=<folder>` names local wheels; it replaces `CLIO_DOCUMENT_HELPER`. A change of the engine and of CLIO can then be tested together before the wheel is published.

## A4. What changes in the plan

| Package | Change |
| --- | --- |
| **E1, before it merges** | Keep: `upstream.*`, `build.mjs`, `editor/`, grouping, `.gz`, types, `document-tools.json`, the tests. Replace: the check in `hatch_build.py` (moves to the wheel's own build), the second folder in `kit_files.py` (becomes `./@packages/…`), `installed_build()`, the two installers' warnings, the workflows that copy `dist/` into the wheel, Docker's stage |
| **New E1b**, size M, about 900 lines | `gact/views/package_files.py`; the opening that waits, in clio-agent and gact-tui; the wheel's build and release; `CLIO_PLUGIN_WHEELS`; the bundle's lock; `document_helper_install.py` reading the plugin's environment |
| **E0** | The format program's declaration and contract number; `preparing` in an opening |
| **E2** | Asks for a format by file type, never `if docx`. TEXT-FILES already asks for that |
| **E3** | `serve` is the format program; nothing of it in the wheel |
| **E4** | Tool lists from the engine; the marketplace plugin states a `min_clio_version` |
| **E5 to E7** | Import from `./@packages/clio_document_engine/`. Decide before E5 starts, or every page changes its imports |
| **E9** | `VIEWED_BY_PLUGIN` gains the Office types; removing the plugin is tried once, on the real app |
| Plan, section 1 | Its table and "Why not the engine in the plugin?" are rewritten. Its two reasons, Git history and a second pin, are both met |

## A5. What speaks against it

1. **It saves almost nobody a byte.** The standard agent has Documents. What it buys: a CLIO without documents has none of it, an engine fix reaches people without a CLIO release, and any plugin can have a heavy page.
   Far heavier is the 649 MB environment, and `install.sh` installs that without the plugin. Making it wait, as desktop does, matters more for the owner's sentence. It is also the Python and Node of the agent's shell and of Obsidian, so it cannot simply belong to the plugin.
2. **Three versions can disagree** (CLIO, plugin, engine) where one could not. The contract number refuses a wrong pair in words; the pinned marketplace makes it rare.
3. **Two releases for one fix**: engine first, then the pin.
4. **The first opening can fail** (no network, a company's package mirror). Python packages of every plugin have the same risk.

**Rejected.** *A `Runtime` with a file from a GitHub release:* fewest lines, but the pin stays in CLIO, only CLIO can add one, and a page still cannot read it. *npm packages:* our patches are not on npm.
*Files in the marketplace:* 15 MB into Git at each release. *What would change my mind:* if E1 must merge this week, merge it as it is, but serve it under the final address `./@packages/clio_document_engine/`; the move out of the wheel then touches no page.

# B. How the agent sees its work

## B1. Format by format

Each was run through CLIO's own tools on a real server with a scripted model, or by calling the tool's function, and I looked at the pictures.

| Format | How, today | It gets | Time [ran] | Works? | A skill says to look? |
| --- | --- | --- | --- | --- | --- |
| **.docx** | `prepare_document(action="render")`, then `view_image` or `view_pdf` | PNG of each page, contact sheets of six, the PDF, what is missing | 16.9 s, 10 pages | Yes, good | Yes, in detail |
| **.xlsx** | The same | The **printed pages**, not the grid | 11.8 s, 2 pages | Yes; wide sheets are too small to read on the overview | Yes |
| **.pptx** | The same | Slides | 16.2 s, 19 slides | Yes, good | Yes, in detail |
| **.pdf** | `view_pdf`, or the same render | Pages | 9.4 s, 3 pages | Yes | Yes |
| **LaTeX** | `latex_build`, then `view_pdf` on its PDF | PDF, problems by line, page count | 1.1 s to build; 42 s the first time, with downloads | Yes; fonts are wrong, see gap 7 | `view_pdf` only: nothing for a model that takes pictures and no PDF |
| **HTML** | (a) `create_artifact(pdf_preview=true)` and render that PDF; (b) `browser.open("file://…")` and `screenshot()` in `run_python` | (a) pages (b) a picture of the window | (a) 1.0 s and then 5.7 s (b) 1.0 s | Yes, scripts drawn in both | **No.** The browser's skill speaks of web pages |
| **Markdown** | (a) only | Pages | 1.9 s and then 11 s | It draws, **but not what the person sees** | **No** |
| **Code, text** | `fs_read_file` | Text | | Text is the view | Not needed |

`prepare_document` refuses .md, .html, .tex and .py: "Rendering is unsupported" [ran]. `look_at_view` on a .md or .html answers "No plugin's viewer opens it" [ran].

**Most of each render is not rendering.** Every call checks all Python packages again: 10.4 and 11.2 s of it, against 2.2 to 4.2 s for the helper and 2.5 s for the page pictures. The lighter check that exists
(`discovery_only`) took 1.2 s [ran].

## B2. Gaps, and the smallest fix

| # | Gap | Fix | Kind, size |
| --- | --- | --- | --- |
| 1 | **Word page in the editor: `clio/look` gives a white picture** after 6 to 11 s, with a note `html_not_drawn` [ran]. Cause [ran]: the editor has an `<img>` with no address; the drawing library loads the page itself as that picture and gives up | In gact-tui `packages/view-kit/src/picture.ts`, leave such pictures out (one line). With it, Word is drawn [ran] | Tooling, S |
| 2 | A look that fails to draw the page's text is handed over as if it were good | When `html` is in `skipped`, use the look CLIO takes in its own browser (`views/background_look.py`), and say so | Tooling, S |
| 3 | **Markdown: the PDF is another rendering than the app's.** Formulas, diagrams, ticked lists and footnotes are left as source, and the front matter becomes a heading (`browser_pdf.py:185`) [ran]. The app draws formulas with KaTeX and diagrams with Mermaid and takes the front matter out of the text [read] | Print from a page that uses the app's own renderer, carried in the view kit. Also repairs Export to PDF and Preview. Until then: say what was not drawn in `omitted` | Tooling, M |
| 4 | Markdown, HTML and LaTeX have no single way to look | `prepare_document(action="render")` takes .md, .html and .tex through the same conversions the previews use | Tooling, S |
| 5 | Skills that never say to look | Text below | Skill, S |
| 6 | Ten seconds of checks for each look | Full check once for each install, then the light one | Tooling, S |
| 7 | **The IEEE template builds in the wrong typeface**: no Times and no bold (`TU/ptm` undefined, 9 warnings) [ran]. The venue's page limit is then measured on the wrong font. Other templates not built | Name a Times font the build has in the template; treat a missing main font as a problem of the venue check | Plugin, S |
| 8 | `browser.open("page.html")` and an absolute path both fail with "invalid URL"; only `file://` works, and no text says so [ran] | Resolve a path to the file in the browser's binding | Tooling, S |
| 9 | One sheet, or a range, cannot be rendered: `sheet` and `cell_range` are accepted and not used by `render` [read] | Use them, or refuse them. The editor's grid by `look_at_view` covers the rest | Tooling, S |

**Skill text.** `edit-markdown-html`: "`prepare_document(path, action="render")` draws the page; `view_image` on its pictures shows formulas, diagrams, tables and images as the reader gets them. For a page with
scripts, or at a phone's width, the browser shows it: `browser.open(path)`, then `screenshot(width=390)`." `author-latex-pdf`: "`view_pdf` shows the affected pages; for a model without it, `prepare_document` on the built PDF gives pictures for `view_image`." Both depend on fixes 4 and 8, so they ship with them.

## B3. What the new editor changes

I opened E1's three editors in Chromium and compared a true screenshot with what the kit's `clio/look` gives. This was a plain page, not the plugin frame; E1's own test covers opening in the frame.

| | True screenshot | `clio/look` today | With fix 1 |
| --- | --- | --- | --- |
| Word (shadow roots) | Right | **Blank** | Right words and colours; some lines break elsewhere, as the copy has scroll bars |
| Excel (shadow roots, canvas) | Right | Right, with scroll bars that are not on screen; 9 s | Not run again |
| Slides | Right | Right layout, but the document's fonts are replaced; 0.9 s | The same fonts are missing: turning font loading on did not help |

So shadow roots and canvas are not the obstacle. Two things remain for E5: scroll bars, and fonts the editor loads from bytes.

**Decision: two looks, for two questions.**

- **"Is the document right?"** The agent looks at the **rendered revision**: `prepare_document`, which reads the live file's newest revision and says which it was. It has every page, the true fonts and the file's own colours, and it does
  not depend on a window being open. This is what the skills teach.
- **"What does the person see?"** `look_at_view(path)`: the grid, the slide, the selection, CLIO's colours. On screen it asks the page; when that fails, or the file is not open, CLIO draws the page in its own browser. That browser must
  then answer `clio/file/read` for a document and open it read-only, which E5 has to prove.
- **Never one in place of the other unsaid.** The answer names the source ("page 3 of version 14, as printed" or "the editor, as the person has it").
- **Markdown and code** get the second look for free once they have a page (T3, T4), since any file with a plugin's viewer can be looked at. That page shows exactly what the person sees, so fix 3 then matters for PDFs and exports.
- **LaTeX:** the PDF pane is what both look at. The source pane is text, and the agent reads it as text.

**Where it goes in the plan.** Fixes 1, 2, 4, 5, 6 and 8: one small package now, without waiting for the editor. 3 with T4. 7 in the marketplace now. 9 with E6. E5's check becomes: "`look_at_view` on each open editor shows the words on screen", with
the pictures looked at. Add one live case: "make this report look better", for a .docx, a .md and a .tex, with no tool named, and read whether the agent looked before it said it was done.

## Not verified

WebKit and WebView2 for `clio/look`; the background look on an editor page; the wheel's exact size; whether a CLIO plugin with `requirements` and only native tools needs any change (its own Python would run in a separate process; it has none);
`view_pdf`, which the scripted model is not offered (`view_image` ran); what a real model does with any of this. I did not look at the browser's own screenshot of the HTML page, only at its text and at the printed page.
