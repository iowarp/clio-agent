---
title: "Marimo notebooks and browser"
description: "Build and interact with reactive Marimo Python notebooks, share live web pages with CLIO, sign in to sites yourself, and control which sites the agent may load."
source: https://clio.iowarp.ai/docs/notebooks-and-browser/
---

# Marimo notebooks and browser

Build and interact with reactive Marimo Python notebooks, share live web pages with CLIO, sign in to sites yourself, and control which sites the agent may load.

CLIO has a built-in browser and reactive Marimo Python notebook support. When the agent opens a web page or launches a Marimo app, it appears as a tab in the side panel where you and the agent share the same live view.

The agent uses the browser for pages a plain download cannot read, such as pages that
need a sign-in, pages built by scripts, forms, and web apps running on your computer.
For a public page it can read directly, it fetches the page instead.

![A live NASA Exoplanet Archive Marimo app running in 50% split view beside the CLIO conversation, plotting 3,636 confirmed planets across the radius valley](plugin-asset://guide/captures/marimo-exoplanet-50.webp)
*A reactive Marimo Python app running directly in the side panel beside the conversation (50% split view), built from a live NASA Exoplanet Archive query.*

![The NASA Exoplanet Archive Marimo app maximized to 100% canvas width showing interactive Plotly scatter and radius histogram controls](plugin-asset://guide/captures/marimo-exoplanet-100.webp)
*Maximize the workbench to 100% width when exploring interactive Marimo controls, scatter plots, and distributions.*

![CLIO offering the Marimo plugin inline in the conversation with one-click Install and Discover controls](plugin-asset://guide/captures/plugins-discover-marimo-50.webp)
*When a task calls for a reactive Python notebook, CLIO offers the Marimo plugin inline so you can install it with one click.*

![Marimo edit-pairing mode in 50% split view showing live notebook source and cell execution alongside the CLIO conversation](plugin-asset://guide/captures/marimo-edit-pairing-50.webp)
*Edit-pairing keeps your Marimo notebook cells and CLIO's edits synchronized live.*

## Use the shared page

- **Links in an answer.** Choose a web link and it opens in the side panel. To open it
  in your own browser instead, hold Shift (or Ctrl, Cmd or Alt) as you click.
- **Taking part.** Anything you do on the page is yours: the agent is told you used the
  page and reads it again before it continues.
- **More than one window.** The first window that shows a page controls it. Another
  window, or another device, shows the same page to watch only.
- **Pages a conversation opened.** The **Work** summary lists the pages of the
  conversation and of its subagents.
- **Closing.** Deleting a conversation closes its pages. A subagent's pages close when
  its work ends. A page nobody uses or watches closes after 30 minutes.

## App presentation

When a page is content opened for you — an HTML file you open from **Files** or that the
agent opens by path, or a local web app the agent opens as an app — the Browser tab shows
the page's title in place of the address row, with **Reload**, **Comments**, and the **…**
menu. Back, Forward, the address field, `@`, Downloads, and Open are hidden. Comments and
region marks work the same way as on any page.

To switch to the full browser row, open the **…** menu and choose **Show the address**.

If the page navigates to another site — or, for a local HTML file, to another file — CLIO
switches to the full browser row on its own and keeps it there, so you always see the
address of a page that is no longer what was opened for you.

![The Oscillator decay app open in the Browser tab in app presentation, showing only its title, Reload, Comments and the open overflow menu with Show the address at the bottom](plugin-asset://guide/captures/browser-app-show-address.webp)
*A page opened in app presentation shows its title instead of the address row. Choose Show the address in the … menu to switch to the full browser row.*

![A local Three.js HTML 3D phase torus opened from Files in app presentation, with region mark S1 drawn over the outer lobe and the comment box open](plugin-asset://guide/captures/browser-app-region-comment.webp)
*An HTML file opened from Files appears in app presentation, and region marks and comments work directly on the rendered scene.*

![The Browser tab after following an external link from the Three.js HTML page: the full browser row and destination address http://127.0.0.1:18813/ are shown automatically while the region comment remains in the draft](plugin-asset://guide/captures/browser-app-link-switches-to-address.webp)
*Following a link to another site switches the tab from app presentation back to the full browser row so the destination address is visible.*

## Which sites the agent may load

The first time the agent loads a site in a conversation, CLIO asks you, with the site's
name. You can allow it once, for the conversation, or for the workspace. While you
decide, the agent's time limit does not run.

Pages you open, links you follow, and a page's own redirects (such as a sign-in that
passes through another site) load without a question, as in any browser. If a page
reaches a site the agent may not use yet, CLIO asks before the agent reads or acts
on it. A page is refused only when its address is of a kind the browser does not open,
or when CLIO cannot check the site; the panel then says so.

HTML files inside the folders the conversation may read — its workspace, folders you
allowed for it, and its scratch folder — open in the panel in app presentation. Local
paths outside those folders and browser-internal addresses are refused.

## Sign-ins, passwords and files

- **Sign in yourself.** The agent does not type into password fields. When a site needs
  a sign-in, it asks you to sign in in the panel, then continues.
- **Sign-ins are kept.** CLIO's browser keeps its cookies between conversations and
  across restarts, so you sign in to a site once.
- **Uploads** follow the same [file permissions](https://clio.iowarp.ai/docs/permissions/) as the rest of
  CLIO.
- **Running a script in the page** asks you first.
- **Screenshots and downloads** are saved with the conversation's files. A screenshot
  records the page it came from.

## Devices with their own certificate

A printer, a home server or a lab instrument on your network often uses a certificate
the browser does not trust. CLIO never gets around such a warning on its own: the agent
stops, tells you the site and the certificate's fingerprint, and asks you to look.

The page stays on the browser's warning in the side panel, with a note above it. Hover
over the note's information icon to see who the certificate was issued to and by, when
it expires, and its fingerprint. If you know the device, choose **Trust this certificate
for** **This conversation** or **This workspace**. The browser restarts, the page loads,
and the agent can continue.

- **The trust is for that certificate.** If the device later presents a different
  certificate, CLIO asks you again.
- **The browser's own Proceed link is not the same.** Clicking through the warning lets
  you see the page until the browser closes, but the agent still treats it as untrusted.
- **Removing the trust.** The trusted certificate is listed in
  [Choose what CLIO may do](https://clio.iowarp.ai/docs/permissions/), where you can remove it.
- **Your running Chrome.** When CLIO uses your own Chrome, proceed in Chrome if you trust
  the site. CLIO keeps no record of it.

## When a site does not answer

Pages load from the computer the CLIO backend runs on, not from yours. When a site does
not answer, the agent says which computer tried, and for an address on a local network
(such as `192.168.1.20` or `printer.local`) that the address was looked up on that
computer's network. A CLIO backend on a cluster or a remote server cannot reach devices
on your home or lab network.

## Choose the browser CLIO runs

Choose the browser in **Settings**, under **Browser**. The change applies when you save
it: the pages open now close, and the next page opens in the browser you chose. The
browser runs on the computer the CLIO backend runs on.

| Browser | What happens | In Settings |
|---|---|---|
| Bundled Chromium (default) | CLIO downloads its own Chromium the first time the browser is used and keeps it in your user cache. It does not change any browser you have installed. | **Which browser**: A separate browser. **Separate browser**: Bundled Chromium. |
| Your installed Chrome or Edge | CLIO runs the Chrome or Edge you have installed, on a profile of its own. You sign in there once. | **Which browser**: A separate browser. **Separate browser**: Installed Google Chrome, or Installed Microsoft Edge. |
| Your running Chrome or Edge | CLIO opens its pages as tabs in the Chrome or Edge you are using, with your own sign-ins. | **Which browser**: Your running Chrome or Edge. **Running browser to connect to**: `chrome` or `msedge`. |

In every case the pages show in the side panel the same way.

CLIO does not copy cookies or saved passwords out of your own Chrome: Chrome keeps them
encrypted with your operating system's keys. To work with your own sign-ins, let CLIO use
your running Chrome:

1. Use Chrome 144 or later, and open `chrome://inspect/#remote-debugging`.
2. Turn on **Allow remote debugging for this browser instance**.
3. In **Settings** > **Browser**, choose **Your running Chrome or Edge**, enter `chrome`
   under **Running browser to connect to**, and save. In `config.yaml` the same choice is:

   ```yaml
   browser:
     backend: cdp
     cdp_url: chrome
   ```

4. Chrome asks you to allow CLIO when it connects. Stopping CLIO closes the tabs it
   opened and leaves Chrome running.

> **Caution**
>
> With your running browser, the agent works where you are signed in. The site questions
> above still apply, but choose the sites you allow with that in mind.

## Browser settings

`backend`, `channel` and `cdp_url` are in **Settings** > **Browser**. All of them can be
set in [`config.yaml`](docs/configuration.md) under `browser:`, and each has an environment
variable: `CLIO_BROWSER_` followed by the setting's name in capitals, such as
`CLIO_BROWSER_CHANNEL`. A change to `config.yaml` or the environment applies after a
restart.

| Setting | Default | What it does |
|---|---|---|
| `backend` | `managed` | `managed` runs a browser for CLIO; `cdp` connects to a browser you run, at `cdp_url`. |
| `channel` | `chromium` | The browser `managed` runs: `chromium` (CLIO's own), `chrome` or `msedge` (your installed one). |
| `cdp_url` | unset | `chrome` or `msedge` for your running browser, or a DevTools address such as `http://127.0.0.1:9222`. |
| `profile` | `default` | The profile whose sign-ins every conversation shares. |
| `granted_hosts` | unset | Sites every conversation may load without asking, such as `*.example.org`. |
| `max_pages` | `12` | Pages open at once. Opening one more is refused. |
| `idle_minutes` | `30` | Minutes before a page nobody uses or watches closes, and a browser with no pages. |
| `action_timeout_s` | `30` | Seconds one browser action may take. Time waiting for your answer is not counted. |
| `frame_width` | `1280` | Width in pixels of the side panel's picture of the page. Lower it on a slow connection. |
| `frame_quality` | `70` | Picture quality, 1 to 100. |
| `allow_unsandboxed` | `false` | Run Chromium without its sandbox when the sandbox cannot start. The panel shows when it is on. |

## Web apps on your computer

The agent can start a web app, open it in the panel, and work in it with you. The
`marimo` plugin does this for [marimo](https://marimo.io) notebooks: the agent starts the
notebook's server, opens it in the panel, and runs code in the notebook's own Python
session, so you see each change as it happens. marimo runs on CLIO's own Python, so it
works without Python installed on your computer and changes none of your environments.

The `marimo` plugin is not part of any agent by default. Add it to a conversation from
the Agent panel, as described in [Agents and plugins](https://clio.iowarp.ai/docs/agents-and-plugins/), or ask
for an interactive app and let the agent offer it in the conversation.

![A conversation showing the compact offer card Add Marimo to this conversation? with View plugin, Not now and Add buttons after a plain request to build an interactive app](plugin-asset://guide/captures/marimo-offer-card.webp)
*When a request calls for an interactive notebook app, the agent offers the marimo plugin in the conversation.*

CLIO shares its current colors, fonts, and light or dark mode with plugins through a
host theme token file. A marimo app or editor starts in your current CLIO theme rather
than marimo's defaults, and follows a later switch between dark and light mode live
without restarting the server.

### Exploring a dataset

Given a plain question over a multi-variable dataset — such as the `6,083`-planet NASA
Exoplanet Archive catalog (`exoplanets.csv`) — the agent designs an exploration app
around what you asked to investigate: summary cards, tabbed views, linked brush
selection, two-cohort comparisons, and per-planet and per-system views, sized to fit
the Browser tab on both desktop and phone.

![The Exoplanet Explorer marimo app open in app presentation in CLIO dark mode beside the person's plain exploration question, showing summary cards for 6,083 planets, 4,518 hosts and 10 discovery methods, Explore, Compare, Planets and Systems tabs, and inline filter controls](plugin-asset://guide/captures/marimo-exoplanet-overview.webp)
*Exoplanet Explorer built from a plain exploration request: summary cards, view tabs, and inline filters open in CLIO's dark theme.*

![The Explore tab of Exoplanet Explorer beside CLIO's reply, showing filter and axis controls, a brushable 6,059-planet log-log scatter plot colored by discovery method, and the linked Matching catalog rows table below](plugin-asset://guide/captures/marimo-exoplanet-relationships.webp)
*The Explore view pairs axis, scale, and filter selectors with a brushable scatter plot that drives the matching catalog table below.*

![The Compare tab of Exoplanet Explorer contrasting Transit and Radial Velocity planet cohorts with empirical cumulative distribution curves and quantile statistics](plugin-asset://guide/captures/marimo-exoplanet-compare.webp)
*The Compare view lets you define two cohorts independently and contrast their empirical cumulative distributions and quantiles.*

![The Systems tab of Exoplanet Explorer in CLIO dark mode inspecting the seven-planet TRAPPIST-1 system with an orbital-period versus radius plot and stacked planet table](plugin-asset://guide/captures/marimo-exoplanet-systems-dark.webp)
*Inspecting the seven-planet TRAPPIST-1 system in the Systems view in dark mode.*

![The same Systems tab of Exoplanet Explorer after switching CLIO to light mode, showing the TRAPPIST-1 chart and table updated live in CLIO's warm light palette and typography without restarting](plugin-asset://guide/captures/marimo-exoplanet-systems-light.webp)
*Switching CLIO from dark to light mode updates the running marimo app live in place.*

On a phone (`390 × 844`), summary cards wrap cleanly and controls stack above the plot
without overlapping cell menus.

![Exoplanet Explorer at 390 by 844 phone width in dark mode, showing the Browser tab with wrapped summary cards and the Explore, Compare, Planets and Systems tabs](plugin-asset://guide/captures/marimo-exoplanet-phone-overview.webp)
*Exoplanet Explorer at phone width: summary cards and navigation tabs wrap without horizontal scrolling.*

![Exoplanet Explorer scrolled to the Explore controls at 390 by 844 phone width, showing stacked filter and axis selectors clear of cell menus above the scatter plot](plugin-asset://guide/captures/marimo-exoplanet-phone-scatter.webp)
*Further down on a phone: stacked filter and axis controls stay clear of cell menus above the scatter plot.*

### Pairing and app mode

The `marimo` plugin opens one `.py` notebook in two ways:

- **Pairing (`marimo edit`)**, where you and the agent see the cells and code and share
  the live Python kernel.
- **App mode (`marimo run`)**, where code is hidden, controls sit inline above the view
  so you see the result while choosing at side-panel width, and the page opens in app
  presentation.

Both can be open at the same time on separate servers. When the agent updates a cell
through the pairing kernel, the notebook saves and the app updates on its own (`--watch`)
without a reload. Every server binds `127.0.0.1` and requires an access token.

![The Oscillator decay marimo notebook open in app mode in the Browser tab, with code hidden, inline Damping control set to 0.02, decay rate 0.1251 per second, and the fitted curve visible below](plugin-asset://guide/captures/marimo-app-mode.webp)
*A marimo notebook opened in app mode: code and the address row stay out of the way while inline controls and the fitted curve stay visible together.*

![The Oscillator decay marimo app after choosing damping 0.10, showing the fitted decay rate updated live to 0.6199 per second and the steeper curve below the control](plugin-asset://guide/captures/marimo-control-live-update.webp)
*Choosing another damping value refits the curve and updates the decay rate live.*

![The Oscillator decay — code marimo edit tab open beside the live Oscillator decay app tab in the Browser workbench, showing editable Python cells in CLIO's dark theme](plugin-asset://guide/captures/marimo-edit-pairing.webp)
*Opening the code behind the app adds a marimo edit tab with editable cells beside the live app tab.*

![The Oscillator decay app tab updated automatically without a reload after a pairing edit added a Fit model selector and fitted offset 0.0270 alongside decay rate 0.1251 per second](plugin-asset://guide/captures/marimo-pairing-watch-update.webp)
*After the agent edits the model in the pairing kernel, marimo saves the notebook and updates the open app in place without a reload.*

### Slow cells and live results

A computation that takes minutes or hours runs as a background task (or a relay run) and
writes its result to a file in the workspace instead of computing when the app opens. The
notebook watches that file (`mo.watch.file`), keeps controls responsive while showing
live progress (and any previous stored result with when it finished), and updates in
place with no reload when the file is replaced.

![The Bootstrap decay rate section of Oscillator decay during a background run, showing Run bootstrap, Progress refresh, and 31,771 of 106,750 refits (30%) at 66 seconds elapsed while the rest of the app stays interactive](plugin-asset://guide/captures/marimo-bootstrap-progress.webp)
*While a multi-minute bootstrap runs in the background, the app stays responsive and reports live refit progress.*

![The Bootstrap decay rate section of Oscillator decay after the background run finishes, showing the 95% bootstrap interval 0.1226 to 0.1275 per second and the 106,750-refit histogram updated from the watched file without a reload](plugin-asset://guide/captures/marimo-bootstrap-watch.webp)
*When the background bootstrap finishes, the watched result file updates the interval and histogram in the open app without a reload.*

### Exporting for outside CLIO

A notebook can be exported to WebAssembly (`marimo export html-wasm`) in two forms:

- **A folder to host** on any static web host. Data and stored results placed in `public/`
  beside the notebook travel with the folder so the exported app can read them over HTTP.
  A folder export must be served over HTTP and does not open directly from disk; before
  handing it over, the agent serves it locally and checks it in the browser.
- **One HTML file to send** (`--single-file`), which embeds the notebook and small data
  so it opens directly from disk in a browser with internet access (to load Pyodide and
  marimo's frontend) and does not carry a separate `public/` folder.

![The exported Oscillator decay WebAssembly folder app served over HTTP in a standalone browser, showing the inline controls, fitted decay curve and stored 106,750-refit bootstrap histogram read from public/](plugin-asset://guide/captures/marimo-wasm-export.webp)
*A folder export served over HTTP in a standalone browser, reading its data and stored bootstrap results from public/.*

![The single-file export oscillator-decay.html opened directly from disk in the Browser tab with file:///D:/scratch-verif-marimo/... visible in the address bar and interactive Damping and Fit model controls working below](plugin-asset://guide/captures/marimo-single-file-export-disk.webp)
*A single-file export opened directly from a file:// path on disk, ready to send as one HTML attachment.*

## Next steps

- [Choose what CLIO may do](https://clio.iowarp.ai/docs/permissions/)
- [Agents and plugins](https://clio.iowarp.ai/docs/agents-and-plugins/)
- [Configuration](docs/configuration.md)
