# How should the agent edit Word, Excel and PowerPoint: many tools, a few tools, or code?

Checked 2 January 2027. Serves section 3 of `document-editor-plan.md`.

Labels: **[doc]** the maker's own page. **[code]** source read at the commit named. **[extract]** a product's prompt and
tools taken out by a third party; not confirmed by the maker, and the version may differ. **[paper]** read in full text unless
"abstract" is said. **[tool]** a tool description I see myself. **[inferred]** my conclusion. Numbers like [12] are the sources at the end.

## 1. The answer

**Neither 80 tools nor raw editing alone. One batch edit tool for each format, one read tool, the existing render tool, and scripts for the big work.**

1. Nobody I found gives one agent 80 PowerPoint tools. Anthropic's own PowerPoint add-in is reported to have about 20 deck tools, several of
   which take *code or XML*, not parameters [extract, 6]. OpenAI and the public Anthropic skills use scripts only.
2. The `ooxml` project does not do it either for its own document assistant. Its suite lets the model send **one list of at most 30
   typed edits** [code, 1], through batch functions that already exist for Word and Excel. Its 81 tools are what its MCP server and its PowerPoint panel offer.
3. For a small edit, limited operations on named objects keep the rest of the file intact better than free code, and the gain is
   largest for weaker models (section 3b). For new documents and restyling, code and libraries are what the makers use.

## 2. What others do

| Product | What the model emits | How it checks the page | Source |
| --- | --- | --- | --- |
| **Anthropic public skills** | Code. New: `docx` (JS), `pptxgenjs`. Excel: `openpyxl`, `pandas`. **Edit an existing Word or PowerPoint file: unpack, edit the XML, zip.** No edit tools; helper scripts (`merge_runs.py`, `add_slide.py`, `comment.py`, `validate.py`). PDF: `pypdf`, `pdfplumber` | LibreOffice to PDF to pictures, then read them; `recalc.py` for formulas; XSD checks | [code, 2] |
| **Claude file creation** | Code run in a sandbox | Not stated on the page | [doc, 3] |
| **Claude for Excel** | 22 tools in all, **4 of them for cells** (`get_cell_ranges`, `get_range_as_csv`, `set_cell_range`, `copy_paste_range`) plus a chart reader; everything else is Office.js through `execute_office_js`. `set_cell_range` refuses filled cells until `allow_overwrite` | Written formulas' results come back with the write | [extract, 4] |
| **Claude for Word** | 32 in all, about 15 on the document. Exact-text edit (`edit_doc_text`: old words, new words, must match once); `propose_doc_edits` stages **a batch**; Office.js for tables, styles, structure | `verify_doc`, `verify_doc_visual` | [extract, 5] |
| **Claude for PowerPoint** | 35 in all, about 20 on the deck. `edit_slide_text` takes paragraph **XML**; `edit_slide_xml` takes **code over the slide's zip**; charts take a spec; Office.js for geometry. "Editing text in 2+ shapes on one slide: one `edit_slide_xml` call, not repeated `edit_slide_text` calls" | `verify_slides` (geometry), then `verify_slide_visual`: screenshot judged by a separate reviewer | [extract, 6] |
| **Claude in Google Docs, Slides** | Same split: structured tools first, Apps Script as "escape hatch only" in Docs | `verify_doc`, `verify_slides` | [extract, 7] |
| **Claude Docs** | 8 tools. `update` carries `ops` (insert, replace, delete, move, set, wrap, join). Target: a block id, or quoted words. Whole-block edits carry a hash and a read revision. Sheets: `applyEdits` against a `base` revision | Not through these tools | [tool]; [extract, 8] |
| **ChatGPT, Codex** | Code. ChatGPT: `python-docx`, `pptxgenjs`, `openpyxl`, `artifact_tool` [9]. Codex: its own JS library `@oai/artifact-tool` for decks and workbooks; it forbids `python-pptx` and asks that `openpyxl` be a fallback [10] | "Render → inspect PNGs → iterate" is called non-negotiable for Word | [extract, 9, 10] |
| **Copilot in Excel (Agent Mode)** | **Writes and runs code**: "interacts with the workbook by writing and executing code", through Excel APIs in a JavaScript runtime, with "distilled documentation" because thousands of APIs are too many | Lightweight tests written before each action; the grid's own results | [doc, 11] |
| **Copilot, earlier research** | A small domain language, ODSL, with the same four kinds of statement (select, insert, format, delete) for each entity; validated, then translated to the app's API. Argues a general language is less safe and harder to learn from examples | Not covered | [paper, 12] |
| **Copilot in Word, PowerPoint** | Not found | Not found | |
| **Microsoft's Word MCP server** (preview) | 4 tools: create from HTML or text, read, comment, reply. **No edit tool** | None | [doc, 13] |
| **Google Docs API** | One `batchUpdate` with a list of typed requests. All are validated first; one invalid request fails all; applied together | Caller's job | [doc, 14] |
| **Gemini in Docs, Sheets, Slides** | Not found. Google publishes a score (70.48% on SpreadsheetBench), not the method | Not found | [doc, 15] |
| **Canva** | One edit tool taking **JavaScript that calls about 50 macros and returns operations**, inside a transaction (keep open, commit, cancel); a code guide is returned when the transaction opens | Thumbnails; layout warnings at commit | [tool]; [doc, 16] |
| **Manus** | HTML slides for editable decks; with Nano Banana Pro each slide is one picture | Not stated | [doc, 17] |
| **Gamma** | API takes text, splits it into cards, exports the result | Not stated | [doc, 18] |
| **Genspark, Beautiful.ai** | Not established from a maker's page I could open | | |
| **Notion** | First MCP server mapped each API endpoint to one tool. Notion says that gave "suboptimal experiences", with "high-context token consumption" from block JSON, and rewrote create and update around Markdown. Update: exact old words, new words | None | [doc, 19, 20] |
| **Tiptap AI Toolkit** | `tiptapRead`, `tiptapEdit` with a list of operations on node hashes; a result for each operation; 409 when the document moved | None | [doc, 21] |
| **Aider** | SEARCH/REPLACE text or the whole file, chosen per model; code inside JSON scored worse than plain text | Tests, lint | [doc, 22, 23] |

**Read across it:** reading is a tool; small text edits are exact-match or addressed operations; the long tail (styles, tables,
charts, masters) goes to code or XML. The products with a *live* document (add-ins, Claude Docs, Canva, Tiptap) all have a
structured edit; the products that make *files* (ChatGPT, Codex, the skills) use code alone [inferred from the table].

### MCP servers for Office files

| Server | Tools | Notes |
| --- | --- | --- |
| `ooxml` [1] | 24 + 9 + 81 | Below |
| Office-Word-MCP-Server [24] | 54 (decorators counted) | About 2,100 stars |
| Office-PowerPoint-MCP-Server [25] | 37 counted; its README says 32 and 34 | About 1,900 stars |
| excel-mcp-server [26] | 46, plus 2 that write macros | About 4,500 stars. "Every tool costs context in every request": offers `--tools AREAS`. Its own table adds up to about 60,000 characters |
| negokaz/excel-mcp-server [27] | 7, one a screenshot | |
| sbroenne/mcp-server-excel [28] | "64 tools … with 437 operations" | Operations grouped inside tools; drives real Excel |

User reports for these: **not found.** Their issue pages did not load here and search gave only directories.

### The `ooxml` project, read at `e9783cfb` (core 3.11.0) [1]

- **Size.** Names and input schemas, *without* descriptions: Word 12,100 characters, Excel 12,600, PowerPoint 81,400. Together about 26,000
  tokens [estimate, 4 characters per token].
- **Granularity.** Word's text tool sets **one run** by paragraph id and run index. A sentence with one bold word is three runs, so three calls. Ids are
  positions: "after an insertion or a deletion, the ids that follow change".
- **Batching.** `xlsx_set_cells`, `update_table_cells`, `docx_create` and the Excel proposal take lists. `batch_update_elements` gives the *same* values to
  many shapes. No tool takes several different Word or PowerPoint edits.
- **But the batch exists below the tools.** `applyDocxEdits(bytes, edits, {track})`: `setRunText`, `formatRuns`, `insertParagraphs`, `deleteParagraph`; all
  references mean the document as given, so any edit can be left out. `applyXlsxEdits`: 14 operations, run in order. The suite's assistant uses
  these. PowerPoint has no such function; the suite only replaces the text of a run there.
- **PowerPoint can be batched cheaply** [inferred from code]: each tool is a function over an already loaded deck (`deck-tool.ts` loads, runs one, saves).
  Loading once, running several and saving once needs no change in the project.
- **A second way in for PowerPoint:** an object model named like Microsoft's PowerPoint JavaScript API. Each sync is applied whole or not at all. No charts,
  backgrounds or theme colours. Its page says that for single edits by an agent "the MCP tools are simpler".
- **Results:** JSON with warnings. Scripts that load a file into an open editor: refused when the person changed it meanwhile, and refused for a shared Word or Excel document.
- **The `update_element` fault our study saw:** the code at this commit replaces only the changed span (`text-editing.ts`). I read it; I did not run it. Test before keeping the workaround.

## 3. What the evidence says

### Many tools, few tools, code

- **Too many visible tools hurt.** Anthropic's documentation: the choice "degrades once you exceed 30–50 available tools" [29]. LongFuncEval: accuracy fell
  7% to 85% as the catalogue grew from 8,000 to 120,000 tokens; GPT-4o barely moved, one 8B model lost 82% in a test [30]. VS Code went
  from 40 to 13 built-in tools: 2 to 5 points better on two coding benchmarks with GPT-5 and Sonnet 4.5 [31].
- **Deferring repairs much of it, not all.** With tool search Opus 4 went from 49% to 74% and Opus 4.5 from 79.5% to 88.1% in Anthropic's internal test [32]. So the
  stronger model still missed about one in eight. That compares deferred with all-loaded, not with a well-chosen few. Anthropic says to
  skip tool search below 10 tools, and that "tools that merely wrap existing software functionality or API endpoints" are a common error [33].
- **PowerPoint directly.** PPTC-R added 97 unneeded calls to 49: GPT-4 lost 2 to 4 points; ChatGPT fell steadily; WizardLM fell sharply at the first 25 [34]. Old models, but the only such test on PowerPoint.
- **Code against JSON calls.** CodeAct: up to 20 points better, up to 30% fewer steps; the gain was in open models, while newer GPT-4 did better with JSON [35]. BFCL across
  14 models: code equal or better in 11; three failed on multi-line scripts, 20 to 27 points worse [36]. A pre-registered study: code over tool stubs beat plain
  MCP for Qwen and Nemotron with 70–90% fewer tokens, and removing the return shapes cost Gemma 23 and Nemotron 40 points [37]. All of this is
  general tool use, not Office files.
- **Cloudflare** reduced 2,500 endpoints to two tools, search and execute [38]. Vercel replaced specialised tools with bash: 80% to 100%, on **five** queries [39]; an anecdote.

### (a) Making a new document: code

OpenAI, Anthropic and, for Excel, Microsoft all use code here (section 2). PPTAgent builds new slides by editing reference slides through a small edit API shown to the model as HTML;
without the HTML view success fell from 95.0% to 74.6% [40]. That supports templates plus a readable view; it does not support 80 tools.
I found no controlled comparison of tool calls and code for *creating* documents.

### (b) A small edit to an existing document: a limited set of operations on named objects

- **DeckEdit-Bench** (183 edits, 28 real decks) [41]:

  | System | Model | Task success | Rest preserved | Cost for a task |
  | --- | --- | --- | --- | --- |
  | 37 fixed tools, split among 5 specialists, checked | Sonnet 5 | 74.3% | 97.6% | $0.92 |
  | Claude Code with the PPTX skill | Sonnet 5 | 73.8% | 93.9% | $0.39 |
  | 37 fixed tools, split | Haiku 4.5 | 66.7% | 98.0% | $1.03 |
  | Claude Code with the PPTX skill | Haiku 4.5 | 53.6% | 84.7% | $0.18 |
  | 37 fixed tools, split | Qwen3.8-27B | 72.1% | 97.4% | local |

  A strong model does as well with code but touches more it should not, at under half the cost. Weaker models gain a lot from fixed operations.
- **The same paper warns against the flat list.** One agent holding all 37 tools: success 73.8% to 61.7%, unwanted edits 0.54% to 5.59%. The authors say this
  isolates the split into specialists, not tools against code. 81 tools in one agent is the losing arrangement, only larger [inferred].
- **PPTArena** [42], instruction score: XML only 0.95, `python-pptx` only 2.06, routed between both 2.36, with a look-and-fix loop 2.84. So keep an XML way, but not as the only one.
- **Word** [43], 642 tasks, agents choosing their own way: Opus 5 87.1%, GPT-5.6 66.7%, Qwen3.8-27B 47.5%. Of GPT-5.6's cases 18.4% ended with no file or a broken one. A fixed operation set that always
  saves a valid file removes that failure, not wrong choices [inferred].
- **A 9B model** [44]: after training, its gains were large where a library has clean write calls and small in Word, where it fell back to raw XML and looped. The authors call the tool layer the bottleneck "especially for Word".
- **Against me:** SheetCopilot found *finer* spreadsheet actions did better than merged ones (43.3% against 37.2% for charts), and actions beat VBA 44.3% to 16.3% [45]. GPT-3.5, 2023. It argues for
  plain, single-purpose *operations*, which a batch tool can have; it did not test batches.

### (c) Large restructuring: code, then look

PPTPilot sends edits over more than about five slides to code and 34% of all edits to XML [42]. Every system in DeckEdit-Bench is worse on long decks [41]. The trained 9B model taught itself edit, render, inspect [44].
CLIO's visual loop should stay whatever the tools are.

### (d) Guarded, attributed edits in a shared document: addressed operations

No benchmark measures this. The precedents agree: Claude Docs (hash and revision for each block), Tiptap (node hash, 409), Google (`requiredRevisionId`),
Excel's overwrite refusal, `ooxml`'s sealed proposal. Each needs the edit to **name its target**, which a free script does not. A script is only
guarded afterwards, by our three-way merge. "CLIO changed this paragraph" falls out of an operation; after a script it must be worked out from a comparison.

### Strong models against small local ones

Strong: either works; code is cheaper for them in the one direct comparison. Small: a few loaded tools, plain operations, quoted words in place of run
indexes, no raw XML, errors that show the fix. Search first, then an unfamiliar schema, is an extra step at which a small model can fail [inferred].
**No source tests a nested list of operations with small models against flat tools.** That is the main risk in my recommendation.

## 4. Recommendation for CLIO

Six tools in all; at most three are loaded in an ordinary conversation about one file.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `document_read` | `path`, `part` (heading, sheet and range, slide), `since`, `find` | The version; blocks with a short id and their words in simple Markdown, or cells, or shapes with place and size |
| `docx_edit` | `path`, `edits[]` | See below |
| `xlsx_edit` | `path`, `edits[]` | See below |
| `pptx_edit` | `path`, `edits[]` | See below |
| `prepare_document` | exists today: inspect, render, recalculate | Pages as pictures |
| `pptx_script` (later, only if tests ask for it) | `path`, `code` against the object model, run in the fence on the newest bytes | As an edit |

`docx_edit`, `xlsx_edit` and `pptx_edit` load with their skill (`work-with-word` and so on), not by search. `document_read` loads with any of them.

**Operations** (the `op` of each entry; `at` is an id from `document_read`):

- **Word:** `replace_words` {at, find, with} (words anywhere in the block, across runs, keeping the format); `set_text` {at, text}; `insert` {after or before, blocks: paragraph, heading, list,
  table, picture}; `delete` {at, to?}; `format` {at, find?, style or bold, italic, colour…}; `table` {at, cells or add or remove row, column}.
  Strong models also get `xml` {at, xml}: replaces that one block, validated before it is saved.
- **Excel:** the project's operations nearly as they are (`set_cells`, `clear`, `format`, `merge`, rows, columns, sheets, names), plus `chart`.
- **PowerPoint:** `replace_words`, `set_text`, `place` {at, x, y, w, h}, `format`, `insert` (box, picture, table, chart), `delete`, `cells`, `chart_data`, `notes`, `slide` {add from a layout, copy, move, delete}, and `xml` for one shape.

**Rules for a call**

- One call is one lock, one save, one revision. Guards are judged on the document as it stood before the call (Claude Docs and `applyDocxEdits` do this for references).
- Word and PowerPoint: a refused edit does not stop the others; the result says which. Otherwise eleven good paragraphs are sent twice for one the person touched.
  Excel, where later edits depend on earlier ones, is all or nothing. Google is all or nothing everywhere; Tiptap reports each. This split is my judgement.
- A call **returns** the new version; for each edit `done` or the reason; the words as they stand now in each changed block; for a refusal the three things
  the plan lists (as last seen, as it is, what the person added and removed); what else changed; which pages or slides to look at.
- The presenter draws one row for each edit: "Changed a paragraph in *Method*", old and new words.

**What stays a script**

- New documents and decks; restyling a whole file; anything over about five slides that is not one plain replacement; what the operations lack. Libraries as today, XML where they stop, then `prepare_document` and look. Merged by the server if the file is open.
- **Between the two: `run_code` calling `docx_edit`.** CLIO's code mode already offers every tool to a script, deferred ones too (`code_mode/stubs.py`). A
  script can read 200 cells or 40 slides, build the list in a loop, and send it in one guarded call. This is the code-mode gain with the guard kept, and nothing needs building.

**What to build against the plan**

- Drop the registration of the 114, `dist/document-tools.json` and the `pptx_` prefixing. Keep `document_read`. `docx_insert_table`, `docx_insert_picture`, `xlsx_add_chart` and `pptx_set_box_text` become operations.
- Word and Excel operations call `applyDocxEdits` and `applyXlsxEdits`. Missing for Word: words across runs, whole-paragraph text, tables, pictures, and adding or deleting paragraphs in headers and notes. PowerPoint: load once, run the project's functions, save once.
- The project's rare functions (custom XML, OLE, content controls, custom shows) stay unregistered. A script can call them through the library; add an operation when a real request needs one.
- This keeps CLIO's own rule of five to seven chosen tools, none generated from a schema.

### When the 114 would be the better choice

Any one of these, shown on CLIO's tasks and models:

1. Small models fill a flat schema correctly and a list of operations wrongly, and simplifying the operations does not fix it. Then: flat tools, but the eight or so everyday ones, not 114.
2. CLIO gives document work to specialists that each hold a handful (the arrangement that won in [41]), and the cost is acceptable: 2.4 times Claude Code with Sonnet, 5.7 times with Haiku.
3. People often ask for what only the long tail does (transitions, SmartArt, content controls, OLE), so that search finds them reliably and scripts do them badly.
4. Each tool could carry several different edits in one save. Without that, ten edits are ten revisions and ten model steps.

### Settle it with one test before E4

Three arms: (1) the 114 deferred, (2) the edit tools above, (3) scripts only. About 30 edits for each format, from real files, in plain words, naming no tool. One strong model, two local ones. Count: right result, damage elsewhere, file opens,
model steps, tokens, seconds, same text sent twice. DeckEdit-Bench (shape-level answers) and WordEval are public and can supply tasks. If arm 1 is not clearly ahead for any model, drop it. Arm 2 must beat arm 3 on *damage elsewhere*, or the edit tools are only worth having for the live guard.

## 5. Not found, or not sure

- What the model emits in Copilot for Word and PowerPoint, in Gemini for Docs, Sheets and Slides, in Genspark and in Beautiful.ai.
- Anthropic does not publish the add-ins' tools. Every count above is from one third-party collection, commit dated 27 December 2026.
  Independent support is thin: a security firm watching the traffic saw Excel's `get_range_as_csv` and PowerPoint's `read_slide_text` [46].
- User reports on the community MCP servers.
- Any controlled comparison of a batch edit tool with single tools on Office files, for any model. Section 4 rests on precedent, on [41] and [42], and on argument.
- Any measurement of guarded edits while a person types.
- InstructExcel, TheAgentCompany, DocBench: not examined. OSWorld (2024): best model 12.24% by screen and mouse, people 72.36% [47]; I give it no weight here. SpreadsheetBench scores of
  products (Copilot 57.2%, ChatGPT agent 45.5%, Gemini 70.48%) come from different systems and dates and do not compare action spaces.
- The project's tools were read, not run, in this task.

## Sources

1. https://github.com/ChristopherVR/ooxml/tree/e9783cfbaa635a9508ec0e2c5a7f450df7e9c296 : `docs/shared/mcp.md`, `docs/shared/agent-edit-review.md`, `docs/shared/embedding.md`, `docs/suite/ai-config.md` ("What a reply can change"), `docs/pptx/packages/object-model.md`, `src/core/automation/docx-edits.ts`, `src/core/pptx/automation/catalogue/deck-tool.ts`, `src/core/pptx/automation/tools/text-editing.ts`, the three `tool-schemas.*.json` snapshots
2. https://github.com/anthropics/skills/tree/719bc4d770751e89b8937629f83a2f87bcdef070/skills (docx, pptx, xlsx, pdf)
3. https://support.claude.com/en/articles/12111783-create-and-edit-files-with-claude
4. https://github.com/asgeirtj/system_prompts_leaks/blob/b805324127e6ba43fda2d1d39b4c8633d6ffe3dd/Anthropic/claude-for-microsoft-365/claude-for-excel.md
5. Same commit, `Anthropic/claude-for-microsoft-365/claude-for-word.md`
6. Same commit, `Anthropic/claude-for-microsoft-365/claude-for-powerpoint.md`
7. Same commit, `Anthropic/claude-for-google-workspace/`
8. Same commit, `Anthropic/claude-docs/tools.md`, `guide/editing.md`, `guide/sheets.md`; the tools are also connected to my session
9. Same commit, `OpenAI/tools/code-interpreter-tool.md`
10. Same commit, `OpenAI/Codex/plugins/{presentations,spreadsheets,documents}`
11. https://techcommunity.microsoft.com/blog/ExcelBlog/building-agent-mode-in-excel/4457320
12. https://arxiv.org/abs/2306.03460 (Semantic Interpreter, ODSL)
13. https://learn.microsoft.com/en-us/microsoft-agent-365/mcp-server-reference/word
14. https://developers.google.com/workspace/docs/api/reference/rest/v1/documents/batchUpdate and https://developers.google.com/workspace/docs/api/how-tos/best-practices
15. https://blog.google/products-and-platforms/products/workspace/gemini-google-sheets-state-of-the-art/
16. https://www.canva.dev/docs/apps/mcp/tools/ (older names: start, perform, commit, cancel); the `edit-design-v2` description is from the connector
17. https://www.manus.im/blog/manus-slides-nano-banana-pro
18. https://developers.gamma.app/docs/how-does-the-generations-api-work
19. https://notion.com/blog/notions-hosted-mcp-server-an-inside-look
20. https://developers.notion.com/reference/update-page-markdown
21. https://tiptap.dev/docs/ai/ai-toolkit/api-reference/rest-api-v3
22. https://aider.chat/docs/more/edit-formats.html
23. https://aider.chat/2024/08/14/code-in-json.html
24. https://github.com/GongRzhe/Office-Word-MCP-Server/tree/a3bbbb6d6167e68cf855d73ef7dc6cd8cfbfedba
25. https://github.com/GongRzhe/Office-PowerPoint-MCP-Server/tree/3631ba2ec0c24504476f78bf74d329c9be11caaa
26. https://github.com/haris-musa/excel-mcp-server/tree/9533fdd4554b051b5910917df2d356cc02a274ba
27. https://github.com/negokaz/excel-mcp-server/tree/1ff4340573c3e421920282da1602afd89f3bb282
28. https://github.com/sbroenne/mcp-server-excel
29. https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool
30. https://arxiv.org/abs/2505.10570
31. https://github.blog/ai-and-ml/github-copilot/how-were-making-github-copilot-smarter-with-fewer-tools/
32. https://www.anthropic.com/engineering/advanced-tool-use
33. https://www.anthropic.com/engineering/writing-tools-for-agents
34. https://arxiv.org/abs/2403.03788 (PPTC-R; the original PPTC is https://arxiv.org/abs/2311.01767)
35. https://arxiv.org/abs/2402.01030
36. https://arxiv.org/abs/2608.06370
37. https://arxiv.org/abs/2611.19123 (abstract and introduction)
38. https://blog.cloudflare.com/code-mode-mcp/ (the first post: https://blog.cloudflare.com/code-mode/)
39. https://vercel.com/blog/we-removed-80-percent-of-our-agents-tools
40. https://arxiv.org/abs/2501.03936
41. https://arxiv.org/abs/2608.20381 (EditPPT, DeckEdit-Bench)
42. https://arxiv.org/abs/2512.03042 (PPTArena, PPTPilot; v3)
43. https://arxiv.org/abs/2611.10475 (WordEval)
44. https://arxiv.org/abs/2612.13448 (OfficeRL)
45. https://arxiv.org/abs/2305.19308 (SheetCopilot, tables 1 and 4)
46. https://pluto.security/blog/inside-claude-office-addins/
47. https://arxiv.org/abs/2404.07972 (OSWorld)
