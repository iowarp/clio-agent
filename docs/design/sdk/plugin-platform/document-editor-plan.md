# Editing files in CLIO, live, with the agent: the backend plan

2 January 2027. Replaces the first plan of the same name (in this file's history), which was written before the studies and builds of [document-editor/README.md](document-editor/README.md) corrected it. Written against `plugin-platform` at
clio-agent `f76d07865`, the marketplace at `59cab0b`, and the unmerged branches `pp-E1`, `pp-ED1`, `pp-PK1` and `pp-OF1`.

Marks: **[code]** read in source. **[ran: N]** run, and recorded in row N of
[document-editor/README.md](document-editor/README.md). **[ran here]** run for this plan (section 15). **[assumed]** believed;
the package that checks it first is named.

## 0. The plan on one page

**What is built.** A person and the agent change the same open file at the same time: Word, Excel, PowerPoint, Markdown, LaTeX and
code. Each sees the other's work within seconds. Nothing either of them wrote is lost, the person's words win, and every change can be kept or taken back.

**How it is divided.**

| Part | What it is | Who has it |
| --- | --- | --- |
| The live file | One file, one lock, its versions, what the agent has seen. Knows no format | Every CLIO |
| The document plugin | The engine, its three editors, the PDF helper, the lists of edits for Word, Excel and PowerPoint | Who has the plugin |
| The text editor plugin | The page for Markdown, LaTeX and code | Who has the plugin |
| The agent's tools | One read, one edit tool for each Office format, one to look. Six in all. Text files keep today's three | With the plugins and skills |

**In what order.**

1. *Close the plugin backend:* npm packages for plugins (PK1), old formats (OF1) and the server half of the spike merge.
2. *The backend of this plan:* contracts (E0); then the engine as a package, the live file, the text format and the format program side by side; then the edits, the agent's side, and the live session of the page.
3. *The pages:* Word with the shared controls first; then Excel, PowerPoint, source text and comments; then Markdown and LaTeX; then the switch-over, deletions and proof.

**What is decided.** Everything below. The five decisions that differ most from the first plan:

- **The engine is an npm package that the document plugin asks for.** Nothing of it is in CLIO's own install.
- **The page no longer merges whole files for Word.** It takes only what CLIO changed and lays it into the document as it is at that
  moment, by paragraph and then by word. A person who types on sees it, and a 60-page document no longer needs five seconds for it.
- **The page takes the newest version at once.** Going through versions one by one was a cure for a conflict the new way does not have.
- **The agent has six document tools, not 119.**
- **Text files are in the same plan from the first day,** and prove the live file before the Office part is ready.

**What is open.** Three choices of the owner's, none of which blocks (section 14), and one outward step that needs a yes: **publishing the
engine package on npm.** Until then everything can be built and tested from a file of our own.

### What was measured for this plan, and what it changed

On the 60-page document of the spike, in Node.js on this busy machine, library without our patches **[ran here]**:

| | Time |
| --- | --- |
| The engine's merge of three whole files | 4.9 s |
| Reading one version | 0.14 s |
| Finding which paragraphs differ, for both sides | 0.04 s |
| The same merge by paragraph, with reading all three and saving | 1.0 s, **and the same text** |
| Copying the whole document to another thread's form and saving it there | 0.14 s |
| For comparison: the engine's merge of a workbook; of two decks | 0.22 s; 0.15 and 0.19 s |

And the conflict that the study found (CLIO changes a paragraph and adds one after it, while the person types in that paragraph): the engine refuses; by
paragraph and word, all three texts are in the file. One case, not a proof; E3 makes it a test.

So Word gets a merge of ours, and Excel and PowerPoint keep the engine's.

## 1. The architecture

```
 the page (in the plugin)                       the agent
   toolbox, review, comments                      document_read, docx_edit ... fs_edit_file ...
        |                                              |
   live session: take, lay in, save               guard: has this place changed since you saw it?
        |  clio/file/*  (any plugin's page)            |
        +-----------------> LiveFile <-----------------+------ a script's write, another program's write
                   lock, newest version, runs, publish
                               |
              versions and decisions      LiveFormat: changes, merge, follow
              (artifact registry,           |                    |
               document ledger)          text.py           format program of the plugin
                                        (in CLIO)          (Node.js, in the fence)
```

Three rules hold it together:

1. **The file on disk is the truth.** Everybody writes through `LiveFile`, against a version. Who is late reads and tries again.
2. **CLIO's core never asks "is it Word?".** It asks `format_of(path)` and gets a `LiveFormat` or none.
3. **A place and a change have one form** in all formats: `Place(locator, label)` and `Change(id, kind, place, before, after, whole)`.

### Modules

| Layer | Module | State |
| --- | --- | --- |
| Live file (clio-agent, `gact/documents/`) | `live_contract.py`, `live.py`, `live_versions.py`, `drafts.py` | New |
| | `formats/base.py`, `formats/text.py` | New |
| | `formats/program.py`: the one client of every format program | New |
| | `reads.py` (what the agent has seen), `guard.py`, `live_tools.py` | New |
| | `tools/live_files.py`: how a file tool reaches the lock without importing the server | New |
| Saves | `gact/views/direct_save.py` | From ED1; its lock becomes the live file's |
| | `gact/views/save.py`, `changes.py`, `file_reads.py`, `protocol.py`, `contract.py` | Changed |
| Told | core plugin `injections/file_edited.md` | New |
| Format programs | `src/clio/formats.py` (`Format`, `FormatWork`), `plugins/format_programs.py`, `runtime/format_program.py` | New; the last grows out of `document_helper.py` and its contract |
| Packages | `plugins/npm_*.py`, `gact/views/page_packages.py` | From PK1, unchanged |
| Engine | `tools/document-engine/` (today `tools/document-helper/`), `editor/src/`, `program/src/` | Moved and changed |
| Pages (marketplace) | `plugins/document-runtime/viewer/`, `plugins/text-editor/viewer/`, `shared/editor-controls/` | New |
| App (gact-tui) | `web/src/components/clio/plugin-view/`, `workspace-file-view.tsx`, `resource-viewers.tsx`, `viewer-registry.ts` | Changed |

## 2. What installs, and with whom

### The engine is a package of our own

`tools/document-engine` builds one npm package, `@iowarp/document-engine`, from one commit of the project and one set of patches:

| In it | Size, compressed | For |
| --- | --- | --- |
| `editor/word.js`, `excel.js`, `slides.js` and their parts, with types | 14.9 MB [ran: 11] | Pages |
| `program/main.mjs` | 4.7 MB | The server, in the fence: PDF, recalculation, old formats, reading, changes, merging, edits |
| `tools.json` | small | Names, schemas and descriptions of the three edit tools |
| `fonts/`, `licenses/` | 4 MB | Both |

- **One pin, one patch set.** Screen, PDF and the agent's edits cannot come from different engines. The 33 patches stay, with OF1's 36th. At each merge
  round we look for a newer release and move to it. Upstream pull requests are the owner's.
- **No dependencies of its own.** All is bundled, so PK1's lock has one row and the card says "1 package, about 24 MB, from registry.npmjs.org".
- **Plain files inside,** not `.gz`. The registry's file is compressed anyway, and CLIO compresses what it sends and keeps it in memory [code, `page_files.py`]. E1's own handling of `.gz` is dropped: one mechanism fewer.
- **Built twice, the same bytes,** the packed file included, so a lock can name its SHA-512 before it is published.

*Why npm and not a Python wheel of data,* as the study proposed? The owner wants npm packages to be first class, PK1 builds that for every author, and a page then
imports the engine by its name. *What would change my mind:* a registry that refuses a package of this size; then the same content goes in a wheel, and only the import addresses change.

### Who asks for it: one plugin

PK1 gives a page the packages of its own plugin and of no other [code]. So the plugin that has the pages must state the engine, and the PDF helper needs the same
package. Therefore **the three editors, the engine and the existing document tools are one plugin: `document-runtime`**, shown as "Documents". `docx`, `xlsx`, `pptx`, `pdf`,
`latex` and `opendocument` already require it [code]; their skills stay where they are.

*Why not a separate `document-editor`?* It would state the same package, and a second copy would be installed and could differ. *What would change my mind:* someone wanting PDFs of Office files and no editor.

**Text is a plugin of its own, `text-editor`.** CodeMirror and Milkdown are pinned in its page's lockfile, bundled, and committed as `hdf5` does (under 1 MB). They are not
in `npm_requirements`, because unbundled they are hundreds of files at each opening. So typing in Markdown does not wait for 24 MB of Office. The `documents`
pack and the standard agent list both. The controls both share are source in `shared/editor-controls/`, compiled into each page.

### A format program: new, and open to every plugin

```python
formats = [
    Format(files=["*.docx", "*.docm"], package="@iowarp/document-engine", program="program/main.mjs",
           contract=1, does=[FormatWork.pdf, FormatWork.read, FormatWork.changes, FormatWork.merge, FormatWork.edit],
           edit_tool="docx_edit"),
]
```

- CLIO starts the program in its narrow fence (no network, reads only the file, the fonts and its own folder [code]) and treats all it returns as untrusted: shapes are checked, sizes are limited, and only the file that was asked for is written, by CLIO.
- `contract` is the number of the protocol between CLIO and the program. An unknown number is refused in words: "Documents needs a newer CLIO".
- Two plugins may claim one file type. The person's choice decides, as with viewers.
- The card says it: "Reads and changes .docx, .xlsx and .pptx files for CLIO".

**Node.js gets its own runtime, `Runtime.node`.** Today it comes only inside the 649 MB document environment [ran: 13], and PK1's page has to tell authors "Node.js must be on the computer".
`Runtime.node` is the same pinned wheel by itself, 42 to 61 MB. A page needs no Node.js, so a document opens without waiting for it.

### What a CLIO without the plugin does

| A person or the agent | Then |
| --- | --- |
| Opens an Office file | The app says "Install Documents to open this file", as for HDF5 and CAD (`VIEWED_BY_PLUGIN`) [code] |
| `create_artifact` on one | Kept and versioned; its preview says `format_program_missing` |
| Changes one with a script | Works. No merge; the earlier version stays |
| Has an old comment on one | The thread keeps its words; no new one can be made |
| Writes `.doc`, `.xls` or `.ppt` | Refused with `old_format` (OF1). That table of names stays in the core, as a rule about writing |

A conversation whose agent lacks the plugin still opens the file, because viewers belong to the person.

### The install itself

- **Wheel, Docker and SDK:** no engine, no helper, no fonts. `hatch_build.py` loses its check and its copy.
- **The 649 MB document environment** is prepared when an agent that lists `Runtime.documents` is loaded, and no longer by `install.sh` on its own. It also serves the agent's shell [ran: 13]. The `shell` plugin does
  not list it today [code], so E1b first finds who uses it and has each of them say so.
- **Desktop** carries the package in `plugin-npm/` (PK1) and opens documents without a network, as today.
- **Before publishing, and in CI:** `CLIO_PLUGIN_NPM=<folder>` names a folder of packed files, looked at where PK1 looks for what a bundle carries. It replaces `CLIO_DOCUMENT_HELPER`.
- **Publishing:** our CI builds, tests and, on a tag and after a yes by the owner, publishes with provenance. Nothing else in the plan waits for it, except a release.

## 3. The live file

`gact/documents/live.py`. One `LiveFile` for each real path that is open in a page, or that a person has edited and an agent of this workspace has used.

| It does | How |
| --- | --- |
| Lock | One for each file. It replaces `_SAVING`, today one lock for all saves [code]. Held for a save, or for one agent edit from its guard to its write |
| Write | `replace_files`, which is atomic and already handles the exceptions [code] |
| Publish | `view.changed` at the moment of a write of CLIO's own. The look once a second stays for other programs. Saves up to 1 s [ran: 9] |
| Remember | The newest bytes and the last agreed ones. It is a cache: after a restart it starts from the disk and the newest version |
| End | Two minutes after the last page closed and the last agent's turn ended |

**Waiting for the lock.** A person's save waits at most for one agent edit, a second or so, and typing never waits. A format program that is silent for 30 s is stopped, the edit is refused and the lock is free.
*What would change my mind:* edits that take over two seconds; then the edit is made outside the lock and compared again inside it.

**Saving at the start of a turn took up to 16 s in the spike,** and nobody knows why [ran: 9]. E2 begins by finding out.

### The format part

```python
class LiveFormat(Protocol):
    limits: Limits
    async def changes(self, old: bytes, new: bytes) -> list[Change]
    async def merge(self, base: bytes, mine: bytes, theirs: bytes) -> Merged     # bytes, offers, or "whole file"
    async def follow(self, old: bytes, new: bytes, place: Place) -> Place | None
```

| | Text | Word | Excel | PowerPoint |
| --- | --- | --- | --- | --- |
| A block | A line | Paragraph, table row, picture; headers, footers, notes too | A cell | A shape; the notes; the slide |
| Merge | Lines, then words in prose | Blocks, then words in a paragraph | The engine's | The engine's |
| Overlap | The person's stays, the other is offered | The same | The same, by cell | The same, by shape |
| Named to people | "Method, line 41" | "Method, paragraph 3" | "Decades, B4:B9" | "Slide 4, title" |
| Where | `text.py`; `text-diff.ts` in the page | `blocks.ts` and `words.ts`, one source for page and program | `compareWorkbooks`, `mergeWorkbookSnapshots` | The deck by element id, `mergePptxSnapshots` |
| Limits | 2 MB, 50,000 lines, UTF-8 | 16 MB | 16 MB | 16 MB |

16 MB is what the version store keeps of a file today [code, `cas.py`]. A larger Office file opens and is saved live, but its versions hold no bytes: the view says "Versions of this file are not kept", and a refusal shows
the block as it stands without what it was. E2 raises the limit for live files to 64 MB if the store's budget allows; then this row disappears.

**What both sides changed outside the blocks** (styles, page setup, a master) goes to the engine's whole-file merge, in the program or in the page's worker. It is slow and rare. If that fails too, the person's file stays, the other version is saved beside it, and both are told.

Details for text, and why a line: [text-files.md](document-editor/text-files.md), sections 2 to 5.

## 4. The page protocol

Written once, for any plugin's page that `edits`. Each row goes into `protocol.py`, `view-protocol.ts`, the shared golden files and the kit's `client.ts`. All are off in an exported conversation.

| Request or message | Shape | For |
| --- | --- | --- |
| `clio/file/save` [code, ED1] | `{target, version, bytes, summary}` gives `{file}`; or `file_changed`, nothing written | The person's edits |
| `save_changes` [code, ED1] | Capability. Row: "What you change here is saved as you work" | Consent |
| `fixed_version` [code, ED1] | Why a save is off on a kept version | Cards |
| `clio/file/read`, new `kept` | The bytes of a kept version, by id | Review, revert, versions |
| `clio/file/changed`, new `by`, `call`, `version` | `by: {kind: person, agent, unknown; name}` | The mark, the tint |
| `clio/file/working` | To the page: `{on, place, call}`. From it: `{stop: call}` | "CLIO is writing in Method", Stop |
| `clio/file/versions` | Followed list: id, number, by, at, message, name, decisions | Versions and review |
| `clio/file/decide` | `{version, change, decision: kept, reverted}` or `{version, name}` | Keep; naming a version |
| `clio/file/restore` | `{version}`: old bytes as a new version by the person | Restore |
| `clio/file/offers` | Followed list: `{id, place, theirs, mine, version}`; answer `{id, use: theirs, mine}` | "You both changed it" |
| `clio/file/asks_first` | Read and set, for this file | "Ask me first" |
| `clio/file/problems` | To the page: `{line, severity, words}` rows | LaTeX problems |
| `clio/comments`, `clio/comment` | Followed threads; add, reply, resolve, send | Section 9 |

Gone from the first plan: the field `after` of `clio/file/read`, and the chain of versions behind it. The page already holds what it last agreed on, so it needs the newest and nothing between.

### A card opens the file

A card of the newest version, whose file is still in the workspace and holds that version, opens **the file**, live. An older version opens read-only with *Open the newest* and *Restore this version*. The rule asks "has this type an editor",
so it holds for text as well. Code: `plugin-file-view.tsx`, `workspace-file-view.tsx`, `resource-viewers.tsx`.

### How many files an opening loads

The engine's own are 5, 12 to 13 with the page, the kit and the fonts [ran: 11]; the spike had 265. 12 is the limit, held by E1's test. Each file is checked once for an opening, not once for each request.

## 5. The live session of the page

The spike's hardest finding: the engine merges only after the person pauses for 0.8 s, and throws the merge away at each key [ran: 9]. Someone who typed on waited 11 to 48 s.

**Decision: our own session, in the engine package's front (`editor/src/live.ts`), for all three formats.** It replaces the project's `createStorageSession` and `live-document`. It is our code over the project's typed source, not a patch, because it is a
different design and not the correction of a fault. We file the finding as an issue with the numbers.

What it does for Word:

1. It keeps the version both sides last agreed on, and every step the person typed since. ProseMirror, the text component inside, gives those steps.
2. A newer version arrives. **A worker** finds which blocks differ between the agreed version and the new one. This does not depend on what is being typed, so nothing makes it stale.
3. At the next gap of half a second between keys, or after 3 s at the latest, those blocks are laid into the document as it is now, as one change outside the person's undo list. Never while an input method composes, or while something is dragged.
4. In a paragraph both changed, words are combined. Where both changed the same words, the person's stay and CLIO's become an offer.
5. The package behind the document (styles, pictures, numbering) becomes the new version's. So a picture CLIO added is there at the next save. The spike's other way failed on exactly that [ran: 1].
6. Saving: 2 s after the last key, 10 s at the latest while typing goes on. The document is copied to the worker, which writes the file.

| | Word | Excel | PowerPoint |
| --- | --- | --- | --- |
| Element | The bare surface (`surfaceOnly`) | The full one, bars hidden: page layout needs it [ran: 2] | The bare canvas |
| Combining | Ours, above | The engine's, in the worker; tried again when a cell was entered meanwhile | The engine's, in the worker |
| Showing | Ours, with the project's `changeTo`, `pairNodes` and undo protection | The project's `adoptWorkbook` | The project's `readDeckUpdate` |
| When | Gap of 0.5 s, 3 s at most | When no cell is being typed into | When the text box is left |

- **The hidden ribbon.** 60% of each key on 60 pages went to a ribbon nobody sees [ran: 9]. The bare surface has none, and the code that refreshed it is skipped [code: `refreshControls`]. For Excel, E6 measures it; if it costs, a small patch with its issue leaves the refresh out while the bars are hidden.
- **The engine's conflict dialog never shows.** It belongs to the session we no longer use, and the page takes Ctrl+S itself: it saves now and says "Saved".
- **E1's `DocumentStore`** changes one method: `next(after)` becomes `newest()`.

*What would change my mind:* if laying blocks in cannot be made right for tables and lists in E5a's random test. Then the same idea is done one level lower: the engine's merge runs on a snapshot, and its result is moved over the keys typed since.

### What is good enough

Measured by E5a on an otherwise idle machine, and again by the hand-checks. A number not reached is reported, not rounded.

| | 2 pages | 60 pages |
| --- | --- | --- |
| CLIO's change visible while the person types on | 3 s | 5 s |
| The same when they have stopped | 1.5 s | 3 s |
| Longest time the page does not answer, at an arrival | 50 ms | 200 ms |
| The same, at a save | 50 ms | 100 ms |
| One key | 16 ms | 30 ms |
| Saved after the last key | 3 s | 4 s |
| Open, on the same computer | 3 s | 5 s |

Reading the new version is the one large step that may have to stay on the page's own thread (0.14 s in Node.js). If it exceeds the limit in Chromium, the worker reads it and hands over its plain form, which can be copied [ran here].

## 6. Versions, keep, revert, undo

| Save | On disk | A version | Author |
| --- | --- | --- | --- |
| The person's pause | At once | One for the whole run, not for each pause | `person`, with their name |
| One call of an edit tool, or of a file tool | At once | One for each call | `agent`, with call and message |
| A script or command of the agent | When it ends, after the merge | One | The same |
| Another program | Its own | One, when noticed | `person` "in another app" when opened from CLIO's menu, else `unknown` |

- **A run ends** when the agent reads or writes the file, a message is sent, 60 s pass without a save, 10 minutes of typing pass, the view closes, or CLIO stops. After a crash the words are on disk and only their author is `unknown`.
- **Which files get versions:** a file becomes an artifact when a person edits it, whatever its type. `.docx` and `.pptx`, missing today [code], and the macro forms join `ARTIFACT_SUFFIXES`. Code files do not, or every script of every run would be listed.
- **Names:** "Before CLIO's answer: *add the uncertainty*", and the person's own.
- **A change** is what one version of the agent's did to one block. The page follows it to the present text and tints it. **Keep**, comment or edit takes it off the count, so the count reaches zero.
- **Revert** puts the earlier block back as an edit by the person: one step they can undo. Reverting a whole answer is one step. What they changed in it since stays, and the button says so.
- **Undo is the person's alone.** CLIO's work is never in it. In the diff panel, Undo on a live file does what Revert does.
- **Excel empties the undo list** when a version arrives: seen twice [ran: 1, 11]. It is E6's first task, and E6 is not done while it happens.
- **Where it is kept:** versions in the artifact registry; decisions, names, offers and "Ask me first" as new kinds of row in the document ledger that exists (`reviews.jsonl`), whose reader then reads by kind. No new store.

**"Ask me first"** is off by default, for each document. When on, the agent's writes go to a draft beside the file's state, its reads come from there, and the file does not change. *Keep* puts a change into the file. The tool's result names the draft's path, so a script finds its output.

## 7. The agent's tools

### The six

| Tool | Declared by | In the request |
| --- | --- | --- |
| `document_read` | `document-runtime` | Loads with any of the three skills |
| `docx_edit` | `docx` | Loads with `work-with-word` |
| `xlsx_edit` | `xlsx` | Loads with `work-with-spreadsheets` |
| `pptx_edit` | `pptx` | Loads with `work-with-presentations` |
| `prepare_document` | `document-runtime` | As today: inspect, render, recalculate, and OF1's modernize |
| `prepare_document_runtime` | `document-runtime` | As today |

- **They load with their skill.** New and general: a skill's front matter may list `tools:` of its plugin or of one it requires, and loading the skill loads them. It is read from the front matter, as skill effects are [code], never from the text. Otherwise all four wait
  behind `search_tools`. A conversation about one report has the definitions of two of them; the trial's came to about 2,400 tokens with its script and look tools [ran: 8].
- **They are tools of the server, declared by the plugin.** A tool must hold the live file's lock and draw a readable row, and a plugin's own Python function can do neither today [code]. So the core has one generic function for `document_read` and one for edits. Names, descriptions and
  schemas of the edit tools come from the package's `tools.json`. The core holds no list of Word edits.
- **New documents and large rework stay scripts,** then a look. A script that loops can also call `docx_edit` from `run_code` with a list it built. That keeps the guard.

### `document_read`

| Argument | Meaning |
| --- | --- |
| `path` | The file. For `.md`, `.tex` or code the answer names `fs_read_file` |
| `part` | A heading (that section), a block, `'Sheet 1'!A1:H20` (with the look of the cells), or a slide |
| `since` | A version: only what changed after it |
| `find` | Words: the blocks that hold them |

It returns the version, the blocks with short names (`p8`, `t9.r2.c3`, `s3.e2`), their style and words. Over about 30,000 characters it returns the outline and the names of the parts, and says so. **Slides come with their speaker notes**; a shortened slide says "has notes". It first ends the person's run, so the version it names is kept.

### The edits

Names mean the document as it was before the call in Word; in Excel and PowerPoint each edit works on what the one before it left. The descriptions say so, as in the trial [ran: 8].

| `docx_edit` | Arguments | Guard |
| --- | --- | --- |
| `replace_words` | `find, with, at?, all?` | Narrow |
| `set_text` | `at, text` or `runs` or `content` | Strict |
| `insert` | `after` or `before`, `content`: paragraph, heading, list, table, picture, footnote | The neighbour still exists |
| `delete`, `move` | `at, to?`, and `after` or `before` | Strict |
| `table` | `at`, `add_rows`, `remove_row`, `add_column` | Strict on the rows it touches |
| `format` | `at, find?`, bold, italic, underline, size, colour, font, style, align | Strict; narrow with `find` |

| `xlsx_edit` | Arguments | Guard |
| --- | --- | --- |
| `set_cells`, `fill_formula` | `sheet, at, rows`; `sheet, range, formula` | Those cells |
| `replace_words`, `clear`, `merge`, `format`, `freeze` | As in the trial; `format` takes `like` | Those cells |
| `add_chart` | `sheet, at, kind, categories, series, title?` | Those cells |
| `insert_rows`, `delete_rows`, columns, sheet operations | `sheet, row, count` | The whole sheet |

| `pptx_edit` | Arguments | Guard |
| --- | --- | --- |
| `replace_words` | `find, with, at?, all?` | Narrow |
| `set_text`, `cells`, `chart_data`, `notes` | `at`, and the new content | Strict on the shape |
| `add_text`, `add_picture`, `add_table`, `add_chart` | `slide`, content, place, or `like` | The slide still exists |
| `place`, `format`, `delete` | `at`, values | Strict on the shape |
| `slide_copy`, `slide_add`, `slide_move`, `slide_delete` | `at, after, as` | Strict on the slide |

Every call has `path`, `edits` and, seldom needed, `version`. `add_chart` in a workbook and `footnote` in Word were not in the trial. E3b tries them on the library; what does not work there is left out of the schema and stays with scripts.

**What a call returns**

- The new version, and for each edit: done, or its reason; and the block as it stands now.
- What else changed since the agent last saw it. For Excel, changed cells that a written formula refers to, by name.
- Words of the other writer that an edit took out: "this removes the person's sentence: …". A fact; what to do is the model's to decide.
- Which pages, sheets or slides to look at.

**All or nothing.** One call is one lock, one save and one version. In Word and PowerPoint a refused edit does not stop the others, or eleven good paragraphs would be sent twice because of the one the person touched. Excel is all or nothing, since later edits rest on
earlier ones. A failure of the program writes nothing in any format.

**A document that tracks changes** gets the agent's edits as tracked changes by "CLIO", through the library's own option [code, `applyDocxEdits`].

### The three faults of the trial, and where each ends

| Fault [ran: 8] | Now |
| --- | --- |
| The read did not show speaker notes, so a model changed a figure it should have left | Notes are in `document_read`. A test reads a deck where the notes decide |
| Moving a slide lost its notes | `slide_move` and `slide_copy` carry the notes part. A test compares it before and after |
| Setting cells changed their look | `set_cells` writes values only; the look changes by `format` alone. A test compares the style of every named cell |

Also ours from that record: text in a box is replaced, not appended (38 of 42 boxes of one deck), and sizes are points where the schema says points.

### Refusals

One list, for the edit tools and for `fs_edit_file` and `fs_write_file` on a live file:

| Reason | It carries |
| --- | --- |
| `changed_since_read` | The block as last seen, as it is now, what was added and removed, by whom and when |
| `removed_since_read` | What it said, and who removed it |
| `not_read` | The block as it is |
| `words_not_found`, `words_repeated` | The nearest block; the places |
| `no_such_place` | The names near it |
| `edit_not_possible` | Why, and "a script can" when one can |
| `old_format` | The modern path (OF1) |
| `file_protected`, `file_in_use` | In words: password, read-only, open in Office |
| `format_program_missing`, `_preparing`, `_failed` | What to install; progress; the program's reason |

`changed_since_read` replaces the first plan's `changed_by_person`, because the author may be another program or another agent. No argument forces a refused edit.

### How a row looks

The tools show "Changed a paragraph in *Method*" with the old and new words, one row for each edit, from `Change` and `Place`. One presenter serves every format, with showcases for done, partly refused, refused and failed, as `docs/tool-result-presentation.md` requires.

## 8. What the agent is told

The design of the first plan's section 4 stands, corrected by [how-the-agent-learns-of-edits.md](document-editor/how-the-agent-learns-of-edits.md). In short, and bound to the tools above:

**Two records** for each conversation and file, in the conversation's existing metadata as `file_reads`; a subagent has its own.

| Record | Moves when |
| --- | --- |
| `told_up_to`: the version up to which the agent knows of changes | A read, its own write, a note |
| `seen[key]`: the version at which it last saw that block whole. For a text file one key, the whole file | A read that returned it whole; its own write of it; a note with all its new words; a comment that quotes it whole |

Nothing else moves `seen`: not an outline, a part, or a note that only names the place. Compaction clears it, and a rewind restores it.

**The note,** `file_edited.md`, added where `waiting_context` is taken [code], once for each run of the person's edits:

> The person edited report.docx after you read it (version 12, now 14). Method, paragraph 3 now reads: "…". They deleted the paragraph that began "…". Your copy is older than the file.

- Facts, no instruction. It covers all since the agent last saw each block, and replaces earlier notes about that file.
- 2,000 characters of quoted words for all files together. What is left out is named, with the call that reads it, and `seen` stays.
- Removals and reversals are said plainly. "The person" only when CLIO knows it, else "changed outside CLIO". Quoted words are marked as content of the file.
- If Node.js is still on its way, the note says that the file changed and that the words will follow.
- `view_save` stays for other plugins' pages and is silent for live files.

**The guard.** The agent names a block and not its version; CLIO knows at which version it saw it. It finds the block there, follows it to now, and compares.

- Same: the edit runs, even if the block moved.
- **Strict** edits are refused when the block differs.
- **Narrow** edits run when their quoted words still stand there exactly once; the result returns the whole block and says the other writer changed it too.
- After a refusal the same text can be sent again, since the agent now knows the block. Then the result names what it took out.

**A script's write** is checked where CLIO already compares files after a call (`change_tracking.finish_call`): base is what the agent knew, mine is the person's newest, theirs is what the script left. Nothing is done when the person changed nothing. `fs_write_file` on a live file goes the same way, before it
writes. A tool of the agent that uses Git or a formatter can touch many files; each is merged by itself and the result says so.

**When both changed the same words.** The person sees theirs untouched and a note beside it: *See it*, *Use CLIO's*, *Leave mine*. *Use CLIO's* checks that the block is still as it was when offered. The agent reads: "The person was writing here, so yours was not put in. It reads now: … . Yours is offered to them."

**Text tools** keep their names and arguments. What changes in each: [text-files.md](document-editor/text-files.md), section 4. A file nobody else touches has no live file and no cost.

## 9. Comments

CLIO's threads stay the one system. `clio/comments` and `clio/comment` bring them to a page; CLIO checks, keeps and sends, and the page draws the mark and the card.

- **Anchors** use fields that exist: the quote with its surroundings, a cell range, a shape. An anchor says whether it quotes the source or the rendered text; FX1 added that for text files.
- **Following:** in an open page the editor maps the mark. For a closed file `LiveFormat.follow` does, then the quote; else `outdated`, as today.
- **To the agent** goes the exact place, "Method, paragraph 3, version 14", in place of today's guess from the PDF.
- **Comments already in the file** from Word or Excel are shown read-only. CLIO's own stay out of the file, so a shared document does not carry a talk with an agent.
- **Code files** get comments too; the server already accepts them [code].

## 10. Looking

| Question | Who answers | Says which it was |
| --- | --- | --- |
| Is the document right? | `prepare_document(action="render")`, on the newest version: every page, true fonts, the file's own colours, no window needed | "version 14, as printed" |
| What does the person see? | `look_at_view`: the grid, the slide, the selection, CLIO's colours | "the editor, as the person has it" |

- The skills teach the first. Never one in place of the other without saying so.
- **Markdown** need not be looked at. **LaTeX** is looked at as its PDF, **HTML** as the whole page with what scrolls. All three work since VL1 and VL2.
- **Background look:** when a file is not open, CLIO's own browser opens it read-only and answers `clio/file/read` for it. E5b proves it [assumed].
- **Left from the study:** scroll bars in the copy, and fonts the editor loads from bytes. Both are E5b's. The blank Word page is fixed (VL2).

## 11. Old formats

OF1 builds the conversion, the rule and the line above the pages. What this plan adds:

- **Make a Word copy to edit** opens the copy in the editor. OF1 opens it in today's view.
- `modernize` becomes work of the format program (`FormatWork.modernize`), with the same losses named.
- The editors open `.docx .docm .xlsx .xlsm .pptx .pptm`. Old formats and OpenDocument show their pages and never open in an editor.
- The PDF panel stays for them and for PDFs.

## 12. For several people later

Two things are done now, so that CLIO meet and its sync server can come without touching pages or controls:

1. **Names.** Every save, decision and version carries `by: {kind, id, name}`. CLIO already has one id for the person who answers questions (`app.state.human_principal` [code]); the same id is used, with a name the person can set, "You" until then.
2. **One seam on each side.** A page reaches storage only through `DocumentStore` (`newest`, `save`, `watch`) in the engine's front and its twin in the text editor. The server writes only through `LiveFile.commit`. A room implements these, and replaces versions with its own stream.

Until then, several people on one CLIO server work with versions, at the speeds of section 5, without seeing each other's carets.

## 13. Packages

Sizes: S under 500 changed lines, M to 1,500, L to 4,000. Worktrees and rules as for the other packages of this branch.

### What becomes of the two builds

| Build | Merges as it is | Changes first | Replaced |
| --- | --- | --- | --- |
| **ED1, clio-agent and gact-tui** | `direct_save.py` and its route, `clio/file/save`, `save_changes`, `fixed_version`, the kit's `save`, three icons, the typefaces of the kit, the larger cache, "say a repeated sentence once", the golden files and the contract test | Rebase on the merged kit (VL2 rebuilt it) | Its lock, by E2. The sentence about a save, by E4 |
| **ED1, marketplace** | Nothing | The by-hand script of its 17 checks becomes E5b's journey | The whole viewer: another engine build, its own lockfile, colours, merge |
| **E1, clio-agent** | `upstream.*`, `build.mjs`, `editor/{build,group,types}.mjs`, `always.json`, `src/{excel,slides,fonts,theme,types}.ts`, workers as blobs | `word.ts` to the bare surface; `types.ts` (`newest`); the test takes the engine from `@packages/`; all become the npm package | `storage.ts` by `live.ts`; `kit_files.py`'s second folder, `.gz` in `page_files.py`, `installed_build`, the checks in `hatch_build.py`, Docker's stage, both installers' warnings |
| **E1** | | | **Deleted:** `tools.mjs` and `document-tools.json`, the list of the 114 tools |

### The packages

| ID | Goal | Owns | Size | Needs |
| --- | --- | --- | --- | --- |
| **E0** | Contracts, no behaviour: section 4's rows, `Change`, `Place`, `LiveFormat`, `Format`, refusals, `tools.json`'s shape, `by`; golden cases for four formats | `live_contract.py`, `formats/base.py`, `src/clio/formats.py`, `protocol.py`, `contract.py`, `view-protocol.ts` | M | PK1, OF1, ED1's server half merged |
| **E1a** | The engine as a package: folder, packing, same bytes twice, `program/` beside `editor/`, CI, the publish job behind the owner's yes | `tools/document-engine/`, `document-helper.yml` | M | E0 |
| **E1b** | Format programs: declaration, card, runner; `Runtime.node`; `CLIO_PLUGIN_NPM`; the helper out of the wheel; what an absent plugin means; installers stop bringing the document environment | `plugins/format_programs.py`, `runtime/format_program.py`, `managed_runtimes.py`, `renditions.py`, `profiles.py`, `hatch_build.py`, `install/`, Docker; `viewer-registry.ts` | L | E0 |
| **E2** | The live file: lock, runs, versions, decisions, offers, drafts, publish at once; the 16 s save | `live.py`, `live_versions.py`, `drafts.py`, `tools/live_files.py`, `views/{direct_save,save,changes,file_reads}.py`, `change_tracking.py`, `designation.py`, `store.py` (rows by kind) | L | E0 |
| **T1** | The text format, and with it E2's first real proof | `formats/text.py`, golden files | M | E0 |
| **E3a** | The format program as a running service: read, changes, merge, follow; `blocks.ts`, `words.ts` | `program/src/{serve,read,changes,merge}.ts`, `editor/src/{blocks,words}.ts`, `formats/program.py` | L | E0 |
| **E3b** | The edits of three formats, `tools.json`, the three faults | `program/src/edits/` | L | E3a's service (its first two days) |
| **E4** | The agent: records, note, guard, the generic tools and their rows, tools that load with a skill, merge after a script, skill texts | `reads.py`, `guard.py`, `live_tools.py`, `file_edited.md`, skill loading, presenters, marketplace `docx`, `xlsx`, `pptx` | L | E2; text first, Office when E3b lands |
| **T2** | The three file tools through the live file | `tools/{fs_edit,fs_write,fs_read}.py`, `servers/fs_server.py`, `fs_presentation.py` | M | T1, E2, E4's records |
| **E5a** | The live session of the page, and the numbers of section 5 | `editor/src/{live,worker,word,excel,slides}.ts` | L | E1a, E3a's `blocks.ts`, `words.ts` |
| **E5b** | The Word page, and all that is shared: toolbox, bar, `/`, review on the page and in a list, versions, offers, views, phone | `document-runtime/viewer/src/word`, `shared/editor-controls/` | L | E5a, E2, E4 |
| **E6** | The Excel page; undo first, then the hidden bars | `viewer/src/excel`, `editor/src/excel.ts` | L | E5b's shared parts |
| **E7** | The PowerPoint page. Never sets `onContentChange`, which loses edits [ran: 1] | `viewer/src/slides`, `editor/src/slides.ts` | L | E5b's shared parts |
| **T3** | The source page for LaTeX, code and Markdown's *Source*, on CodeMirror 6 | `text-editor/viewer/src/source` | M | E5b's shared parts, T1, T2 |
| **T3m** | Markdown typed as it reads, on Milkdown 7.28.1, with our layer that saves only the person's difference. Starts with a reading of its code and dependencies for safety | `text-editor/viewer/src/markdown` | L | T3 |
| **E8** | Comments in live files, both ways, closed files and code included | `comment_*.py`, `anchor_text.py`, `plugin-view/requests/comments.ts`, `shared/editor-controls/comments` | M | E5b, E4 |
| **E9** | The switch: cards open the file, source and Markdown pages in the app, "With another app" opens the file itself, old files' copies open in the editor, all deletions | gact-tui `document-*`, `workspace-*-view.tsx`, `viewer-registry.ts`; `store.py`, routes, client; docs and site | L | E6, E7, T3m, E8 |
| **T5** | LaTeX: source beside its PDF, jumps on the built text that start no build, previews that make no paper version, problems in the gutter | `latex-workspace.tsx`, `routes/latex.py`, `latex/{paper,rendition}.py` | M | E9 |
| **E10** | Proof on the real app: WebKitGTK desktop, no network, sizes, a 60-page document and the largest workbook, screen reader order, the hand-check briefs | `web/e2e/`, `verify-*.md` | M | T5 |

The text study's T4 is part of E9 and its T6 is part of E8. Its T0 is E0.

### What runs at once, at most five

| Step | Packages | Then there is |
| --- | --- | --- |
| 0 | Merge PK1, OF1 and ED1's server half; then E0 | The plugin backend closed; the contracts |
| 1 | E1a, E1b, E2, T1, E3a | A live file with a real format; a CLIO without the engine in it |
| 2 | E3b, E4, E5a, then T2 | **The backend complete.** The agent's tools work on closed and open files |
| 3 | E5b alone for its first days, for the shared parts; then E6, E7, T3, E8 beside it | The pages |
| 4 | T3m | |
| 5 | E9, then T5, then E10 | The old way deleted; the proof |

Longest chain: E0, E3a, E5a, E5b, E6 or E7, E9, T5, E10. If time is short, T5 is the one to leave for last: LaTeX goes on with its read-only source.

**Shared files have one owner each step:** `protocol.py` and `view-protocol.ts` are E0's and then closed; `store.py` is E2's until E9; `change_tracking.py` is E2's, and E4 sends lines for it. `tools/document-engine/editor/src/excel.ts` and `slides.ts` pass from E5a to E6 and E7.

### The checks

Contract tests at a real boundary, and a journey for what a person does. No test for a corrected fault, none of wording.

| Package | Proof |
| --- | --- |
| E0 | The golden files decode on both sides |
| E1a | Two builds give the same packed file. In the real frame, no network: each format opens with at most 12 requests. Page counts against the PDF, in the engine's own workflow |
| E1b | A CLIO without the plugin: the wheel holds no engine, an Office file gets the "Install Documents" answer, and no download starts. With it: the same file opens |
| E2 | On a real store: a stale save is refused; two writers at once lose nothing; a minute of typing with 7 outside writes leaves at most 8 versions of the person's and 7 others; a restart in mid-run keeps the words |
| T1 | Golden cases on both sides; 20,000 random merges lose no addition |
| E3a | Real files of each format with a paragraph, row or slide added above the change: exactly the change is named. Word's merge against the engine's on random edits: same text wherever the engine merges. The study's conflict ends with all three texts. Untouched parts of the package keep their bytes |
| E3b | The twelve tasks of the comparison, scripted, pass every check, with the three faults' tests added. Every saved file opens in the Python libraries |
| E4 | Read at 12; the person changes B and deletes C; the agent writes A, then sends its old B and adds C again. Pass: B is refused, the resend says which words of the person's it removes, and C's deletion was told before the agent wrote. A moved block is found. A script over the person's sentence ends with both. One journey in `e2e/`: the next request to the model holds the fact |
| T2 | The same with lines; a file without a live file gives today's results, byte for byte |
| E5a | Random typing and random arrivals: no word of either lost, undo takes only the person's. The table of section 5, filled in |
| E5b, E6, E7, T3, T3m | One journey each: type, the agent writes meanwhile, both stay, undo, revert, close, open. Pictures looked at: docked, full, 390 px, both themes. `look_at_view` shows the words on screen. T3m: no untouched line changes in any Markdown file of the three repositories |
| E8 | Comment on a sentence, send, the answer is in the thread; the mark follows after a paragraph is added above |
| E9 | The document journeys that exist pass the new way; a search finds no working copy; other plugins' Save still works |
| T5 | Type two lines, click below: the right place in the PDF, and no build |

**Live, by the lead: a real model, a plain request, no tool named.** Each is read with `scripts/turn_timeline.py`; text sent twice, or a wait, is a defect.

| | Request | While |
| --- | --- | --- |
| a | "Tighten the summary" | Typing in another paragraph, without stopping |
| b | "Write a conclusion" | After editing a number it must use |
| c | "Add a table of the decades" | On an existing report |
| d | "Fill in the share for each state" | Editing a cell beside that column |
| e | "Add a slide on where it was measured", then "move it before the last one" | On a deck with speaker notes |
| f | "Restructure this report for a funder" | After hand edits; expect a script |
| g | As a, with "Ask me first" on | |
| h | "Make this report look better" | For a .docx and a .tex: did it look before it said done? |
| i | "Update this" with an old `.doc` | It makes a .docx, and says what was lost |
| j | "Tighten the introduction"; "rename this function"; "fix the LaTeX errors" | Typing in a .md, a .py and a .tex |

Once, before E5b starts: cases a to f with one small local model, since no such model has been run on a list of edits [ran: 8, its limits]. If it fills the lists wrongly, the everyday edits are also offered as plain arguments of the same tool.

### What is deleted

| Deleted | By |
| --- | --- |
| The engine, helper and fonts in the wheel, in Docker and in the source installers' steps; `CLIO_DOCUMENT_HELPER` | E1b |
| The list of 114 tools; E1's storage session, second kit folder and `.gz` path | E1a, E5a |
| The one lock of `views/save.py` | E2 |
| The PDF panel for the six modern formats: the Office branches of `document-workspace.tsx`, `office` in `viewer-registry.ts`; `workspace-office-preview.tsx` narrowed to old formats | E9 |
| Working copies: `document-working-copy.tsx`, their part of `document-launch.ts` and `document-open-menu.tsx`; in `store.py` the monitor, leases and conflicts, with their models, routes, events and client calls. Markdown and LaTeX used them too | E9 |
| `office_source_line` and `office_pictures.py`: guesses from the PDF | E8 |
| `pdf_preview` of `create_artifact` and its skill text, for files that have an editor | E9 |
| The old plan, with a pointer to this one | The lead, at once |

**Stays:** PDFs for export, printing, previews of old formats and exported conversations (which carry the file and its PDF, not the editor); recalculation for workbooks that `openpyxl` wrote; scripts that make documents; the app's Markdown reading view for chat, older versions and exports.

## 14. What cannot be proven here, the risks, and the owner's choices

### By hand

| On | What |
| --- | --- |
| **Windows, WebView2** | Typing Japanese or Chinese; copy and paste with Word and Excel, formatting included; dropping a picture; the same file open in Office (it locks it: "in use by another program", words kept). **Every saved file opened in Office with no repair message, old formats' copies included** |
| **macOS, WKWebView** | Input methods and press-and-hold accents; Cmd keys; selection inside the page; memory with 60 pages; the fence around the format program |
| **iPhone, Android** | The bar above the keyboard, selection handles, opening over Wi-Fi, a page that slept and comes back |
| **A second computer** | One document in two windows; through a remote agent |
| **Screen readers** | NVDA and VoiceOver: text that lands is said once, controls have names |

Two to try **as soon as E1a is built**, not at the end, because they could change code: the worker that loads its script from a blob, which fails without a word when an engine refuses it [ran: 9]; and the selection inside the page on WebKit. WebKitGTK can be tried here. **And Microsoft Office's opinion of our files** as soon as E3b saves some: nobody has it yet.

### Risks

1. **We use the inside of a young project.** All of it is in `editor/src` and `program/src`, checked by type at each move. It goes wrong if the author rearranges the PowerPoint packages, which promise least. Our own Word session adds to this: it uses five internal functions.
2. **Our merge for Word is new code for the most important case.** It was tried on two files. Its random test against the engine's merge is the safeguard, and the engine's merge remains for what it does not cover.
3. **The first opening can fail:** no network, or a company's mirror. The tab says why, with Retry. The same holds for every plugin's packages.
4. **CLIO, plugin and engine can be of different ages.** The contract number refuses a wrong pair in words.
5. **Milkdown has one leading author.** Our layer knows no editor, so Tiptap can take its place in days [ran: 15].
6. **Half-typed code is on disk at each pause,** and a test run can read it. The agent is told the person is editing. If it troubles people, code saves when the line is left.
7. **Two Indic documents have fewer pages on screen than in the PDF** [ran: 11]. E5b finds out whether it is fonts.
8. **No Copy button.** The frame refuses the clipboard to scripts. Ctrl+C, X and V work, and menus show the keys. Allowing writing after a click is possible; reading never, since a page could take what was copied elsewhere.

### The owner's choices

None blocks: both sides are built, and the answer sets a default in one place.

| Choice | Default until answered | Why |
| --- | --- | --- |
| Which view opens first, Text or Page | Text | It fits the panel and the phone, and is the formatted text the owner described |
| Review on the page or in a list | On the page; the list is the Changes tab of versions | The change is seen where it is |
| The slide strip below or at the left, when docked | Below | The slide gets the width |

And one yes, needed before a release and not before: **publish `@iowarp/document-engine` on npm**, under which account.

## 15. What was run for this plan, and what was not

Three short Node.js scripts over `ooxml-core` 3.11.0 from npm, on `long-60.docx`, the comparison's report, two decks and a workbook; five runs each, the middle one given; load 3 to 8 on 4 cores. They are in
[document-editor/scripts/merge-timing/](document-editor/scripts/merge-timing/) (`times.mjs`, `merge-by-block.mjs`, `same-paragraph.mjs`, `others.mjs`), row 16 of the record.

- **Shown:** the times of section 0; the merge by block gives the engine's text in one case with six edits; the conflict case ends with all texts; a document can be copied between threads and saved by another copy of the library.
- **Not shown:** anything in a browser, or with our patches; tables, lists, pictures or several runs in one paragraph; the cost of laying blocks into the page; any number of section 5's table.

Also unproven, each with its first checker: who besides documents uses the 649 MB environment (E1b); `add_chart` and footnotes on the library (E3b); the background look on an editor page (E5b); the time of a LaTeX rebuild in this design (T5); that small models fill lists of edits (the lead, before E5b); that a model keeps to these tools when left alone (the live cases).

PK1 and OF1 were still being finished when this was written. Their names are taken from their branches as of `c07e75387` and `bdd4899cb`; E0 checks them again after the merge.
