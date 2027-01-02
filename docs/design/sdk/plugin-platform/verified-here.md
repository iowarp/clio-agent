# What is already proven

For the owner. The branch `plugin-platform` was built and tried in two places: a Linux machine in the cloud ("here"), and GitHub's own
machines, which run the tests again on Linux, Windows and macOS each time we ask ("CI"). This page says what held, and where. What no machine could
show is in the three prompts: [Windows](verify-on-windows.md), [Mac](verify-on-macos.md), [phone](verify-on-a-phone.md).

The last full round of CI was on 1 January 2027, at clio-agent `130163026` and gact-tui `9a6fcb622`. All was green but one job, named at the end. Work merged later
has not been through that round; the integrator runs it again at hand-over.

The workflows, by file: **ci** = clio-agent `.github/workflows/ci.yml`; **desktop smoke** = `desktop-bundle-smoke.yml`; **Mac smoke** = `macos-bundle-smoke.yml`;
**apps** = gact-tui `.github/workflows/apps.yml`. A *journey* is a test that does what a person does, with a stand-in for the model. A "yes" is only for what the log of the work or the run itself shows.

## Security

| What holds | Here | CI Linux | CI Windows | CI macOS |
| --- | --- | --- | --- | --- |
| The agent's commands and plugins cannot read CLIO's own secrets, nor the sign-ins of yours that had a file to try | yes | ci | ci (8 of 25 kinds had a file) | Mac smoke (4 of 26) |
| They cannot go online past CLIO | yes | ci | ci, for plugins. A command cannot connect, but it can look names up, and CLIO says so | Mac smoke |
| A plugin cannot read what another plugin keeps. On Windows its programs also run in a closed room of their own | yes | ci | ci | Mac smoke |
| A plugin uses a sign-in without ever seeing it; no command sees it | yes | ci | ci | |
| The agent uses GitHub without seeing the token (with a stand-in for GitHub) | yes | ci | ci | |
| Your own Git and SSH sign-ins are asked about before use | yes | ci | | |
| CLIO answers only to who has its key, on your own computer too | yes | ci, apps | ci, for the agent's commands | |
| A hostile page cannot send anything out | yes | apps: Chromium, Firefox, WebKit and the Linux desktop app | | |
| A plugin's card, its review, and the question before it runs | yes | apps | the questions, without the screen: ci | |
| A guard sees the last form of a command, also after another plugin changed it | yes | ci | | |
| CLIO refuses to start under an organization's rules it cannot read, and says why (rules in a file of the test's own) | yes | ci | ci | |

## The plugin platform

| What holds | Here | CI Linux | CI Windows | CI macOS |
| --- | --- | --- | --- | --- |
| Plugin files: written, accepted, changed, undone, limited to a conversation or a workspace | yes | ci, apps | ci | |
| Behaviors (rules a plugin keeps by itself), commands, and records a plugin keeps | yes | ci, apps | ci, without the screen | |
| What `@` can name inside a file, and several agents in one plugin | yes | ci, apps | | |
| The nine ports of pi's extensions: that they work, not how they compare with pi | yes | ci | ci | |
| Tabs and viewers: shown in a new conversation, follow a new version, save, ask about unsaved edits | yes | apps | | |
| HDF5 files open, from the installed app and with no network | yes | desktop smoke | desktop smoke | Mac smoke |
| 3D parts, building a part with CadQuery, the study log, exports with their plugin pages | yes | apps | | |
| A plugin's servers in Python and Node, also when they start programs of their own | yes | ci | ci | |
| Word, PowerPoint and Excel without LibreOffice, compared with Microsoft Office's PDFs | yes, for the documents in the repository. Seven of a larger collection differ in known ways, listed in `tools/document-helper/patches/README.md` | | | Mac smoke: a conversion and a calculation, not compared |

With a real model, asked in plain words, CLIO wrote here: a tab for notes, a viewer for instrument scans that changed while it was open, a board that three agents shared, and a talking face that read a service's own
documentation first. Of the face, all but the picture and sound was seen here; you ran it on Windows.

## The app

| What holds | Here | CI Linux | CI Windows | CI macOS |
| --- | --- | --- | --- | --- |
| Recall, save and edit your prompts; a draft survives a switch and a reload (in a browser) | yes | apps: editing a sent message | | |
| A prompt that comes back brings its files, pictures and comments: a draft, a saved prompt, a recalled and an edited message (in a browser; merged 2 January, after the last CI round) | yes | | | |
| Each shell marks its prompt, so that CLIO knows when it is free | yes | | apps: PowerShell 7, Windows PowerShell 5.1, cmd | apps: zsh, bash |
| The desktop app builds, and its inner parts pass their tests | | apps | apps | apps |
| The texts of this work are in Spanish, Greek and Japanese (written by machine: no native reader has read them) | yes | | | |

## Install and start

| What holds | Here | CI Linux | CI Windows | CI macOS |
| --- | --- | --- | --- | --- |
| A fresh install of CLIO Desktop has its first chat, and starts again with no network | | desktop smoke (Ubuntu 22.04) | desktop smoke | Mac smoke (macOS 15 and 26), from its disk image |
| The app's seal is whole before and after use | | | | Mac smoke |
| The tests of the install and uninstall scripts | yes | Mac smoke, its first job | Mac smoke, its first job | Mac smoke, its first job |
| The server moves the plugins and conversations of an older release | | ci | ci | |
| CLIO and a run that was stopped tell the truth after a crash and a restart | yes | ci | ci | |

## Editing documents

Nothing of the document editor is in CLIO yet. What was studied and tried for it, outside CLIO, with what each study did not show, is kept in
[document-editor/README.md](document-editor/README.md), and its rows come here as each part is merged and run.

## Not proven anywhere, and not in the three prompts

- **The coder's package** is the one red job of CI. Its own part passes; the rest waits for clio-kit 2.15.1, which is not published yet.
- **Document quality on Windows and macOS.** The job exists and was skipped in every run, because the workflows that share it only build the program. The prompts ask for it.
- **The workflows `document-runtime.yml` and `install-matrix.yml`** were not run on this branch. The prompts ask for what matters of them.
- **The Linux desktop app on a real desk.** It cannot make live audio and video connections at all: its web engine lacks them.
- **Clusters and other services:** clio-relay and ParaView with your SSH keys, a real Kerberos ticket, NDP with your sign-in.
- **The nine ports beside pi** with a real model: [a brief of its own](briefs/pi-ports-live.md), which spends money.
- **Signed and notarized** Mac packages, and the signed updater: only a release makes them.
