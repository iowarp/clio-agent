---
title: "Comment on results"
description: "Mark the part of a document, figure, web page or answer you mean, and say what to change."
source: https://clio.iowarp.ai/docs/comments/
---

# Comment on results

Mark the part of a document, figure, web page or answer you mean, and say what to change.

A comment points at the exact part of a result you mean: a sentence in a report, a
chart in a PDF, a button on a web page or an area of a map. CLIO sends each comment
with what lies under it, so you do not have to describe where it is.

## Comment on a file

1. Open the file from **Files** or from its card in the conversation, and choose
   **Comment** in the viewer's toolbar.

2. Choose how to mark it with **Select**, at the lower right of the viewer:
   - **Text**: select words in a document, a PDF or an answer.
   - **Region**: drag a box over a figure, a PDF page or a web page.
   - **Element**: on an SVG figure or a web page, point at a part and click it.

3. Write your comment in the box that opens beside the mark, and choose **Done**.
   Each mark gets a label, S1, S2 and so on, and stays drawn where you made it. The list
   beside **Select** shows them all.

4. Choose **Send** (for example **Send 2 comments**) to send every comment at once.

![CLIO 50% split view showing a Markdown review document in the workbench ready for inline comments](plugin-asset://guide/captures/comments-50.webp)
*Open any artifact in the workbench at 50% split to comment on text or figures.*

You can mix modes on one file and maximize the document to 100% width when reviewing dense figures or equations:

![CLIO full-width 100% workbench view showing the full review document for focused annotation](plugin-asset://guide/captures/comments-100.webp)
*Maximize the workbench to 100% when reviewing dense tables and figures.*

## What CLIO receives

Each comment reaches CLIO as a short entry with its label: the words you selected and
the text around them, or, for a region, an image of the page with every mark drawn on
it and a close-up of the area. For a Word, PowerPoint or Excel file, the entry names the
paragraph, slide shape or cells. For a figure CLIO registered with the script that drew
it, it names that script, so the change goes into the script, not the image.

Comments on a saved result become threads on that version. CLIO's answer is kept on
each comment, and so is the version it made. When the file changes, each thread says
whether the part you marked is still there, **Moved to version 2** or **Outdated**.
Open the threads from **Comments** in the viewer's more menu (the three dots).

![CLIO 50% split view with a region comment anchored on a paper figure](plugin-asset://guide/captures/comments-paper-region-50.webp)
*Draw a region on a figure or paper page to attach a targeted comment.*

To keep a comment for yourself, turn off **Send to agent** in its box. It is saved as a
note and starts nothing.

## Comment on a web page, an answer or a chart

The same controls work in the browser, on CLIO's answers and on the charts and maps in
the conversation. These comments are added to your next message, with **Add 2 marks to
message**, instead of becoming threads on a file.

## On a phone

The controls fit a phone screen, and you can drag a region with your finger.

> **Note**
>
> HTML files open in the browser, where their scripts and libraries run. Comment on them
> there.

To comment on a LaTeX paper's source or its PDF, see [Write a paper](docs/papers.md).
