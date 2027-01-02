# Editing documents in CLIO: the record

What was studied, tried and decided for the document editor, with the evidence kept beside it. The plan these records
serve is [../document-editor-plan.md](../document-editor-plan.md). A row is added here each time a study or a test of this
work reports, with what it did not show. "Ran" means a program was run and its result read; "read" means code or
documentation was read; nothing here was run with a real model unless the row says so.

## The owner's decisions

| Date | Decision |
| --- | --- |
| 2 Jan 2027 | In CLIO, on one computer, a person and the agent edit the same open Word, Excel or PowerPoint document, live. Only the cloud sync server is later. |
| 2 Jan 2027 | CLIO's own interface, built as a plugin, on the open-source `ooxml` project's engine. No ribbons; CLIO's design language, not Microsoft's. |
| 2 Jan 2027 | Faults found in the engine are reported to its author and CLIO moves to the fixed release. Our patches are a bridge. |
| 2 Jan 2027 | Word and Excel open in CLIO's colours and type; white only in a view for print. Slides keep their own look. |
| 2 Jan 2027 | A floating toolbox at the top and a full select-and-edit bar on a selection. An action is a word or an icon, not both. |
| 2 Jan 2027 | CLIO writes straight into the file, live; the person keeps or reverts afterwards. |
| 2 Jan 2027 | The engine's own agent tools are never in the agent's list by default. Whether they are used at all is being measured (row 8). |
| 2 Jan 2027 | Reports CLIO writes have no subtitle line under the title and no header or footer unless asked (the Word skill in the marketplace). |
| Open | Which view opens first, Text or Page. Reviewing CLIO's changes on the page or in a list. The slide strip below or at the left when docked. |

## Studies and tests

| # | Date | What | How | What it showed | What it did not show | Record |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 2 Jan 2027 | The engine outside CLIO: its editing surfaces with our own control, and a person and an agent editing one file | Ran, in headless Chromium, on a report, a workbook and four decks | Their core and page with our controls works for all three formats. Live editing works through one file and a revision number, with no sync server; the other writer's change arrives in 1.2 to 3.4 s. On slides it arrives when the text box is left | Any engine but Chromium. Anything inside CLIO | [engine-study.md](engine-study.md), first part; pictures in [images/](images/); scripts in [scripts/engine-study/](scripts/engine-study/) |
| 2 | 2 Jan 2027 | CLIO's colours, a flowing view, and a command for each control | Ran, same way | Word has a flowing, editable view and a page view on one surface; Excel's grid and the area around a slide take our colours by a colour map; every Word control has a command, most Excel ones, and on slides only bold, italic and underline act on selected words. Found: a merge conflict when one agent save changes a paragraph and adds one after it while the person types there | Comments, tracked changes, footnotes and equations in the flowing view; the light theme; cost of the colour map on long documents | [engine-study.md](engine-study.md), part "Themed and flowing views" |
| 3 | 2 Jan 2027 | The engine moved to its newest release (core 3.11.0) | Ran: the helper's tests and the document workflow on Linux, Windows and macOS (CI, clio-agent `bc11450b1`) | All 33 of our patches are still needed. 34 issues are written for its author | The issues are not filed yet | `tools/document-helper/upstream-issues/INDEX.md` |
| 4 | 2 Jan 2027 | How calm editors and AI writing tools look, and a clickable wire demo in three versions | Read (products' pages and documentation), then built and clicked through by script at three widths and two themes | The principles the pages follow; the owner's choices above came from it | It is a mock-up: fixed content, no engine | [interface-review.md](interface-review.md), [interface-principles.md](interface-principles.md), [interface-changes.md](interface-changes.md), [wire-demo.html](wire-demo.html) (open it in a browser), `images/demo-*.jpg`, [scripts/wire-demo/](scripts/wire-demo/) |
| 5 | 2 Jan 2027 | The build plan, checked against the code | Read CLIO's code; ran four things | The project's source can be fetched; its three releases are one commit, the one the PDF helper pins. All 33 patches apply and touch only the core. The three editors build over the patched core (32.7 MB, 11 MB compressed). The conflict of row 2 goes away when the page takes revisions one at a time, in order: one run each way (`images/walk-false.jpg`, `images/walk-true.jpg`) | Excel and PowerPoint were built, not opened. The order finding is one run, outside CLIO | [../document-editor-plan.md](../document-editor-plan.md); [scripts/revisions-in-order/](scripts/revisions-in-order/) |
| 6 | 2 Jan 2027 | How other products let an agent know what a person changed | Read: 21 products and systems, 45 sources | Our design matches the best-documented practice. Two faults in it were found and corrected in the plan: one record for the whole document could let a stale edit through, and a refused rewrite sent again would have passed | How ChatGPT canvas, Gemini, Copilot in Word and Notion's agent do it: not documented. No measurement of telling the agent against letting it find out | [how-the-agent-learns-of-edits.md](how-the-agent-learns-of-edits.md) |
| 7 | 2 Jan 2027 | Many small tools, a few tools, or code, for an agent that edits these files | Read: products, tool servers and benchmarks | Nobody found gives one agent a flat list of 80 tools; a benchmark of 183 slide edits fell from 73.8% to 61.7% with a flat list of 37. Products that make files write code; products with a live document send lists of addressed edits. The engine's own assistant sends one list of typed edits | No source compares a list-of-edits tool with single tools on these files, or on small models | [agent-tooling.md](agent-tooling.md) |
| 8 | being built | The same twelve tasks done three ways: the engine's tools, scripts as CLIO does today, a few tools that carry a list of edits | To be run with a real model, one strong and one small | | | This row, when it is run |
| 9 | being built | A Word document edited inside CLIO's own plugin frame by a person and by the agent | Ran, real app and server, stand-in model | | | This row, when it reports |
