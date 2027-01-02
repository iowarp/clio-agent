# Work with Word documents

`python-docx` creates and edits documents. Styles
and native headings, lists and tables keep the result editable. A template's
section dimensions and existing styles are visible by inspection. Imported
documents may use custom heading and table styles: the actual style objects from
comparable content work where an assumed built-in name may not exist or match.
A new section's heading and content belong together in document order. Page
size, margins and table widths are explicit settings. Assigning paragraph text
replaces its runs; replacing text in individual runs keeps their formatting.
Images, hyperlinks and fields outside the task are part of the person's document;
an existing document recreated from extracted text loses them.

A new report's content comes from the supplied evidence: its reader, purpose,
main conclusion and source limitations, with length set by the material and the
user's intended use. A report needs connected explanation, supported findings
and useful figures or tables where the evidence calls for them. A short sample,
outline or placeholder is not a completed report. Results invented to fill pages
are fabrication.

A well-set report has a coherent heading hierarchy, readable body text around
11–12 points and deliberate paragraph spacing. The title stands alone: the line
under it is the first paragraph, and there is no subtitle, byline, date or
source line beneath the title, and no header or footer. Where the data came from
and what period it covers is a sentence in the text. A subtitle, a header, a
footer or page numbers are added when the user asks for them, and kept when the
document being changed already has them. Figure captions stay with their figures, images keep their
proportions, and source images have enough detail. Quantitative evidence carries
its units and source identifiers. Table headers repeat across pages; isolated
headings and large accidental blank gaps are layout defects. A restrained report
gets its visual quality from typography, alignment and clear evidence rather
than decorative boxes.

`python-docx` does not provide every OOXML feature. Tracked changes, complex
fields, native comments and unsupported objects live in the package XML and
relationships, where `lxml` or `defusedxml` make scoped changes. A successful
library save does not show that revisions or comments survived. A legacy `.doc`,
an `.rtf` or an `.odt` renders to pages, but nothing here turns one into a
`.docx`: an editable version is a new document written from its content, or a
copy the person saves as `.docx` in Word.

# Edit OOXML Word Documents

- Anchored text in `word/document.xml` sits in run/paragraph context. Run boundaries carry styles, fields, links, bookmarks, proofing, and tracked changes; collapsing them loses those.

- A targeted OOXML edit suits a local review change. `python-docx` round-trips only the features its surface covers.

- `<w:ins>`/`<w:del>` are review markup: tracked changes the person asked for. Ordinary edits are clean document content.

- The real `.docx` is the canonical artifact. A PDF is an optional derived rendition, not a substitute.
