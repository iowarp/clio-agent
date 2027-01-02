# Work with presentations

A new deck's slides follow from its intended narrative: what each slide needs the
reader to understand. Native text, charts and tables stay editable; images suit
actual image content, and a whole slide flattened into a picture is no longer
editable. Explicit slide dimensions and font choices, and shared layout
constants, keep slides consistent. A PowerPoint object's declared bounds do not
prove that its text fits; wrapping depends on the renderer and installed fonts.

A new presentation's substance and slide count follow from its audience,
occasion and the supplied evidence. An outline, two-slide sample or empty
placeholder deck does not complete a request for a meeting presentation. Strong
slides have a distinct purpose, a clear title and the actual evidence as the
visual focus: a legible figure, comparison, table or explanation. Source
identifiers, units and caveats belong with findings; speaker notes hold
supporting references and presenter context.

A consistent type and colour system, generous margins and varied compositions
suited to the content read well. Around 30–36 point titles and 18–24 point body
text are useful starting sizes for a widescreen meeting deck. A few readable
points and a meaningful visual communicate more than dense paragraphs or repeated
default bullet layouts. Generic slogans, blank slides and filler added merely to
reach a slide count weaken a deck. The slide overviews show weak composition as
well as clipping or overlap.

In `python-pptx`, a small edit to the relevant text runs keeps their formatting;
assigning `shape.text` or `paragraph.text` rebuilds the runs and can discard
their font, size and colour. Unsupported objects need scoped OOXML edits or a
preservation-aware tool. Reopening the generated file shows its slide count,
content, notes and objects.

Slide order, notes, hyperlinks, charts and other objects outside the requested
edit are part of the person's deck.

# Edit OOXML Presentations

- `python-pptx` handles new decks and the edits it supports. Targeted slide XML edits keep an existing sophisticated deck's unsupported features, which a library save can drop.

- Theme-based formatting, placeholder bindings, crop/fill settings, alt text, notes, and relationship IDs are part of the deck. Editable charts or diagrams flattened into images are no longer editable.

- The real `.pptx` is canonical. PDF previews are derived and may not show animations or transitions.
