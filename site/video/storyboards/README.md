# Storyboards

One for each film the site needs. 1 to 4 are also modules that `run.mjs` runs; they were tried against the app with a scripted model, so the buttons they press are there, and what a real model answers was not. 5 to 8 are to be filmed the same way and have no module yet. The times are a guide: choose the speed so that no wait is longer than the seconds given, and write the factor you used into the caption.

How a film is made, and the standard, are in [the README above](../README.md).

## Inputs

| File | Where it is from |
|---|---|
| `inputs/mauna-loa/co2_mm_mlo.csv` | [Monthly mean CO2 at Mauna Loa](https://gml.noaa.gov/webdata/ccgg/trends/co2/co2_mm_mlo.csv), NOAA Global Monitoring Laboratory, file of 16 December 2026. "These data are made freely available to the public and the scientific community", and NOAA asks to be cited. Values to April 1974 are from the Scripps Institution of Oceanography |
| `inputs/mauna-loa/co2_measurements.pdf` | [How we measure background CO2 levels on Mauna Loa](https://gml.noaa.gov/ccgg/about/co2_measurements.pdf), Pieter Tans and Kirk Thoning, NOAA. A work of the United States government |
| `atlantic-hurricanes-noaa.csv`, `bike-stations.csv` | `site/public/datasets/`. The second is fictional |

## What is true (to check the results)

`co2_mm_mlo.csv`, 825 months, March 1958 (315.71 ppm) to November 2026 (429.18 ppm). Annual means from the column `average`:

| Years | From | To | Rise per year |
|---|---|---|---|
| 1960 to 1970 | 316.91 | 325.68 | 0.88 ppm |
| 1970 to 1980 | 325.68 | 338.76 | 1.31 |
| 1980 to 1990 | 338.76 | 354.45 | 1.57 |
| 1990 to 2000 | 354.45 | 369.71 | 1.53 |
| 2000 to 2010 | 369.71 | 390.10 | 2.04 |
| 2010 to 2020 | 390.10 | 414.21 | 2.41 |
| 2020 to 2025 | 414.21 | 427.35 | 2.63 |

Traps a good answer meets: `-9.99` and `-0.99` mean "no value"; 1958 and 2026 are not whole years; December 2022 to 4 July 2023 was measured on Maunakea after the eruption; values to April 1974 are from Scripps.

---

## 1. A Word report from data: `docs-word-report` (45 to 55 s)

**Workspace** "Mauna Loa", folder with `co2_mm_mlo.csv` only. New conversation, workbench closed.

**Typed:**

> Write a two-page Word report from co2_mm_mlo.csv for our group meeting: how fast has CO2 at Mauna Loa risen in each decade since 1960? Include a chart and a table.

| Film | On screen | Done |
|---|---|---|
| 0 to 9 s | The composer alone, "What should we investigate?" | Point at the composer, type, rest 0.7 s, **Send** |
| 9 to 14 s | The request on top, the first rows of work | **Show the workbench**, **Files**, click `co2_mm_mlo.csv`, **Source**. The table view shows one column, since the file starts with lines of text. Scroll to the header and the first numbers, rest 2 s |
| 14 to 27 s | Left: the rows as CLIO reads the file, computes and writes. Right: the file | Nothing. `waiting(8)` or more, at most 13 s |
| 27 to 31 s | The answer, with the file's card under it | Point at the card, rest, click **Open …docx** |
| 31 to 41 s | The report beside the conversation, page 1: title, chart, first finding. **Read document** is on | Rest 3 s, scroll slowly to the table and page 2 |
| 41 to 47 s | The table and the limits the report states | Point at the row of the last decade, rest 2 s |
| 47 to 51 s | The toolbar | Point at **Download**, click: the original `.docx` is saved |

If CLIO opens the report itself ("Opened … for you"), do not click the card: point at the tab.

**Captions**
1. A person asks for a two-page Word report from NOAA's CO2 record at Mauna Loa.
2. The data: one row a month since 1958.
3. CLIO reads the file, works out the yearly rise and writes the report. Waiting is played 8 times faster; the clock shows the real time.
4. The report opens beside the conversation.
5. A chart, a table by decade, and what the data cannot say.
6. Download saves the Word file, to edit as usual.

**Publish only if** the seven rates agree with the table above to 0.1 ppm, the chart's axis has its unit, the document has two pages, and it opens in Word.

## 2. A slide deck from the same data: `docs-slide-deck` (45 to 55 s)

**Workspace** the same folder, new conversation. Remove the report of film 1 first, so the deck is made from the data.

**Typed:**

> Make a five-slide PowerPoint from co2_mm_mlo.csv for a ten-minute talk to students: what the record shows, how the yearly rise has changed, and what the data leaves out.

| Film | On screen | Done |
|---|---|---|
| 0 to 9 s | The composer | Type, **Send** |
| 9 to 22 s | The work | `waiting(8)` or more, at most 13 s. Open **Files** once, so that the new file is seen to appear |
| 22 to 26 s | The answer and the card of the `.pptx` | Open it from the card |
| 26 to 44 s | The slides one below the other, `1 / 5` in the toolbar | Scroll one slide at a time, 3 s each. Rest 4 s on the chart |
| 44 to 50 s | The last slide | **Maximize canvas**, rest 2 s, and back |

**Captions**
1. The same data, another reader: five slides for students.
2. CLIO chooses what goes on each slide and draws the chart. Waiting is played 8 times faster.
3. The deck opens as its slides, beside the conversation.
4. One point a slide. The chart is part of the PowerPoint file.
5. What the record leaves out has a slide of its own.

**Publish only if** there are five slides, no text runs out of its box, and the numbers agree. Say "part of the PowerPoint file" only if the chart is a native one: click it in PowerPoint to find out. If it is a picture, drop that half of the line.

## 3. Revise by comment: `docs-comment-revision` (40 to 50 s)

**Start** in the conversation of film 1 (`--conversation`), its report open beside it, page 1. Read the sentence and the chart's place off the report and give them: `--set sentence="…" --set chart=840,370,1260,560` (left, top, right, bottom in the window).

**Done instead of a prompt:** two comments.
- S1, **Text**, on the sentence that gives the last decade's rise: "Say here how this compares with the 1960s."
- S2, **Region**, a box over the chart: "Mark where the eruption moved the measurements to Maunakea."

| Film | On screen | Done |
|---|---|---|
| 0 to 4 s | Report beside the conversation | Point at **Comments** in the toolbar, click. The controls open at the lower right: **Select**, **Mark: Text** |
| 4 to 13 s | | Drag over the sentence. The box S1 opens with the quoted words. Type, **Done** |
| 13 to 23 s | | **Mark**, choose **Region**, drag over the chart. Type in the box S2, **Done** |
| 23 to 26 s | The button says **Send 2 comments** | Click it. "2 comments sent to the agent." |
| 26 to 36 s | Left: the message with both comments and "Page 1 with S1, S2 drawn on it". CLIO works | `waiting(8)` or more, at most 10 s |
| 36 to 46 s | The new version in the viewer | Rest 3 s on the changed sentence, 3 s on the marked chart. Then **Comments**, **Earlier threads**: each comment with CLIO's answer |

**Captions**
1. Comment on the part you mean. Select a sentence and say what to change.
2. Or draw a box over the chart.
3. Both go to CLIO together, with the words and a picture of the page.
4. CLIO changes the Word file. Waiting is played 8 times faster.
5. The new version: the sentence and the chart are changed, the rest is as it was.
6. Each comment keeps its answer and the version it made.

**Check first, off camera:** whether the open tab takes the new version by itself or needs a click on the new card. Film what happens and write line 5 from it. **Publish only if** the rest of the document did not change (compare the two `.docx`) and the mark is at December 2022.

## 4. Read a PDF: `docs-read-pdf` (35 to 45 s)

**Workspace** "Mauna Loa", add `co2_measurements.pdf` (NOAA, 8 pages). New conversation, the workbench open with the PDF on page 1.

**Typed:**

> In co2_measurements.pdf, how much of a year's data is thrown out as not background air, and which rule removes the most? Show me where it says so.

**True answer:** in 2014, 3323 of 8760 hours (37.9 %) kept no flag. The flag U, hours likely affected by plants lower on the island (11 am to 7 pm), is the largest: 2680 hours (30.6 %). Table 1, page 4. The question has a catch: page 5 says "No data are thrown away": the hours are flagged and not used for the background values, and a good answer says so.

| Film | On screen | Done |
|---|---|---|
| 0 to 4 s | The PDF, `1 / 8` | Scroll a little, so it is seen to be a long text |
| 4 to 13 s | The composer, the PDF still beside it | Type, **Send** |
| 13 to 20 s | CLIO reads | `waiting(4)`, at most 7 s |
| 20 to 30 s | The answer with the numbers and the page | Rest 4 s, pointer under the percentage. Click the page reference if the answer has one; else scroll the PDF to page 4 |
| 30 to 38 s | Table 1 beside the answer | Point at the row U, then "No flag". Zoom in once (**Zoom in**) |

**Captions**
1. An eight-page description of how CO2 is measured on Mauna Loa.
2. A question about it, in plain words.
3. CLIO reads the pages. Waiting is played 4 times faster.
4. The answer gives the numbers and says where they stand.
5. Table 1 on page 4, beside the answer: check it yourself.

---

# Films to make again: the page shows the old interface

## 5. `clio-select-reference` on `widgets/interaction` (25 to 30 s)

Input `atlantic-hurricanes-noaa.csv`. Before filming, in the same conversation: "Map Hurricane Dorian near the Bahamas from 29 August to 4 September 2019, coloured by wind speed." Start with the map in the conversation, workbench closed.

1. Point at **Box select map points**, click, drag a box over the Bahamas (normal speed, about 2 s).
2. Point at **Reference this**, click. The selection is on the composer.
3. Type "When were the winds strongest here?", **Send**. `waiting(4)`, at most 6 s.
4. Rest 4 s on the answer. True: 160 kt at 16:40 and 18:00 UTC on 1 September 2019.

Captions: Select observations on the map. / Reference this puts them on your next question. / CLIO answers from the selected records: 160 kt, twice on 1 September.

## 6. `clio-region-figure` on `widgets/interaction` (40 to 45 s)

Same conversation and map, a new take. The old clip needed a second request to correct its coastline; film the first answer and use it only if the geography is right.

1. **Capture labelled regions**, drag a box over the northern Bahamas. In the box S1 type "A close-up of this, with the coastline and the times of both peaks", **Done**, then **Add 1 mark to message**.
2. Type "Make this as a PNG for a slide.", **Send**. `waiting(8)`, at most 12 s.
3. The figure is in the answer. **Full screen**, rest 4 s, close.

Captions: Draw a box over the part you mean and say what you want. / The marked picture goes with your message. / CLIO draws the figure. Waiting is played 8 times faster. / The close-up, with both peak times.

The page already names the present buttons (**Capture labelled regions**, **Add 1 mark to message**).

## 7. `docs-dashboard-html` on `dashboards` (20 to 25 s)

Input `bike-stations.csv`, with the request the page gives under "Build a report from a file". Start with the finished dashboard open beside the conversation.

1. **Download options**, the arrow beside **Download**, then the row for **HTML dashboard (all tabs and data)**. The file is saved.
2. Turn the network off, open the saved file in a browser tab, rest 2 s.
3. Click Fernhill on the map: the charts and the table follow. Rest 3 s.

Captions: Export the dashboard as one HTML file. / Open it anywhere, here without a network. / Selecting Fernhill still reaches the charts and the table.

The place of the HTML choice is read from the app's code (`file-viewer-take.tsx`, `dashboard-view.tsx`); nobody opened a dashboard for this storyboard. Look before filming.

## 8. `docs-session-export.mp4` of the app's widget gallery (15 to 20 s)

Not in `site/`: gact-tui `web/tests/fixtures/docs-media/docs-session-export.mp4`, which `web/src/lib/gallery-repository.ts` serves to the live Video and Carousel examples on `docs/widgets/video` and `docs/widgets/carousel`. It shows the old interface.

1. In the finished conversation of film 1: **Conversation menu**, **Export session**, the readable HTML.
2. Open the saved file, scroll to the report.

Captions: Export the conversation from its menu. / One file a colleague can read without CLIO.

Replace the file under the same name, set `size_bytes` beside it, and move the gact-tui pin in `.github/workflows/pages.yml`, or the site keeps the old one.

The home page's `cap-*` and `one-composable-agent` clips are drawn animations, not films of the app, and the page says so.
