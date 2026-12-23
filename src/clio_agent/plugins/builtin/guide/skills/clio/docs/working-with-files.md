---
title: "Working with files"
description: "Attach, inspect, edit, and export datasets, figures, PDFs, Office documents, and remote object-store files in your CLIO workspace."
source: https://clio.iowarp.ai/docs/working-with-files/
---

# Working with files

Attach, inspect, edit, and export datasets, figures, PDFs, Office documents, and remote object-store files in your CLIO workspace.

Every CLIO conversation runs inside a **workspace** — a folder on disk where your datasets, scripts, figures, and reports live. Open the **Files** tab in the right panel to browse folders, preview outputs, and track where every file came from.

![CLIO 50% split view showing workspace files and a live preview in the Files workbench tab](plugin-asset://guide/captures/working-with-files-50.webp)
*Browse and preview workspace files at 50% split beside the conversation.*

## Attach, reference, or link data

| Method | Best for | How to use |
| --- | --- | --- |
| **Attach to a message** | Small CSVs, PDFs, images, or notes for one question | Drag and drop onto the composer, or click the paperclip button. |
| **Keep in the workspace** | Project data, scripts, notebooks, and outputs | Place files inside the workspace folder and mention them by name or path. |
| **Reference without copying** | Large multi-GB datasets already on local disk or shared storage | Link external folders or catalog entries so CLIO reads them in place without duplicating gigabytes of data. |
| **Connect cloud object storage** | S3-compatible buckets, Zenodo, or remote URLs | Configure a remote source in **Files → Sources** or ask CLIO to inspect a public dataset URL. |

Every imported or downloaded file is recorded in **Files → Sources** with its origin URL or path and content hash so you can always trace which version of a dataset produced a result.

Connected accounts such as Google Drive, GitHub, Globus and NDP are stored in CLIO's credential vault and reused across workspaces. When the work runs on another machine, open **Settings ? Data sources** and choose **Share with a machine?** to send a time-limited copy; see [Sign-ins and other machines](docs/credentials.md).

## Supported scientific and office formats

CLIO reads and produces standard scientific and document formats natively:

- **Tabular & columnar:** CSV, TSV, Excel (`.xlsx`), Parquet, JSON/JSONL, SQLite
- **Scientific arrays & binary:** HDF5 (`.h5`/`.hdf5`), NetCDF (`.nc`), Zarr, FITS, ADIOS2 (on Linux/macOS), NumPy (`.npy`/`.npz`)
- **Documents & slides:** PDF, Word (`.docx`), PowerPoint (`.pptx`), Markdown, LaTeX, HTML
- **Images & vector:** PNG, JPEG, WebP, SVG, TIFF

For example, ask CLIO to audit a dataset before analyzing it:

```text
Inspect measurements.parquet: report missing values, unit inconsistencies,
and outlier rows, then save a clean summary report and a 5-slide deck.
```

## Review, comment, and export

- **Preview in the side panel:** Click any image, PDF, CSV, Markdown file, or HTML report in **Files** to open it beside the conversation.
- **Region and inline comments:** Highlight a passage in Markdown/PDF or draw a region box on a figure or HTML preview to ask CLIO for targeted revisions.
- **Safe edits:** Under **Ask first** or **Workspace edits**, CLIO proposes edits inside your workspace while the [OS sandbox](docs/security-and-sandbox.md) blocks writes outside approved roots.

## Next steps

- [Knowledge bases](docs/knowledge-bases.md): Index a folder of papers and notes for grounded Q&A.
- [National Data Platform (NDP)](docs/data-sources/ndp.md): Search and pull scientific datasets and live streams from NDP.

![CLIO 100% full-width file preview in the workbench](plugin-asset://guide/captures/working-with-files-100.webp)
*Maximize any code, Markdown, CSV, or HDF5 file to 100% width.*
