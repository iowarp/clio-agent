---
title: "Knowledge bases"
description: "Index project papers, protocols, lab notes, and manuals into a searchable workspace knowledge base for grounded answers with citations."
source: https://clio.iowarp.ai/docs/knowledge-bases/
---

# Knowledge bases

Index project papers, protocols, lab notes, and manuals into a searchable workspace knowledge base for grounded answers with citations.

A **knowledge base** turns a folder of PDFs, Markdown notes, protocols, or technical manuals into a searchable collection that CLIO queries alongside your live workspace files.

![A structured Markdown and BibTeX literature vault open in 50% split view beside the conversation, showing wiki links and verified DOIs](plugin-asset://guide/captures/knowledge-vault-50.webp)
*A Markdown + BibTeX literature vault (`index.md`, wiki links, and verified DOIs) rendered beside the conversation.*

![The Markdown knowledge vault maximized to 100% width with document metadata, cross-linked notes, and citation keys](plugin-asset://guide/captures/knowledge-vault-100.webp)
*Maximized 100% view of the linked literature vault for reading full notes and navigating cross-references.*

## When to use a knowledge base

- **Group literature & protocols:** Keep 50–500 PDFs, instrument manuals, and lab SOPs indexed so CLIO can cite exact sections without re-reading every file from scratch on each turn.
- **Long-running studies:** Index meeting notes, prior reports, and experiment logs alongside your datasets.
- **Shared reference packs:** Point multiple conversations in the same workspace at one curated folder.

## Set up and query a knowledge base

1. Open the **Files** tab in the right panel and choose **Sources** (or **Knowledge**).
2. Add a local folder of PDFs, Markdown, text, or HTML documents and choose **Index**.
3. Ask a question in the conversation — CLIO retrieves the matching passages and cites the source document and page/section in its answer.

```text
Using our lab protocols folder, what annealing temperature and hold time did we
use for the 2025 nickel-oxide films, and which document specifies it?
```

## Keeping the index current

- **Incremental updates:** When you add or revise notes in the indexed folder, re-index to pick up only changed files.
- **Grounded citations:** Every retrieved excerpt keeps its file path and section anchor so you can open the source document directly in the side panel to verify a number or quote.

## Next steps

- [Working with files](docs/working-with-files.md): Attach, preview, and organize workspace datasets and documents.
- [Memory across sessions](docs/memory.md): Remember preferences and search past conversations.
