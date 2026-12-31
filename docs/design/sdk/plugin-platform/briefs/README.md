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
| A plugin's own process: what it does, how it ends, a computer that cannot confine it | W3 | M3 | | Job Objects on Windows, process groups on a Mac; both fences share the computer's loopback, which Linux's does not |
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

1. **On a Mac, and on Windows with MXC, a fenced process reaches this computer's own ports.** Both
   refuse every connection to another computer that does not go through CLIO's proxy
   (`net_enforcement` `proxy-external`), so a plugin is confined there. But they share the computer's
   loopback, so a hostile plugin can still speak to a program that listens there: CLIO's own server,
   which asks a local caller for no token, or the proxy of another fenced program.
2. **The camera on a Mac.** The app declares it (`NSCameraUsageDescription`, the camera entitlement),
   added without a Mac to try it on. `macos.md` M8 checks that macOS asks once and the page gets it.
