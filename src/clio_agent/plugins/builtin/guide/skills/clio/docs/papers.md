---
title: "Write a paper"
description: "Ask for a LaTeX paper, read its source beside the built PDF, comment on either and follow its versions."
source: https://clio.iowarp.ai/docs/papers/
---

# Write a paper

Ask for a LaTeX paper, read its source beside the built PDF, comment on either and follow its versions.

CLIO writes LaTeX papers as projects: a `main.tex` that brings in one file per section,
a bibliography and figures. It builds the project to PDF and gives you the result as one
**paper**, shown by its title, that opens with its source and its PDF side by side.

## Ask for a paper

1. Say what the paper is about, where it is going and how you want it laid out.

   ```text
   Write a short paper on how burst buffers change
   checkpoint performance on shared HPC storage, for an
   IEEE conference. Put it in a new folder paper-ee: a
   main.tex that brings together five sections, each
   section in its own .tex file. Then build it so I can
   read it.
   ```

2. CLIO starts from a template for the venue, writes the files, builds the paper and
   fixes the problems the build reports.

3. The answer ends with the paper's card. Choose it to open the paper.

![CLIO 50% split view with a research paper open in the workbench beside the conversation](plugin-asset://guide/captures/papers-twin-50.webp)
*Read a paper in the workbench at 50% split while asking CLIO to check equations and figures.*

The templates cover IEEE conference and journal papers, ACM conference papers (with
double-blind review) and journal articles, Springer LNCS and Elsevier articles. When the
paper is for one of these venues, CLIO also checks it against the venue's usual rules:
the page limit, double-blind review, required packages and the paper size. Give CLIO the
call for papers to use its exact limits.

## Read the source beside the PDF

The paper opens with its outline, its source and its PDF. The source pane shows one
project file at a time; choose another from the file menu above it.

![CLIO 100% full-width paper view in the workbench](plugin-asset://guide/captures/papers-twin-100.webp)
*Switch to 100% width for focused reading and figure inspection.*

- **Choose a section in the outline** to open its file and outline its place on the PDF.
- **Click a source line** to outline where it lands on the PDF.
- **Double-click the PDF** to open the source file and line behind that point.

![CLIO 50% split view showing a region comment pinned to a figure in the paper](plugin-asset://guide/captures/comments-paper-region-50.webp)
*Pin a region comment directly on any figure or table to reference it in chat.*

To give one side the whole width, choose **Source** or **PDF** above the panes, or use
the arrows on the strip between them. **Source and PDF** brings both back. On a narrow
screen, the paper shows **Source**, **PDF** and **Outline** as tabs.

## Check the build

The summary above the panes says how the build went, in words: its pages, problems and
warnings. Choose it to list every problem; choose a problem to open its file at its line.
Problems are also marked beside their lines in the source.

When the paper is written for one of the venues above, the list also has that venue's
checks: the page limit, the paper size and, for double-blind review, author names outside
the title block and acknowledgments. A check that names a place opens it.

> **Caution**
>
> The first build that needs a TeX package downloads it, so it needs network access.
> Packages that run other programs, such as `minted`, are not supported; use `listings`
> for code. Bibliographies build with BibTeX, not biber.

## Comment on the paper

Choose **Comment**, then select text in the source or on the PDF, or drag a region over
a figure. CLIO receives each comment with the source file, the lines and the section it
falls in, so the change is made in the source.

Each mark stays drawn where you made it, on the source or on the PDF, with its label, and
follows the text as you scroll. Choose the label to change the comment.

See [Comment on results](docs/comments.md) for the comment controls.

## Follow its versions

Each build after a change is the paper's next version, and the answer shows the new
card. Your comments follow the paper: open **Comments** from the more menu (the three
dots) to see each one, CLIO's answer and whether the part you marked **Moved to
version 2** or was changed.

**Lineage**, beside the paper's name, shows which version of each source file the
paper was built from.

## Write with a method

The `latex` plugin knows how to build a paper. How to write one is a separate plugin:
WTF-P, a method for writing a scientific paper from evidence, by Anthony Kougkas. Add
**wtfp** to the conversation's agent (**Customize**, then add the plugin), and the agent
keeps the paper's plan and progress in validated records under `.planning/` while the
manuscript stays the paper's LaTeX under `paper/`, one file per section.

Ask in your own words. Asked for "a 6-page IEEE Cluster workshop paper … set it up,
outline it, then plan, draft and review the introduction, and build it with the venue
checks", the agent started the paper from the IEEE conference template, wrote the
outline and section records, had the plan checked by an independent checker, drafted
the introduction, counted its words, built it with the venue checks and had a reviewer
read it.

Its actions are commands: type `/wtfp:` to see them, from `/wtfp:new-paper` and
`/wtfp:plan-section` to `/wtfp:check-refs`. During `/wtfp:write-section`,
`/wtfp:polish-prose`, `/wtfp:execute-outline` and `/wtfp:quick`, files can be written only
under `paper/` and `.planning/`.

Its roles are subagents you can name with `@`: `@wtfp-section-reviewer` to review a
section, `@wtfp-citation-expert` to check the bibliography against the claims. The
checker, reviewer and verifier roles only read.

Two commands run a role after another as a workflow: `/wtfp:plan-and-check <section>`
(a planner, then an independent plan checker) and `/wtfp:draft-and-review <section>` (the
section writer, then a reviewer). The plan is approved only when you say so.

A comment on the built PDF works as for any paper: the agent edits the section's file,
counts the section again and rebuilds.
