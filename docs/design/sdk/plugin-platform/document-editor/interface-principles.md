# CLIO's document interface: principles

Version 3, with the owner's decisions of 2 January 2027. The aim: clean, while allowing what a person does
by hand, in CLIO's design language and not Microsoft's. No ribbon, no menu bar, no format sidebar.

**Three views of a document, one switch.** It is the last control in the toolbox, and you can type in all three.
- **Text:** the document as flowing text in CLIO's reading font, as wide as the panel.
- **Page:** the document as its pages, with its own fonts, margins and breaks, on CLIO's surface and in CLIO's
  text colour.
- **Print:** for checking what comes out of the printer. The only white one.
- Which of Text and Page is the default is the owner's choice, still open. A phone starts in Text.
- A sheet has Grid and Print. A slide has no switch: its look is its content.

**Typing is ordinary typing.** Click and the caret is there; type, delete, select, paste. Undo and redo cover
typing, formatting, inserts and cells alike.

**CLIO writes no subtitle under a title, and no page header or footer.** Where data comes from is a sentence in
the text. Slides CLIO makes have no source line at the foot; it goes in the notes.

**Text view is honest about the file.** It is the editor's own flowing view, not a copy.
- It wraps to the panel and has no pages, so it never gives a page number.
- A page break shows as a faint dashed line, and one quiet line at the top says when the file has a header or
  footer. Both lead to Page view.
- Base text takes CLIO's reading font and text colour. The document's own colours move to CLIO's nearest one:
  blue headings take CLIO's blue, light fills become dark ones of the same hue. The file keeps the originals.
- What someone set by hand on some words still shows: bold, a font, a size, a colour.
- Pictures and charts are never recoloured. They keep their own white box, with a soft corner and a margin.
- A table wider than the panel scrolls sideways by itself, keeps its first column, and fades at the edge where
  there is more.

**The toolbox** floats at the top of the document area, in the same place in all three formats.

| | Contents |
|---|---|
| Document | paragraph style; bullets, numbers; move in and out; align; Insert; undo, redo; Text / Page / Print |
| Slides | layout, new slide; text box, shape, picture, chart; undo, redo; notes, Present |
| Sheet | number format, decimals; functions, sort, filter, freeze; ask for a chart; undo, redo; Grid / Print |

- On scroll: text fades out beneath it. Scrolling down folds it to a small “Tools” tab; scrolling up, or the
  tab, brings it back. In slides and sheets it has its own strip, because a grid cannot slide under it.
- With a selection: it stays in place and fades back, so the bar on the selection leads.
- When narrow: less-used controls move into its “…” menu. It is never two rows.
- During a review it becomes the review bar: previous, next, keep all, revert all.

**The bar on a selection** is an ordinary select-and-edit bar, in one row and in groups: turn into; font, size;
bold, italic, underline, strikethrough; text colour, highlight; link; Comment, Ask CLIO; “…” for the rest,
including clear formatting. Cells add number format, cell colour and alignment. It sits above the selection, or
below when there is no room.
- On a slide, selecting a box changes the whole box.
- Selecting words inside it offers bold, italic and underline for those words. Font, size, colour and alignment
  sit in their own group, labelled “Whole box”, and the box lights up while one of them is open.

**What CLIO does for you is named as that.** Where there is no direct command, the menu says “Ask CLIO for”: a
chart in a sheet or document, an equation, a footnote.

**CLIO's changes go straight into the file.**
- They land whole, when you pause typing (one to three seconds), or when you leave a text box on a slide.
- While CLIO works: its mark and name are beside the paragraph, column or slide, and the toolbar says where.
  Nothing locks, the view does not move by itself, and the composer's round stop control is beside the work.
- New content is tinted *and* underlined until you keep, revert or comment on it. Each change says when it was
  made and which message asked for it. The count to review must reach zero.
- “Ask me first” is a setting of each document, off by default, in More.

**CLIO knows what you changed.** When you ask for something after editing, one quiet line under your message says
“CLIO sees your 3 edits to this report since it last read it”. It opens to the changed paragraphs. It is a fact,
not a warning: no colour, no icon that alarms, closed until opened.

**When you both changed the same sentence, yours stays.** CLIO's version waits beside it, dashed and marked “not in
the file”, with two equal choices: Use CLIO's, Leave mine.

**A word or an icon, not both.** An icon everyone knows stands alone, with a tooltip and a name for screen readers
(stop, undo, comment, close, resolve, present). Where an icon would be a guess, the word stands alone (Keep,
Revert, Insert, Freeze). Lists in menus keep both, because there the icon helps you scan.

**History.** Every version has an author, “You” or “CLIO”, with a name and a different icon shape. One CLIO
answer is one undo step. Undoing your typing never undoes CLIO's work, and the reverse. “Saved” opens versions.

**Comments.** On a sentence, shape or range. An icon in the margin when docked, beside the text when wide, a
sheet from the bottom on a phone. Replies go to CLIO unless you untick it.

**The panel toolbar** keeps CLIO's rules: one download control with its other formats; opening in another app
is separate; everything secondary is once in More.

**Keyboard first.** “/” inserts, the usual shortcuts work, arrows move inside a bar, Ctrl+F6 enters the bar and
returns with the selection kept, Escape closes one thing at a time.

**Phone.** The toolbox stays at the top, with fewer controls. The selection bar sits at the bottom, clear of
the phone's own selection handles; its menus rise from the bottom and the selected words stay in view.

**Accessibility.** Never colour alone: a name, icon or line style says it too. Every control and every colour
has a name. New text is announced once, when it lands. With reduced motion nothing slides or fades.
