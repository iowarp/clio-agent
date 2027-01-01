# Dashboard export recording, 10 October 2026

`docs-dashboard-html.mp4` (20 s) is a continuous recording of a real dashboard with
fictional bike-station counts: the HTML download, the saved file opened offline, and a
selection that reaches the charts. The dashboard was prepared through CLIO's artifact and
dashboard tools, not by a model in the take. `dashboard-html.edit.json` names the source
interval; nothing is sped up. The VTT captions describe the recorded actions.

The downloaded HTML was opened with networking disabled. It keeps all five station
records, the charts and the linked selection. Map tiles are not bundled, so the map's
background is unavailable offline while the station markers stay usable. The recording and
the guide say so.

`capture-docs-walkthroughs.mjs` recorded it and refuses to overwrite a raw take.
`review-docs-walkthroughs.mjs` plays the encoded video in the built guide, embedded and
fullscreen, and checks the guide at 390 pixels. Set `CLIO_DOCS_EVIDENCE`,
`CLIO_DOCS_ARCHIVE` and `DEMO_CHROME_PATH` before capturing.

The raw take, its action timestamps and the downloaded file are kept in
`D:/Libraries/Videos/clio_recordings/2026-10-10-docs-task-walkthroughs/`.
