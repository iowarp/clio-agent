---
title: "National Data Platform"
description: "Search National Data Platform catalogs, connect institutional Endpoints, sample live streams, and publish datasets back from CLIO."
source: https://clio.iowarp.ai/docs/data-sources/ndp/
---

# National Data Platform

Search National Data Platform catalogs, connect institutional Endpoints, sample live streams, and publish datasets back from CLIO.

Search [National Data Platform](https://nationaldataplatform.org/) catalogs, attach published datasets to your workspace, connect an institutional Endpoint over HTTPS or SSH, and sample bounded slices of live streams.

## Key terms

| Term | Meaning |
| --- | --- |
| **Catalog** | Searchable index of dataset descriptions and file locations across institutions. |
| **Organization** | Publisher listed in the catalog (for example `earthscope_consortium`). Filtering by publisher does not change your account permissions. |
| **Dataset** | A collection of scientific measurements, simulation outputs, or analysis results. |
| **Resource** | One file, stream, service, image, or document belonging to a dataset. |
| **Endpoint** | An institution's running data service with its own local catalog, queries, storage, or streams. |

For ordinary file-based data, start in **Datasets** — you do not need to connect an Endpoint just to read a published CSV, NetCDF, or HDF5 resource. Use **Endpoints & streams** when you need an institution's local catalog, API queries, or live streams.

## Search and attach datasets

1. Open **+ → Attach**, then choose **Connect** beside **National Data Platform** (or open **Settings → Data sources**).
2. In **Datasets**, search by title, keyword, or filename, and narrow by **Organization** if needed.
3. Expand a dataset and pick only the resources you want (for example, the data CSV without preview PNGs).
4. Choose **Continue**, then **Link** (read on demand while recording source IDs and content hashes) or **Download** (save a local copy for offline or derived analysis).

![Settings Data sources showing Obsidian, Google Drive, Globus, GitHub, and National Data Platform accounts with remote access grants](plugin-asset://guide/captures/data-sources-100.webp)
*Connect National Data Platform alongside Obsidian, Google Drive, Globus, and GitHub under Settings → Data sources.*

![National Data Platform catalog list showing collapsed dataset entries and organization filters](plugin-asset://guide/captures/catalog-collapsed.webp)
*Browse datasets by keyword or organization, then expand a record to inspect its resources.*

![Expanded Alta-Collins dataset showing its description and selectable CSV measurement resources](plugin-asset://guide/captures/catalog-expanded.webp)
*Select individual resources from a dataset before linking or downloading them into Sources.*

Attached NDP originals are read-only under **Files → Sources**. Derived tables, scripts, and figures stay in your workspace alongside the source receipts.

## Sign in when an Endpoint requires it

Public datasets and public API actions work without an account. For restricted Endpoints or dataset publishing, choose **Sign in to NDP** and complete browser authorization. CLIO saves the connection for reuse across workspaces on the same backend.

## Connect an Endpoint

Open **Endpoints & streams → Connect endpoint**, name the connection, and choose its route:

| Route | What to enter |
| --- | --- |
| **Direct URL** | The service base URL (without `/docs`). |
| **SSH** | A saved SSH profile and the API URL as seen from that host (for example `http://127.0.0.1:PORT` for a loopback-bound service). |

Under **API sign-in**, pick **No NDP sign-in** for public endpoints or **Use my NDP sign-in** when the service requires your NDP token. SSH authentication is separate from API sign-in.

![Endpoint connection form using a saved SSH route, loopback API URL, and separate API sign-in option](plugin-asset://guide/captures/endpoint-ssh.webp)
*Connect an institutional Endpoint directly or over a saved SSH profile.*

Once connected, CLIO shows only the views the service advertises: **Catalog** (Local and Global), **Organizations**, **Services**, **Stations**, **Files**, and **Streams**. Use **Endpoint actions** beside a saved connection to **Edit**, **Hide**, or **Remove** it; removing a connection keeps any files you already captured in **Sources**.

## Live streams and bounded captures

Ask CLIO to inspect a stream, check what historical coverage the service provides, and analyze the observations. You do not need to copy continuation cursors or collect samples by hand.

- **Bounded budgets:** Stream captures default to **30 seconds / 100 SSE events** (maximum **30 seconds, 1,000 events, and 2 MiB**). Control messages count toward the event budget.
- **Resuming cleanly:** CLIO saves each capture's continuation checkpoint in **Sources** along with timestamps, byte count, SHA-256 hash, and stop reason, so a follow-up request continues from the saved position.
- **Live vs. replay:** Closing CLIO's reader stops local reading without stopping a separate remote producer. Always check measurement timestamps before treating a replayed CSV or rolling buffer as live data.

![Endpoint stream capture with saved continuation checkpoint and Capture next records control](plugin-asset://guide/captures/endpoint-stream-capture.webp)
*Each bounded capture saves the observations and its continuation checkpoint in Sources.*

![Exported map of 161 USGS earthquake event estimates with selected rows highlighted](plugin-asset://guide/captures/stream-earthquake-map.webp)
*Explore captured stream events on a linked map and table; saved views remain inspectable offline.*

## Ask the agent and publish results

Choose the **NDP** agent (or add the `ndp` plugin) so CLIO can search the catalog, query connected Endpoints, and register new datasets:

```text
How did the 2023–24 snow-to-liquid ratio at Alta-Collins compare with the
available historical record? Show what the observations support and note
any gaps in coverage.
```

To publish derived outputs back to an institutional Endpoint:

```text
Take these three selected artifacts and create a private dataset titled
"Lake survey results" in our group's organization on our NDP Endpoint,
keeping their original filenames.
```

CLIO checks your target organization, uploads or verifies hosted resource locations, creates the dataset record, and reads it back to confirm byte counts and hashes. New datasets default to private visibility unless you ask to make them public.

## Next steps

- [NDP scientific investigations](docs/examples/ndp-science.md): Four real studies across snowpack, shoreline geometry, wildfire smoke, and Endpoint publishing.
- [Files and Office documents](docs/working-with-files.md): How linked and downloaded sources work in your workspace.
