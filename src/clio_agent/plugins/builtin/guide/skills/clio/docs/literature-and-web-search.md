---
title: "Literature and web search"
description: "Search scholarly databases for papers, preprints, citations, and datasets, or search the web and read pages directly from CLIO."
source: https://clio.iowarp.ai/docs/literature-and-web-search/
---

# Literature and web search

Search scholarly databases for papers, preprints, citations, and datasets, or search the web and read pages directly from CLIO.

CLIO searches both scholarly literature databases and the open web out of the box, with no API keys required to start. Ask an ordinary question and the agent picks the right search tool.

## Scholarly literature search

```text
Find three recent papers on lossy compression of scientific data stored in HDF5, with DOIs.
```

| Tool | What it does |
| --- | --- |
| **Search literature** | Queries enabled scholarly sources together, filtering by date, field, preprints, reviews, or datasets. |
| **Look up a work** | Retrieves full metadata, open-access links, references, citations, and preprint-to-journal links from a DOI, arXiv ID, PubMed ID, or OpenAlex ID. |

Every enabled scholarly source is queried together and deduplicated by DOI, arXiv ID, or PubMed ID:

| Source | Coverage | Free allowance |
| --- | --- | --- |
| **OpenAlex** | All disciplines, citations, open-access links | ~100 searches/day per network without a key; free key raises limit 10× |
| **Crossref** | Journal and preprint DOI metadata | Paced, no daily cap |
| **arXiv** | Physics, math, computer science, quantitative fields | 1 request per 3 seconds |
| **ChemRxiv** | Chemistry preprints (via Crossref) | Shares Crossref pacing |
| **Europe PMC** | Life sciences, bioRxiv, medRxiv, open full text | No key needed |
| **OSTI.gov** | U.S. DOE technical reports and papers | No key needed |
| **OpenCitations** | Reference and citation graphs | No key needed |
| **DataCite** | DOIs for datasets and research software | No key needed |
| **Semantic Scholar** | All disciplines | Requires your API key |

When one source is busy or hits its daily allowance, results from the other sources still return and the row notes which source was skipped and why.

![Solid-state electrolyte literature synthesis comparing 13 verified OpenAlex and arXiv papers in 50% split view beside the conversation](plugin-asset://guide/captures/literature-search-50.webp)
*A real OpenAlex and arXiv literature synthesis on LLZO and Li6PS5Cl dendrite suppression in 50% split view, keeping methodological caveats beside the chart.*

![Maximized 100% literature comparison dashboard plotting critical current density and ionic conductivity across 23 configurations from 13 verified papers](plugin-asset://guide/captures/literature-search-100.webp)
*Maximized 100% dashboard comparing 23 configurations across 13 verified papers with explicit cross-study comparability warnings.*

## Web search and reading pages

```text
What changed in the HDF5 2.0 release compared with 1.14?
```

| Tool | What it does |
| --- | --- |
| **Search web** | Searches the web with optional date, domain, or document-type filters. |
| **Read page** | Downloads and reads a public web page or PDF as text. |

Web search uses hosted services in your configured order (**Keenable**, **Exa**, **Firecrawl**, **You.com**, **Parallel**), falling over automatically if one service is busy or out of free quota. **Read page** downloads directly from your computer first and uses a hosted reader only when a public page blocks direct fetch or requires script rendering — never for private/intranet addresses or URLs containing credentials.

![Opened Search web row listing matched web pages with titles, dates, and snippets](plugin-asset://guide/captures/chat-web-results.webp)
*Open any search row to inspect the returned titles, dates, and snippets.*

## Approvals and settings

Because searches send queries off your computer, CLIO asks once before using each new search service (under every confirmation policy, including Bypass checks) and remembers your choice.

Open **Settings → Web search** to reorder web providers, toggle individual literature sources, request a free OpenAlex key, or add your own API keys.

![Settings Web search Literature tab listing OpenAlex, Crossref, arXiv, ChemRxiv, Europe PMC, OSTI.gov, OpenCitations, and DataCite toggles](plugin-asset://guide/captures/settings-literature.webp)
*Enable or disable individual scholarly databases and add optional keys under Settings → Web search.*

## Next steps

- [Deep research](docs/deep-research.md): Run a multi-agent literature review with independent source checking.
- [Marimo notebooks and browser](docs/notebooks-and-browser.md): Open interactive web pages and sites that require sign-in.
