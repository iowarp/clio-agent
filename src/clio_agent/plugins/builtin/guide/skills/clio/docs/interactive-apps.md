---
title: "Interactive apps and desktop control"
description: "Launch rich interactive applications inside CLIO's side panel or let CLIO drive local desktop software when no CLI or API exists."
source: https://clio.iowarp.ai/docs/interactive-apps/
---

# Interactive apps and desktop control

Launch rich interactive applications inside CLIO's side panel or let CLIO drive local desktop software when no CLI or API exists.

Beyond text, plots, and tables, CLIO can open live interactive apps in the side panel and — when you explicitly enable it — drive local desktop applications on your machine.

## Interactive side-panel apps

When an agent builds a custom HTML/WebGL viewer, launches a local web server, or opens a reactive Marimo notebook, it renders in the right-hand side panel in **app presentation** mode:

- **Direct interaction:** Pan, zoom, filter tables, move sliders, or inspect 3D geometry yourself — CLIO sees the updated state on the next turn.
- **Region comments:** Draw a box on any rendered figure, 3D scene, or UI section and leave a comment asking the agent to adjust it.
- **Portable exports:** Local HTML apps and exported Marimo notebooks can be saved straight to your workspace and shared with colleagues.

## Desktop control

Some scientific instruments, CAD packages, and legacy GUI tools do not expose a command-line interface or API. When enabled, CLIO's desktop-control capability lets the agent:

- capture a screenshot of a window or display to read its current state,
- click, type, or send keyboard shortcuts to an approved application window, and
- verify each UI step visually before continuing.

Desktop control is **off by default** and subject to your confirmation policy. Under **Ask first**, CLIO requests permission before sending input to any desktop window, and you can stop the turn immediately at any time with **Stop** or by moving the cursor.

## Next steps

- [Marimo notebooks and browser](docs/notebooks-and-browser.md): Build reactive Python apps and share live web pages.
- [Dashboards and widgets](docs/dashboards.md): Assemble multi-view interactive dashboards from workspace data.
