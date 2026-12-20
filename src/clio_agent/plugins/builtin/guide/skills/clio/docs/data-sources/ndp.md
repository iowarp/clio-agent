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

![CLIO 50% split view querying the National Data Platform catalog and inspecting dataset metadata](plugin-asset://guide/captures/ndp-50.webp)
*Discovering National Data Platform datasets and previewing results in the workbench.*

![CLIO 100% full-width workbench view of the National Data Platform dataset summary and access endpoints](plugin-asset://guide/captures/ndp-100.webp)
*Full-width view of discovered NDP catalog records and endpoints.*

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

Once connected, CLIO shows only the views the service advertises: **Catalog** (Local and Global), **Organizations**, **Services**, **Stations**, **Files**, and **Streams**. Use **Endpoint actions** beside a saved connection to **Edit**, **Hide**, or **Remove** it; removing a connection keeps any files you already captured in **Sources**.

## Live streams and bounded captures

Ask CLIO to inspect a stream, check what historical coverage the service provides, and analyze the observations. You do not need to copy continuation cursors or collect samples by hand.

- **Bounded budgets:** Stream captures default to **30 seconds / 100 SSE events** (maximum **30 seconds, 1,000 events, and 2 MiB**). Control messages count toward the event budget.
- **Resuming cleanly:** CLIO saves each capture's continuation checkpoint in **Sources** along with timestamps, byte count, SHA-256 hash, and stop reason, so a follow-up request continues from the saved position.
- **Live vs. replay:** Closing CLIO's reader stops local reading without stopping a separate remote producer. Always check measurement timestamps before treating a replayed CSV or rolling buffer as live data.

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

## Worked scientific investigations

Explore complete, downloadable standalone HTML archives of real NDP sessions (no CLIO account needed; each opens with its saved charts, figures, and recorded tool activity):

| Investigation | Questions | Data | Read | Download |
| --- | --- | --- | --- | --- |
| Alta-Collins snowfall (2023–24 vs historical winters) | 3 | NDP-acquired Hive observations | [Open](https://clio.iowarp.ai/conversations/ndp/alta/) | [40 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Alta-snowfall-session-maps-v2.html) |
| Lake Tahoe surface area & shoreline resolution | 3 | NDP-acquired TRPA geometry | [Open](https://clio.iowarp.ai/conversations/ndp/tahoe/) | [61 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Lake-Tahoe-session-maps-v2.html) |
| Konza Prairie burn observations | 3 | Previously acquired NDP data | [Open](https://clio.iowarp.ai/conversations/ndp/konza/) | [47 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Konza-session-maps-v2.html) |
| Endpoint discovery, storage, and reuse | 7 | Institutional Endpoint workflow | [Open](https://clio.iowarp.ai/conversations/ndp/endpoint/) | [33 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Endpoint-workflow-session.html) |

You can also run an interactive station-selection query against public EarthScope GNSS data directly from a session:

```text
Find the five EarthScope GNSS stations nearest Palm Springs, California,
show them on a map, and wait for me to choose one. Then plot the east,
north, and up position time series for the station I pick.
```

## Next steps

- [Files and Office documents](docs/working-with-files.md): How linked and downloaded sources work in your workspace.
- [Ocean and weather](docs/ocean-and-weather.md): Query atmospheric, oceanographic, and climate datasets.
