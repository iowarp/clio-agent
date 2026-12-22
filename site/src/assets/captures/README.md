# Current product captures

## Task walkthrough controls

The `docs-*` images accompany the task guides for comparison, refinement,
dashboard exports, and session exports. They show real development controls and
actual downloaded results using fictional bike counts. Comparison and refinement
stills are decoded from genuine Codex/Luna recordings. The complete shoot,
accepted and rejected takes, output files, captions, and review evidence are
documented in `site/video/edits/docs-20261010/README.md` and archived under
`D:/Libraries/Videos/clio_recordings/2026-10-10-docs-task-walkthroughs/`.

## Report overview and lineage

These light-mode browser captures show the release UI (gact-tui develop
`96dbbd2e1`) on 11 November 2026, at one device pixel per CSS pixel, with the
artifact canvas maximized. They are original product screenshots, without painted
controls, composited responses or private research data. The 10 October set showed
the earlier Observability canvas; the seed data and relationships are unchanged.

The fictional bike-station walkthrough is authored through the real
`create_artifact`, transform-recording and dashboard-publication tools. It is
not a model run. The source table branches into computed balance, availability
and capacity tables, then joins in the findings report. Only declared
relationships appear in Lineage.

| File | Viewport | What to inspect |
| --- | --- | --- |
| `current-dashboard.png` | 1440 x 1280 | Complete charts, map, legends and five-station table. |
| `current-data.png` | 1120 x 420 | All six registered files in Artifacts, including the source table. |
| `current-lineage.png` | 1120 x 420 | All nine nodes and ten relationships, with no clipped branch. |
| `current-report.png` | 1120 x 520 | The finding, its limits, and the three evidence tables. |

`capture-manifest.json` records source revisions and SHA-256 checksums. The
10 October originals and browser review screenshots are archived under
`D:/Libraries/Videos/clio_recordings/2026-10-10-website-showcase/`. Astro creates
responsive WebP derivatives; clicking a homepage image exposes its full-size
version.

Reproduce with `site/video/serve-website-showcase.py` in a new empty state
directory, then `site/video/review-current-showcase.mjs`. Both refuse private
session imports. The service bounds its private core to 64 MB and shuts it down
through `POST /review/close`; remove disposable state after review.

The separate Gantt/Timeline acceptance images use an explicitly labelled
fictional test fixture with four child agents and twelve tool calls. They test
the production React components, including duration geometry, agent filters,
keyboard activation and resize behavior. They are not website session captures
or evidence of fresh inference. The fixture lives only under the UI test tree.
## Memory recall — 10 October 2026

`docs-memory-search.png` is an original browser detail capture at two device
pixels per CSS pixel (1792 × 782), of the production
Memory settings UI searching retained fictional station conversations. It shows
the controls and the first of four matches. The matching Open link was followed
to the recorded message. No OPAL content, fabricated UI or new model inference
is included. The summary JSON under `public/examples/` is the actual read-only
tool result from that same retained session.

Raw contextual and detail screenshots, source responses and capture code are
archived under `D:/Libraries/Videos/clio_recordings/2026-10-10-docs-memory-evidence/`.

## Questions, operations, and injections — 12 October 2026

Four new light-mode detail captures accompany the end-user work guides:

| File | Source and meaning |
| --- | --- |
| `docs-question-choice.png` | A real native question from the retained public `question-04` qualification, replayed with the current production question response component. No answer is submitted. |
| `docs-question-visual-controls.png` | The actual website Choice Picker gallery, with Region selected through its control. An illustrative gallery view, not a pending agent question. |
| `docs-tool-call.png` | The actual recorded shell command, result, timing, and presentation from `docs-final-transcript.json`, replayed with the current compact tool component. The recorded successful result maps to the production `succeeded` state. |
| `docs-injection-detail.png` | The actual `loop_wake` text from that same transcript, expanded in the current production injection component. |

These are unmodified browser detail captures at 1.5 device pixels per CSS pixel.
The component replays preserve the recorded prompts, options, instructions,
commands, and results. They do not launch a model, rerun a command, or create a
fresh unanswered question. Capture provenance remains in this README and the
manifests; website captions explain the depicted controls and actions. The guides
also reuse the existing Evidence, conversation-family Gantt,
and Work captures with their recorded provenance.

Originals, selected source records, display projections, rejected framing,
browser review, and authoring notes are retained at
`D:/Libraries/Videos/clio_recordings/2026-10-12-user-work-guides/`.
`user-work-guides-manifest.json` records file checksums and source identity.
The initial guides were merged into develop in PR #1724. The gallery screenshot
is illustrative and is not visual-question submission evidence.

## Work guides visual expansion — 12 October 2026

Sixteen additional images replace the sparse arrangement in the four work
guides. Each page now introduces its subject visually before the reference
tables. `work-guides-visual-expansion-manifest.json` records the exact assets,
dimensions, checksums, source revisions and framing crops.

The native confirmation, text response, full visual question, open-question list,
todos, compact Work, Evidence inventory and report preview come from a new
isolated fictional bike-station documentation workspace. Real production tools
created its artifacts, chart surface, three durable async questions and five
todos. The real UI controls were opened, expanded and filled. No answer was
submitted and no model inference was started.

The command, wait and injection images replay retained public-example records in
the production components at UI commit `3d3ce9b2`. The unbounded wait uses the
actual `timeout_s: null` input and collected subagent result from
`delegation-acceptance-corrected/parent-transcript.json`. The loop wake and shell
operation are from the same turn in `long-horizon/docs-final-transcript.json`.
The goal judgment is shown separately. No source instruction or result text was
invented. These are still walkthroughs, not recordings of a new agent run.

Original browser captures, contextual frames, source excerpts, tool display
projections, authoring code, crop specifications and review evidence are under
`D:/Libraries/Videos/clio_recordings/2026-10-12-work-guides-visual-expansion/`.
Rejected edge crops and redundant frames remain in that archive; only the
manifest's selected images are installed in the site. The complete visual
question replaces the thin Choice Picker strip in the guide. A submitted
structured-answer-and-resumption video is still outside this capture's evidence.

## Child tab navigation (2026-10-13)

docs-child-tab.png is an untouched full WorkspacePage browser capture against the test-only HTTP fixture. Ordinary activation opens the child in the workspace tab system; Shift-click and Shift+Enter select the central conversation. No live agent/model run is represented. Source captures, geometry receipts and authoring evidence: D:/Libraries/Videos/clio_recordings/2026-10-13-child-tab-navigation/.



## Obsidian vault setup — 13 October 2026

The knowledge-source guide adds four production-browser captures: creating a
new vault, attaching an existing Markdown folder, the Obsidian row in Data
sources, and the installed official Sync client ready for sign-in. They use
light mode at two device pixels per CSS pixel, with fictional names and notes.
CLIO created the new vault through its actual connection form; the folder
picker attached a normal Markdown folder read only without adding `.obsidian`.
No remote Sync account was used in these captures.

The four graph, file-list, and tool images retain the fictional notebook captures
from 11 October. The tool image is that recorded actual Codex/Luna turn, not a
new model run. `knowledge-source-manifest.json` records all eight image hashes,
source revisions, and the unchanged example ZIP. Originals, conversion code,
rendered-page review, and verification receipts are archived under
`D:/Libraries/Videos/clio_recordings/2026-10-13-obsidian-managed-vaults/`.
The personal-vault acceptance capture and file manifests remain private and are
excluded from the website and public capture archive.

## Knowledge source actions and provider information — 13 October 2026

The Settings, new-vault, existing-folder, and Sync captures were refreshed after
adding explicit New vault and Connect actions. A fifth capture shows the shared
provider info icon, with the knowledge graph explained before the optional
Obsidian app and paid Sync service. The other four fictional notebook captures
remain unchanged. The current manifest records nine image hashes.

Live checks used Settings to create an empty vault and connect a fictional
Markdown folder read only, then opened their source-named graph tabs. Provider
info was checked on hover, keyboard focus, and touch; Settings and the connection
flow were reviewed at 390px. The final media comes from the production build,
with untouched originals and checks archived at
`D:/Libraries/Videos/clio_recordings/2026-10-13-knowledge-source-actions/`.
Authenticated remote Sync was not exercised. No personal vault data appears.

## Plugins, flows, hooks and MCP services — 22 October 2026

Light-mode browser captures at 1440 x 900, one device pixel per CSS pixel, of
the development UI against a live CLIO backend in a cloud session, using the
`claude_code` provider with `claude-haiku-5-5`. Every conversation is a real
model run; none is painted or composited.

| File | What it shows |
| --- | --- |
| `docs-flow-council.png` | A completed `council` run (three members, one synthesis). |
| `docs-flow-workflow.png` | A completed workflow whose critic editor added `verify_stripe_default`. |
| `docs-agent-plugins.png` | The Agent panel of a conversation that added `wtf-p/wtfp`. |
| `docs-plugins-marketplaces.png` | Installed marketplaces, including `wtf-p` from GitHub. |
| `docs-plugin-command.png` | WTF-P's `/new-paper` running as a turn and starting its interview. |
| `docs-answer-hook.png` | An `Answer` hook's revision, note and passed check under an answer. |
| `docs-mcp-saved.png` | Settings, MCP tools, with `colab-mcp` saved under Your MCP services. |

Reproduce with `bash scripts/cloud/stack.sh start` and
`node scripts/cloud/ui_check.mjs --steps <file>`, setting `localStorage.theme`
to `light` before each page loads.

## Long-term memory — 23 October 2026

The `docs-memory-*` images other than `docs-memory-search.png` are light-mode browser captures at two device pixels per CSS pixel (1200 × 820 viewport) of the production memory page and conversations, from the live verification run recorded in `docs/design/sdk/memory-ledger.md` (`claude_code` provider, conversations on `claude-haiku-5-5`, background memory on `claude-sonnet-5-5`). The conversations are real model runs; the memory they show was written by those runs, by edits on the memory page and by imports in the same run. Nothing is painted or composited. Reproduce with `scripts/cloud/capture_memory_docs.mjs` against `bash scripts/cloud/stack.sh start`.

| File | What to inspect |
| --- | --- |
| `docs-memory-documents.png` | What is remembered: account documents by category, then a workspace's own |
| `docs-memory-inbox.png` | One imported proposal waiting for review, with its marker and evidence |
| `docs-memory-document.png` | The preferences document: facts, source icons (person, wrench), replaced values |
| `docs-memory-history.png` | A document's history with a diff and Restore |
| `docs-memory-popover.png` | An answer that used a remembered preference, with its memory popover |
| `docs-memory-notice.png` | A memory write in a conversation, expanded: the fact it saved and Edit in memory |
| `docs-memory-off.png` | Memory off in the composer for a new conversation |

## Browser panel

`docs-browser-panel.png` (1440 x 900, dark mode) is an untouched screenshot of a real
development session on 4 November 2026: CLIO read the test fixture site's dataset table,
and the link in its answer opened the page in the side panel's Browser tab. The browser
was the installed-browser channel (`browser.channel: chrome`); the panel looks the same
with CLIO's own browser. The table is synthetic test data.

The `docs-permissions-*` images are light-mode browser captures at two device pixels per
CSS pixel (1200 × 820 viewport) of a real model run on 6 November 2026: in a fictional
`bike-counts` workspace the agent was asked, with a tool-directed prompt, to copy
`counts.csv` to `/home/user/Reports` without declaring the folder, so the sandbox blocked
it. They show the folder access request the block raised, the notice on the message, the
dialog its Allow button opens, and the folders listed in Observability after allowing.
Nothing is painted or composited. Reproduce with `scripts/cloud/capture_permission_docs.mjs`
against `bash scripts/cloud/stack.sh start`, with the workspace folder inside
`CLIO_ALLOWED_ROOTS` and the outside folder not.

## Comments and papers

Real development sessions on the cloud stack (`claude_code` provider, workspace
`p0-figures`), 5 November 2026, at 1440 x 900 with the canvas maximized, or 390 x 844
with touch input for the phone captures. The burst-buffer reports, figures and papers
were written in those sessions from plain requests, from a fictional modelled throughput
table; they are not measurements. The full record is in
`docs/design/comments-ledger.md` and `docs/design/latex-and-comments-ledger.md`.

| File | What it shows |
| --- | --- |
| `comments/comment-markdown-text-editor.png` | A text comment on a Markdown report, with the controls at the lower right. |
| `comments/comment-pdf-three-marks.png` | Two text marks and a region on one PDF page, listed together. |
| `comments/comment-text-on-markdown-sent.png` | The sent comment in the conversation. |
| `comments/comment-human-note.png` | A comment kept as a note (Send to agent off). |
| `comments/comment-browser-element-editor.png` | An element picked on a web page in the browser. |
| `comments/comment-a2ui-map-region.png` | A region over three locations on a map in the conversation. |
| `comments/comment-phone-touch-region-editor.png` | A region drawn by touch at phone width. |
| `papers/paper-card-in-reply.png` | The paper's card at the end of CLIO's answer (`sess_b41dc2e302b5`). |
| `papers/paper-opened.png` | The paper opened full width: outline, source and PDF. |
| `papers/paper-outline-to-pdf.png` | Background chosen in the outline, outlined on the PDF. |
| `papers/latex-workspace-source-to-pdf.png` | A source line outlined on the PDF (the IEEE sample paper, `sess_3ac39589848e`). |
| `papers/latex-paper-pdf-only.png` | The PDF-only view. |
| `papers/latex-workspace-problems.png` | The build's problems listed (font substitutions). |
| `papers/paper-venue-checks.png` | An ACM double-blind paper's venue checks: the author's name found at `sections/body.tex` line 2 (`sess_9ccb9f12c1bb`). |
| `papers/paper-comment-on-pdf.png` | A comment on a phrase of the PDF. |
| `papers/paper-marks-on-both-panes.png` | Two text marks drawn where they were made: S1 on a source line, S2 on a PDF phrase. |
| `papers/paper-threads-on-v2.png` | The two comment threads after CLIO's edit and version 2: one moved, one outdated, each with CLIO's reply. |
| `papers/paper-lineage.png` | The paper's lineage: each source file, the build and the paper. |
| `papers/latex-workspace-phone.png` | The paper at phone width, with Source, PDF and Outline tabs. |

## Commands and @ mentions

Captured on 6 November 2026 from the development UI against a live CLIO with the
marketplace's `testing/` fixtures (`commands-fixture`, `commands-clash`,
`prompts-fixture`), at one device pixel per CSS pixel, in dark mode, with the sidebar
collapsed where the composer is the subject. Sessions and checks are recorded in
`docs/design/sdk/summoning-ledger.md` (N1, N6, N11, N16, N19).

| File | Viewport | What to inspect |
| --- | --- | --- |
| `commands/slash-menu.png` | 1440 x 900 | The / menu's Commands, Skills and prompt groups, with sources. |
| `commands/slash-menu-prompts.png` | 1440 x 900 | `fixture-docs prompts`, including `summarize_notes` added while the server ran. |
| `commands/slash-menu-same-name.png` | 1440 x 900 | Two plugins' `review-notes`, each under its full name, marked Same name elsewhere. |
| `commands/at-popover.png` | 1440 x 900 | The @ menu as it opens: workspace files listed, Agents, Workflows, Flows and Tools collapsed. |
| `commands/at-popover-typed.png` | 1440 x 900 | `@dr`: the matches in every category, including the `draft-review` workflow. |
| `commands/chip-in-draft.png` | 1440 x 900 | An `@explore` chip before the message text. |
| `commands/two-chips-phone.png` | 390 x 844 | Two chips on one line and the text wrapping under them. |
| `commands/summoned-subagent.png` | 1440 x 900 | The answer to an `@explore` message, with "Started explore as you asked". |
| `commands/summon-not-started.png` | 1440 x 900 | An `@review` the agent did not start, and "review was not started" under the answer. |
| `commands/summoned-server.png` | 1440 x 900 | "You pointed this message at the fixture-docs tools" and the answer from two of its tools. |
| `commands/mcp-prompt-sent.png` | 1440 x 900 | A sent `/mcp__fixture-docs__show_figure` with its image and the opened prompt text. |

## Writing a paper with WTF-P

From the live run recorded as W7–W10 in `docs/design/sdk/summoning-ledger.md`
(`sess_098491793925`, the `wtfp` plugin from `JaimeCernuda/wtf-p` `clio-plugin/`), at
1440 x 900, dark mode, sidebar collapsed. The conversation is long, so each shot waits for
its Markdown to render (`CAP_SETTLE` in `scripts/cloud/checks/site_capture.mjs`).

| File | What to inspect |
| --- | --- |
| `papers/wtfp-new-paper.png` | The answer to the plain request: what exists, the defaults chosen, the review findings. |
| `papers/wtfp-commands.png` | `/wtfp:` in the composer: WTF-P's commands. |
| `papers/wtfp-roles.png` | `@wtfp` in the composer: the eleven roles. |
| `papers/wtfp-plan-and-check.png` | `/wtfp:plan-and-check background` as a two-step workflow run. |
| `papers/wtfp-comment-applied.png` | A comment on the paper and the edit to `introduction.tex`. |

## Web search, literature and deep research

The `search/` images are dark-mode browser captures at two device pixels per CSS pixel
of real development sessions on 13 November 2026, on a fresh CLIO state with no search
keys and nothing approved (agent branch `claude/nifty-mccarthy-ybiwgz` on develop
`4cb6d13a`, UI develop `4d040650`, model Claude Haiku 5.5 through the Claude Code
provider). Nothing is painted or composited.

| File | Viewport | What it shows |
| --- | --- | --- |
| `settings-web.png` | 1440 x 900 | Settings, Web search, Web tab before any search. |
| `settings-web-phone.png` | 390 x 844 | The same tab on a phone. |
| `settings-literature.png` | 1440 x 900 | The Literature tab. |
| `chat-permission.png` | 1440 x 1000 | The Ask first permission request for the first literature search. |
| `chat-approval.png` | 1440 x 1000 | The first-use question for Keenable. |
| `chat-web-results.png`, `chat-literature-results.png` | 1440 x 1000 | Opened search rows from the same conversation. |
| `deep-mode-menu.png` | 1440 x 1000, cropped | The composer's mode menu. |
| `deep-delivered.png`, `deep-report.png` | 1440 x 1000 | A Deep research run from a plain literature-review request under Ask first: the end of the answer, and the report opened. The run took 49 minutes and wrote a 5,283-word report. |
| `deep-run-graph.png` | 1440 x 1000 at 2x | A finished Deep research run (deep-research 0.6.0, Sonnet 5.5) from a plain request under Ask first, shown full screen: three named directions, a check per researcher, Coordinate, and three follow-ups. The run took 11 minutes, verified 106 claims and wrote a 5,441-word report. Captured 14 November 2026 from gact-tui develop `63c67331`. |
| `article-*.png` | 1440 x 1000 at 2x | The worked example [Research a question in depth](../../content/docs/docs/examples/deep-research.mdx), from one plain Deep research request under Ask first (deep-research 0.6.0, Sonnet 5.5, captured 14 November 2026 from gact-tui develop `63c67331`): `article-running` the run at six minutes, `article-check-step` and `article-coordinate` the finished run full screen with a step selected, `article-answer-end` the end of the answer, `article-report` the report opened. The run took 16 minutes: four directions, three follow-ups, 143 verified and 44 rejected claims, a 6,078-word report delivered with open review notes. `article-approval` is the literature-source question from an earlier run of the same question in the same profile (the final run's sources were already allowed). |

The chat requests were plain questions with no tool or step named. The capture script
answered the search approvals and allowed the search tools for the session, as a person
would; it answered nothing else. The OpenAlex note in `chat-literature-results.png` is
real: earlier development runs from the same network had used OpenAlex's keyless daily
allowance. Reproduce with `scripts/cloud/capture_search_docs.mjs` against a stack started
with `bash scripts/cloud/stack.sh start` and a fresh `CLIO_AGENT_HOME`.

## Connectors and apps

Untouched screenshots of real development sessions on the cloud stack (`claude_code`
provider, Sonnet 5.5), dark mode, 1440 x 900, CLIO brand. Files at 2880 x 1800 were taken
at two device pixels per CSS pixel; the rest at one. `capture-manifest.json`
(`connectors_and_apps`) records each file's checksum, size and source. The record of each
run is in `docs/design/sdk/mcp-apps-ledger.md`: the `DOCS` rows (stack N=35, 14 November
2026) for the fresh captures, the `PF` rows (stack N=38) for the two offer cards
retaken after the compact-card fix, and the stream named below for those copied from
the qualification gallery. Requests are plain unless a row says otherwise; permission prompts
were answered "This session" and offer cards "Add" by the harness,
`scripts/cloud/checks/apps/docs_capture.mjs`.

The station list `example_stations_rainier.csv` is example data (ten made-up codes at
real places). The Home Assistant captures use ha-mcp's public demo instance
(`https://ha-mcp-demo-server.qc-h.net`, token `demo`, reset weekly) with read requests
only; its sensors are demo sensors. `wave.pvd` is synthetic test data. The Extensions,
picker and offer captures were retaken after the `plugins` stream (connectors and
plugins shown as what they are), on a fresh stack.

| File | What it shows | Source |
| --- | --- | --- |
| `apps/geo-card-inline.png` | Geo's globe in its card in the conversation, workspace `cascadia`. | `docs`, DOCS-C1 |
| `apps/geo-in-tab.png` | The same view in a workbench tab; the card reads Open in a tab. | `docs`, DOCS-C1 |
| `apps/geo-maximized.png` | The view maximized, navigation collapsed. | `docs`, DOCS-C1 |
| `apps/geo-look.png` | The agent's answer after looking at the globe in its tab. | `docs`, DOCS-C2 |
| `apps/geo-reopened.png` | The view reopened in its tab after CLIO restarted. | `docs`, DOCS-C2 |
| `apps/geo-dashboard-linked.png` | The globe and a station table in one dashboard, selection linked both ways. | `geo-globe`, GG3 |
| `apps/paraview-in-tab.png` | The ParaView plugin's view in a tab, workspace `wave-study`. | `final`, FQ-WEB |
| `apps/paraview-region-comment.png` | A region comment being written on the ParaView view. | `final`, FQ-WEB |
| `apps/paraview-region-comment-answer.png` | The agent's answer to that comment. | `final`, FQ-WEB |
| `apps/paraview-dashboard-time-linked.png` | ParaView and two charts in one dashboard, linked by time, from a plain request. | `final`, FQ-WEB |
| `apps/pdf-dashboard-table.png` | The PDF viewer in a dashboard beside a table built from the paper. | `more-conn`, MC4 |
| `connectors/discover-catalog.png` | Discover: the catalog as cards grouped by domain, each with its logo, what it brings, its description, where it comes from and its + (Enable). | `discover`, DC |
| `connectors/agent-load-card.png` | The agent-load card: EarthScope asks to enable Geo and National Data Platform, each with its logo. | `logos`, LG |
| `connectors/connector-card.png` | Geo's card after Enable: Ready, 12 tools, Connector (an MCP server), In conversations. | `docs`, DOCS-C9 |
| `connectors/add-plugin-picker.png` | A new conversation's Add plugin menu: Connectors, then Packs. | `docs`, DOCS-C10 |
| `connectors/add-plugin-picker-plugins.png` | The same menu scrolled: the Plugins group with Home Assistant. | `docs`, DOCS-C10 |
| `connectors/offer-connector-geo.png` | The compact offer card for the Geo connector, with View connector. | `prefinal`, PF-C2 |
| `connectors/offer-plugin.png` | The compact offer card for the Home Assistant plugin; its saved address and token wait under Settings (2). | `prefinal`, PF-C1 |
| `connectors/offer-view-plugin.png` | View plugin over the waiting card: two skills, one MCP server. | `docs`, DOCS-C13 |
| `connectors/offer-plugin-answered.png` | The reply after Add: a skill loaded and the plugin's tools used. | `docs`, DOCS-C13 |
| `connectors/add-by-command.png` | Add by URL or command, filled for a local command; not added. | `docs`, DOCS-C11 |
| `connectors/marketplaces.png` | Installed marketplaces, with clio-kit from GitHub. | `docs`, DOCS-C11 |
| `connectors/earthdata-results.png` | A NASA Earthdata granule search, and a download refused without a login. | `docs`, DOCS-C3 |
| `files/cad-step-assembly.png` | A two-part STEP assembly in the file viewer, with its size and parts list. | `cad`, CAD2 |
| `files/cad-region-comment.png` | A region comment on the whistle's section, a 1.60 mm wall measured. | `fileview`, FV-Q1 |

Reproduce with `bash scripts/cloud/stack.sh start` (`CLIO_CLOUD_ISOLATE=1`) and
`node scripts/cloud/ui_check.mjs --theme dark --steps scripts/cloud/checks/apps/docs_capture.mjs`
with the `DOCS_MODE` the step file describes.

## Hurricane Helene in HDF5 and ParaView — 15 November 2026

The `helene/` images belong to the worked example
[Explore a hurricane in HDF5 data](../../content/docs/docs/examples/hdf5-paraview.mdx). They are
untouched light-mode browser captures of one live run on the cloud stack (`claude_code`
provider, Sonnet 5.5, CLIO brand), 1440 x 900 at two device pixels per CSS pixel unless
the table says otherwise: workspace `Helene`, conversation `sess_255e12e2e60d`.
`capture-manifest.json` (`helene_hdf5_paraview`) records each file's checksum, size, the
agent, UI and marketplace revisions, and the step file that took it. Dark-mode and phone
copies of the hero shots are in the session's gallery, not on the site.

The data are the ERA5 files `scripts/demo/helene/fetch_era5.py` downloads from the public
NSF NCAR bucket, each cropped to 5–45° N, 105–60° W (all variables and attributes kept) to
fit the recording machine's disk. The requests are the plain requests of
`scripts/cloud/checks/apps/helene_hdf5.mjs`; the clouds request names ParaView and the look,
and the last request ("put it back: from above, tilted a little") was added for the
captures after the walkthrough's final beat had turned the 3D view away from the storm.

| File | What it shows | Step file |
| --- | --- | --- |
| `helene/field-msl.png` | `/MSL` opened from the person's reference, at 26 Sep 12 UTC (step 612 of 720), canvas maximized. | `helene_hero.mjs` |
| `helene/track-answer.png` | The track answer and its caveats beside the field; the next request with `@sst_2024-09.nc › /SSTK` in the composer. | `helene_hdf5.mjs` |
| `helene/deepen-answer.png` | The deepening and sea-surface temperature answer, with its limits. | `helene_hdf5.mjs` |
| `helene/clouds-first-view.png` | The agent's first ParaView view of the 26th, after the person added ParaView from the offer card. | `helene_hdf5.mjs` |
| `helene/dashboard.png` | The shared dashboard (second version), maximized, its track and charts at the 3D view's time. | `helene_hero.mjs` |
| `helene/dashboard-3d-linked.png` | The same dashboard at its live ParaView view, step 23 of 32, time linked both ways. | `helene_hero.mjs` |
| `helene/paraview.png` | The ParaView view in its tab, maximized, from above and tilted, 26 Sep 18 UTC. | `helene_hero.mjs` |
| `helene/export-offline-recording.png` | 1440 x 900 at one pixel per CSS pixel: the conversation export opened from `file://`; the 3D view shows its recording. | `helene_offline.mjs` |

Reproduce with the steps in `docs/demos/helene-hdf5.md`, then
`WS=… SID=… node scripts/cloud/ui_check.mjs --scale 2 --theme light --steps scripts/cloud/checks/apps/helene_hero.mjs`.

## Ocean and weather science — 17 November 2026

The `ocean-weather/` images and the `carousel/oceanography/` slide belong to
[Ocean and weather science](../../content/docs/docs/ocean-and-weather.mdx) and the home
page carousel. They are untouched browser captures of live runs on the cloud stack
(`claude_code` provider, Sonnet 5.5, CLIO brand) from plain requests in the ocean and weather
qualification; `docs/design/earth-ocean-ledger.md` records each conversation.
`capture-manifest.json` (`ocean_weather`) records each file's checksum, size, scale, theme,
revisions and the step file that took it.

| File | What it shows | Step file |
| --- | --- | --- |
| `ocean-weather/section-picked.png` | The A16N temperature section beside its T-S diagram, one cast clicked on the section and the same cast kept bright in the T-S diagram (light, 1440 x 900 at 2x). | `scripts/cloud/checks/apps/ocean_pick_cast.mjs` |
| `ocean-weather/profiles.png` | A profile stack CLIO showed from an Argo fetch's result, without the agent building it: one curve excluded, another picked (light, 1440 x 900 at 2x). | `scripts/cloud/checks/apps/profile_stack_pick.mjs` |
| `ocean-weather/grid-editor.png` | The grid editor on a regional model's bathymetry (dark, 1440 x 900 at 1x, from the qualification run). | — |
| `../carousel/oceanography/section-{dark,light}.webp` | The same section and T-S diagram for the home page, sidebar collapsed (1280 x 800 at 1.25x). | `scripts/cloud/checks/apps/view_slide.mjs` |

## Credential vault and cross-machine sign-ins

The `vault/` images belong to [Sign-ins and other machines](../../content/docs/docs/credentials.mdx),
[Choose a model](../../content/docs/docs/connect-a-model.mdx), and
[Connect a data source](../../content/docs/docs/files/connect.mdx). They are untouched
dark-mode browser captures from an isolated Windows stack (`clio-agent` `a135c068b`,
`gact-tui` `1e729737e` / `356627646`) backed by Windows Credential Manager (`security-file-fallback.png` captured at `gact-tui` `356627646` with keyring disabled), showing the production
Settings panels and Share dialog at 1440 x 900 and 390 x 844. Multi-node Slurm reading
and live GitHub-App forced-renewal fan-out were verified separately on Ares (`gh api user`
before and after rotation).

| File | Viewport | What it shows |
| --- | --- | --- |
| `vault/security-active-share.png` | 1440 x 900 | Settings, Security: Windows Credential Manager active store, Ares Working with Anthropic and GitHub expanded, and Migrate saved credentials. |
| `vault/security-active-share-phone.png` | 390 x 844 | The same Settings, Security view on a phone. |
| `vault/security-file-fallback.png` | 1440 x 900 | Settings, Security when no OS keyring is available: Active store flagged Unencrypted file, the Sign-ins are saved in an unencrypted file warning, and Use an encrypted vault. |
| `vault/providers.png` | 1440 x 900 | Settings, Providers: vault storage badges, On other machines behavior labels, and per-provider sharing switches. |
| `vault/data-sources.png` | 1440 x 900 | Settings, Data sources: signed-in accounts above On other machines. |
| `vault/share-dialog.png` | 1440 x 900 | Share sign-ins with a machine dialog: Ares selected, Anthropic and GitHub checked, neutral Renews through this computer, and Share sign-ins. |
| `vault/share-dialog-phone.png` | 390 x 844 | The same Share dialog sheet on a phone. |
| `vault/share-renew-tooltip.png` | 1440 x 900 | The info tooltip on Renews through this computer explaining how rotating sign-ins renew. |
| `vault/needs-this-computer.png` | 1440 x 900 | Ares Working alongside Cloud Host showing amber Needs this computer after an unreachable GitHub renewal push. |
| `vault/needs-this-computer-phone.png` | 390 x 844 | The same Working and Needs this computer rows on single lines at 390 px. |
| `vault/after-takeback.png` | 1440 x 900 | After Take back: Ares moved to Ended under ended sharing records, and unreachable Cloud Host marked Taking back. |
## Browser app presentation and marimo apps (2026-12-19)

Untouched browser captures (`1440 × 900` desktop in dark and light mode, plus `390 × 844`
touch phone) from the live Windows qualification runs of browser app presentation, the
`oscillator.csv` marimo workflow (`sess_f7c6b21b3f75`), the Three.js HTML app-presentation
check (`sess_655d9fa4871b`), and the clean single-turn `6,083`-row NASA Exoplanet Archive
exploration app (`sess_7df399d96c4a` on `ws_4db87c95bef2`) on `copilot` / `gpt-6.2-sol`
with marimo `0.26.1` and CLIO's host theme bridge (`external/gact-tui` `d43deaa40`,
`external/clio-agent-marketplace` `e7cd8cf`). The full record is in
`docs/design/sdk/marimo-app-ledger.md` and `docs/design/evidence/marimo-app-2026-12/`.

| File | Viewport | Source | What it shows |
| --- | --- | --- | --- |
| `browser/browser-app-show-address.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ9/01-app-menu-show-address.png`) | **Oscillator decay** open in app presentation with the **…** menu showing **Show the address**. |
| `browser/browser-app-region-comment.png` | 1440 × 900 | `sess_655d9fa4871b` (`MQ7/02-threejs-region-comment-1440x900.png`) | `three_scene.html` WebGL 3D phase torus opened from **Files** in app presentation with region mark `S1` and the comment box open. |
| `browser/browser-app-link-switches-to-address.png` | 1440 × 900 | `sess_655d9fa4871b` (`MQ8/02-browser-presentation-address-shown-1440x900.png`) | Following an external link from app presentation switches the Browser tab to the full browser row showing `http://127.0.0.1:18813/`. |
| `browser/marimo-offer-card.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ1/00-offer-marimo-plugin-card.png`) | **Add Marimo to this conversation?** compact offer card triggered from a plain app request. |
| `browser/marimo-exoplanet-overview.png` | 1440 × 900 | `sess_7df399d96c4a` (`MQ13/01-overview-dark-1440x900.png`) | **Exoplanet Explorer** in app mode and CLIO dark theme beside the person's plain exploration prompt: summary cards (`6,083` planets, `4,518` hosts, `10` discovery methods), `Explore`, `Compare`, `Planets` and `Systems` tabs, and inline filters. |
| `browser/marimo-exoplanet-relationships.png` | 1440 × 900 | `sess_7df399d96c4a` (`MQ13/02-explore-scatter-dark-1440x900.png`) | **Explore** view beside CLIO's reply (`Called 5 tools ✓`): filter and axis controls, brushable `6,059`-planet log-log scatter plot, and linked `Matching catalog rows` table. |
| `browser/marimo-exoplanet-compare.png` | 1440 × 900 | `sess_7df399d96c4a` (`MQ13/03-compare-cohorts-dark-1440x900.png`) | **Compare** view: **Transit** vs **Radial Velocity** cohorts with empirical cumulative distribution curves and quantile statistics. |
| `browser/marimo-exoplanet-systems-dark.png` | 1440 × 900 | `sess_7df399d96c4a` (`MQ13/05-systems-trappist1-dark-1440x900.png`) | **Systems** view in CLIO dark mode inspecting **TRAPPIST-1** (`7` planets) with orbital-period versus radius plot and stacked planet table. |
| `browser/marimo-exoplanet-systems-light.png` | 1440 × 900 | `sess_7df399d96c4a` (`MQ13/06-systems-trappist1-light-1440x900.png`) | The same **Systems** view updated live in place after switching CLIO from dark to light mode. |
| `browser/marimo-exoplanet-phone-overview.png` | 390 × 844 | `sess_7df399d96c4a` (`MQ13/09-phone-overview-dark-390x844.png`) | **Exoplanet Explorer** at touch-phone width (`390 × 844`) with wrapped summary cards and `Explore`, `Compare`, `Planets` and `Systems` tabs. |
| `browser/marimo-exoplanet-phone-scatter.png` | 390 × 844 | `sess_7df399d96c4a` (`MQ13/10-phone-explore-controls-scatter-390x844.png`) | **Exoplanet Explorer** phone `Explore` controls stacked cleanly clear of marimo cell menus above the scatter plot. |
| `browser/marimo-app-mode.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ1/01-app-desktop-1440x900.png`) | **Oscillator decay** in marimo app mode (`Damping 0.02`, `0.1251 s⁻¹`) with inline controls and fitted curve visible together in CLIO's dark theme. |
| `browser/marimo-control-live-update.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ1/02-damping-0.10-updated-desktop-1440x900.png`) | **Oscillator decay** updated live at `Damping 0.10` (`0.6199 s⁻¹`). |
| `browser/marimo-edit-pairing.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ2/01-marimo-edit-second-page-desktop.png`) | **Oscillator decay — code** (`marimo edit`) open with editable Python cells alongside the live **Oscillator decay** app tab. |
| `browser/marimo-pairing-watch-update.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ3/02-after-mq3-app-no-reload-1440x900.png`) | **Oscillator decay** updated automatically via `--watch` (`Fit model: With offset`, `0.0270` offset) after a pairing edit, with no reload. |
| `browser/marimo-bootstrap-progress.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ4/01-in-flight-bootstrap-progress-1440x900.png`) | In-flight background bootstrap (`31,771 / 106,750 refits (30%), 66 s elapsed`) while the app stays responsive. |
| `browser/marimo-bootstrap-watch.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ4/02-settled-bootstrap-1440x900.png`) | Completed `106,750`-refit bootstrap interval (`0.1226–0.1275 s⁻¹`) and histogram updated in place from `mo.watch.file` with no reload. |
| `browser/marimo-wasm-export.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ5/04-folder-export-http-bootstrap-histogram-1440x900.png`) | Exported WebAssembly folder app served over HTTP in a standalone browser, reading `public/oscillator.csv` and `public/bootstrap-results.json`. |
| `browser/marimo-single-file-export-disk.png` | 1440 × 900 | `sess_f7c6b21b3f75` (`MQ6/02-single-file-opened-from-disk-address-1440x900.png`) | Single-file export `oscillator-decay.html` opened directly from `file://` with the disk path visible in the address bar. |

## Lean proof verification and studies (2026-12-19)

Untouched dark-mode browser captures (1440 × 900 desktop and 390 × 844 touch phone) from
real Windows qualification runs of the `lean` connector and plugin (`clio-agent`
`1432d90ff`, `gact-tui` `eb382226f`, `clio-agent-marketplace` `f1241b1`, Lean
`v4.38.0-rc2`, `lean-lsp-mcp` `0.33.0`, provider `copilot`, model `gpt-6.2-sol`),
accompanying [Prove mathematics with Lean](../../content/docs/docs/lean.mdx) and the Lean
entry in [Connectors](../../content/docs/docs/connectors.mdx). Qualification records and
archived HTML exports live in `docs/design/sdk/lean-ledger.md` and
`docs/design/evidence/lean-2026-12/`.

| File | Viewport | Source | What it shows |
| --- | --- | --- | --- |
| `lean/lean-discover-card.png` | 1440 × 900 | Settings → Extensions (`ws_5baca3a8181d`) | **Lean** plugin card before enabling: 3 skills (`install-lean`, `lean-verdict`, `prove-in-lean`), 1 MCP server, optional **Lean project folder**, and **Enable**. |
| `lean/lean-offer-card.png` | 1440 × 900 | `sess_e5a060758fb4` (plain Langmuir request) | **Add Lean to this conversation?** offer card after CLIO states the algebraic proof. |
| `lean/lean-install-ask.png` | 1440 × 900 | `sess_e5a060758fb4` (pre-`elan`) | Pre-install consent question stating user-account `elan` scope and Mathlib prebuilt cache download size. |
| `lean/lean-install-ask-phone.png` | 390 × 844 | `sess_e5a060758fb4` (touch phone) | The same pre-install consent question at phone width. |
| `lean/lean-plan-card.png` | 1440 × 900 | `sess_e5a060758fb4` | **Plan** card (*Kernel-check the Langmuir isotherm theorem*) with objective acceptance checklist awaiting approval. |
| `lean/lean-setup-progress.png` | 1440 × 900 | `sess_9d2054adbe2a` (`lq2/lq2-progress.png`) | Live progress while CLIO writes the `.lean` module and runs background toolchain and Mathlib setup. |
| `lean/lean-verified-verdict.png` | 1440 × 900 | `sess_e5a060758fb4` | Kernel-checked Langmuir equivalence and `[0, 1)` range with standard axioms and `Langmuir.lean` open in the workbench. |
| `lean/lean-verified-verdict-phone.png` | 390 × 844 | `sess_e5a060758fb4` (touch phone) | The verified Langmuir verdict and `Langmuir.lean` artifact at phone width. |
| `lean/lean-failed-verdict.png` | 1440 × 900 | `sess_e5a060758fb4` (Turn 2: drop positivity) | Zero-desorption (`k_des = 0`) counterexample explanation beside kernel-checked `LangmuirWithoutPositivity.lean` in the workbench. |
| `lean/lean-failed-verdict-phone.png` | 390 × 844 | `sess_e5a060758fb4` (touch phone) | The zero-desorption counterexample verdict at phone width. |
| `lean/lean-study-log.png` | 1440 × 900 | `sess_e5a060758fb4` | **Science log** workbench (`Concluded`, `1 of 1 evidence checks passed`) beside the Langmuir study conclusion and unvalidated empirical scope. |
| `lean/lean-export-menu.png` | 1440 × 900 | `sess_e5a060758fb4` | **Conversation menu → Export → Download HTML** with **Artifacts** and **Workspace files** options. |
| `lean/lean-exported-html.png` | 1440 × 900 | `sess_3c25f650bb87` (`lq5/sess_3c25f650bb87.html`) | Standalone exported Langmuir study HTML archive opened offline on its **Science log** tab (`Concluded`, `1 of 1` targets met, and study map). |
| `lean/lean-exported-html-phone.png` | 390 × 844 | `sess_3c25f650bb87` (`lq5/sess_3c25f650bb87.html`, touch phone) | The exported Langmuir study HTML archive opened offline at phone width, showing the verified derivation and `Langmuir.lean`. |

