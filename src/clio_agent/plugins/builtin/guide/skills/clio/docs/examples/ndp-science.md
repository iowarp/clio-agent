---
title: "Scientific questions for NDP"
description: "Explore scientific investigations with NDP data, follow-up questions, interactive results and downloadable conversations."
source: https://clio.iowarp.ai/docs/examples/ndp-science/
---

# Scientific questions for NDP

Explore scientific investigations with NDP data, follow-up questions, interactive results and downloadable conversations.

Start with a scientific question, then use follow-up questions to explore the
result's coverage, sensitivity and interpretation. CLIO finds relevant NDP
collections, obtains the available data and keeps its analysis alongside the
sources. You do not need to specify tools or intermediate steps.

NDP can discover and provide access to a collection whose original publisher
hosts the files. Alta's citations therefore still point to the University of
Utah's Hive, and Tahoe's to TRPA. Keep both the NDP dataset/resource identities
and the publisher's attribution with your results, so a colleague can trace the
measurements and reproduce the analysis.

<span id="download-the-four-conversations" />

## Download the conversations

Open a conversation on its own page to explore the saved charts, figures and
recorded tool activity. No CLIO account is needed. These are interactive
archives of the actual sessions; opening one does not run the agent, connect
to a private Endpoint or start a stream. The pages are large because the saved
results and native viewer travel with the conversation.

You can also download the same standalone HTML, including its CSS and viewer,
for offline reading in a desktop browser.

| Conversation | Questions | Data | Read | Download |
| --- | --- | --- | --- | --- |
| Alta-Collins snowfall | 3 | NDP-acquired observations | [Open](https://clio.iowarp.ai/conversations/ndp/alta/) | [40 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Alta-snowfall-session-maps-v2.html) |
| Lake Tahoe area and shoreline | 3 | NDP-acquired TRPA geometry | [Open](https://clio.iowarp.ai/conversations/ndp/tahoe/) | [61 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Lake-Tahoe-session-maps-v2.html) |
| Konza Prairie burn observations | 3 | Previously acquired NDP data | [Open](https://clio.iowarp.ai/conversations/ndp/konza/) | [47 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Konza-session-maps-v2.html) |
| Scientific data through an Endpoint | 7 | Discovery, storage and reuse | [Open](https://clio.iowarp.ai/conversations/ndp/endpoint/) | [33 MB HTML](https://github.com/iowarp/clio-agent/releases/download/ndp-scientific-conversations-2026-10-19/Endpoint-workflow-session.html) |

The examples use **Sol 6.1**. Each archive includes the full conversation and
recorded tool activity, including corrections made during the investigation.

## Follow the investigations

Alta, Tahoe and Konza each develop over three questions: establish a result,
examine it more closely, then prepare it for a colleague. The seven-question
Endpoint conversation follows a collection through discovery, authoring,
publication and reuse. Alta and Tahoe start by finding data through NDP; Konza
and the Endpoint example reuse data already acquired through NDP.

### Alta: from a seasonal total to monthly explanations

1. “How unusual was the 2023–24 snowfall total at Alta-Collins compared with the historical winters available through NDP? Show the comparison and explain any coverage limits.”
2. “Was that driven by especially snowy months, or was snowfall elevated throughout the winter? Let me explore the monthly comparison.”
3. “Can a colleague reproduce the seasonal and monthly comparisons outside CLIO? Package the source data, results and methods, and check that a clean extracted copy reruns.”

The measured October–April total was **635.5 inches**, sixth among 18 winters
with complete coverage, including 2023–24. Seven earlier winters lack October
observations. The follow-up found elevated January–March snowfall alongside
below-baseline totals in the other months. The explorer switches between a
matched set of complete winters and all available complete months; those
baselines answer different questions.

![Actual exported Alta conversation results with all 25 seasonal bars, baseline and month controls, monthly comparison charts and a coverage table](plugin-asset://guide/captures/alta-native-results.webp)
*Explore seasonal totals and monthly comparisons, switching between historical baselines. The source measurements and READMEs were acquired through NDP from Hive.*

The analysis package includes the original measurements and READMEs, a portable
standard-library Python script, derived tables, methods and checksums. An
independent clean extraction reproduced all three result CSVs byte-for-byte.
One station and one winter do not establish a climate trend.

### Tahoe: from mapped area to shoreline sensitivity

1. “Can NDP’s Lake Tahoe boundary tell us the lake’s surface area? Make a map and show how you measured it.”
2. “How much does the estimated shoreline length depend on map detail? Show a comparison at several resolutions.”
3. “Can a colleague reproduce both the area and shoreline comparisons outside CLIO? Package the source boundary, results and methods, and check that the files open and the analysis reruns.”

The TRPA polygon acquired through NDP encloses **497.7 km²**. Its original mapped
perimeter is **123.05 km**; simplifying the geometry with a 100-meter tolerance
reduces that to **112.67 km**. The follow-up compares ten settings and matched
shoreline views. That tolerance describes geometric simplification, not survey
accuracy or image resolution.

![Actual native-export image viewer displaying the complete Tahoe equal-area measurement figure, its grid method and original scientific caveats](plugin-asset://guide/captures/tahoe-native-area.webp)
*The lake-area figure explains the measurement method and its limits. Open the conversation to explore the NDP-acquired TRPA boundary and shoreline comparisons.*

The portable package includes the original GeoJSON, provenance, pinned Python
dependencies, both analyses, an offline report and automated checks. An
independent extracted rerun reproduced the numerical results and both images on
the tested Windows host. The source does not establish its survey date, reference
water level or island exclusions. This measures the mapped footprint, not
today's water extent or the basin's wetland/riparian acreage.

### Konza: particles, wind and carbon dioxide

1. “What do NDP's Konza burn observations actually show about particles, wind and CO₂? Give me a colleague-friendly explanation and a figure I can explore, with gaps and sensor limits visible. No dot separators in titles or captions.”
2. “Are the biggest particle episodes also the largest CO₂ episodes, or does the answer depend on the time window? Quantify the comparison without implying that correlation proves a cause.”
3. “Which conclusions are robust, and what additional measurements would most improve the explanation? Leave a concise summary and the key figures for a collaborator.”

This conversation continues from files already downloaded through NDP and
checked derived tables. The analysis uses reductions of the large wind and CO₂
archives, accounting for multiple measurement packets within individual archive
records. Open the conversation to follow the comparison and interpretation; it
does not repeat the initial catalog search or raw-file processing.

The strongest particle and CO₂ episodes overlap only partly. The figure compares
958 paired minute observations and shows how descriptive correlations change
with the chosen time window. Missing observations, quality flags and unverified
clock synchronization limit interpretation. The particle inlet size is not
documented, so these readings do not establish PM2.5, PM10 or AQI. Correlation
does not establish a combustion source or a causal wind effect.

![Agent-produced Konza figure showing paired particle and carbon-dioxide minute observations and correlations across different time windows](plugin-asset://guide/captures/konza-association.webp)
*Compare particle and carbon-dioxide observations across time windows. The association changes with the window; sensor limits and missing observations remain part of the interpretation.*

### From discovery to a reusable Endpoint collection

The [Endpoint conversation](https://clio.iowarp.ai/conversations/ndp/endpoint/) connects through a saved
SSH profile and compares anonymous discovery with the signed-in account's view.
CLIO reads an existing EarthScope station collection, selects metadata epochs
covering its retrieval date, creates an organization, and saves a new private
dataset. The CSV, map and methods note are each read back and checked against
their original byte counts and SHA-256 hashes.

Follow-up questions update the description without replacing the files, submit
a separate public description to the configured NDP test catalog, and reload the
stored CSV into a linked map and table. The public record contains only the
original EarthScope service link; the derived collection remains private.

Of the 312 selected entries, 52 are explicitly
labeled synthetic by the source. The other 260 are not thereby confirmed as
operating physical stations. Epoch dates describe metadata coverage; this
conversation does not test waveform availability or live telemetry. Test-catalog
submission is also distinct from production publication or scientific approval.

### Share the conversation and the reproducible work

The four downloads on this page are **HTML only**, with the viewer assets and
saved results embedded. They include the conversation, recorded tool activity,
loaded skills and captured views. A transcript does not include every original
data file or analysis artifact.

To share reproducible work as well as a conversation, ask CLIO to package the
original data, analysis scripts, dependencies, and methods. The HTML downloads
above do not include the separate Alta and Tahoe analysis packages.

For catalog setup, Endpoint connections, and stream capture limits, see [National Data Platform](docs/data-sources/ndp.md).
