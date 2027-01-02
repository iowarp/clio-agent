# Editing Word, Excel and PowerPoint documents in CLIO, live, with the agent: the build plan

2 January 2027. Written against `plugin-platform`: clio-agent `dad23ced0`, gact-tui `666c7dec3`, marketplace
`7841e5e`. Engine: the `ooxml` project at commit `e85f8b8d`.

Marks: **[code]** read in CLIO's or the project's source; **[ran]** run for this plan; **[study]** from
[document-editor/engine-study.md](document-editor/engine-study.md); **[spike]** from ED1's `SPIKE.md` (its first version, read at 03:03; nothing had run in the real app yet);
**[unverified]** believed, and named in the package that must check it first.

## 0. The plan in one page

- **One plugin, `document-editor`**, holds three viewers (Word, Excel, PowerPoint) and all of CLIO's controls. The **engine** is not in
  the plugin. It is built by `tools/document-helper`, from the same commit and with the same patches as the PDF helper, ships
  in CLIO's wheel, and any plugin's page can import it.
- **The file on disk is the truth.** The person's page and the agent's tools both save against a revision. CLIO commits every
  save under one lock. A page takes the other side's revisions **one at a time, in order**: that removes the merge conflict
  the study found [ran].
- **Their edit wins.** An agent's tool edit is refused when the person changed that block since the agent last read it. A
  script's whole-file write is merged with what the person did. The person's words are never replaced by CLIO's.
- **The agent is told facts** before its next step: who changed the document, where, and the new words when they are few.
- **Nothing is postponed** except the cloud sync server.

### What I ran, and what it changed

1. **The project's GitHub repository can be reached with Git from here** (the study could not reach it). `ooxml-core@3.11.0`,
   `ooxml-ui@3.10.0` and `pptx-vanilla-viewer@4.32.0` are tags on the **same commit**, the one the helper already pins.
   So "one pin for both" needs no matching of versions.
2. **All 33 patches apply to that tree and touch only `src/core`.** I built the three editors over the patched core with
   esbuild, in 49 s: 32.7 MB in 1,865 files together, 11 MB as `tar.gz`. What loads at the start: Word 5.2 MB, Excel 3.7,
   PowerPoint 9.2, before compression. Word opened, showed the flowing view, took typing, merged and saved. Excel and
   PowerPoint were built and not opened.
3. **The study's conflict, both ways.** The agent changes a paragraph and adds one after it, while the person types in that
   paragraph. With the newest revision only: `conflict`, and the page shows none of the agent's text. With the two revisions
   given in order: both merged, and both writers' text in the page and in the file. One run of each, in Chromium outside CLIO; E5's journey repeats it.
4. **`runWordAction` can be imported from the source**, and inserted a table even in `surfaceOnly`. Most controls the study
   marked "not public" are therefore typed imports that fail our build when they change, not objects reached at run time.

Scripts and pictures of 2 to 4: [document-editor/scripts/revisions-in-order/](document-editor/scripts/revisions-in-order/) and `document-editor/images/walk-*.jpg`. Every study and test of this work is listed in [document-editor/README.md](document-editor/README.md).

## 1. Where the editor lives

| Part | Place | Why there |
| --- | --- | --- |
| Engine build: patched core, `src/ui`, the PowerPoint viewer packages | clio-agent `tools/document-helper/`: `upstream.json` takes a list of folders, `upstream.mjs`, `build.mjs`, new `editor/` | One commit, one patch set, one workflow (`document-helper.yml`), one hash |
| A typed front of that engine, ours: `openWord`, `openExcel`, `openSlides` | `tools/document-helper/editor/src/{word,excel,slides,storage,blocks,theme}.ts` | Every call into the project's internals is in these six files; no page touches them |
| Served to pages as `./@clio/documents/{word,excel,slides}.js`, with fonts and types | `gact/views/kit_files.py` gains a second folder | The view kit is served this way already. Every plugin gets it, as the brief demands |
| The pages: toolbox, selection bar, review, versions, comments | marketplace `plugins/document-editor/viewer/` (source), built into `ai.iowarp.clio/source/views/` as `hdf5` does | About 200 to 400 KB, so it can be committed |
| The agent's skills | stay in `docx`, `xlsx`, `pptx`; each `requires` `document-editor`; the `documents` pack lists it | Skills and the editor change at different times |

**Why not the engine in the plugin?** 33 MB would enter the marketplace's Git history with every release of a project that
makes several a week, and its pin could differ from the helper's. ED1's spike builds from npm with a lock of its own (27 MB, 723 files): right
for a spike, replaced by E1. *What would change my mind:* a team that wants another engine version than CLIO's.

**Why one plugin and not three?** Toolbox, bar, review, versions and comments are one piece of code. *What would change my
mind:* the owner wanting a person to install Word editing without Excel editing.

**Patches: the editor gets the same ones.** They are in the shared core, so leaving them out would take extra work and make
the screen and the PDF disagree. A release of the project removes a patch for both at once. An editor fault may be patched in
`src/ui` under the same rule: only together with its issue, deleted when the release comes.

**Offline and in the desktop bundle.** `hatch_build.py` already refuses a wheel without `dist/`; `dist/editor/` joins that
check. Desktop, Web, Docker and the source installs need nothing else. The wheel grows by about 11 MB [ran, estimate].

**Loading.** A page without an origin caches nothing (`page_files.py`), and about 500 small files at each opening are too many
for a phone or a remote agent. E1 therefore groups what the start needs into **at most 12 files**, keeps rare parts apart,
and writes `.gz` files at build time. Today's in-memory compression cache holds 128 files and would be emptied by one opening.

**Screen against PDF.** Word's Page and Print views and the PDF share one layout engine. With the same 24 fonts, served from
`./@clio/documents/fonts/`, lines and pages should agree [unverified; E1 compares page counts over the corpus]. Slides are
drawn by the browser on screen, sheets by another painter. What the person sees: nothing on the page; *Export to PDF* and
**More, Preview the PDF** open the exact PDF of this revision in CLIO's PDF viewer, with its existing notice of what it lacks.

**Formats.** The editors open `.docx .docm .xlsx .xlsm .pptx .pptm`. `.doc .xls .ppt .rtf .odt .ods .odp` keep today's
PDF view: nothing writes them back. A protected or damaged file answers `clio/unsupported` with the reason in plain words.

**A gap to close first:** `.docx` and `.pptx` are not in `ARTIFACT_SUFFIXES` (`gact/artifacts/designation.py`; `.xlsx` is) [code].
A script's change to a Word file that was never registered leaves no version today. They join the list in E2.

## 2. The live file

### Page protocol, added for every plugin

ED1's three additions are right and are kept [spike]: **`clio/file/save`** `{target, version, bytes, summary}`, refused with
`file_changed`; the capability **`save_changes`**, with the row "What you change here is saved as you work"; the off reason
`fixed_version`. This plan adds:

| Addition | Shape | For |
| --- | --- | --- |
| `clio/file/read`, new field `after` | The revision that follows `after`; the answer says whether it is the newest | Taking revisions in order |
| `clio/file/read`, `kept` | The bytes of a kept version, by its id | Review, versions, revert |
| `clio/file/changed`, new fields `by`, `call` | `person`, `agent` or `unknown`, and the call it came from | The mark, the tint and "where CLIO works" |
| `clio/file/versions` | Followed list: id, number, who, when, message, name, what was decided | Versions and review |
| `clio/file/decide` | `{version, change, decision: kept or reverted}`; or `{version, name}` | Keep, and naming a version |
| `clio/file/asks_first` | Read and set, for this file | "Ask me first" |
| `clio/comments`, `clio/comment` | Followed threads of the open file; add, reply, resolve, send | Section 6 |
| `clio/file/working` (to the page) | `{on, place, call}` while a call that names the file runs; the page can ask CLIO to stop it | "CLIO is writing in Method", Stop |

Each goes into `gact/views/protocol.py`, `packages/core/src/v3/view-protocol.ts`, the shared golden files and
`view-kit/src/client.ts`. All are off for a saved copy (an exported conversation).

### How the engine's session sits on it

`storage.ts` gives `createStorageSession(provider, file, { live: true, maxMergeAttempts: 10, merge })` a provider where
`read` and `latest` mean *the revision after the one I hold*, and `watch` is `clio/file/changed`. Two changes on the server:

- **`gact/documents/live.py`**, new: one `LiveFile` per open path, with a lock, the order of revisions, and the bytes of those
  that are not versions yet. It is a cache: after a restart the chain begins at the newest registered version. A page that
  asks after a revision the chain no longer has gets the newest, and the merge may then meet a real overlap (section 3).
- A commit CLIO makes publishes `view.changed` **at once**. The look once a second stays for changes from outside. With the
  study's 0.5 to 1.5 s for a merge, 1 to 3 s holds.

### A card opens the file, not a version

Today a card opens a *version* of an artifact, where saving live is off [spike]. Rule: a card of the newest version whose
file is in the workspace opens **the file** (`WorkspaceFileSource`); an older version opens read-only, with *Open the newest*
and *Restore this version*. An attached file is opened as the workspace copy the agent works on. Code:
`web/.../plugin-view/plugin-file-view.tsx`, `workspace-file-view.tsx`, `resource-viewers.tsx`.

### What each save records

Versions live in the artifact registry, their bytes in its store (`artifacts/registry.py`, `cas.py`). Every version rewrites
the artifact's record (`version_pacing.py`), so one for each pause would be wrong.

| Save | On disk | A version | Recorded as |
| --- | --- | --- | --- |
| The person's pause, or leaving a slide's text box | At once | No: the run stays open. It becomes **one version** when the agent reads or writes the file, a message is sent, 60 s pass without a save, 10 min of typing pass, the view closes, or CLIO stops | `made_by: person`, `view.save` |
| One call of an agent's document tool | At once | Yes, one for each call | `made_by: agent`, with the call and message |
| A script or shell command of the agent | When it ends, after the merge of section 3 | Yes | The same |
| Another program on this computer | Its own | Yes, when noticed | `person`, "in another app", when opened from CLIO's menu; else `unknown` |

After a crash in an open run the words are on disk; only the author of that last run is recorded as `unknown`. Accepted.

## 3. The agent's side

### Tools: native tools of the server, claimed by `document-editor`, all deferred

> **Decided, 2 January 2027: the few-tools surface** (measured in [document-editor/tooling-comparison.md](document-editor/tooling-comparison.md)). The rest of this note is how it was put on hold; the section is rewritten with the backend plan.
>
> **On hold, 2 January 2027.** Registering the project's 114 tools breaks CLIO's own rule (five to seven curated tools for an
> expert, none generated from a schema), and the study of what others do
> ([document-editor/agent-tooling.md](document-editor/agent-tooling.md)) found no product that gives one agent a flat list of
> that size, and evidence that a flat list does worse. The direction is six tools at most: `document_read`, one edit tool for each
> format that carries a list of typed edits as one guarded save (`docx_edit`, `xlsx_edit`, `pptx_edit`), the existing
> `prepare_document` to render and look, and scripts for new documents and large rework. A measured comparison of the three ways
> (the project's tools, scripts, the few tools) on twelve real tasks decides it before package E4 starts; this section is
> rewritten then. The guard, the records of what the agent has seen, and "one call, one revision" below hold for either outcome.

A tool's read, change and save must sit under the lock that the person's save takes. A separate MCP server cannot hold it: a
person's save between its read and its write would be lost. So the project's tools run as functions from bytes to bytes in the
helper, and the server commits. They are registered like `prepare_document` (`gact/document_tools.py`,
`agents/native_tool_registry.py`), from `dist/document-tools.json`, which the build writes from the project's own schemas.

- **All 114 are there, all `defer=True`.** PowerPoint's get the prefix `pptx_`, since `get_slide` says nothing beside other
  tools. Their schemas stay out of the request. Their *names* are in the prompt's list for `search_tools`, about 1,000 tokens
  [unverified] for a conversation that carries `document-editor`; E4 shortens that entry to one line for each format when it is more.
- **Loaded by need:** loading `work-with-word`, `-spreadsheets` or `-presentations` loads that format's everyday tools (about
  six), the way `gact/summon.py` records loaded tools already. The rest come through `search_tools`.
- **Five tools the project lacks, written on its library:** `document_read` (all formats, section 4); `docx_insert_table`;
  `docx_insert_picture`; `xlsx_add_chart` (the core's session has `addChart`; no tool does); `pptx_set_box_text`, which
  replaces text properly. The project's `update_element` appended text on our deck [study], so it refuses `text` and names
  `pptx_set_box_text` until the issue is fixed.
- **Scripts stay.** `python-docx`, `openpyxl`, `pptxgenjs` and raw XML still make new documents and whole redesigns. The skills
  say: change an existing document with the tools, compose a new one with a script.
- Each tool gets its readable input and result, as `docs/tool-result-presentation.md` requires: one shared presenter,
  "Changed a paragraph in *Method*", with the old and the new words.

**Speed.** One Node.js process for each edit would cost about a second each time. The helper gains a second way to run, `serve`:
one fenced process for each conversation, requests as JSON lines and bytes through its own folder, ended after 2 idle minutes.
Conversion keeps one process for each request. Target: 400 ms median for a warm edit of the 60-page document [unverified].

### One call, one revision

`live.py` takes the lock, checks the guard, runs the tool on the newest bytes, writes with `replace_files`, registers the version and
publishes it. The page walks the revisions, so a batch is a batch of small steps. Should the person save first, the tool runs
again on the newer bytes; the model is not asked to send anything again.

### A script's write, merged afterwards

A script can load the document, think for a minute, and write it back without the person's last sentence. It can also build
the whole document again from nothing. Both are caught where CLIO already compares files after a call (`change_tracking.finish_call`):

- base = the newest version the agent has been told up to or wrote (`told_up_to`); mine = the newest version of the person; theirs = what the
  script left. When the person changed nothing since then, nothing is done.
- Otherwise the helper merges, and the result is the agent's version. A change both sides have counts once, so a script that did load
  the person's text merges cleanly. A page is not told of the raw result while its merge runs.
- `begin_call` keeps the bytes of a document that is open in a page or that the person has edited.

### When both changed the same words

Walking makes this rare. When it happens the session's `merge` answers every overlap with **mine**, the person's, and keeps
the other text. Nobody is stopped and nothing is asked before the save.

- **The person sees** their words untouched and a note beside them: "CLIO wrote something else here", with *See it*, *Use
  CLIO's* and *Leave mine*. It counts as a change to review.
  *Use CLIO's* checks that the person's block is unchanged since the offer; if it changed, both are shown again.
- **The agent reads**, in the tool's result or before its next step: "The person was writing in this paragraph, so yours was
  not put in. It reads now: … . Yours is offered to them." It is not told to try again.
- For a write merged on the server the offer travels as part of that version's record.

### "Ask me first"

Kept for each document, off by default, in More. When on, the agent's commits go to a **draft**, a copy under the
workspace's `documents/` state folder. Its reads and edits use the draft; the file does not change; a script's write to
the file is moved into the draft and the file put back. The page shows the draft's differences with the same review bar, and
*Keep* puts a change into the file, as the person's. *Why not permission questions:* an answer with 20 edits would ask 20 times.
*What would change my mind:* the owner finding the draft confusing when a script then cannot find its own output; the tool result and
the told facts name the draft's path for that reason.

## 4. The agent knows what the person changed

Checked against how 21 other products and systems handle this: [document-editor/how-the-agent-learns-of-edits.md](document-editor/how-the-agent-learns-of-edits.md).
The design below includes the ten corrections that study proposed. What it keeps as it was: the note before each step, the
changed-since read, the merge on the server, and no way to force an edit.

- **Two records, not one bookmark.** For each conversation and document, kept in the conversation's existing metadata as
  `document_reads`: `told_up_to`, the version up to which the agent has been told of changes, and `seen_at`, for each block, the
  version at which the agent last saw that block whole. One version for the whole document would let an overwrite through: read at
  12, the person edits B (13), the agent writes A (14), and a stale edit of B would then pass. A subagent has its own records.
  Reading flushes the person's open run first, so a record always names a version whose bytes are kept.
- **What moves `seen_at` for a block:** a read that returned it whole, the agent's own write of it whole, and a note that carried its
  complete new words. Nothing else. An outline, a partial read or a note that only named the place does not.
- **Tied to what the context still holds.** Compaction clears `seen_at`; a rewind restores it to the message returned to. A cleared
  block is `not_read`.

**What the agent is told.** `injections/document_edited.md` in the core plugin, added where `waiting_context` is taken
(a turn's start, and before each step). Once for each run of the person's edits, not once for each pause:

> The person edited report.docx after you read it (version 12, now 14). Method, paragraph 3 now reads: "…". A row was
> added to the table under Decadal growth rates. Your copy is older than the file.

It holds facts and no instruction, and these rules make it exact:

- It is **cumulative** since the agent last saw each block, names its version, and says it replaces earlier notes about this
  document. A last check is made when the person's run of edits closes, so words typed after a note in mid-run are told.
- **Removals and reversals are said plainly:** "The person deleted the paragraph that began …"; "The person reverted your change
  to …". A revert is saved as an ordinary edit by the person, so without this the agent could redo it.
- **One budget for all documents** of 2,000 characters of quoted words. When words are left out the note says so, lists the
  places, names `document_read(path, since=12)`, and `seen_at` for those blocks does not move.
- **The author is worded truthfully:** "the person" only when CLIO knows it; "changed outside CLIO" when the author is unknown.
  Quoted words are marked as content of the document, not as a message from the person. Today's `view_save` sentence goes on for other plugins' views, and is silent for documents.

**`document_read(path, since="", part="")`** returns the version and blocks. With `since`, only what changed:

| | A block | A changed-since read gives | Made from |
| --- | --- | --- | --- |
| Word | Paragraph, table row, heading, picture; also headers, footers and notes | Changed, added and gone blocks, with the new words and the heading they are under | `blocks.ts` over the core's document model |
| Excel | A cell; runs of cells as ranges | Cells with old and new input, plus results that moved because of them (counted, first 50); rows, columns, sheets | `compareWorkbooks` |
| Slides | A shape, by slide and element id; notes; the slide itself | Slides added, gone or moved; shapes with new words, place or look | The core's deck model, by id |

**Blocks over revisions.** Word's paragraph ids are positions, so a paragraph added above renames all below it [code,
`docs/shared/mcp.md` of the project]. `blocks.ts` lines up two versions: equal hashes first, then the most alike between two equal
neighbours. The same file is built into the helper and into the page, so both always agree on what a change is.

**The guard, on every edit tool.** The model names the block, and may name `version`; left out, it means the version at which
the agent last saw *that block*, never the document's newest. The server has that version's bytes, finds the block there,
follows it to now, and compares the two hashes.

- Same: the edit runs, even when its position moved.
- Another: refused as `changed_by_person`. The refusal carries three things: the block as the agent last saw it, the block as it
  stands, and what was added and removed between them, with who changed it and when. For a table, a row or a list it shows the
  changed cells or items. Nothing is written, and no argument forces it.
- **A refusal is not a licence to resend.** After it the agent holds the new text, so the same rewrite sent again would pass
  the hash. The result of the next edit to that block therefore names any words of the other writer that the edit took out
  ("this removes the person's sentence: …"), as a fact in the result; the decision stays the model's.
- **A narrow edit passes when its quoted words still stand exactly once in the block,** even if the block changed elsewhere; the
  result returns the whole block and says the other writer also changed it. Whole-block rewrites, formats and cell values keep the strict guard.
- Gone: `removed_by_person`. Never seen in what the agent's context still holds: `not_read`, with the block.
- The guard runs again whenever the tool runs again after losing the lock to a save.
- Every edit's result lists what else changed since the agent last saw it; for Excel it names changed cells that the written formula refers to.
- Structural Excel edits (insert or delete rows and columns, sort) guard the whole sheet; `pptx_` tools that touch a slide or a master guard that.

*Why the model sends a version and no hash:* the version's bytes are kept, so the hash follows from it. The guard is equally
strong, and eight hex digits for each block are neither paid for nor miscopied. *What would change my mind:* workbooks over the
store's size limit for kept bytes; those need the hash in the read, and E4 adds it for them.

## 5. Keep, revert, undo, versions

- **A change** is what one version of the agent's did to one block. The page works it out from the two versions with
  `blocks.ts`, follows it to the present text, and tints and underlines it. Per answer, changes are grouped by message.
- **Keep** writes a decision. Decisions, version names and the ask-first setting are new rows of the document ledger that exists
  (`documents/reviews.jsonl`; `store.py` must then read rows by kind). Commenting on a change, or editing its words, also takes it off
  the count. So the count reaches zero.
- **Revert** is an edit by the person: the earlier block goes back into the open document as one step they can undo, and is saved like
  typing. *Revert all* of one answer is one step. What the person changed inside it since stays, and the button says so.
- **Undo is the person's own list.** The engine keeps it, and leaves out what came from others [study]. CLIO's work is never in it;
  it is taken back with Revert or a version.
- **Excel's emptied undo list** [study: one of two runs] is the first task of E6: reproduce, find out why, correct it with a patch and an
  issue. E6 is not done while it happens.
- **Versions** are the rows of section 2. Names come by themselves ("Before CLIO's answer: *add the uncertainty*") and a person can
  name any. Restoring writes the old bytes as a new version by the person; nothing is removed.
- **Review on the page (A) or in a list (B)** share all of the above and differ in one component. E5 builds A, and the list as the
  Changes tab of the versions panel: that is B. The owner's answer sets which opens first.

## 6. Comments

CLIO's threads stay the one system (`documents/comment_*.py`, `reviews.jsonl`). `clio/comments` and `clio/comment` bring them to a page:
CLIO checks, stores and sends; the page draws the mark and the card.

- **Anchors** use fields that exist in `DocumentAnchor`: `text-quote` with the words around and `stable_id` for Word;
  `sheet-range` for cells; `slide-shape` for shapes. `ANCHOR_PROFILES` needs nothing new.
- **Following the text:** in an open page the engine maps the mark (Word's `decorations`). For a closed document `blocks.ts` follows
  the block and then the quote, and the thread is `moved` or `outdated`, as today.
- **Sent to the agent:** the same review block as now, with an exact Source line ("Method, paragraph 3, version 14") in place of the guess
  from the PDF, and the answer lands in the thread. The comment also moves `seen_at` for that block when it quotes the block whole.
- **Comments already in the file** from co-authors show as native threads (`native_comments.py`), read only. CLIO's own stay out of
  the file, so a shared document does not carry a conversation with an agent.
- The generic region comment of plugin views stays as the way to mark a figure.

## 7. Views and theme

| View | Word | Excel | Engine |
| --- | --- | --- | --- |
| **Text / Grid** (opens first) | Flowing text in CLIO's type and colours | The grid in CLIO's colours | `setView('web')`; `themeColors` and the map |
| **Page** | The page layout in CLIO's colours | Pages of the sheet in CLIO's colours | `setView('print')` and `view.page-layout`, `--office-paper`, and the map |
| **Print** | The same over white, the file's own look | The same | No map |

Slides keep their look; the area around them, handles, strip and notes are CLIO's. The switch has three entries for Word and Excel. The view
is kept with `clio/memory`. Page view in our colours was not run [unverified; task DX3 draws it, E5 and E6 prove it].

- **Colour map** (`theme.ts`): reads the colours the page names and gives each a rule by role. Text keeps its hue and gets
  enough contrast; white fills become the surface; light fills become dark ones of the hue. It runs again when `document-change` or a
  scroll in Excel brings a colour not seen yet, at most once for each drawn frame, and never changes the file [study].
- **Cost:** measured on the 60-page document and the largest workbook. Over 8 ms for one refresh, it moves from scanning the drawn
  page to a hook where the engine writes a colour: a patch with the issue of request 3.
- **Light theme:** the same map with CLIO's light surfaces; only white fills and black text move. High contrast and forced colours are checked.
- **Pictures and charts** are never recoloured; they keep their own box with a soft corner.
- **Not yet known:** tracked changes, footnotes, equations and floating shapes in the flowing view; conditional formats and data bars in the
  grid [study]. E5 and E6 start with a sheet of pictures of each, in both themes. Whatever the flowing view hides gets the quiet line that leads to Page view.
- **Phone:** normal text size at once (`setZoom(100)`), the bar at the bottom, menus from the bottom. Width 390 is a gate for every package with a page.

## 8. Our controls

The full Word and Excel elements are used with their bars hidden, since live storage and page layout need them [study]. **P** is public in
the project. **S** is imported from its source: typed, not promised, and the build breaks when it changes. **O** is ours.

| Control | Word | Excel | Slides |
| --- | --- | --- | --- |
| Bold, italic, underline, font, size | P `getToolbarProps` | P `getToolbarProps` | Whole box: P `updateElement`. Words: S `TextActions` |
| Strikethrough, text colour, highlight or fill | S `runWordAction` | S `commands.run('home.…')` | As above |
| Align, lists, indent | P, P, S | P align | S `TextActions` |
| Turn into (styles) | S `addText`; others S on the view | n/a | n/a |
| Clear formatting | S | S `home.clear-formats` | S |
| Link | S, our field | S | P `bb.actions.hyperlink` |
| Undo, redo | P | P | P |
| Insert table, picture, page break | S; picture P in the bare mode, S in the full one | n/a | P shape, text box, picture, chart |
| Number format, decimals, sum | n/a | P | n/a |
| Sort, filter, freeze | n/a | P: the core's `EditSession`, reached by S | n/a |
| Layout, new slide, notes, present | n/a | n/a | P, P, P, O (the page's own fullscreen) |
| Chart, equation, footnote | Ask CLIO | Ask CLIO | Chart P |
| Views, zoom | P | S page layout | n/a |
| Comment, Ask CLIO | O: `clio/comment`, `clio/draft` | O | O |

- **State of a control** comes from `subscribeEditorState`, `getToolbarProps` and the model at the selection.
- **Words in a slide's box:** `TextActions` is in the source with font, size, colour, highlight and lists [code]. Whether it
  acts on selected words inside an open box is [unverified] and the first thing E7 tries. If it does, the "Whole box" group of the design
  shrinks to what really is of the box; if not, the design stays as drawn.
- **Keyboard, `/` menu, folding toolbox, phone bar:** ours, as [the principles](document-editor/interface-principles.md) say, built once in `document-editor/viewer/src/controls/` from view-kit parts.
- **The requests to the author**, filed beside the written issues: (1) a public `runAction`; (2) live storage without the title bar; (3) display colours, display
  font and a colour function; (4) page layout and commands on Excel's bare surface; (5) text actions on selected words. Three more: (6) the merge conflict of an edited paragraph with a new one after it, with our script;
  (7) `update_element` appending text; (8) Excel's emptied undo list. None blocks the work, as building from source covers 1, 4 and 5.

## 9. The frame

| The engine needs | The frame gives (`gact/views/policy.py`) | So |
| --- | --- | --- |
| Inline styles and style sheets in shadow roots | `style-src … 'unsafe-inline'` | Fine [study, in a frame with the same sources] |
| WebAssembly (HarfBuzz, JPEG) | `'wasm-unsafe-eval'` | Fine; it is binary inside the script |
| Fonts from bytes, pictures from blobs | `blob: data:` | Fine |
| Workers from a file: Excel's slow calculation, picture compression, mail merge | `worker-src blob:` only | The build turns these `new Worker(new URL(…))` into blob workers. The policy is not loosened |
| Clipboard | No permission for the clipboard API in a document without an origin | Ctrl+C, X and V work through the browser's own events. Our menus show the keys and have no Paste button [unverified outside Chromium] |
| Files dropped on the page, a picture picker | No rule against either | Checked in E5 on each engine [unverified] |
| Downloads, printing, `alert` | `sandbox="allow-scripts"` only | `clio/export` and the frame's one download; printing through the PDF; our dialogs |
| Browser storage | None | Recovery is the file itself, saved at each pause; settings through `clio/memory` |
| The agent's `look_at_view` | `clio/look` draws the page | Shadow roots and canvas [unverified; E5]. If it fails, the helper draws the page or slide of this revision, and says which it is |

Nothing so far needs the frame loosened. Engines: Chromium here and by ED1; WebKitGTK with the Linux desktop build in E10; WebView2
and WKWebView by hand (section 12). IME input and WebKit's selection inside shadow roots are the most likely trouble.

**When ED1's `SPIKE.md` is final:** sections 2 and 9 and packages E1, E2 and E5 are read again against it before they start. Its
protocol code and its Word page are the base of E2 and E5, not a second version beside them.

## 10. What is deleted

| Deleted | Where | By |
| --- | --- | --- |
| The PDF panel for the six formats: the Office branches of `document-workspace.tsx`, `officeMediaType` for them, `office` as their viewer in `viewer-registry.ts`; `workspace-office-preview.tsx` narrowed to the older formats | gact-tui | E9 |
| Working copies: `document-working-copy.tsx`, that part of `document-launch.ts` and `document-open-menu.tsx`; `DocumentStore`'s monitor, leases and conflicts (about 350 of 690 lines), their models, routes, events and SDK client calls | gact-tui, clio-agent | E9 |
| "With another app" as an edit of a copy. It now opens **the file itself** when it is on this computer, since an outside change is merged like any other | both | E9 |
| The guess from PDF to source: `office_source_line` in `documents/office_map.py` (its native-comment resolver stays), and `office_pictures.py` | clio-agent | E8 |
| `pdf_preview` of `create_artifact` and its skill text: a document no longer needs a PDF to open | clio-agent, marketplace | E9 |
| ED1's own engine build and lock | marketplace | E1, E5 |

**Stays:** the helper's conversion, for Export to PDF, Preview the PDF, printing, exported conversations and the agent's own look at its pages
(`prepare_document` render and recalculate, which a workbook written by `openpyxl` still needs); the PDF viewer for PDFs and the older formats; comment threads; scripts that create documents. An exported conversation carries the
document and its PDF, not the editor.

## 11. Work packages

Sizes: S under 500 changed lines, M to 1,500, L to 4,000. Worktrees and briefs as in `pp/brief.md`. New code is in new modules. ED1 must be reviewed
and merged before E2 and E5 start.

| ID | Goal | Owns | Size | Needs |
| --- | --- | --- | --- | --- |
| E0 | Contracts, no behaviour: the rows of section 2, `LiveFile`, the block and change records, tool errors, the typed front of the engine; golden files both sides decode | `views/protocol.py`, `contract.py`, `view-protocol.ts`, `documents/live_contract.py`, `editor/src/types.ts` | M | ED1 |
| E1 | The engine build: folders, grouped files, `.gz`, blob workers, fonts, types, licences, `document-tools.json`; served at `@clio/documents/`; wheel, bundles, Docker, CI | `tools/document-helper/{upstream,build}*`, `editor/`, `kit_files.py`, `page_files.py`, `hatch_build.py`, workflows | L | E0 |
| E2 | The live file: chain, lock, runs of saves as versions, publish at once, versions and decisions, draft, `.docx` and `.pptx` as artifacts | `gact/documents/live.py`, `live_versions.py`, `drafts.py`, `views/{direct_save,file_reads,changes}.py`, `change_tracking.py` | L | E0 |
| E3 | Helper `serve`; `blocks.ts`; changed-since for three formats; merge with choices; the five tools' operations | `tools/document-helper/src/`, `editor/src/blocks.ts`, `runtime/document_helper*.py` | L | E0, then E1's build |
| E4 | The agent: 119 deferred tools, guard, `told_up_to` and `seen_at`, what it is told, merge after a script, skill texts | `gact/documents/agent_tools.py`, `guard.py`, `reads.py`, `injections/document_edited.md`, marketplace skills | L | E2, E3 |
| E5 | The Word page and everything shared: toolbox, bar, `/`, review on the page and in a list, versions, offers, three views, the map, phone | marketplace `document-editor/viewer/src/{shared,controls,word}` | L | E1, E2, ED1 |
| E6 | The Excel page: undo first; grid, pages, formula line, tabs, range bar, map while scrolling | `document-editor/viewer/src/excel`, `editor/src/excel.ts` | L | E5's shared parts |
| E7 | The PowerPoint page: words in a box first; strip below or left, notes, present, box bar. Never sets `onContentChange` with live storage [study: it loses edits] | `document-editor/viewer/src/slides`, `editor/src/slides.ts` | L | E5's shared parts |
| E8 | Comments on a live document, both ways, closed documents included | `documents/comment_*.py`, `app host requests/comments.ts`, `document-editor/viewer/src/shared/comments` | M | E4, E5 |
| E9 | The switch: cards open the file, Open with another app, deletions of section 10, "Ask me first" in the page, guide and site pages | gact-tui `document-*`, `viewer-registry.ts`, `documents/store.py`, routes, client, docs | L | E6, E7, E8 |
| E10 | Proof on the real app: desktop build on WebKitGTK, offline, sizes, long documents, accessibility, the three hand-check briefs | `web/e2e/`, `docs/.../verify-*.md` | M | E9 |

**Order, at most five at once:** E0. Then E1, E2, E3 (E3 starts against the unbuilt source). Then E4 and E5 with what is left of E3. Then E6, E7, E8. Then E9, then
E10. E5 puts its shared parts on the branch first, in its first day, so that E6 and E7 do not wait for all of Word. **The longest chain:** E0, E1, E5, E6 or E7, E9, E10.

### The checks that prove each

No test for a fixed bug, none of wording, none against a double of something real.

- **E0:** golden files decoded on both sides.
- **E1:** the build twice gives the same bytes; page counts of the editor against the helper's PDF over the corpus (Node and Chromium, in `document-helper.yml` only); a page in the real frame opens each
  format with the network off and at most 12 requests.
- **E2:** contract tests on a real store: a stale save is refused; two writers at once lose nothing; a run of saves is one version by the person; the chain after a restart.
- **E3:** for each format, a pair of real files where the changed-since read names exactly what changed, with a paragraph, row or slide added above it; an unchanged part of the package stays the same bytes.
- **E4:** contract tests: read at 12, the person changes B and deletes C, the agent writes A, then sends its old B and adds C again: B is refused, the resend of old B is reported as removing the person's words, and the agent was told C was deleted before it wrote; an edit of a moved block lands; a script that overwrites the person's sentence ends with both. One journey in `e2e/`, scripted model: the person edits, the next
  request to the model holds the fact, its stale edit is refused, its second one lands.
- **E5, E6, E7:** one journey each in `web/e2e`, real server and scripted model: type, the agent writes at the same time, both stay, undo takes only the person's, revert, close, open again. Screenshots at docked, full and 390 px in both themes, looked at.
- **E8:** one journey: comment on a sentence, send, the answer is in the thread, and the mark follows after a paragraph is added above.
- **E9:** the existing document journeys pass against the new way; a search finds no working copy; `journey-view-save` still passes for other plugins.
- **E10:** the whole on the desktop build; memory and time on the 60-page document and the largest workbook.
- **Live, by the lead, with a real model and a plain request that names no tool:** (a) "tighten the summary" while typing in another paragraph; (b) edit a number, then ask for a conclusion that uses it; (c) "add a table of the
  decades" to an existing report; (d) fill a column beside a cell being edited; (e) "add a slide on where it was measured"; (f) a whole-document rewrite by script after hand edits; (g) the same as (a) with "Ask me first". Each
  read with `scripts/turn_timeline.py`: text sent twice or a wait is a defect.

## 12. What Linux cannot prove

| On | By hand |
| --- | --- |
| **Windows, WebView2** | Typing with a Japanese or Chinese IME; copy and paste with Word and Excel, with formatting; drop a picture; a file open in Microsoft Office at the same time (Office locks it: CLIO must say "in use by another program" and keep the words); **every saved file opened in Office with no repair message** |
| **macOS, WKWebView** | IME and press-and-hold accents; Cmd keys; selection inside the page; copy and paste with Pages and Office; the fence around the helper's `serve` |
| **iPhone and Android** | The keyboard with the bar at the bottom; selection handles; opening over Wi-Fi with nothing cached; a page that was asleep comes back and takes the missed revisions |
| **Second computer** | The same document open in two windows; the same through a remote agent |
| **Screen readers** | NVDA and VoiceOver: landing text is announced once; controls are named |

Microsoft Office's opinion of our files is the one that matters most and the one nobody has: ask the owner for it as soon as E3 saves files, not at the end.

## 13. Risks, and what the owner may be asked

1. **A young project, moving fast.** We import its internals. All of it is in six files, compiled at each move, and we move on purpose, not daily.
   It goes wrong if the author rearranges the PowerPoint packages, which promise least.
2. **Weight on a phone or a far agent.** PowerPoint's start is 9 MB before compression, loaded at every opening. If grouping and compression leave more than 3 s on ordinary Wi-Fi, the
   page shows the helper's picture of the first page while the editor loads.
3. **WebKit.** Everything ran in Chromium. Trouble with selection or IME in WebKitGTK or WKWebView would cost a patch in the project, not a redesign. Try both as early as E1's first build.
4. **Merging a script's write** rests on the project's merger for large rewrites; only small ones were tried. A merge that fails keeps the person's file, saves the script's result beside it, and tells both. Live case (f) decides whether that is rare.
5. **Two owner answers are open, and neither blocks:** review on the page or in the list first; the strip below or left. Both are built, and the answer sets the default.
6. **One choice to confirm:** the agent's answer is never put over the person's words, even where the person asked for exactly that text a minute before and then typed in it. They get the offer and one click.
