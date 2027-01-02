# Editing plain-text files together in CLIO: LaTeX, Markdown, code

2 January 2027. Read on `plugin-platform`: clio-agent `01f82e6bc`, gact-tui `b05ad00d8`, marketplace `7841e5e`. Serves
`docs/design/sdk/plugin-platform/document-editor-plan.md` ("the plan"); E0 to E10 are its packages.

Marks: **[code]** read in the source. **[ran]** run for this study, outside CLIO, in a scratch folder since deleted. **[ledger]** said by
a CLIO ledger. **[assumed]** believed, not checked. `GD` is `clio-agent/src/clio_agent/gact/documents`, `WC` is `gact-tui/web/src/components/clio`.

## 0. The answer

1. **One live-file layer serves both.** Lock, order of revisions, runs of saves as versions, told and seen records, the note, keep, revert and comments do not
   depend on the format. Three things do: *what changed between two versions*, *merging three versions*, and *what a place is called*.
   They become one small interface, `LiveFormat`, with two implementations: `office` (the Node helper) and `text` (Python, in the server).
2. **The agent keeps `fs_read_file`, `fs_edit_file` and `fs_write_file`.** They go through the live file's lock. Exact-text editing is already a guard; what is
   missing is the lock, a base for whole-file writes, and being told. No new tool.
3. **The page is CodeMirror 6**, a fourth viewer of `document-editor`. It takes the place of CLIO's read-only *source* wherever that appears: a
   code file and the source pane of the LaTeX workspace. **A Markdown file opens rendered and the person types there**, in an established rich-text editor, Milkdown, with a layer of ours that leaves untouched text alone (section 9). The PDF, the build and the outline stay as they are.
4. **Build the text format first inside the live layer, not last.** It needs no engine and no helper, so it is the cheapest proof of `live.py`.
   Cheap enough to go with the base formats: the neutral contracts, the text format and the agent's side (T0 to T2). The page and LaTeX (T3 to T5) follow E5's shared parts.

## 1. What is there today

### The person's side

- **No text editor exists.** No CodeMirror, Monaco, ProseMirror or Ace in any `package.json` or in `pnpm-lock.yaml` [code]. Source is drawn by Shiki
  (`WC/source-highlight.ts`, `file-source-view.tsx`), in virtual rows when large (`virtual-source-lines.tsx`). The composer has its own editable element.
- **Nothing can be typed into a workspace file** [code]. There is no route that writes one from the app. The text areas that exist edit other things:
  the plan on the Work rail, a local copy of a plugin (`plugin-source-editor.tsx`), prompts. A plugin's view can change a file by proposing it, and the person presses Save.
- **How each is shown** (`WC/viewer-registry.ts`, `workspace-text-view.tsx`, `file-text-view.tsx`) [code]: Markdown as *Read document* and *Source*; code as *Source*;
  a `.tex` with `\documentclass` as the LaTeX workspace; other `.tex` as source. Over 1 MB a file is read in windows; over 8 MB it asks first.
- **Comments** [code]: text marks on Markdown and `.tex` only. A code file has no comment control in the file view, although the server already accepts a quote on any text
  (`GD/profiles.py`, `anchor_text.py`). In code, a selection can be added to a message with its lines. The anchor is the quote with 64 characters each side; on a new version it is found again or `outdated`.
- **A defect to fix first:** a comment made in the *Source* of Markdown that includes markup is not found. The resolver drops `**` and links before it
  searches. "The \*\*bold words\*\*" gave nothing; "bold words matter" was found [ran, on `text_map` and `find_quote`].
- **Versions** [code]: `.md`, `.txt`, `.tex`, `.bib`, `.csv`, `.json`, `.html` become artifacts when the agent writes them (`artifacts/designation.py`). `.py`, `.c` and other code do not. A file the person saves from a view does, whatever its type.
- **Another app** [code]: a workspace file opens itself in the system's app or one the person picks. Only an artifact's document view makes a *working copy*; Markdown and LaTeX have that too, so E9's deletion touches them.

### LaTeX

- **Built and proven** [ledger, L1 to L40]: a bundled Tectonic in the fence; `latex_build`, `latex_outline`, `latex_locate`; diagnostics with file and line; six venue templates; a workspace with
  outline, source and PDF side by side, problems in the gutter, a click on a line to its place in the PDF, a double click on the PDF to its line; comments on both panes, carried to source lines through SyncTeX; figures traced to their script. One paper
  artifact per build, with its sources as members.
- **Left by design:** "typing in the source pane" was given to the document editing work. That is this.
- **Three things typing will break** [code]:
  1. `latex/locate` calls the build first (`routes/latex.py`). Once a source changed, a click on a line starts a new build and waits.
  2. SyncTeX line numbers belong to the built text. After two lines are typed above, every jump is two lines off.
  3. Each new build makes a version of the paper (L28). A build at each pause would fill its history.

### The agent's side

- **Tools** [code]: `fs_read_file` (numbered lines, by range), `fs_edit_file` (exact text, once, or `replace_all`), `fs_write_file` (whole file). There is no patch tool. They run inside the server's process, so they can take the same lock as a person's save.
- **Guards** [code, ran]: only the exact match. An edit elsewhere in a file the person changed goes through, and nothing says the person changed it. An edit of words that are gone
  answers `old_string_not_found`, without who changed them or what stands there. **`fs_write_file` replaces a file the agent never read, the person's words included.**
  There is no read-before-write and no changed-since-read check.
- **The write is not atomic** [code]: `fs_write.py` empties the file and then writes it. A page that reads in that moment can see an empty file. `fs_replace.replace_files` does it properly.
- **Recorded per call** [code]: path, kind, hashes before and after, who, call and turn (`change_tracking.py`); a diff in the person's panel, with Undo while the file is unchanged since and the old text was under 256 KB.
- **Told of the person's changes** [code]: only when they pressed Save in a plugin's view (`view_save`, one sentence, no words) or edited the plan. A change made in VS Code is recorded as `unknown` and never told. I found no reminder for an Undo either.

## 2. What the plan already gives, and what text needs of its own

| The plan's part | For text |
| --- | --- |
| `LiveFile`: lock, chain of revisions, publish at once | Unchanged. Keyed by the file's real path, not by an opening |
| A run of the person's saves is one version | Unchanged. A code file becomes an artifact when a person first edits it, not by suffix (section 5) |
| One agent call, one version | Unchanged |
| `told_up_to`, and the note before the next step | Unchanged. Words come from line changes |
| `seen_at` for each block | **One value for the file**, `seen_whole` (section 4) |
| The guard by block hash | **The exact match is the guard** for an edit; the merge is the guard for a whole write |
| Merge after a script | Same rule and same place (`finish_call`), other merger |
| Keep, revert, offers, "Ask me first", versions | Unchanged; a change is a run of lines |
| `document_read(since)` | Not needed. The note names line ranges; `fs_read_file` reads them |
| `blocks.ts` in helper and page | `text.py` in the server, `text-diff.ts` in the page, held together by golden cases |

**What a block is: a line, always.** A *change* is a run of neighbouring lines. Names are labels on top, never the unit:

| File | How a place is named to the person and the agent | From |
| --- | --- | --- |
| Markdown | The heading it is under, and lines: "Method, lines 41 to 43" | `#` headings outside fences |
| LaTeX | Section or figure, and lines | `GD/latex/outline.py` and `node_at`, which exist |
| Code | Lines, and the nearest line above that starts at the margin: "lines 88 to 90, after `def fit(x):`" | The rule `git diff` uses by default. No parser |
| Anything else | Lines | |

*Why not paragraphs, environments or functions as units?* Each needs a parser, fails on half-typed text, and disagrees with the agent's own view, which is numbered lines. *What would change my mind:* reviews of Markdown where one comma marks a page-long line. The page then marks the words inside the line, which it can do without changing the unit.

**The merge: three-way, by lines, the person's side wins an overlap and the other side is offered.**

- **Prose** (Markdown, LaTeX, plain text) is merged again by words inside a run of lines both changed, because a paragraph is often one line. **Code** is not:
  two changes to one line of code are an overlap. Two edits of a line can each be right and wrong together.
- I wrote a trial of about 50 lines [ran]: both sides' words kept in a one-line paragraph; the same words changed by both gave the person's, with the agent's offered; the agent deleting what the person was editing did the same. 20,000
  random cases: no person's addition lost or reordered, and every agent's addition either in the text or in an offer.
- **Python's `difflib` alone is too slow:** 1 s at 10,000 lines, 31 s at 50,000. Anchoring on lines that occur once in both first: 0.04 s and 0.2 s [ran].
- No package is needed. The obvious Python one, `merge3`, is GPL [assumed]; `node-diff3` is MIT but would put Node between the agent and its file tools.

## 3. The page

### The component: CodeMirror 6

| | Size, compressed (built and measured) | Licence | Why or why not |
| --- | --- | --- | --- |
| **CodeMirror 6** | 108 KB for the editor with search, folding and undo; 207 KB with Markdown at the start; 611 KB with every language, loaded when used | MIT | Chosen |
| Monaco | 1,219 KB and 28 KB of styles, with everything in one file | MIT | Six times as much at the start. Workers by address, which the frame refuses. Its makers do not support phones [assumed] |
| ProseMirror for Markdown | 107 KB | MIT | Written back whole, **it rewrites the file**; section 9 tries one block by block. Reading and writing back unchanged documents altered 84 of 175 lines of clio-agent's README, 343 of 458 of the plan; one file lost its tables [ran, default Markdown schema] |
| Ace | Not measured | BSD | Older model for changes and collaboration [assumed] |
| A text area over Shiki, as today | None | | No marks, no mapping of positions, poor on long files |

- **Do not use `codemirror-lang-latex`: it is AGPL** [ran: read from the package]. The LaTeX mode in `@codemirror/legacy-modes` is MIT, 1.2 KB.
- **In CLIO's frame** [ran: Chromium, a frame with `sandbox="allow-scripts"`, the headers of `gact/views/policy.py`]: it opened, typed, coloured Python and LaTeX, searched, copied and pasted; nothing was blocked. No worker is needed.
- **An incoming revision while typing** [ran]: laid under the unsaved words; both stay; the caret stays; undo takes back only the person's typing. A composition (IME, simulated) survived one.
- **Its own quick comparison is too coarse for merging.** On 20,000 lines with 19 scattered changes it lumped changes together, and the person's words seemed to overlap all of them. With lines compared first and its comparison only inside a
  changed run, all arrived: 82 ms at 20,000 lines, 307 ms at 100,000. The slowest key took 18 to 36 ms in files of 0.6 and 3 MB [ran].
- **Phone** [ran]: at 390 px it wraps, takes a tap and types. A real phone keyboard is not tested.
- **People together, later:** `y-codemirror.next` (MIT) for a Yjs server, or `@codemirror/collab`, whose ordered list of changes is the same idea as the live file's chain. Text is the easiest format to put behind a sync server.

### Where it sits

**The page edits source and does nothing else.** The app keeps the frame around it and mounts the page where it draws source today. A `Viewer` gains one field, `source=True`, heeded only from CLIO's own origins;
`FileTextView` and the LaTeX workspace then use it in place of `FileSourceView` and `LatexSourcePane`. Without the plugin, without a conversation's right to write, for an older version, or for a file outside the limits, the read-only source of today stays.

*Why a plugin page and not a part of the app?* Saving, revisions, the agent's mark, review, offers, versions and comments reach the editor by one protocol; a second way for the app would be written and kept twice.
*Why not the page for the PDF too?* It exists in the app with its comments, and is not in the kit a page may import. *Rendered Markdown* is the exception: a view to type in has to be the editor itself. The app's own renderer stays for chat, older versions, exports and files outside the limits. *Why not a plugin of its own?* Toolbar, review, versions and comments are `document-editor/viewer/src/shared`.
*What would change my mind:* a frame that takes more than half a second to open when the person switches to Source.

**What the person gets in every text file:** typing with undo of their own; save at each pause of about a second, as in documents; colours; find and replace; line numbers; folding; brackets and indent that follow; the agent's changes tinted and underlined, with Keep and Revert; "CLIO is writing at lines 40 to 52"; comments; versions; "Ask CLIO" on a selection.
The look is CLIO's: its mono font and its token colours, no bar of an IDE. Prose gets the reading font, wrapping and no line numbers until asked. Code does not wrap on a desktop and does on a phone.

- **Markdown:** opens as *Text*: a formatted document, no markers, and you click and type. *Source* is the other mode, in CodeMirror. What the person did not touch is not rewritten. How, and what was tried: section 9.
  A bar on the selection has bold, italic, heading, list, link and code; `/` inserts a table, a picture or a formula.
- **LaTeX:** the workspace stays; its left pane becomes the page, and its file list switches files. Line to PDF and back as today, over `clio/selection` and `clio/focus`. `PluginFileView` must pass `locatorAt`, or a second jump to one line does nothing [code].
  - Jumps use the **built** text: the line is followed from the text now to the text of the build, and the reverse. They never start a build.
  - The PDF says "3 changes since this PDF". **Build** makes a paper version, as now. **Build when I pause** makes a *preview*: the same build, kept as a rendition, no paper version. It is off until the time of a rebuild is measured; I found none recorded and Tectonic is not installed here.
  - Problems from the build reach the gutter by one new message to the page, `clio/file/problems` (line, severity, words), which code can use later.
- **Code: the line.** In: the list above, and completion of words already in the file. Out: language servers, types, go to definition, rename across files, running and debugging, a terminal, several files at once, formatting on save, Git in the editor. The agent does those, or *With another app*.
  *The test for a request:* it is in when it needs only this file's text. HTML, CSV, JSON, notebooks and logs keep their views; their Source becomes editable with no further work, except notebooks, which stay read-only because their source is not what people mean to edit.

**Limits** (one place, `text.py`): UTF-8, at most 2 MB and 50,000 lines, no line over 20,000 characters. Others show as today with the reason in one line. **Line endings:** CodeMirror turns every ending into `\n` [ran], so saving a Windows file would change each line. The page remembers the file's ending and its byte order mark and writes them back; a file that
mixes endings opens read-only and offers to make them one. The final newline is never added or taken.

## 4. The agent's side

**Same tools, same arguments.** When a path has a live file (it is open in a page, or a person edited it in this workspace and the agent has used it), the three tools go through it:

| Call | What changes |
| --- | --- |
| `fs_read_file` | Closes the person's open run first, so a read names a version that is kept. Moves `told_up_to` and, when the agent now has every line of one version, `seen_whole`. The header says "version 14" |
| `fs_edit_file` | Lock, newest text, exact match, write, version. A match means the quoted words are what stands there, so it runs even if the person changed other lines. The result adds those changes, and names any of the person's words the edit took out |
| `fs_edit_file`, words gone | Instead of `old_string_not_found`: `changed_by_person`, when the words stood in the version the agent saw. It carries what they were, what stands there now and who changed it. Otherwise today's error |
| `fs_write_file` | Merged: base is `seen_whole`, else `told_up_to`; mine is the newest; theirs is the content sent. The result says what of the person's stayed, and which of the agent's lines were put aside and offered. If the agent never read the file and its newest words are a person's: `not_read`, nothing written |
| A script or command that changed it | The same merge where the plan puts it, after the call |

- **`seen_whole` in place of `seen_at` per line.** An edit proves what it saw by quoting it, so lines need no record. Only a whole write needs to know what the agent had in hand. The plan's rules apply as they are: cleared by compaction, restored by a rewind, moved by a note only when it carried every new word.
- **Everything else stays as it is.** A file nobody but the agent touches has no live file: same tools, same speed, same results. So this cannot slow a coding run.
- **The note** is the plan's, with lines: *"The person edited method.md after you read it (version 12, now 14). Method, line 41 now reads: "…". They deleted the paragraph that began "…" after line 60. Lines after 41 have moved by 2."* The last sentence matters for text: the agent works by line number when it reads.
- **Changes from outside** (VS Code, Git, a build): told for live files only, as "changed outside CLIO". Telling of every file would report logs and generated output. *What would change my mind:* sessions where an edit in the person's own editor was missed.
- **The write** moves to `replace_files` for live files, so no reader sees an empty file.

## 5. The backend, shaped once

```
gact/documents/live.py            LiveFile: path, lock, chain, runs, publish       both
gact/documents/live_versions.py   versions, decisions, offers, drafts              both
gact/documents/reads.py           told_up_to, seen: {key: version}, the note       both; key "" is the whole file
gact/documents/formats/base.py    LiveFormat, and format_of(path, first bytes)     both
gact/documents/formats/office.py  calls the helper                                 E3
gact/documents/formats/text.py    compare, merge, name places, limits              T1
```

```python
class LiveFormat(Protocol):                      # async: office answers from another process
    async def changes(self, old: bytes, new: bytes) -> list[Change]
    async def merge(self, base: bytes, mine: bytes, theirs: bytes) -> Merged      # bytes, offers
    async def follow(self, old: bytes, new: bytes, place: Place) -> Place | None  # jumps, marks, guard

Change = (id, kind: changed|added|removed|moved, place: Place, before: str, after: str, whole: bool)
Place  = (locator: str, label: str)              # "line:41-43", "sheet:B4:B9", a paragraph's id
```

**To be made general now, in the plan's own packages. Each is small now and a rewrite later:**

1. **E0:** `Change` and `Place` as above. No "paragraph", "block id" or "cell" in `live_contract.py`, the page protocol or the decision rows; ids are strings the format makes. Golden cases get a text example beside the three.
2. **E0, E2:** `LiveFile` knows no helper and no opening. `clio/file/save`, `after`, `kept`, `versions`, `decide`, `asks_first` and `working` are for any viewer that `edits`.
3. **E2:** the lock is reached from `tools/`, which may not import `gact`. So `tools/live_files.py` holds a small registry (`writing(path)` gives the live file or nothing) that `live.py` fills when it opens one. `fs_edit.py` and the office tools both ask it. The one lock of `views/save.py` gives way to the file's own.
4. **E2:** "becomes an artifact" is decided by *being edited by a person*, beside `ARTIFACT_SUFFIXES`. Adding `.py` to that list would put every script of every run among the artifacts. The first save keeps the version before it; `register_versions` already does this for a person's save [code].
5. **E4:** the merge after a call asks `format_of(path)`, not a list of office suffixes. `document_reads` becomes `file_reads`. The injection is `file_edited.md`, and its words come from `Change.place.label`.
6. **E5:** the shared parts (review bar, offers, versions, comments, "CLIO is writing") take `Change` and `Place`, never an engine object. T3 is the check that they do.
7. **E8:** an anchor says which text it quotes: the rendered or the raw. That is the defect of section 1. The Markdown page names source lines from both of its modes; in *Text* the layer of section 9 gives them.
8. **E9:** "a card opens the file, not a version" by *has an editor*, not by office type. The working copies it deletes are also used by Markdown and LaTeX.

**Why text in Python when the plan shares one `blocks.ts`?** The agent's file tools must work before Node is installed and must not wait for a process. The cost is one algorithm written twice, about 150 lines each, with the same golden cases on both sides. *What would change my mind:* the two drifting in practice; then the server sends the page its changes.

**Undo in the diff panel and Revert in the page** become one: for a live file, Undo puts back the lines that call changed, as the person's edit, and the agent is told. For other files it stays.

## 6. Packages

Sizes as in the plan: S under 500 changed lines, M to 1,500.

| ID | Goal | Owns | Size | Needs |
| --- | --- | --- | --- | --- |
| **T0** | The eight points above, inside E0, E2, E4, E5, E8 and E9 | Their files | No package; a few hundred lines in all | Before E0 starts |
| **T1** | The text format: compare, merge, names, limits, endings; golden cases | `GD/formats/{base,text}.py`, golden files | M | E0 |
| **T2** | The agent: three tools through the live file, `seen_whole`, refusals, note, merge after scripts for text; results shown readably | `tools/{fs_edit,live_files}.py`, `servers/fs_server.py`, `GD/reads.py` with E4, `fs_presentation.py` | M | T1, E2; shares E4's records |
| **T3** | The page: editor, save and take revisions, marks, review, comments, bar, phone | `document-editor/viewer/src/text/`, `text-diff.ts` | M | E2, E5's shared parts, T1's golden cases. **Not E1 or E3** |
| **T3m** | Markdown's *Text* mode on Milkdown: the block-keeping layer, revisions as small steps, look, bar, pictures, diagrams, switch (section 9) | `document-editor/viewer/src/text/markdown/` | L | T3 |
| **T4** | In the app: `source=True`; `.md` opens the page; code; cards | `clio/views.py`, `views/contract.py`, `file-text-view.tsx`, `workspace-text-view.tsx` | M | T3m; after or with E9 |
| **T5** | LaTeX: the pane, jumps on the built text, no build on a jump, preview builds, problems | `latex-workspace.tsx`, `routes/latex.py`, `GD/latex/{paper,rendition}.py` | M | T4 |
| **T6** | Comments in source and in code files, both ways | `GD/anchor_text.py`, comment requests | S | E8, T3 |
| **T7** | Proof: one journey for Markdown and one for LaTeX, WebKitGTK, phone brief | `web/e2e/`, verify briefs | S | T5, in E10 |

- **Do with the base formats: T0, T1 and T2.** They are about 2,000 lines. T1 first gives E2 a real format to prove itself on while E3 is being built. Alone they change little for a person: until T3, a text file is live only after a save from a plugin's view.
- **T3 beside E6 and E7,** when E5's shared parts are on the branch. **T4, T5 and T6 after E9.** None is on the plan's longest chain. If time is short, T3, T3m and T4 give Markdown and code; LaTeX goes on with its read-only pane.
- **Checks.** T1: golden cases on both sides, and the random one of section 2. T2: contract tests on a real store: the person changes line 41, the agent edits line 90 and is told; the agent sends its old line 41 and is refused with both texts; `fs_write_file` from an old copy keeps the person's sentence; a file without a live file behaves as today. One journey in `e2e/` with the scripted model. T3 to T5: type while the agent writes, undo, revert, close, open; 390 px and both themes.
  Live, plain request naming no tool: "tighten the introduction" while typing in the next section; "rename this function" while editing its body; "fix the LaTeX errors" while typing.

## 7. What does not fit, and the risks

1. **Saving at each pause puts half-typed code on disk.** A test run, a watcher or the agent's own command can read it. For prose that is harmless. I keep one rule, since the agent can only see what is saved; the agent is told the person is editing the file. If it troubles people, code saves at a longer pause or on leaving the line.
2. **A merge of code can be clean and wrong.** Two far-apart edits can each be right and not run together. The result names both, and nobody claims it works. No syntax check is added: that would be CLIO deciding.
3. **Writers CLIO does not run.** An external coding agent with tools of its own, or a program holding an old copy, can write over saved words. CLIO sees it afterwards as an outside change: the earlier version is kept and can be restored, but there is no known base to merge with. Words still unsaved in the page are merged.
4. **Git.** `git checkout`, a rebase or `ruff format` by the agent changes many files in one call. Each live file is merged by itself, so a person's concurrent edit can survive a checkout. That is the rule, and it will surprise someone: the result must say so.
5. **More versions of code files** in the store, limited to files a person edits. Kept bytes stop at 16 MB a file [code]; the text limit is far below.
6. **Two implementations of one comparison** (section 5).
7. **A frame for each source pane.** Switching files in a paper opens a new page each time. About 200 KB from this computer is quick [assumed]; from a far agent it may not be. T5 measures it, and keeps the last three open if needed.
8. **LaTeX with several files:** the build reads the disk, and an entry changed since its registered version is refused (`rendition.py`) [code]. A build must close open runs of all the paper's files first.

## 8. Not verified

- Nothing was run in CLIO's app or server. The frame was my own page with CLIO's real headers, in Chromium only. WebKitGTK, WKWebView, WebView2, real phones, real IMEs and screen readers: not tried.
- The time of a Tectonic rebuild. It decides whether *Build when I pause* is on by default.
- The start time of the page in the real frame, and CLIO's look on CodeMirror. Nothing was designed or drawn.
- The word-level merge on real LaTeX (a command cut across its braces) and on tables in Markdown. My cases were prose, small code and random letters.
- Whether versions of edited code files clutter the artifact list. I read how they are registered, not how the list shows them.
- That models keep to `fs_edit_file` and act well on the new refusals. Only live runs show it.
- The original `live-documents-plan.md` is in no repository; I did not see it. The only trace is that the LaTeX and comments plans leave "typing in the source pane" to it.

## 9. Typing in rendered Markdown

Rewritten 2 January 2027. The first version said this was out; the second chose a package two weeks old. The owner rejected both, rightly. This one chooses among established projects, by running them.

**Decision: shape B. Milkdown, an established rich-text Markdown editor, with a small layer of ours that keeps the author's source.** The person sees a formatted document and no markers. The fallback inside B is Tiptap; outside it, shape A.

### Who meets the bar

Read from the npm registry and the projects' Git history on 2 January 2027. "6 mo" counts stable releases since July.

| Candidate | First, latest | 6 mo | Who | Downloads a month | Licence | Bar |
| --- | --- | --- | --- | --- | --- | --- |
| **Milkdown** (`@milkdown/kit`, `crepe`) | April 2021; 8.0.0 on 1 Jan 2027, 7.28.1 on 28 Dec | 15 | 40 authors in a year, but **one lead writes most of it and one account publishes** | 6.2 million | MIT | Yes, with that caution |
| **Tiptap** | Nov 2020; 3.35.4, 31 Dec | 32 | A company; 6 publishers, 141 authors | 187 million | MIT | Yes; its Markdown part is from Oct 2025 |
| ProseMirror, `prosemirror-markdown` | 2016; Dec 2026 | 9 | One author; the base of the two above | 51 million | MIT | Yes, as a base |
| Lexical, `@lexical/markdown` | 2022; Dec 2026 | 8 | Meta; 6 publishers | 38 million | MIT | Yes |
| MDXEditor | June 2023; 1 Jan 2027 | 36 | One lead, 49 authors | 7.6 million | MIT | Yes |
| Toast UI Editor | On GitHub 2015; 3.2.3, Nov 2026 | 1 | NHN, but 7 commits in a year by one person | 1.2 million | MIT | Barely |
| Vditor | 2019; Oct 2026 | 3 | Two people | 0.28 million | MIT | Barely |
| Muya (`@muyajs/core`) | 2024 as a package; 0.2.0, May 2026 | 0 | MarkText's engine; MarkText itself is active | 3,200 | MIT | No: a part of an application |
| CodeMirror 6, Lezer Markdown | Dec 2020, 2021; Dec, Nov 2026 | 17, 7 | One author | 117 and 43 million | MIT | Yes, as the core of shape A |

**Out at once:** BlockNote (MPL-2.0); HyperMD (CodeMirror 5, last release 2018); `codemirror-rich-markdoc` (two releases in 2024; its package has no built files and does not load); SilverBullet (MIT, an application); Zettlr, Joplin (GPL, AGPL); Remirror (none since Aug 2025); EasyMDE (none since May 2026, shows markers); Plate (established, but its Markdown sits on Slate and React; not run); Cherry (not run).

### The layer, built once and run under every editor

An editor that holds a model writes the whole file in its own style. So CLIO never saves what it writes. The layer takes three texts: the file, what the editor writes *before* anyone types, and what it writes *now*. It finds the blocks that differ between the last two and applies **only that difference** to the author's source. Every other block is copied.
A table changes by cell, a heading keeps `#` or its underline, a new list item takes the marker of its neighbour. What the editor cannot show (a link definition) differs in neither text, so it stays. Front matter never enters the editor; the page shows it as one line.
The trial is 33 dense lines over `remark` and CodeMirror's comparison, and **it knows no editor**. Changing the editor later does not change it.

### What happened

Five files as before (README, a skill, `DESKTOP-AUTOUPDATE.md`, a 386-line report, my hard file), a Chromium sandboxed frame, CLIO's real page headers. Everything **[ran]**.

1. **Open and save, no edit.** With the layer: identical for every editor that opened the file. Without it, lines rewritten in the README, the skill, the update guide, the report and the hard file:

| Milkdown 8 | Tiptap | ProseMirror | Toast UI | Lexical | Vditor | Muya | MDXEditor |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 3, 15, 9, 106, 16 | 31, 39, 62, 232, 30 | 84, 110, 230, 307, 36 | 35, 48, 98, **did not open in 9 s**, 31 | 15, 8, 3, 214, 17 | 3, 17, 17, 35, 17 | 3, 13, 4, 35, 12 | **3 of 5 files refused**: an HTML comment or block stops it |

2. **Seven single edits on the hard file** (a word in a hard-wrapped paragraph, a table cell, a list item added, a nested item, the heading, a quote, bold), with the layer:

| Editor | Result |
| --- | --- |
| **Milkdown 7.28.1 and 8.0.0, with and without Crepe; Toast UI; Lexical** | **All seven changed only their own line.** Emphasis style, markers, wrapping, reference links and the other cells stayed |
| ProseMirror | The same; bold landed on another word, through my test |
| Tiptap | Five. In the hard-wrapped paragraph and in the quote it also added two spaces at a line's end, which makes a forced line break |
| Vditor | The same as Milkdown, but it loads inline scripts, which CLIO's frame blocks |
| Muya | The new list item and bold went wrong |

3. **Random edits** under Milkdown 7.28.1, five files: 155 words typed and 79 words deleted, **none changed anything else**; 250 paragraphs added, none. 250 whole blocks deleted: 226 clean. In 24 the block stood between two lists; Milkdown then gives one of them another marker so that they stay two lists, and that list is rewritten. No words were lost.
   Tiptap, five files: 1 of 132 typed words went wrong, inside an HTML block.
4. **More edits under Milkdown:** a new row, a deleted row, a new task, leaving a list, text typed into code, a footnote's text: one line each. `*`, `<` and `[` typed as text are escaped, so they stay text. **Not yet right:** adding or deleting a *column* rewrites the table; indenting an item indents it by its marker's width; splitting a paragraph left `&#x20;` at the start of the new one.
5. **The agent's revision arriving while the person types**, changing the same paragraph, a list, a table row and adding a paragraph:

| | In a paragraph | In a table cell | Undo takes only the person's | A simulated IME word |
| --- | --- | --- | --- | --- |
| **Milkdown 7 and 8** | Both kept, caret stays | Both kept, caret stays | **Yes** | **Survived** |
| Tiptap | Both kept | Both kept | No, in the paragraph: it undid the agent's word too | Broken text |
| Toast UI | Both kept | Both kept | **No: it emptied the document** | Lost its place |
| Lexical, Muya | Caret jumps to the start | The same | No | Broken text |

   *How:* for editors on ProseMirror, about 15 lines of ours compare the two documents and send small steps that stay out of the undo list: 10 to 60 ms. Lexical and Muya were given the whole document, their public way; Lexical could do better with its collaboration part, not tried. Yjs exists for Milkdown, Tiptap and Lexical, for people together later.
6. **Phone** (390 px, Crepe): it fits; tap, type and Tab to the next cell worked. **Hebrew** typed in order. **Speed:** the 3,546-line `SPEC.md` opened in 2.6 s and a key took 14 to 24 ms, but the layer needed 0.4 to 1.9 s for one save. In the 64-line file: 20 ms.

**What Milkdown's ready set, Crepe, shows:** everything in the hard file as a document, with check boxes, **footnotes**, formulas, and code blocks in CodeMirror. HTML blocks and comments stand as raw text that cannot be typed in, and stay as they are. Tiptap hid `<details>` and `<sub>`, and broke paragraphs at the author's line ends.

### B against A

| | **B: Milkdown and our layer** | A: CodeMirror 6, source drawn in place |
| --- | --- | --- |
| Markers | **Never show** | Show on the caret's line |
| Untouched text | Kept by our layer, tested; a mistake in it could rewrite a block | Kept by its nature |
| What is established | The editor, tables, lists, footnotes, code blocks | The core only. **No code for the drawing or the tables meets the bar:** `ink-mde` (2022, last release Sept 2024) colours text and shows the markers; `ixora` stopped in 2023; ProseMark and the others are young |
| Ours to write | The layer (400 to 600 lines), revisions as steps (150 to 200), look, bar, pictures, places for comments: **about 1,500 to 2,000** | Drawing about 400, **tables 1,000 to 1,500**, then look, bar and pictures: about 2,000 to 2,500 |
| Serves | Markdown only | LaTeX and code too, which CodeMirror serves anyway |
| Comments, agent's marks, review | By block, mapped to source lines by the layer | Direct |
| *Text* to *Source* | Two editors | One |

Estimates are mine.

**Why B.** It is what the owner asked for: markers never show, and most is adopted. My earlier objection, that the promise would rest on a writer, falls away: the writer's text is never saved, only the difference between two of its texts. **Why Milkdown and not Tiptap,** the stronger organization: Tiptap failed at taking the agent's words while a person types, which is this project's whole point, and shows less of the file. Both stand on ProseMirror and take the same layer, so moving is days, not a rewrite. That also answers Milkdown's one lead.

**What would change my mind:** to Tiptap, if Milkdown goes quiet for six months or Tiptap mends those faults. To A, if T3m's random test cannot be brought to zero in real files, or if people work mostly in files of thousands of lines.

### What to pin, and what is ours

- **Pin** `@milkdown/kit` and `@milkdown/crepe` **7.28.1**, not 8.0.0: both passed the same edits, but 8.0.0 was one day old. Move to 8 after two or three of its fixes. Under it: `prosemirror-*`, `remark` 11 and its GFM part, all MIT. Pins by hash in the lockfile. **I did not review any of this code for safety.**
- **Size, compressed:** 161 KB for Milkdown alone; 391 KB with Crepe's tables, lists, pictures, link card and code blocks, and the layer; 450 KB with formulas in place of some of those; 764 KB for all of Crepe 8. Crepe's parts use Vue 3 inside. Take its parts one by one, and leave out its menus, its theme and its AI part.
- **Look:** Milkdown draws plain headings, lists and tables, so the classes of the app's reading view (`document-markdown.ts`) can style it alike [assumed]. Diagrams: the kit's own component inside a code block. Formulas: KaTeX 0.19 here, 0.16.47 in the app; one should move.
- **Ours:** the layer; the steps; front matter as a line; HTML blocks as a quiet card; look, bar, `/`; pictures in folders (a page may read only files *beside* the open one today [code, `CompanionFile`]); source lines for comments and marks.

### The switch, and the limits

*Text* and *Source* are two modes in the frame's bar. They are two editors over one saved text: a switch saves, then opens the other at the same block and words. **The undo list does not cross it.** I did not build this one.
*Text* is for files up to about 1,500 lines until the layer works on the changed blocks only, in a worker; longer files open in *Source*, and *Text* is offered. Older versions and a workspace without the plugin open in the app's reading view of today.

### Building it (T3m, after T3)

1. The layer, with the random test over every Markdown file of the three repositories. 2. Revisions as steps; typing, IME and undo against them. 3. Columns, indents, splits, lists that meet. 4. Look, front matter, HTML cards, pictures, diagrams. 5. Bar and `/`. 6. Comments and marks. 7. The switch.

**The line:** every `.md` and `.markdown` file is B. LaTeX, code and *Source* are CodeMirror. Word documents have the Word page.

### Not verified

Real phones and IMEs, WebKit, screen readers, pasting from Word or Excel, drag and drop, pictures that load, very wide tables, formulas with the app's KaTeX. Random edits were single ones, not long sessions. The editors had plain set-ups.

### Appendix: measured before, not chosen

Live-preview packages on CodeMirror 6, same five files. All fail the bar on age, upkeep or number of maintainers.

| Package | Untouched text | One cell edited |
| --- | --- | --- |
| `@osdlc/markdown-editor` 0.7.4 (**not chosen:** two weeks old, one author) | Kept | Only that cell; took revisions in text and cells, IME included |
| `@atomic-editor/editor` 0.6.2 and a fork | Kept | Table rewritten, alignment lost |
| `codemirror-markdown-tables` 1.0.1 | **All five files rewritten at opening** | Table rewritten |
| `@prosemark/core` 0.0.11; `@retronav/ixora` 0.3.3 | Kept | No tables |
| `codemirror-live-markdown`; `codemirror-markdown-hybrid` | Kept; typing went wrong | Table rewritten; typed outside the cell |
| My own trial, 53 dense lines | Kept | Only that cell. This is the base if A is ever needed |
