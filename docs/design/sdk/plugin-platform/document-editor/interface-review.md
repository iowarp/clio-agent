# Review: calm document editors, and AI that writes in the document with you

2 January 2027. From public pages only: no product was signed in to or used. Each claim has its source.
**Seen** means I looked at a published screenshot. **Read** means I only read about it. Products change;
where a page and a screenshot disagree I say so.

## What we are moving away from

The ooxml project's own editor, seen in our study's screenshot ([`images/live-docx.jpg`](images/live-docx.jpg)): an app
bar, eleven tabs, a two-row ribbon of about 45 controls, and a status bar. In a 1200 x 850 window the
text starts about 360 px down. In CLIO's docked panel (about 676 px) that ribbon would not fit.

## Text documents

| Product | On screen at rest | Where formatting lives | How the AI's writing appears | Comments, versions | Phone |
|---|---|---|---|---|---|
| **Claude Docs** (the reference) | **Seen**, two layouts. One has title, comments, Share and a short insert row [1]. A December 2026 screenshot has a bottom pill: table, insert, list, +, More, Ask Claude [2]. | A floating bar on selection; Ctrl+F6 moves into it and the selection is kept (read) [3]. | In the document while you edit: “Nothing is locked while Claude works.” Claude then says what changed (read) [3]. I found no accept/reject step documented. | Threads; @Claude edits and explains in the thread. Icons in the margin when narrow, threads beside the text when wide. Every change attributed to a person or Claude (read) [3]. | Apps can open and edit a doc (read) [3]. |
| **Google Docs + Gemini** | **Seen**: title, nine menus, a row of about 20 controls, and a Gemini bar over the page [4]. | Fixed bar and menus. | Suggestions in the text; Accept one, Accept all, Reject all. A Refine button on selection. The bar minimises by itself (read) [5]. Suggestions stay private until accepted (read, from a search summary of [4]). | Gemini can turn comments into suggested edits (read) [6]. Named versions, filterable (read, 2017) [7]. | Suggesting works in the phone apps (read, 2017) [7]. |
| **Notion + AI** | **Seen**: breadcrumb, Share, comments, history, More; otherwise the page [8]. | Bar on selection with Ask AI, text type, link, comment, B/I/U. “/” is “the easiest way” to add. A + and a handle appear beside the line on hover [8]. | The agent edits pages [9]; suggested edits leave the page alone until accepted [10]. How changes look in the page: not found. | Page history; the agent can search it [9]. | Not found. |
| **Craft** | **Seen**: a +, Share, three style icons, an Assistant button [11]. | “/” for everything, including text style, colour and alignment [11]. | Two modes: propose first, or apply with “edits appear in real time”. One Ctrl+Z undoes the whole last answer (read) [12]. | Not checked. | Not found. |
| **Coda** | Not seen (the help page showed no picture). | Bar on highlight, or Ctrl; “/” after a space for everything else (read) [13] [14]. | Not found. | Not found. | Not found. |
| **Dropbox Paper** | Not seen. | Bar on highlight, + beside an empty line. Italic and underline have shortcuts only (read) [15]. | None found. | Comment from the bar or the right margin (read) [16]. | Not found. |
| **Quip** | Not seen. Retired: no renewals after 1 March 2027 (read) [17]. | | | | |
| **Pages for iCloud** | **Seen** in Keynote’s guide only: a Format sidebar beside the page [18]. | A sidebar that changes with the selection and can be hidden (read) [18]. | None found. | A Pages file with tracked changes can be viewed but not edited on iCloud.com (read) [19]. | Not checked. |
| **Word for the web** | **Seen**: an old picture of the classic ribbon [20]. Microsoft says the default is now one line, and some buttons no longer fit in it (read) [20]. | Ribbon. | Copilot: Replace, Insert below, Regenerate (read) [21]. Edits are visible by default and can use Track Changes (read) [22]. | Track Changes, comments. | Not checked. |
| **Canva Docs** | Not seen. | Floating bar and + (read) [23]. | Text is made in a box, then you press Insert (read) [23]. | Not checked. | Not checked. |

What people still need from Word: styles, page breaks, footnotes, equations, tracked changes, and a file
that opens correctly for a co-author. All of these can exist without a ribbon. The file matters more than
the look of Word.

## Slides

- **Pitch** is the best model. **Seen** [24]: strip on the left, insert row on top, a small bar beside the
  selected text, a rail of round buttons. Pitch says it removed its right-hand panel for that rail (read)
  [24]. Notes open from it (read) [25]. Its phone picture is for viewing and commenting (seen) [24].
- **Gamma**: before/after preview with an Original / Modified switch. Changes from one request are all or
  nothing: “you cannot pick and choose individual edits” (read) [26].
- **Beautiful.ai**: **seen** [27]: one “Add cell” button under the slide. A control bar sits under the slide
  with undo on the left and notes and comments on the right (read) [28]. Templates limit layout; that is
  their point, but it does not suit a deck that arrives as a .pptx.
- **Google Slides + Gemini**: the side panel adds one slide at a time in the deck's theme (read) [29];
  whole decks start from an outline you approve (read) [30].
- **Keynote for iCloud**: slide navigator at the left and format sidebar at the right, both can be hidden
  (read) [18].
- **PowerPoint for the web**: not seen; same ribbon family as Word.
- **Tome** dropped its slides product, according to a competitor’s blog (read) [31].

Slides need what text does not: a strip, object handles, order and alignment, layouts, notes, and Present.

## Sheets

- **Rows**: **seen** [32]: a short word menu (Insert, Data, Formats, Styles), a thin line with cell name and
  value, and an AI panel where each step says what it did and links to it (“Added column Cost per Click”).
  The phone picture shows the AI chat first and the grid behind a switch. Rows has joined Superhuman [33].
- **Excel + Copilot**: “Review edits” lists what the last request changed; clicking an item goes to the
  cells; each can be undone alone, or all at once (read) [34].
- **Google Sheets**: “Fill with Gemini” fills a table from its headings (read) [35]. On phones people
  complain about a one-line formula bar (read, user reports) [36].
- **Airtable**: an AI column has a Generate action and can rerun when its inputs change (read) [37].
- **Grist**: **seen** [38]: + after the last column opens a short menu with column types; a formula covers
  the whole column. That suits data tables, but .xlsx cells are individual, so it cannot be copied whole.
- **Numbers for iCloud**: nothing found.

Sheets need: where am I, what is in this cell, number format and decimals, whole-range feedback, tabs, and
frozen headings on a phone.

## Code editors: the most developed review of an AI's change

- **Zed**: keep or reject each change or all of them, inline or in one review view; a count beside the
  message box; a control that follows the agent as it works (read [39]; the count and “Review Changes” row
  seen [40]).
- **VS Code + Copilot**: pending edits with Keep and Undo for one change, a file or everything; a snapshot
  before each request (read) [41].
- **Cursor**: its documentation page now redirects elsewhere, so this is from user posts only. People ask
  for per-change Keep and Undo when it goes missing [42], and complain when reviewed changes never leave the
  review list [43].

## Ten patterns to take

1. **Almost no chrome, and one quiet tool pill** (Claude Docs). Scientists read more than they format.
2. **Formatting comes to the selection** (Notion, Pitch). It fits a half-width panel; a ribbon does not.
3. **“/” and + open the same list** (Notion, Craft). Hands stay on the keyboard; + is there for everyone else.
4. **Nothing locks while the AI writes** (Claude Docs). This is the owner’s “edit together, live”.
5. **Keep or revert each change, or all** (Zed, VS Code). A wrong number must not ride in with a good sentence.
6. **A list of changes that jumps to each place** (Excel, Zed). Checking is the scientist’s job; make it short.
7. **Ask in a comment; the answer and the edit stay in the thread** (Claude Docs). The reason stays with the claim.
8. **Comments shrink to margin icons when narrow** (Claude Docs). Our docked panel is narrow.
9. **Each AI step names and links the thing it made** (Rows). The conversation becomes an index to the file.
10. **Every version names its author, and AI edits undo as one step** (Claude Docs, Craft). A record of who changed what.

## Ten patterns to avoid

1. **The ribbon** (Word, the ooxml editor). It spends the panel on controls not in use.
2. **A one-line ribbon that hides what does not fit** (Word for the web). Where a control is depends on window width.
3. **Menu bar plus toolbar plus AI bar** (Google Docs). Three places to look for one action.
4. **All-or-nothing AI changes** (Gamma). One wrong value would reject the whole revision.
5. **A review list that never empties** (Cursor, user reports). “3 to review” must reach zero.
6. **AI text made in a separate box, then inserted** (Canva, Word). It cuts the text off from its surroundings.
7. **An AI mode you switch into** (Gamma’s Agent switch). Working with CLIO is the normal state.
8. **Commands with a shortcut but no control** (Paper’s italic). Impossible on a phone, hidden from newcomers.
9. **A permanent format sidebar** (Keynote). It would take a third of the docked panel.
10. **Refusing to edit a file with tracked changes** (Pages on iCloud). Co-authors send exactly those files.

## What I could not see

- No product was used. All “while it writes” behaviour is from text: no recording was watched.
- No usable picture of Gemini’s suggestion marks, Copilot in Word, Notion’s suggested edits, Cursor,
  Airtable, Coda, Paper, Canva Docs, Quip, or PowerPoint and Excel for the web.
- Phone behaviour is the weakest part: two marketing pictures (Pitch, Rows) and help text.
- Several help pages contradict older posts about the same product; newer pages were preferred.

## Sources

Read or opened on 2 January 2027. “Search” marks a page I know only through a search summary.

1. https://animaapp.com/blog/ai-en/claude-docs/ (third party, screenshots)
2. https://its.syr.edu/write-together-with-claude-docs/ (Syracuse University, screenshots)
3. https://support.claude.com/en/articles/16923645-get-started-with-claude-docs
4. https://workspaceupdates.googleblog.com/2026/04/new-gemini-capabilities-in-google-docs-help-you-go-from-blank-page-to-brilliance.html
5. https://support.google.com/docs/answer/13447609?hl=en
6. https://workspaceupdates.googleblog.com/2026/07/streamline-collaboration-in-google-docs-with-Gemini-powered-comment-workflows.html (search)
7. https://blog.google/products/g-suite/get-same-page-new-google-docs-features-power-team-collaboration/ (search)
8. https://www.notion.com/help/writing-and-editing-basics
9. https://www.notion.com/help/notion-agent
10. https://developers.notion.com/guides/mcp/tools-comments (search)
11. https://support.craft.do/en/write-and-edit/formatting/slash-menu
12. https://support.craft.do/en/ai-assistant/editing
13. https://help.coda.io/en/articles/5167174-formatting-text (search)
14. https://help.superhuman.com/hc/en-us/articles/46210104421005-The-slash-command (search)
15. https://help.dropbox.com/view-edit/formatting (search)
16. https://help.dropbox.com/view-edit/doc-collaboration (search)
17. https://www.salesforceben.com/salesforce-announces-end-of-life-for-quip/ (search)
18. https://support.apple.com/guide/keynote-icloud/gil0070ac6dc/icloud
19. https://support.apple.com/en-us/ht206181 (search)
20. https://support.microsoft.com/en-us/word/using-the-simplified-ribbon-in-word-for-the-web
21. https://support.microsoft.com/office/agent-mode-in-word-647d5d14-eaec-4e8a-a574-7cefffa7f8f0
22. https://techcommunity.microsoft.com/blog/microsoft365copilotblog/copilot-in-word-new-capabilities-for-document-workflows/4508974 (search)
23. https://www.canva.com/help/use-magic-write/ (search)
24. https://pitch.com/blog/pitch-product-redesign-collaboration-features (not dated in what I read; may be older than today's product)
25. https://help.pitch.com/en/articles/4301460-add-speaker-notes (search)
26. https://help.gamma.app/en/articles/8033284-how-to-edit-content-using-ai
27. https://www.beautiful.ai/
28. https://support.beautiful.ai/hc/en-us/articles/39691310811533-New-Updates-to-our-Editor-October-2025 (search)
29. https://support.google.com/docs/answer/14355071?hl=en (search)
30. https://support.google.com/docs/answer/16961475?hl=en (search)
31. https://2slides.com/blog/tome-shut-down-best-alternatives-2026 (competitor, search)
32. https://rows.com/
33. https://rows.com/docs/whats-new-changelog (search)
34. https://digitaltrends.com/computing/excel-now-lets-you-undo-individual-copilot-edits-instead-of-rolling-back-the-whole-batch
35. https://blog.google/products-and-platforms/products/workspace/gemini-workspace-updates-march-2026/ (search)
36. https://www.applevis.com/forum/ios-ipados/using-google-sheets-ios-and-without-bluetooth-keyboard (search)
37. https://support.airtable.com/docs/using-airtable-ai-in-fields (search)
38. https://support.getgrist.com/col-types/
39. https://zed.dev/docs/ai/agent-panel
40. https://zed.dev/blog/fastest-ai-code-editor
41. https://code.visualstudio.com/docs/copilot/chat/review-code-edits
42. https://forum.cursor.com/t/per-change-keep-undo-buttons-missing-after-agent-edits-only-undo-all-available/158983 (search)
43. https://forum.cursor.com/t/review-panel-doesnt-dismiss-rendering-it-useless-reproduced-by-another-user-too/163722 (search)
