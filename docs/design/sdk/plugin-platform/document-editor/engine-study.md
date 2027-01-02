# What the ooxml project offers, and what CLIO uses of it

2027-01-02. Read-only study. Versions, unless another is named: `ooxml-core` 3.11.0, `ooxml-ui` 3.10.0, `docx-react-viewer` / `docx-vanilla-viewer` 2.14.3, `@christophervr/xlsx-react-viewer` / `xlsx-vanilla-viewer` 2.7.3, `pptx-react-viewer` 5.31.0, `pptx-vanilla-viewer` 4.32.0.

Each claim is marked: **[ran]** I ran it here; **[code]** read in the published code or type declarations; **[readme]** only the package's README says so. The upstream GitHub repository is not open to this session (one request, refused), so changelogs, the project's docs folder and its issues were not read.

## Summary

**Can the project carry "a person and the agent edit the same open document, live" on one computer today?**

| | Verdict | What was run | What is missing |
| --- | --- | --- | --- |
| Word | **Yes, in the full editor element. Partly in its bare page.** | The person types while an agent rewrites the file five times: nothing lost on either side, caret mapped, undo takes back only the person's text, the editor saves by itself | In the chromeless mode (`surfaceOnly`) the built-in live following never starts. A public method (`applyDocumentModel`) does the job there, but a picture the agent adds then makes the next save fail |
| Excel | **Yes, in the bare grid** | The same, with the agent writing other cells while a cell is being typed | One run in which the person's undo list was emptied when the agent's version arrived |
| PowerPoint | **Yes, in the bare canvas**, per text box | Agent edits arrive after the person leaves the text box; all 10 runs of a correct setup kept both | Nothing arrives while a text box is open by that route. Passing `onContentChange` together with live storage silently loses the person's edit |

The route is one the project ships: `createStorageSession(provider, file, { live: true })` in `ooxml-core/embedding`. The host keeps **one file with a revision number**. The editor is told when a newer revision exists, merges it three ways with what is unsaved on screen, shows the result in place, and saves by itself after a pause. No Yjs, no sync server, no second person is needed. An agent is just another writer of that file.

**Their core, their page, our controls: possible for all three formats.** I built one page per format with only the editing surface and one button of our own ([`surface-docx.jpg`](images/surface-docx.jpg), [`surface-xlsx.jpg`](images/surface-xlsx.jpg), [`surface-pptx.jpg`](images/surface-pptx.jpg), in this folder). No ribbon, no dialogs, no Office look.

- **Word:** possible. `<docx-editor>` with `surfaceOnly = true`, in `ooxml-ui`. The page you type into is in `ooxml-ui`, not in the core.
- **Excel:** possible. `<xlsx-editor>` with `surfaceOnly = true`, in `ooxml-ui`. Nearly all editing is in the core.
- **PowerPoint:** possible. `createViewerBuildingBlocks()` and `mountCanvas()`, in `pptx-vanilla-viewer`. No stability promise from the author.
- **On the core alone** (without `ooxml-ui`), Word and PowerPoint would need our own text surface. That is a large piece; section 0b says how large.

**What CLIO uses:** PDF export and recalculation, from `ooxml-core` 3.8.1 with 33 patches. Nothing else.

**The three biggest things unused:**
1. The editing surfaces and their commands.
2. The live-storage and three-way merge code (`createStorageSession`, `mergeDocxSnapshots`, `mergeWorkbookSnapshots`, `mergePptxSnapshots`). It also runs in Node.
3. The agent tools, 24 for Word, 9 for Excel and 81 for PowerPoint, which edit the real file in place. A Word edit changed one part of the package and nothing else.

**Uncertain, or to be careful with:**
- None of the 33 patches can be dropped at 3.11.0: every one of the faults they correct is still there [ran]. So an unpatched editor and CLIO's PDF will not always look the same. An editor built on the patched core was not tried.
- The project is three months old (first `ooxml-core` release 2026-10-02) and has made 158 releases of the core since. Word and Excel call themselves stable; PowerPoint does not.
- Word and PowerPoint agent tools are narrower than `python-docx` and `python-pptx`: no tool inserts a table or a picture into an existing Word file.
- One PowerPoint tool (`update_element` with `text`) appended the text instead of replacing it on one of CLIO's own decks [ran].

---

## 0. Two writers in one process

### (a) A change from outside the open editor

There are four ways in. All were found in the types; the ones marked ran were exercised in Chromium.

| Way | Formats | What happens to the person |
| --- | --- | --- |
| **Live storage** (`storage.live`) | Word (full element), Excel (surface too), PowerPoint (canvas too) | **[ran]** Merged in place. See the table below |
| **Apply a model:** `DocxEditorElement.applyDocumentModel(model)` | Word, surface too | **[ran]** One transaction holding only the blocks that differ. Caret mapped, also when the agent inserts text before it in the same paragraph. The person's undo stays and does not touch the agent's text. 26 to 87 ms. New pictures: see below |
| **Replace the bytes:** `replaceContent(bytes)` | Word, Excel | **[ran for Word]** The view stays, but undo is emptied and the caret keeps its *number*, not its place: 6 characters inserted above moved it 6 characters to the left. Refused with "The document changed while its new content was read" when the person types meanwhile |
| **Call the editor:** `updateElements`, `addSlide`, `getAiBridge().updateElement / applySlidesUpdate` | PowerPoint | **[ran]** In place. `updateElements` first commits and closes the text box being typed in. `getAiBridge().updateElement` leaves it open, and typing continued. Both are undo steps of the same list, so the person's Undo takes back the agent's edit if that was the last one |

`createLiveToolHost` and `useWordAssistant` / `useExcelAssistant` (`ooxml-core/automation`, `ooxml-ui/bindings/assistant`) run the agent tools on an open editor, with a review callback. They work by snapshot, tool and `replaceContent`, so they have that row's effects [code: `automation/live.d.ts`]. The Excel README says the same: "the undo history starts over".

Live storage, as run:

| | Word | Excel | PowerPoint |
| --- | --- | --- | --- |
| Scripts | `scripts/live-docx.mjs` | `scripts/live-xlsx.mjs` | `scripts/live-pptx2.mjs` |
| Agent's edit visible after | 1.6 to 3.4 s | 1.3 to 1.7 s | about 1.2 s after the text box is left |
| Caret or selection | Stays at its text | Stays (`C14`) | Text box is not interrupted |
| Undo | Kept; does not take back the agent | Worked when the agent wrote *during* a cell edit; **empty** in the run where the agent wrote after the person's edit | Kept |
| While the person is mid-edit | Waits for a pause in typing | Waits until the cell is entered; both values kept | Waits until the box is left; both kept |
| Saves by itself | Yes | Yes | Yes |

The delay is mostly the editor waiting for a pause, then the merge (0.5 to 1.5 s in Node on this loaded machine).

**Word without chrome.** `LiveChanges` refuses to start when there is no title-bar chrome object (`!chrome || chrome.startedNew`), and `surfaceOnly` mounts none [code: `ooxml-ui/dist/chunk-T3IB2YJI.js`]. I removed that one condition in a scratch copy: the session then failed on `chrome.signatures`, and it reads the chrome in about six more places [ran]. So it is a small upstream change, not one line. Two ways round it without a patch:
- Use the full element with `showToolbar = false`. The title bar can be hidden with CSS (`docx-editor::part(title-bar)`), and live editing worked that way [ran]. The status bar has no CSS part; it can be hidden only by reaching into the open shadow root [ran, hiding only].
- Keep `surfaceOnly`, run the merge ourselves and call `applyDocumentModel` [ran: merge and apply 0.6 to 1.1 s]. The gap: a picture added by the agent is shown in the model, but the next `saveBytes` fails with "Missing bytes for newly inserted media part: word/media/agentnew.png" [ran]. The full element with live storage kept the same picture and saved it [ran].

**PowerPoint setup trap.** With `onContentChange` set, the viewer counts an edit as delivered to the host, marks itself clean, and a newer stored version then replaces it: the person's edit was gone in 5 of 5 runs. Without that callback, 10 of 10 runs kept both [ran].

### (b) What the editor says when the person changes something

- **Word:** `document-change` with the whole new `DocumentModel`, `dirty-change`, `selection-change` with paragraph id, run and offset. No list of what changed [code: `docx/events.d.ts`; events seen in the runs]. When step-based sharing is started (`startCollaboration`), `collaboration-send` carries the exact ProseMirror steps [code].
- **Excel:** `workbook-change` with the whole workbook, no ranges. The core's own `EditSession` does report kind, sheet and ranges (`WorkbookChange`) [code: `xlsx/edit/types.d.ts`]; the element does not pass it on.
- **PowerPoint:** `onChange`, `onDirtyChange`, `getSaveRevision()`; `onContentChange` gives bytes [code].
- **All:** with live storage, the host's `save()` receives the full file at each pause [ran]. What changed can then be computed on the server: `compareWorkbooks` gave `A1 entered value: "..." -> "EDITEDWORD"`, and `compareDocuments` returned a redlined file with 1 insertion and 1 deletion [ran: `scripts/u.mjs`]. `comparePresentation` exists [code].

So a version per pause and an exact description of it are both available, but the description is ours to compute.

### (c) Source of truth, order and conflicts

With live storage the truth is the **stored file and its revision**. The editor holds a copy plus unsaved edits. `VersionedStorageProvider.save` must compare the revision atomically and refuse a stale one; the editor then merges and tries again (3 attempts by default) [code: `embedding/versioned-storage.d.ts`]. There is no lock and no operation log.

Conflicts, run in Node with `scripts/merge.mjs`:

| Both edit | Word | Excel | PowerPoint |
| --- | --- | --- | --- |
| Different places | merged | merged | merged |
| Same paragraph, different ends | merged | n/a | not merged |
| Same cell / same title | (overlapping words merged as two insertions in the one case tried) | unresolved, names `'2022_VM-1'!B8`, mine 111, theirs 333 | unresolved, names `Slide 2, Text 1, paragraph 1` |

An unresolved place comes back as data (`overlaps`, with both versions and an id), and the same call takes `choices`. In the browser the Excel grid kept the person's value and reported `state: "conflict"` [ran].

### (d) The same model in Node and in the browser

Yes. The tools and the writers are the same package on both sides.

- **Word:** typing `NEW ` at the start through the editor surface, and the same change through `applyDocxEdits` in Node, gave a byte-identical `word/document.xml`. Of 19 parts only `docProps/core.xml` differed [ran].
- **Excel:** typing 999 in C13 and `xlsx_set_cells` in Node: 21 of 22 parts identical; `sheet1.xml` has the same length but differs [ran]. I did not look into that difference.
- **PowerPoint:** the viewer and the tools both use `ooxml-core/pptx` [code]. No same-file pair was run.

---

## 0b. Core versus interface

"Interface" here is `ooxml-ui` and the `*-viewer` packages.

| | Word | Excel | PowerPoint |
| --- | --- | --- | --- |
| **Laying out** | Core: `layoutDocumentModel(model, measurer)`, `createLayoutSession` in `ooxml-core/docx/layout`. No DOM; needs a text measurer | Core: `createGridMetrics`, `pageViewLayout`, `xlsx/layout` | No page layout in the core for the screen: the browser lays text out |
| **Drawing on screen** | Interface (`docx/print-*.ts`: pages drawn as DOM) | Interface | Interface (`ooxml-ui/pptx/dom`: `renderSlideStage`). The core has `SvgExporter` and `exportDeckSvg` |
| **Same as the PDF?** | Same layout engine. The fonts given to `editor.fonts` are also embedded in the PDF so both "break lines the same way" [code comment]; CLIO's patches are missing from the npm editor | Same metrics code, other painter | Different text layout: browser on screen, the core's own in the PDF |
| **Point to position and back** | Core keeps character ranges per line for it; the hit test and `caretRect` are in the interface | Core: `GridGeometry` in `ooxml-core/xlsx/ui` (`Hit`: cell, row, column), `pageViewHit`, `pageViewCellRect` | Interface: `data-element-id` on each drawn element, `resolveHitElementId` |
| **Editing operations** | Split. The ProseMirror schema pieces, marks, tables, comments and tracked-change commands are in `ooxml-core/docx/ui` (496 exports). The conversion between file model and edited document (`modelToDoc`, `docToModel`) is in the interface. For programs, the core has `applyDocxEdits` | Core: `createEditSession(workbook)`: about 100 methods, each one undo step, with recalculation | Core for the model and the 81 tools; selection, history and gestures in the interface |
| **Caret, keyboard, IME, clipboard** | Interface: ProseMirror does the input behind the drawn pages (`createPrintEditingBridge`) | Interface | Interface: a `contenteditable` box over the shape |

[code for all rows]

### The smallest piece that can be embedded

**Word and Excel.** `surfaceOnly = true`, set before the element is connected ("mounts only the document and its editing surface", "mounts only the grid, without application UI"). Our controls read and act through `getToolbarProps()`:
- Word: bold, italic, underline, font, size, alignment, list, undo, redo with their current state, plus link, find and picture, which call dialogs we supply (`surfaceActions`). `getNavigationProps()` and `getStatusProps()` give pages, zoom and word count.
- Excel: the same kind plus number format, formula input with caret, sheets, cell selection, and headless Find, Format Cells and Insert Function.
- Styling: `--office-*` and `--dve-*` / `--xve-*` CSS variables, and `decorations` in Word, which lay a class of ours over a paragraph, field or content control (usable for comment marks).
- Beyond that short list (for example insert a table in Word) `getToolbarProps()` has no command. That route is not public, or goes through `applyDocumentModel`. I did not find a public method that runs any ribbon command by id on a Word surface.

**PowerPoint.** `createViewerBuildingBlocks({ content, canEdit })`, `mountCanvas(host)`, and optionally `mountSlidesPane(host)`. Commands on `bb.viewer` (add, delete, move and duplicate slides and elements, `updateElement`, undo) and `bb.actions` (insert picture, media, chart, SmartArt, equation; layouts; find and replace; links).

**Shown [ran]:** double-click a word and our Bold button made it bold; our button set B3 to `=6*7` and the grid showed 42; our button added a slide, and text was typed into a title. The pages load nothing from the internet with `googleFonts: false`.

### If we did not take `ooxml-ui`

- **Excel:** the core does editing, undo, calculation, grid metrics and hit testing. We would write the grid painter, cell editor, keyboard and clipboard.
- **Word:** we would write page painting, caret drawing, the model conversion and the wiring of ProseMirror input to the pages. The interface has 464 module files in the Word build and that is the part they make up; I cannot put a time on it.
- **PowerPoint:** slide painting and text boxes, 475 module files in the build.

---

## 1. Map of the project

47 packages by the same npm maintainer belong to it. All Apache-2.0 except `mtx-decompressor` (MPL-2.0). [npm registry]

| Package | Latest | Role | Unpacked | Runs in |
| --- | --- | --- | --- | --- |
| `ooxml-core` | 3.11.0 | **The engine** for Word, Excel, PowerPoint, Visio, PDF, charts, collaboration, agent tools | 269 MB | both |
| `ooxml-ui` | 3.10.0 | **The editors** as web components, and shared controls. Needs `ooxml-core ^3.11.0`, `lit`, ProseMirror, `yjs` | 37 MB | browser |
| `docx-core` 2.5.2, `@christophervr/xlsx-core` 2.2.3, `visio-core` 2.3.3, `pptx-viewer-core` 5.1.4 | | Re-exports of areas of `ooxml-core` | under 0.3 MB each | both |
| `docx-{react,vue,angular,svelte,solid,vanilla}-viewer` | 2.14.3 | Word editor per framework, thin wrappers of `ooxml-ui` | 0.1 MB | browser |
| `@christophervr/xlsx-react-viewer`, `xlsx-{vue,angular,svelte,solid,vanilla}-viewer` | 2.7.3 | Excel editor, same | 0.1 MB | browser |
| `pptx-{react,vue,angular,svelte}-viewer` 5.31.0, `pptx-vanilla-viewer` 4.32.0 | | PowerPoint editor; these contain real code | 10 to 21 MB | browser |
| `visio-{react,vue,angular,svelte,solid,vanilla}-viewer` | 2.7.3 | Visio viewer and editor | 0.1 MB | browser |
| `docx-viewer-mcp` 2.6.1, `xlsx-viewer-mcp` 2.3.1, `pptx-viewer-mcp` 3.3.1, `visio-viewer-mcp` 2.3.1, `ooxml-mcp` 2.3.1 | | **Agent tools** as MCP servers over `ooxml-core/automation` | up to 0.1 MB | Node |
| `openteams-server` | 2.1.7 | **Sync server:** Yjs sync, call signalling, files, for a chat product | 0.2 MB | Node |
| `openteams-{react,vue,angular,svelte,solid,vanilla}-viewer` | 2.3.2 to 3.1.3 | That chat product's interface | small | browser |
| `@christophervr/pptx-viewer` | 3.1.4 | An installer | 0.2 MB | Node |
| `@christophervr/ole2` 1.5.0, `emf-converter` 5.2.0, `mtx-decompressor` 1.9.0, `vba-interpreter` 0.2.145, `vba-to-js` 0.1.274 | | Old Office formats, metafiles, fonts, macros | 0.3 to 25 MB | both |

**Collaboration exists.** It is Yjs (a CRDT): `ooxml-core/collab` has sessions, presence, and transports for WebSocket, WebRTC, tabs of one browser, and memory; each editor takes a `collaboration` option. Word also has a second, step-based protocol with a small in-memory `CollaborationAuthority` ("a host should replace it with its server and persistence") [code]. In a Word room, headers, footers and notes are incomplete and table commands are off [readme]. I ran none of it.

---

## 2. Editing in a browser, and round trips

### What a person can do

| | Word | Excel | PowerPoint |
| --- | --- | --- | --- |
| Type, format, undo | ran | ran | ran |
| Tables, pictures, charts | readme and code | readme and code | readme and code |
| Comments | readme and code | code | code |
| Tracked changes | readme and code | none found | none found |
| Formulas | equations | ran, more than 500 functions claimed | equations |
| Speaker notes | n/a | n/a | code |
| Author's own status | "Stable" | "Stable" | no label, "not a lossless round trip" |

The file is read back as real bytes: `saveBytes()` for Word and Excel, `getContent()` for PowerPoint [ran]. Embedding is a web component with properties and DOM events, or the same as React props and callbacks; the React packages are thin adapters [readme, code].

Known limits the author states [readme]: Word pages break approximately like Word's, no kerning or complex-script shaping, no right-to-left reordering. PowerPoint: no Notes Master, approximated 3D and some WordArt. Excel: no PivotTables from external sources. (The Excel README says both that `.ods` opens and that it does not.)

### Round trips [ran: `scripts/roundtrip.mjs`, `scripts/lost.py`, `scripts/render.py`]

5 Word, 4 PowerPoint and 10 Excel files: the film outputs and CLIO's corpus. Each was loaded, saved unchanged, then saved with one word changed. Logs in `out/`.

| | Save without change | One word changed | Lost |
| --- | --- | --- | --- |
| **Word** (5 of 5) | **Identical bytes** | Only `word/document.xml` changed. In the two files compared element by element, exactly one text node differed | Nothing |
| **PowerPoint** (4 of 4) | 6 or 7 small parts rewritten | The slide, its master and its layouts rewritten. In the two decks compared, the rewriting is markup form (`<a:off/>` to `<a:off></a:off>`), not content, except that the changed text on the film deck was split into one more run with the same look | No part dropped. `docProps` updated. On the film deck a duplicate shape id was corrected |
| **Excel** (9 of 9 edited; one file has no text cell to change) | The sheet, style and workbook parts rewritten | Same, plus the cell | `calcChain.xml` (Excel rebuilds it) in most, `persons/person.xml` in one. Unused styles removed and renumbered, Excel's `revisionPtr` and `absPath` removed. Macros kept in both `.xlsm` files |

Drawn with CLIO's own helper before and after, 8 files had the same number of pages and **only the page with the changed word differed**. CLIO's pytest comparison was not used: it compares with a PDF from Office, which does not exist for a changed file.

---

## 3. Agent tools, and how CLIO's agents work today

### What the project has

`ooxml-core/automation` and `/pptx/automation`, also as MCP servers. Each tool takes file bytes and JSON, and returns bytes plus a report [ran: listed]. Files are confined to a folder, written atomically, and an unsupported edit is refused rather than written [readme].

- **Word, 24:** inspect, find text, create from blocks (title, headings, lists, tables), set or **suggest** run text (a tracked change), insert and delete paragraphs, format runs, fields, forms, content controls, accept changes, export PDF. One library call, `applyDocxEdits`, does a batch, optionally all as tracked changes.
  **Not there:** insert a table or a picture into an existing file, comments, sections, headers, charts.
- **Excel, 9:** inspect, read range, read filled cells, read table, find, create, set cells, **propose edits** (returns the effect on dependent cells) and apply the proposal. Edits cover cells, clear, format, merge, rows and columns, sheets and names. **Not there:** charts, conditional formats, validation (the core can do them, the tools do not).
- **PowerPoint, 81:** slides, elements, tables, charts with data, SmartArt, notes through slide properties, comments, themes, layouts, placeholders, find and replace, accessibility and layout checks, SVG export. `create_presentation` builds a themed deck from an outline.

**A fault found:** `update_element` with `text` appended instead of replacing on all 4 shapes tried in the deck of the slide film (`mauna-loa/mauna-loa-co2-talk.pptx` ("...yearly breathing cycle on topAGENT TEXT"). On the other three decks it replaced correctly for single-run text [ran].

### What CLIO uses [read in `clio-agent-marketplace/plugins`]

`docx`, `pptx` and `xlsx` hold skills, not tools. The agent writes and runs scripts:

| | Create | Change | Deep edits |
| --- | --- | --- | --- |
| `docx` | `docx` for Node, `python-docx` | `python-docx` | raw XML (`edit-ooxml-word`) |
| `pptx` | `pptxgenjs`, `python-pptx` | `python-pptx` | raw XML |
| `xlsx` | `openpyxl` | `openpyxl` | raw XML |

`documents` is a pack that names the six format plugins; `document-production` holds practice and review rules. Checking and rendering go through `prepare_document`.

### If ooxml's tools replaced them

- **Gained:** an edit of an open document as one bounded operation; tracked suggestions; a dry run with dependent cells; formula values calculated at once (`openpyxl` cannot); untouched parts kept.
- **Lost:** free composition. A new styled report with figures, or a deck of one's own design, needs more than the create tools offer. Word pictures and tables in an existing file have no tool.
- Both can write the same file, so the tools need not replace the libraries: live storage only sees that the file has a new revision.

---

## 4. What CLIO uses today, and the drift

### Entry points called [read in `tools/document-helper/src/`]

| File | From `ooxml-core` |
| --- | --- |
| `convert.mjs` | `exportDocxPdf`, `loadDocument`, `exportPptxPdf`, `PptxHandler`, `exportXlsxPdf`, `loadWorkbook` |
| `recalculate.mjs` | `createCalcEngine`, `loadWorkbook`, `saveWorkbook` |
| `fonts.mjs`, `replacements.mjs` | `parseTrueType`, `symbolCharToUnicode`, `getSubstituteFonts`, `METRIC_FONT_SUBSTITUTES`, `loadOpenTypeReader` |

One process per request. In Python, `document_helper.convert` is called by `renditions.py` and `document_runtime.py`, `document_helper.recalculate` by `document_runtime.py`. `office_map.py` uses no ooxml code.

### The 33 patches against 3.11.0 [ran]

I built the helper from unpatched 3.11.0 and ran CLIO's own tests of the patches. As a control, CLIO's patched build passes 50 of 50 in the same setup.

**Result: every test that shows a patch's correction fails on 3.11.0. None of the 33 can be dropped.**

| Patches | Still wrong in 3.11.0 |
| --- | --- |
| 01, 10, 11, 16, 17, 35 | characters no font has; Arabic and Indic joining; script fonts; full-width spaces; East Asian punctuation; Indic line grid |
| 03, 15, 18, 31 | transparent metafiles; SVG-only pictures; metafile text |
| 04, 05, 21, 26, 27, 30, 32, 34 | shrink to fit; table cells; equations; inherited bullets and links; line ends; justified lines; fitted spacing |
| 06, 13, 22, 23, 24, 29 | chart titles and markers, axis steps, labels, series colours, label boxes, charts on slides |
| 08, 14, 25 | `.odt`, `.rtf`, `.odp` refused or incomplete; `.xls` print areas and charts |
| 09, 12, 28 | slicers and timelines; column widths; hidden anchors |
| 19, 20, 33 | text frames; widths of the named font; text boxes |

Limits of this result: each patch has one or two tests, so it says "not fully fixed", not "nothing of it was fixed". Whether the patches still apply to 3.11.0's source was not checked, as that source is on GitHub. `dependencies.json` was not checked against `emf-converter` 5.2.0.

`ooxml-ui` 3.8.1 is the release that goes with CLIO's pinned core 3.8.1, and that core source already contains the live-storage code (`embedding/storage-live.ts`) [code]. Nothing was run at that version.

---

## 5. Where an editor would meet CLIO's platform

Facts only, no design. Read on the `plugin-platform` branch.

| CLIO has | Verdict | Why |
| --- | --- | --- |
| **A plugin page as a file viewer** (`gact/views/`) | **Fits** | All three surfaces loaded, took input and returned a saved file inside `sandbox="allow-scripts"` with the source directives of `policy.py`'s page policy, origin `null`, no blocked request and no error [ran: `scripts/csp.mjs`; without its `Connection-Allowlist`, `report-uri` and `webrtc` parts] |
| **Page size** | **Fits, heavy** | At start: Word 6.4 MB (2.2 gzip), Excel 5.1 (1.7), PowerPoint 10.0 (3.2). With parts loaded on demand: 28 to 39 MB in 1,175 to 1,421 files [ran: esbuild]. Uploading a plugin by hand is limited to 2 MB and 128 files (`plugins/upload_files.py`), archives to 256 MB |
| **Workers** | Fits with a limit | The policy allows `worker-src blob:` only. Excel's slow-calculation worker comes from a file address; without it the work runs on the page [readme]. Not seen to matter in the one macro workbook opened |
| **Fonts** | Fits with work | `editor.fonts` takes bytes; `font-src` allows `blob:` and `data:`. The helper's 24-file pack is about 8 MB |
| **Browser storage** | Fits | The page has none; recovery copies and small preferences are not kept. `DocumentStorage` has recovery methods for a host to supply |
| **`clio/file/read`** | **Fits** | The bytes, with a version |
| **`clio/file/changed`** (`views/changes.py`) | **Fits** | What the editor's `watch` needs. The file is looked at once a second |
| **`clio/file/propose` and Save** (`views/save.py`) | **Needs a change** | By design the person presses Save for every save, and a changed file is a question about the whole file (keep mine, theirs, both). An editor that saves at every pause needs saving without a press, and the merge instead of the question |
| **Telling the agent** | Fits | `_tell_agent` already tells it before its next step; for a binary file it gives size, not content. The exact change would come from `compareDocuments` and its siblings |
| **Working copy** (`documents/store.py`, `/v1/artifacts/{id}/working-copies`) | **Partly** | See below |
| **Artifact versions** | Fits, watch the number | A version per stable save. With autosave at each pause there would be many |
| **Comment marks** (`office_map.py`) | **Another way is needed for the open document** | It guesses the source place from text on the PDF. The editors give it exactly: `getSelectionRange()` (paragraph id, run, offset), a cell reference, a slide and element id. `decorations` can draw the mark. Paragraph ids like `p3` are positions in the loaded file, not lasting names |
| **The agent looking at the view** | Not tested | `clio/look` needs a picture of a DOM page with shadow roots |

**The working copy in this light.** It is a file beside the artifact, looked at every 0.5 s and turned into a version after 1.5 s without change. When another version appeared meanwhile it stops with `conflict`, and the person picks one whole file.
- *Serves a live editor:* a place to save to, a version at each pause, the base version remembered, a compare before writing.
- *Must differ when both write at once:* the agent must write to the same place, with a revision check; a newer version must be merged and sent to the page instead of stopping; the whole-file question is left only for an unresolved place. The mergers run in Node, so that step can be on the server or in the page [ran in both].

---

## 6. Cloud: what is there for a server

- **Headless editing:** everything in `ooxml-core` without a DOM: load, edit, calculate, merge, compare, export PDF, and the tools [ran in Node].
- **Storage contract:** `DocumentStorage`, `VersionedStorageProvider`, `createStorageSession`; one ready adapter, OneDrive, with the sign-in supplied by the host [code].
- **Sync:** a y-websocket compatible address per room (`collaboration: { serverUrl, roomId, authToken }`), or any transport of our own (`provider`) [code]. The only server published is `openteams-server`: signed sessions, accounts or a hook, an authorization hook, rooms persisted to disk, every update checked, metrics. It "understands neither chat nor Office formats" and is in Beta [readme].
- **From a room back to a file:** PowerPoint has write-back by one elected window (`onWriteBack`). The PowerPoint tools can write into a live Yjs document (`executeToolWithContext` with a `collaboration` provider). For Excel, `readSharedWorkbook` and `writeSharedWorkbook` do it. For Word I found the class the editor uses, but no such helper for a program [code].
- **Not in the library**, and needed by several people: who may open what (a viewer role in the editor is "advisory: a server must enforce it"), version history, a record of who changed what, and a document service that holds rooms and writes files.
- **No conversion or document server** is published.

---

## What I could not establish

- The changelog between 3.8.1 and 3.11.0, and whether any patch is under way upstream.
- Whether CLIO's patched core can be built under `ooxml-ui` so screen and PDF agree.
- Why Excel's undo list was emptied in one of the two runs, and how often.
- Safari, WebKit, WebView2 and phones: only Chromium was used. IME input was not tried.
- Large documents: the largest were a 10-page Word file, a 19-slide deck (round trip only) and a 6-sheet workbook.
- Agent edits that add tables, sections or charts to an open Word file through live storage. Text and one picture were tried.
- Screen readers, and how the surfaces look in a dark theme.
- Microsoft Office's own opinion of the saved files. There is no Office here.

## Files in this folder

- [`surface-docx.jpg`](images/surface-docx.jpg), [`surface-xlsx.jpg`](images/surface-xlsx.jpg), [`surface-pptx.jpg`](images/surface-pptx.jpg): the bare surfaces with one button of ours.
- [`live-docx.jpg`](images/live-docx.jpg), [`live-xlsx.jpg`](images/live-xlsx.jpg), [`live-pptx.jpg`](images/live-pptx.jpg): after both writers edited.
- `scripts/`: every run above. `web/`: the page sources. `out/`: logs, edited files and their PDFs.
- To run again: `package.json` lists the packages installed; `npm install --ignore-scripts --legacy-peer-deps`, then build `web/*.js` with esbuild (`--bundle --splitting --format=esm --outdir=web/dist/NAME`) and put `web/index.html` beside each.

---

# Themed and flowing views (added for the owner's direction of 2027-01-02)

Same versions and same marks ([ran], [code], [readme]). All runs in Chromium.

## Verdict

**The view he described exists in their surface, and it is editable.** No part of it has to be drawn by us.

| | Default view in CLIO's colours | Print view over white |
| --- | --- | --- |
| **Word** | **Yes.** Their "Web Layout" (`setView('web')`): no pages, text wraps to the panel, real editing. Screenshots: [`flow-word-700.jpg`](images/flow-word-700.jpg), [`flow-word-390.jpg`](images/flow-word-390.jpg), [`flow-word-700-table.jpg`](images/flow-word-700-table.jpg) | **Yes.** `setView('print')`: [`print-word.jpg`](images/print-word.jpg) |
| **Excel** | **Yes**, the same grid: [`dark-xlsx.jpg`](images/dark-xlsx.jpg), [`dark-xlsx-filled.jpg`](images/dark-xlsx-filled.jpg) | **Yes, but only in the full element**, with its bars hidden: [`print-xlsx.jpg`](images/print-xlsx.jpg) (bars still shown there) |
| **Slides** | The area around the slide: **yes**, [`pptx-dark-around.jpg`](images/pptx-dark-around.jpg) | n/a |

- **Typing, selection, undo and live storage work in the flowing Word view.** The agent's text arrived in 1.6 s in CLIO colours, both texts were saved [ran: `scripts/flow-live.mjs`, [`flow-word-live.jpg`](images/flow-word-live.jpg)].
- **The file is untouched by the view.** Opened, themed, shown in both views and saved without an edit, it has the same size and is not marked changed. After typing one word, only that text and the modified date differ: page size, margins and fonts are as before [ran].
- **The colours need two kinds of hook.** The page, grid, headers and selection have documented settings. The text colour, the font and the document's own colours do not: I set them with a stylesheet added to the component's open shadow root. It works, but class names there are not a promise. Two or three small upstream additions would make it one (listed below).
- **Selection bar and toolbox:** nearly every control works and undoes in one step. For Word the best base is the **full element with its bars hidden**, not `surfaceOnly`: it has every command, live storage and the same page. The command call is not a public API either.

## A. Colours

**What is documented** [code, ran]

| | Word | Excel |
| --- | --- | --- |
| Page or sheet | `--office-paper` | `--xve-sheet-bg` / `themeColors.sheetBg` |
| Grid lines | n/a | `themeColors.gridLine` |
| Headers, selected header | n/a | `headerBg`, `headerFg`, `headerActiveBg` |
| Selection | none for the flowing view | `selection`, `selectionBorder` |
| Around the page | `--office-background` and the other `--office-*` | the same |

The author's intent is the opposite of ours: "the document paper stays white like Word's page", "cells stay white like Excel's sheet in every theme" [code comments].

**What has no setting**
- Word: page text is a fixed `#202124`. Excel: cell text is a fixed black, and the cell editor is white.
- The document's own colours are written on each run and cell.
- There is no dark reading mode. An "automatic colour" exists in the core, but only to turn automatic text white on a dark *shading in the file*; an explicit black stays black [code: `auto-text-color.d.ts`].

**What I did about the document's own colours.** Two ways, both only on screen:
1. **A colour map (recommended by the result, not by the library).** A small script reads the colours the page names and adds one rule per colour: near-black text takes CLIO's text colour; dark coloured text is lightened in its own hue; white fills become the page; light fills become dark ones of the same hue; dark fills stay. Five rules were enough for the report. It must run again when a new colour appears, which `document-change` tells; in Excel also when other cells scroll in.
2. **One CSS filter** over the text (`invert` and `hue-rotate`), undone on pictures: [`flow-word-700-filter.jpg`](images/flow-word-700-filter.jpg). Simpler, no script, and looks close. But it also turns selection and caret colours, and dark fills become light.

**Pictures and charts keep their own colours** in the first way, so a chart on white stays a white box in the dark page ([`dark-xlsx-chart.jpg`](images/dark-xlsx-chart.jpg)). That is the one bright thing left.

**Excel in detail:** cells the workbook fills with white (common: 386 cell parts in one sheet) must be treated as "no fill", otherwise half the sheet stays white. Cells it colours blue became dark blue and readable. Black borders became grey.

**Slides:** the background around the canvas and the frame of a selected shape took CLIO's colour. The square handles kept their white with a black edge.

## B. The flowing Word view

- `setView('web')` works with `surfaceOnly` and in the full element, and is public. It sets the page to the width of its container and hides page breaks, headers and footers [code: `view-web.css`; ran].
- **Widths:** 390, 700 and 1,100 px, no sideways scrolling in the report. At 390 px the editor first zooms out to fit the page; `setZoom(100)` or `onZoomChange(100)` puts the text at normal size, and it wraps.
- **Font:** ours is shown by one rule in the added stylesheet. There is no font-substitution setting for display. The editor still reports the file's real font (Calibri) to our bar.
- **Changing to print and back** keeps the selection.
- **Other documents:** four Word files of the corpus opened in the same view. Three fitted at 700 px; `mark-scheme.docx` has a table 58 px too wide. One is shown in [`flow-word-other.jpg`](images/flow-word-other.jpg).
- It is the browser's text layout, so line breaks here are not those of the printed page. That is what the print view is for.

**What you give up in this view:** headers, footers and page breaks are not visible. I did not check how comments, tracked changes, footnotes, text boxes and floating shapes look.

**Print view of a sheet:** `view.page-layout` shows real pages with margins. In the full element it worked and did not mark the workbook as changed. In `surfaceOnly` the command is missing; setting it through the session marked the workbook as changed and the pages did not appear [ran].

**A limit of live editing found here.** When the agent changes the text of a paragraph *and* inserts a new paragraph right after it in one save, while the person types in that paragraph, the merge stops with a conflict. Either change alone merges [ran: `scripts/merge2.mjs`]. So an agent that saves after each small step meets fewer conflicts.

## C. The fallback

Not needed: A and B hold. So I did not measure it.

## D. Commands for our own bar and toolbox

"Full" is the complete element with its bars hidden by our stylesheet. "Bare" is `surfaceOnly`.

- **P**: public. **R**: works, but reached at run time through something not declared public.

### Word [ran: `scripts/cmd-word.mjs`, `scripts/misc.mjs`]

Two routes:
- **Public**, both modes: `getToolbarProps()`.
- **Ribbon event**, full only: `ribbonElement.dispatchEvent(new CustomEvent('ribbon-action', { detail }))`. The `detail` type (`RibbonAction`) is in the published types. The ribbon is inside the open shadow root. In the bare mode the same changes can be made on the ProseMirror view (`element.core.view`), also R.

| Control | Call | Read the state | Result |
| --- | --- | --- | --- |
| Bold, italic, underline | `onBold()`, `onItalic()`, `onUnderline()` | `bold`, `italic`, `underline`; `null` when mixed | **works, P** |
| Font, size | `onFontFamilyChange()`, `onFontSizeChange()` | `fontFamily`, `fontSize` | **works, P** |
| Alignment | `onAlignmentChange()` | `alignment` | **works, P** |
| Bullets, numbers | `onListChange('bullet' / 'number' / 'remove')` | `list` | **works, P** |
| Link | `surfaceActions.onOpenHyperlinkDialog`, then `request.apply(url)` | `request.href` | **works, P** (bare); our own dialog |
| Picture | `surfaceActions.onOpenImagePicker`, then `request.insert(file)` | n/a | **works, P** (bare) |
| Undo, redo | `undo()`, `redo()` | `canUndo()`, `canRedo()` | **works, P** |
| Strikethrough | `{type:'format',key:'strike'}` | from the model | **works, R** |
| Text colour, highlight | `{type:'font',key:'color'/'highlight',value}` | from the model | **works, R** |
| Clear formatting | `{type:'clear'}` | n/a | **works, R** |
| Heading 1 to 3, normal | `{type:'addText',level}` | from the model (`style`) | **works, R** |
| Any other paragraph style | no ribbon event; `setNodeAttribute(…,'style',id)` on the view | the same | **works, R** |
| Indent, outdent | `{type:'paragraph',key:'indent',value}` | from the model | **works, R** |
| Insert table | `{type:'table',rows,columns}` | n/a | **works, R** |
| Page break | `{type:'insertBreak',kind:'page'}`, or Ctrl+Enter | n/a | **works, R**; the key is P |

- Each undid in **one** step back to the exact document before.
- "From the model": `getSelectionRange()` gives paragraph id, run and offset; `documentModel` has `strike`, `color`, `highlight` on the run and `style` on the paragraph. Both are public. The style names for a menu are in `documentModel.paragraphStyles`.
- When to refresh: `subscribeEditorState(listener)`, public.

### Excel [ran: `scripts/cmd-xlsx.mjs`]

Public: `getToolbarProps()`. Run time: `element.core.commands.run(id, value)` (56 commands bare, 476 full) and `element.core.ctx.session()`, which is the core's documented `EditSession`.

| Control | Call | Read the state | Result |
| --- | --- | --- | --- |
| Bold, italic, underline, font, size, alignment | `on…` | same names | **works, P** |
| Number format | `onNumberFormatChange('0.00%')` | `numberFormat` | **works, P** |
| Sum | `onFormulaChange('=SUM(…)')` and `commitEdit()`; or `home.autosum` (full) | `formula` | **works, P**; the command is R |
| Strikethrough, text colour, fill | `home.strikethrough`, `home.font-color`, `home.fill-color` | from the cell's style in `workbook` | **works, R** |
| Sort | `session.sort(…)`; `data.sort-asc` / `-desc` (full) | n/a | **works, R** |
| Filter | `session.setAutoFilter(…)`; `data.filter` (full) | `sheet.autoFilter` | **works, R** |
| Freeze | `session.setFreeze(…)`; `view.freeze-panes` (full) | the sheet's view | **works, R** |
| Chart | `session.addChart(…)` exists; `insert.chart-column` answered true but added nothing in my run | n/a | **not shown** |
| Clear formatting | `home.clear-formats` (full) | n/a | present, not run |

Each that was run undid in one step.

### Slides [ran: `scripts/cmd-pptx.mjs`, `scripts/misc.mjs`]

| Control | Call | Read the state | Result |
| --- | --- | --- | --- |
| Add slide, text box, shape | `viewer.addSlide()`, `addElement({…})` | `getSlides()` | **works, P** |
| Chart, picture, link | `bb.actions.chart.insert()`, `.insertImage(file)`, `.hyperlink.apply({targetType,…})` | `hyperlink.current` | **works, P** (picture not run) |
| Layout | `bb.actions.layout.apply(path)` | `layout.current`, `layout.available` | P; the deck has one layout, so no change could be seen |
| Font, size, colour, bold, italic, alignment of a **whole box** | `getAiBridge().updateElement(slide, id, {…})` | `getElementById(id)` | **works, P** |
| Bold, italic, underline of **selected words** | our button sends Ctrl+B / I / U to the open text box | the box's HTML | **partial**: works, but is a trick |
| Colour, font, size, highlight, lists of **selected words** | the actions exist inside the package (`TextActions`), but I found no way to reach them | | **missing** |

## What is worth asking the author for

Each is small, and each would remove an "R" above:
1. Word: a public `runAction(RibbonAction)`, also for `surfaceOnly`. It exists inside as `runWordAction(core, action)` [code].
2. Word: live storage without the title bar.
3. Word and Excel: default text colour and display font as theme settings, and a colour-mapping function for a dark page.
4. Excel: page layout view in `surfaceOnly`; commands as a public call.
5. PowerPoint: the text actions on selected words in the building blocks.

## Not established

- Comments, tracked changes, footnotes, equations and floating shapes in the flowing view, and how the colour map treats them.
- Cost of the colour map on a long document or while scrolling a large sheet.
- Conditional formats, data bars and tables in the dark grid.
- Live storage with Excel in the themed view (it was run unthemed).
- A light CLIO theme, and high contrast.

(Correction to section 0: in the full Word element the status bar can also be hidden, with a stylesheet added to the open shadow root; live storage was run that way here.)
