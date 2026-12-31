# What the other systems have to prove

`plugin-platform` was built and run on Linux. It merges to `develop` only after the cases below have
been run on Windows, on a Mac, and with a phone, and what they find is settled.

| File | Paste it to |
| --- | --- |
| [windows.md](windows.md) | A Claude on a Windows 11 x64 computer |
| [macos.md](macos.md) | A Claude on an Apple Silicon Mac with macOS 15 or later |
| [phone-and-second-browser.md](phone-and-second-browser.md) | A person with a phone and a second computer, with a Claude on the first |
| [voice-demo.md](voice-demo.md) | Something else: it records a demonstration. It proves nothing below |
| [pi-ports-live.md](pi-ports-live.md) | Something else: a person with a real model and pi, who runs the nine ports of pi extensions beside the originals. It spends money |

Each file stands alone. The cases run with a scripted model, so nothing is spent.

## The cases

| Case | Windows | Mac | Phone, second computer | Why Linux cannot show it |
| --- | --- | --- | --- | --- |
| What a fenced process may read and write | W1 | M1 | | Each system has its own fence: MXC or restricted accounts on Windows, Seatbelt on a Mac, bubblewrap and Landlock on Linux |
| Stored sign-ins, each plugin server's own data folder, the GitHub token (K2) | W2 | M2 | | The same fences, and access lists in place of file modes on Windows |
| A plugin's own process: what it does, how it ends, a computer that cannot confine it | W3 | M3 | | Job Objects on Windows, process groups on a Mac; neither fence confines a process's network as Linux's does |
| A plugin's Python packages | W4 | M4 | | Other wheels for each system, path lengths and locked files on Windows |
| The server's journeys | W5 | M5 | | CI runs them on Linux and Windows, never on a Mac |
| The app's journeys in a browser: draft tabs, saving, unsaved edits, a new version in an open view (R2), exports (E1) | W6 | M6 | | The server under them is the system's own: file replacing, watching and paths differ |
| A hostile page stays in its frame | W7 | M7 | P1 | WebView2, WKWebView and Safari are not on Linux |
| Sound, live connections, microphone, camera | W8 | M8 | P2 | The system asks the person, and the app needs its permission |
| The same by hand in the desktop app | W9 | M9 | P2 | As above; no test drives a Mac's webview |
| Documents: conversion, fonts, preview | W10 | M10 | | The system's fonts, and the helper under the system's fence |
| Certificates | W11 | M11 | | The Windows and macOS certificate stores are read by code that does not run on Linux |
| Desktop install, HDF5 with no network (DB), update from 0.9.7.8, source install, uninstall | W12 | M12 | | Setup program and disk image, signing, the system's folders |
| The list of files the installer reads ahead | W13 | | | It is used on Windows, and lists Windows' own libraries |
| A 20 GB file on another computer | | | P3 | Runs on Linux too, but needs two computers and the space |

R2, K2, E1 and DB are packages that were in work when these briefs were written. Their cases come
from their task files, so a button or a message may have other words. Check the branch has them
before you start: each file says how.

## What is known before the first run

Read from the code on Linux at clio-agent `851ebcc33` and gact-tui `0e9f34cc5`. The files say where
each one shows.

1. **A Mac, and Windows with MXC, never count as able to confine a plugin.** `can_confine()`
   (`plugins/own_access.py`) wants the network enforcement `proxy`; macOS has `env-cooperative` and MXC
   `proxy-external`. So every card says that the plugin runs with the person's own access, and each
   tool of a plugin that is not CLIO's asks at every call. Only Windows' restricted accounts answer
   yes. Whether MXC should count is a decision to take, not a thing to change while testing.
2. **On a Mac a plugin's process can go online past CLIO's proxy.** The fence restricts files there,
   not the network. A program that ignores the proxy variables is not stopped and not recorded.
3. **The camera on a Mac.** The app declares it (`NSCameraUsageDescription`, the camera entitlement),
   added without a Mac to try it on. `macos.md` M8 checks that macOS asks once and the page gets it.
4. **CI's Windows setup cannot be installed from its artifact.** The setup carries a manifest only,
   and the runtime archive it needs is not uploaded. `windows.md` builds the setup instead.
5. **`pnpm --filter @clio/desktop tauri:build:bundled:windows-pack` cannot build.** It takes the
   source with `git archive`, which leaves out the built documents helper that the wheel must carry.
