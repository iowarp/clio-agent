---
title: "Let CLIO operate desktop applications"
description: "Let CLIO's agent open programs, read their windows, click and type on the computer CLIO runs on, and what it asks of you."
source: https://clio.iowarp.ai/docs/desktop-control/
---

# Let CLIO operate desktop applications

Let CLIO's agent open programs, read their windows, click and type on the computer CLIO runs on, and what it asks of you.

> **Note: Development build**
>
> Desktop control is in the development build. v0.9.6.6 does not have it. See
> [Features and versions](docs/versions.md).

CLIO's agent can operate desktop applications on the computer CLIO runs on: open a
program, read what its windows show, click, type, and check the result. Use it for a step
that no [connector](docs/connectors.md), file or command reaches, such as a menu with no
command behind it or a dialog only the application shows.

It is the slowest route. When a connector, a command or the file itself can do the job,
the agent takes that route, because it is faster and can be checked more precisely. You
only see the desktop being operated when nothing more precise exists.

## The driver

The driver is the program that operates the desktop. CLIO's agent uses **Cua Driver**, a
[connector](docs/connectors.md) you add the first time it is needed. It opens the
application behind your own window and works on its controls by name, so you can keep using
the computer. It works on X11, Wayland, Windows and macOS.

Some steps need the foreground, which is your keyboard focus: work inside an Office
document (a click in a spreadsheet cell or on a ribbon command brings that application
forward), a canvas, and sometimes a menu's popup. The agent asks before a step that takes
the foreground, and says when it is done. A spreadsheet or document is normally changed as
a file, not through its window.

## What you are asked, in order

1. **Add the Desktop control plugin.** The agent offers it from a plain request such as
   "open the spreadsheet and fill in the totals". The offer card shows the agent's reason.
   Choose **Add**, or **Not now** to leave things as they are. The plugin holds the agent's
   method for operating the desktop and for giving it back.

2. **Approve the install of the driver.** If Cua Driver is not on the computer, the
   agent asks to run its installer. The approval shows the exact command, and you decide.
   Installs are per user and need no change to the rest of the computer. The installer comes
   from Cua Driver's pinned release, and the agent checks each file it fetches before
   anything runs.

   On Windows, the agent leaves out the task that would start the driver's
   service every time you sign in, so Windows shows no administrator prompt. The connector
   works without it. If you want the driver to reach Microsoft Store apps or to be used from
   a command line, tell the agent, and it installs the task, which Windows asks you to
   approve once. Cua Driver's usage reporting is turned off, and the installer does not
   change your `PATH` or connect other agents to the driver.

3. **Add the connector.** The agent offers the Cua Driver connector with the driver's
   location already filled in, so its server never starts without it. You can change the
   location on the card before you choose **Add**.

4. **Answer the one-time question about the sandbox.** When you choose **Add**, and before
   the connector's server starts, CLIO asks whether that server may run outside the
   sandbox. A desktop driver has to: it reads other applications' windows and sends them
   input, which the sandbox otherwise blocks. The question is a second card beside the
   first; the **Add** card waits until you answer it. Your answer is kept for that
   connector. If its command changes later, CLIO asks again.

5. **Keep your hands off when the driver needs the foreground.** Before a step that takes
   the foreground, the agent tells you to leave the mouse and keyboard alone. When the task
   ends, it says the desktop is yours again.

The driver opens applications itself. If the agent has to start one with a command
instead, on Windows that command has to run outside CLIO's sandbox, and the approval shows
it.

## What stays with you

The agent does not handle these. It tells you what is waiting and continues when you say it
is done.

- **Windows approval prompts (UAC)** and other secure prompts that no program can read.
- **Passwords and one-time codes.**
- **The macOS permissions.** The driver needs Accessibility and Screen Recording. You grant
  them once in System Settings, under Privacy & Security, to `CuaDriver`. A later update of
  the same driver keeps them.

## Where it works

| Your computer | Cua Driver |
|---|---|
| Linux with X11 | Yes |
| Linux with Wayland | Yes. How much it reaches depends on your desktop environment |
| Windows | Yes |
| macOS | Yes |

CLIO has to be able to reach your desktop session. On a computer with no desktop session,
such as a server reached over SSH, or when CLIO runs outside your session, the connector
shows **Not available on this computer** in **Settings → Extensions**, with the reason. It
has no **Enable** button until that changes.

The **Infrastructure** page shows each computer's desktop on its card, for example
**Desktop: X11 session** or **No desktop session**. When CLIO cannot reach the session, the
card says so. See [Managed infrastructure](docs/managed-infrastructure.md).

## Scripts

A [script run](docs/scripts.md) has nobody to answer a card or a question. It can operate
the desktop with Cua Driver, if you already installed it, added it as a connector and
allowed it to run outside the sandbox. It cannot install a driver, add a connector or answer the sandbox
question by itself, and it cannot open an application with a command outside the sandbox,
so it opens one through the driver instead. When one of those is missing, the run reports what a person has to do
first. Set the driver up once in a conversation, and scripts can use it.

## Remove the driver

Ask the agent to remove it. The agent runs Cua Driver's uninstaller with your approval,
the same way it ran the installer. Afterward the connector still exists but
has nothing to start. It says so, and you can add the driver again when you need it.

- [Connectors](docs/connectors.md): Add, turn on and set up connectors.
- [Choose what CLIO may do](docs/permissions.md): Approvals, the sandbox and what each one allows.
- [Write a connector entry](docs/sdk/connectors.md): The entry fields for a desktop connector.
