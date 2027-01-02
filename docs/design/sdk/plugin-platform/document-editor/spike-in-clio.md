# ED1: a Word document edited in CLIO's plugin frame, by a person and by the agent

2027-01-02. Final. Branch `pp-ED1` in clio-agent, gact-tui and the marketplace. Everything below was run in the real app
(built web, real `clio-agent serve`, scripted model, headless Chromium), except where it says *not run*. The machine was busy all
the time (load 15 to 30 on 4 cores), so the times are high. Compare them with each other, not with a clock.

## Result

It works. The `docx` plugin has a viewer, "Word editor", with the engine's full editor, its bars hidden, in the flowing view and
CLIO's colours, under the real content policy. One run of `web/e2e/word-editor-by-hand.mjs` passes all 17 checks (`final-run.log`):

- What the person types is saved at a pause as a version with the person as author. The agent is told before its next step.
- The agent changes the same file with a Python script (`fs_write_file`, then `shell_bash`) while the person types elsewhere. Its
  words appear in the page, the person's words and caret stay, and the file holds both. Six more outside writes in a row: the same.
- Undo takes back the person's words and never the other writer's.
- The same word changed by both: the page keeps the person's, the file keeps the other's, and the page says so.
- Copy, paste, a dropped picture, the document's pictures, the print view, and turning saving off and on again.

Screenshots in `shots/`, each looked at: `1` open, `2` typed, `3` after the agent, `4` and `5` at 390 px, `6` sixty pages, `7` print view,
`8` saving switched off, `9` and `10` the same word changed by both.

## Findings the plan must act on

1. **Someone who keeps typing does not see the agent's change.** The engine takes a newer version in only after 0.8 s without a
   key, and throws the merge away when a key is pressed before it is done. It then waits longer and longer (0.4 s up to 10 s). With
   a 2.5 s stop after every eight words, the agent's words took **11 to 48 s** to appear. With 1.2 s stops they did not appear in 90 s.
   Once the person stopped they took **1.6 to 4.9 s**. Nothing is lost meanwhile. Cause: `live-document` in `ooxml-ui` (`PAUSE_MS`,
   `cannotTakeIt`). Fix: work out the other writer's change from base and theirs alone, which does not depend on what is being
   typed, and apply it to the document as it is at that moment. The engine applies a model in 26 to 87 ms (study).
2. **The merge costs seconds and held the page.** It compares whole files as XML: 0.8 to 1.4 s of processor time for the
   2-page report, **6.3 s for 60 pages**. On the page's thread nobody could type for 8.5 s. *Fixed here:* the merge runs in a worker, and the
   page is held for 0.7 to 1.0 s, which is showing the result. The wait stays, and finding 1 makes it worse: on 60 pages a person must stop for
   10 to 13 s. Taking several versions one at a time, as the plan wants, multiplies it. A merge by block, not by file, is needed for long documents.
3. **Hidden bars still cost.** On 60 pages each letter takes about 100 ms of processor time. 60% of it is `refreshControls`: the ribbon
   nobody sees. Saving holds the page for 2.3 to 3.5 s. Ask upstream, or use `surfaceOnly` with our own live session.
4. **A conflict dialog that can lose work.** Ctrl+S in a conflict opens the engine's own dialog. It offers "Discard my
   changes… Your version is downloaded first, so nothing is lost". The sandbox has no `allow-downloads`, so there is no download. It also
   says "cloud storage". CLIO needs its own question before this ships. The line above the document asks the person to save, and the frame shows no Save then.
5. **A document opened from its card is a kept version.** Live editing is off there (`fixed_version`), because such a view never moves to a
   newer version. The card must open the file when it still holds that version.
6. **A version for each pause.** Typing for about a minute, with 7 outside writes, left 16 to 20 versions. Consecutive saves by one person in one
   sitting should be one version.
7. **265 files at each opening.** The browser keeps none of them (no origin). Loading them was about half to two thirds of the 8 to 17 s until the document was
   there. Each costs the server 17 to 24 ms here, mostly checks made again for each file. Fewer, larger files, as the plan has it. *Fixed here:* the server's cache of
   compressed files held 128, so every opening compressed them all again. It holds 1024 now.
8. **A save during the start of a turn can take long** (up to 16 s here, 1 to 3 s else). Not looked into.

## What the frame refuses

The policy was listened to in every run of the `frame` scenario: **nothing the editor needs was blocked**, and nothing was loosened.

| Need | In the frame |
| --- | --- |
| Styles in shadow roots, inline styles, pictures from `blob:` | Work |
| WebAssembly | The editor loaded none |
| Worker from a file | Refused (`worker-src blob:`). A blob that loads the script works, **but only with `import()`**: an `import` statement in a worker counts as starting one, and fails with no message. Pattern: `viewer/src/merge.ts` |
| The engine's own two workers (picture effects, mail merge) | Start from a file, so they are refused. Mail merge goes on without; effects such as blur are left out. *Read in the code, not run.* The build should turn them into blobs |
| Fonts | The page asked for CLIO's typeface and had no copy. *Fixed for every plugin:* `view-kit.css` brings the themes' typefaces (`@clio/fonts/`, 1.2 MB, and a browser loads only what a page shows). The document's own fonts in print view are still the computer's |
| Copy, cut, paste by key; dropping a file | Work |
| `navigator.clipboard` (a Copy or Paste *button*) | Refused by the permissions policy. Narrowest allowance: `clipboard-write *` on both frames, for writing after a click. Reading would let a page take what the person copied elsewhere: do not allow it, and say "press Ctrl+V". **Not done: needs a decision** |
| Downloads, `alert`, printing | Refused by the sandbox. Use `clio/export` and CLIO's frame. Nothing to allow |
| Browser storage | None. The engine's recovery copies are therefore off: what was typed in the last 2 s is lost if the window dies |

The console line "Unrecognized Content-Security-Policy directive 'webrtc'" is old and harmless.

## Added to the page protocol, for every plugin

- **`clio/file/save`** `{target, version, bytes, summary}` gives `{file: {name, mimeType, size, version}}`. Written only while the file is
  still `version`; otherwise `file_changed`, and nothing is written. `PUT /v1/workspaces/{ws}/views/openings/{opening}/file`, with the target,
  `summary` and `size` in the query, `If-Match: "<version>"`, and the file as the body; it answers `{file, message}`. Kit: `view.save({bytes, version, target?}, summary)`.
  The check and the write are under the lock of every view save. A program that writes the file itself is not under it: between the last check and the move into place a few milliseconds stay open.
- **Capability `save_changes`**: on the plugin's card, or the person is asked. A row above the page with a switch. Off: the editor goes on through
  `clio/file/propose` and CLIO's own Save, and back. Checked in the app and on the server.
- **Off reason `fixed_version`** for `clio/file/save`.
- **Icons** `redo`, `save`, `file-text` for a page's controls.
- The agent reads the same sentence about a save once, however many pauses said it.
- No addition was needed for reading, for the current version (a read of one byte says it) or for news of a newer one (`clio/file/changed`, which looks once a second).

## Measured

| | 2-page Mauna Loa report | 60 pages |
| --- | --- | --- |
| Agent's write to the page, person has stopped | 1.6 to 4.9 s (42 writes in 7 runs) | 9.8 to 14.3 s (4 runs; 3 with the worker) |
| The same, person keeps typing with 2.5 s stops | 11 to 48 s (8 runs) | not run |
| Saved after the last key | 2.5 to 3.2 s (the engine waits 2 s) | 2.6 to 3.3 s |
| Opened | 8 to 17 s | 4 to 18 s |
| Loaded by the page | 6.3 MB in 270 files, before compression | the same |
| JavaScript heap of the window | 86 to 131 MB | 199 to 322 MB |
| The window's process | +65 to 150 MB over CLIO without it | +450 to 560 MB |
| Built, in all | 27 MB in about 720 files | |

Heap and process are of the whole window: in this browser the frame shares its process with CLIO. The helper's corpus has no 60-page Word file (its longest is 10), so
`long_document.py` puts that one together six times with ids of its own: 1,584 paragraphs, `long-60.docx`. Copied *with* their ids, the
merge refuses the file ("overlapping changes of a list"). A script of the agent that duplicates paragraphs can therefore cause a conflict.

## To check on the other engines (*nothing was run there*)

WebKitGTK, WebView2, WKWebView (and Firefox, Safari):
1. `import()` of the page's script inside a blob worker. It is the one thing here that fails without a word.
2. The selection inside a shadow root. Chromium has `shadowRoot.getSelection()`; WebKit has not, and then the sentence about a save may not name the paragraph. Use the editor's `getSelectionRange()`.
3. Typing with an input method, and the phone's keyboard and handles.
4. Ctrl/Cmd+C, X, V and dropping a file from the desktop. In the Tauri app, the window itself may take the drop.
5. Style sheets adopted into the editor's shadow root, and `:has()`.
6. Memory with 60 pages on WKWebView, which ends a page that uses much.

## Still missing

- **Word:** toolbox, selection bar, review, comments, versions (not in this task). `clio/focus` into the document. The page's own words are English only.
  A light theme, comments, tracked changes, footnotes and floating shapes in this view were not looked at. On screen and in the PDF, CLIO's 33 patches are missing from this engine.
- **Excel and PowerPoint:** nothing was run in the app. `stored-file.ts`, `merge.ts` and the protocol know nothing of Word except one import and the
  word `docx`. To write: each page's `look.ts`, and a merge worker for each. PowerPoint: never pass `onContentChange` with live storage (study). Excel: its
  slow-calculation worker needs the blob pattern.

## What I would build differently

1. **Our own live session, not `createStorageSession`.** Keep base and theirs, and apply their change as a transaction on the document of that moment. This removes findings 1, 2 and 4, and
   most of 3, since `surfaceOnly` is then possible. First solve that a picture the agent adds makes the next save fail there (study).
2. **Merge on the server, or by block.** The server sees every save and can work out each change once.
3. **One watcher event for each write, not a look once a second,** for writes CLIO makes itself. It is up to 1 s of the 1.6.
4. **Undo, redo and the saving switch in the toolbox.** As rows above the page they take 72 px, a lot at 390 px.
5. **A page's files checked once for an opening,** not once for each file.

## To run it again

`editor/run.sh [--scenario edit|frame|large] [--large long-60.docx]`. Before it: `pnpm install --frozen-lockfile --ignore-scripts && pnpm build` in the marketplace's
`plugins/docx/viewer`, and `pnpm exec vite build` in `web/`.
