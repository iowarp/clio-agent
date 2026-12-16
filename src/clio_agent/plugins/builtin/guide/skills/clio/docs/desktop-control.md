---
title: "Let CLIO operate desktop applications"
description: "Let CLIO's agent open programs, read their windows, click and type on the computer CLIO runs on, with the driver you choose, and what it asks of you."
source: https://clio.iowarp.ai/docs/desktop-control/
---

# Let CLIO operate desktop applications

Let CLIO's agent open programs, read their windows, click and type on the computer CLIO runs on, with the driver you choose, and what it asks of you.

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

## Two drivers

A driver is the program that operates the desktop. CLIO's agent uses one of two, and each
is a [connector](docs/connectors.md) you add the first time it is needed.

| Driver | How it works | Works on |
|---|---|---|
| **Cua Driver** | Works in the background while you keep using the computer, where the application allows it, and says when an action needs the foreground. | X11, Wayland, Windows, macOS |
| **Hybrid Computer Use** | Sends real mouse and keyboard input to the desktop. It is faster when the desktop is left alone, and it takes over your pointer and keyboard while it works. | X11, Windows, macOS. Not Wayland |

When you have not said whether you will keep working, the agent asks, with both choices in
one question. Say you will keep working, and it uses Cua Driver. Say you will step away, and
it can use Hybrid Computer Use.

The first Hybrid Computer Use release has no macOS build. On a Mac, the agent offers Cua
Driver.

## What you are asked, in order

1. **Add the Desktop control plugin.** The agent offers it from a plain request such as
   "open the spreadsheet and fill in the totals". The offer card shows the agent's reason.
   Choose **Add**, or **Not now** to leave things as they are. The plugin holds the agent's
   method for choosing a driver and for giving the desktop back.

2. **Approve the install of a driver.** If the driver you need is not on the computer, the
   agent asks to run its installer. The approval shows the exact command, and you decide.
   Installs are per user and need no change to the rest of the computer. Hybrid Computer
   Use's installer checks what it downloads against the release's published checksums.
   Cua Driver's installer comes from its pinned release, and the agent checks each file it
   fetches before anything runs.

   For Cua Driver on Windows, the agent leaves out the task that would start the driver's
   service every time you sign in, so Windows shows no administrator prompt. The connector
   works without it. If you want the driver to reach Microsoft Store apps or to be used from
   a command line, tell the agent, and it installs the task, which Windows asks you to
   approve once. Cua Driver's usage reporting is turned off, and the installer does not
   change your `PATH` or connect other agents to the driver.

3. **Add the connector.** The agent offers the driver's connector with the driver's
   location already filled in, so its server never starts without it. You can change the
   location on the card before you choose **Add**.

4. **Answer the one-time question about the sandbox.** When you choose **Add**, and before
   the connector's server starts, CLIO asks whether that server may run outside the
   sandbox. A desktop driver has to: it reads other applications' windows and sends them
   input, which the sandbox otherwise blocks. The question is a second card beside the
   first; the **Add** card waits until you answer it. Your answer is kept for that
   connector. If its command changes later, CLIO asks again.

5. **Keep your hands off when the driver takes the desktop.** Before Hybrid Computer Use
   starts sending real input, or Cua Driver needs the foreground, the agent tells you to
   leave the mouse and keyboard alone. When the task ends, it says the desktop is yours
   again. Opening an application brings its window to the front with either driver.

If a window moves or changes while Hybrid Computer Use is working, the driver refuses
input that was planned from the older view, and the agent reads the screen again before it
goes on. Your own typing during its work can land in the application it is driving, and
its clicks can land in yours.

On Windows, CLIO's sandbox does not let a program inside it open a window on your desktop.
To open an application the agent asks to run that one command outside the sandbox, and the
approval shows the command.

## What stays with you

The agent does not handle these. It tells you what is waiting and continues when you say it
is done.

- **Windows approval prompts (UAC)** and other secure prompts that no program can read.
- **Passwords and one-time codes.**
- **The macOS permissions.** The driver needs Accessibility and Screen Recording. You grant
  them once in System Settings, under Privacy & Security, to Hybrid Computer Use's
  `ComputerUseProvider` app or to `CuaDriver`. A later update of the same driver keeps them.

## What the agent shows you

The two drivers see different amounts of your screen. Cua Driver reads and captures the
window it is working in. Hybrid Computer Use takes a picture of the whole desktop, every
monitor, each time it looks at the screen, so whatever else is open there, such as mail or
messages, becomes part of the conversation and is kept with it. Close or minimize what you
do not want seen before a Hybrid Computer Use task, or choose Cua Driver.

## Where it works

| Your computer | Cua Driver | Hybrid Computer Use |
|---|---|---|
| Linux with X11 | Yes | Yes |
| Linux with Wayland | Yes. How much it reaches depends on your desktop environment | No |
| Windows | Yes | Yes |
| macOS | Yes | No macOS build yet |

CLIO has to be able to reach your desktop session. On a computer with no desktop session,
such as a server reached over SSH, or when CLIO runs outside your session, the connectors
show **Not available on this computer** in **Settings → Extensions**, with the reason. They
have no **Enable** button until that changes.

The **Infrastructure** page shows each computer's desktop on its card, for example
**Desktop: X11 session** or **No desktop session**. When CLIO cannot reach the session, the
card says so. See [Managed infrastructure](docs/managed-infrastructure.md).

## When Windows refuses the driver

The Windows build of Hybrid Computer Use is not signed. Most computers run it. A computer
with Smart App Control, or with an App Control policy from an administrator, refuses to start
it. CLIO cannot override that. The connector reports that the computer's security policy
refused to run the file, with the file's path, and the agent offers Cua Driver instead,
whose Windows programs are signed.

Turning a Windows protection off is your decision about your computer's security. The agent
does not suggest it.

## Scripts

A [script run](docs/scripts.md) has nobody to answer a card or a question. It can operate
the desktop with a driver that you already installed, added as a connector and allowed to run
outside the sandbox. It cannot install a driver, add a connector or answer the sandbox
question by itself, and it cannot open an application with a command outside the sandbox,
so it opens one through the driver instead. When one of those is missing, the run reports what a person has to do
first. Set the driver up once in a conversation, and scripts can use it.

## Remove a driver

Ask the agent to remove it. Each driver has its own uninstaller, and the agent runs it with
your approval, the same way it ran the installer. Afterward the connector still exists but
has nothing to start. It says so, and you can add the driver again when you need it.

- [Connectors](docs/connectors.md): Add, turn on and set up connectors.
- [Choose what CLIO may do](docs/permissions.md): Approvals, the sandbox and what each one allows.
- [Write a connector entry](docs/sdk/connectors.md): The entry fields for a desktop connector.
