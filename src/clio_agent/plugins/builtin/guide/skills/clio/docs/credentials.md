---
title: "Sign-ins and other machines"
description: "How CLIO stores your API keys and account sign-ins in its vault, shares scoped copies with a cluster or cloud host, renews rotating tokens from this computer, and takes access back."
source: https://clio.iowarp.ai/docs/credentials/
---

# Sign-ins and other machines

How CLIO stores your API keys and account sign-ins in its vault, shares scoped copies with a cluster or cloud host, renews rotating tokens from this computer, and takes access back.

When you save an API key or sign in to a model provider or data source, CLIO keeps
that secret in one vault on your computer. When your work moves to another machine
configured on [the Compute page](docs/compute/overview.md) — whether a single CLIO session on a
cloud host or many agents running across cluster nodes — you can share chosen sign-ins
with that machine for a bounded time and take them back whenever you finish.

## How sign-ins are stored on this computer

Open **Settings → Security** to check where CLIO stores your credentials.

![Settings, Security: Credential storage shows Active store Stored in Windows Credential Manager and Storage policy System credential store preferred; On other machines shows Ares Working with Anthropic and GitHub expanded; Maintenance shows Migrate saved credentials](plugin-asset://guide/captures/security-active-share.webp)
*Settings → Security shows the active credential store, every machine currently holding shared sign-ins, and the one-click migration for older credential files.*

![The same Settings, Security view on a narrow phone screen, showing Stored in Windows Credential Manager, the expanded Ares row with Working and Take back, and Migrate saved credentials](plugin-asset://guide/captures/security-active-share-phone.webp)
*Settings → Security on a narrow screen.*

Under **Credential storage**:

- **Active store** names where secrets live on this computer: **macOS Keychain** on
  macOS, **Windows Credential Manager** on Windows, or **Secret Service** on Linux
  desktops. When no system credential store is available — for example, on a headless
  server without a keyring — CLIO falls back to a file (`0600` permissions, readable only
  by your OS user) inside your [user configuration folder](docs/configuration.md). Because
  an unencrypted file is less secure, **Settings → Security** flags **Unencrypted file**
  with the warning **Sign-ins are saved in an unencrypted file** and offers **Use an
  encrypted vault** so you can protect saved sign-ins with a passphrase instead. **Turn
  off…** in the same place moves them out of the vault again, to your system credential
  store or, where there is none, to the file.
- **Storage policy** defaults to **System credential store preferred**, using your OS
  credential store whenever available.
  Your organization can require a system credential store, or that one or an encrypted
  vault. CLIO then does not use the unencrypted file. Sign-ins you saved there before move
  to the store the policy allows, as soon as it can be used, and the file is removed. Until
  then the file stays as it is, and CLIO says why you are signed out and what to do: unlock
  the encrypted vault, or ask for a system credential store.
- **Migrate saved credentials** under **Maintenance** imports keys and tokens left by
  earlier versions (such as `provider_api_keys.json` or `~/.codex/auth.json`) into the
  vault so they sit in one place.

![Settings, Security when no OS keyring is available: the Sign-ins are saved in an unencrypted file warning banner sits cleanly above the Settings window, Active store is flagged Unencrypted file, and the card offers the Use an encrypted vault button](plugin-asset://guide/captures/security-file-fallback.webp)
*When no system credential store is available, Settings → Security flags the Unencrypted file fallback as less secure, shows the top warning banner cleanly above the Settings window, and offers Use an encrypted vault.*

If an environment variable such as `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `GH_TOKEN`
is set when CLIO starts, CLIO uses it for local calls and marks that row **Read from
environment**, without writing it to disk or copying it to other machines unless you
save a key in the vault.

## Check which sign-ins can be used on other machines

Open **Settings → Providers** for model keys and subscriptions, or **Settings → Data
sources** for storage and repository accounts. Each row reports where the credential is
stored and how it behaves on another machine.

![Settings, Providers: Anthropic API, GitHub Copilot, and ALCF Sophia through Tara show Stored in Windows Credential Manager with toggles under On other machines; Google Vertex AI and AWS Bedrock show Managed by Host cloud sign-in and Not used on other machines](plugin-asset://guide/captures/providers.webp)
*Settings → Providers shows where each model key or sign-in lives and whether it can be shared with another machine.*

![Settings, Data sources: Google Drive, Globus, GitHub, and National Data Platform show Ready; below, On other machines lists Ares as Working and Cloud Host as Needs this computer](plugin-asset://guide/captures/data-sources.webp)
*Settings → Data sources lists connected accounts alongside the machines currently holding shared sign-ins.*

Each sign-in falls into one of four behaviors when shared:

| Label in the app | What it means | Examples |
| --- | --- | --- |
| **Works on any machine** | The secret does not expire on a short timer, so the shared copy works independently until your sharing window ends or you take it back. | OpenAI, Anthropic, Gemini, OpenRouter, NVIDIA NIM, GitHub Copilot |
| **Stays signed in on its own until …** | The access token carries its own lifetime (such as 48 hours for ALCF). The remote copy works on its own until that time, and this computer pushes fresh tokens ahead of expiry. | Argonne / ALCF (Sophia, Metis), Globus, Google Drive, National Data Platform |
| **Renews through this computer** | Renewing the token replaces the previous token everywhere. Only this computer holds the refresh token; each time it renews, it sends the new access token to every machine holding a copy. | GitHub, Codex |
| **Not used on other machines** | Bound to a local CLI login or cloud host identity on this computer, so CLIO never copies it elsewhere. Sign in directly on the target machine if you need it there. | Claude Code, Google Vertex AI, AWS Bedrock |

Use the switch on any provider row in **Settings → Providers** to turn cross-machine
sharing off for that specific sign-in even when you share others.

## Share sign-ins with a cluster or cloud host

You can share sign-ins from **Settings → Security**, **Settings → Providers**, or
**Settings → Data sources** — all three open the same **On other machines** controls.

1. **Open the share dialog.** Choose **Share with a machine…**.

2. **Pick the machine and the sign-ins.** Choose a saved endpoint under **Machine**
   (added on [the Compute page](docs/compute/overview.md)), check the accounts under **Sign-ins
   to share**, and pick a duration under **Share until** (such as **4 hours** or **24
   hours**). Sign-ins that cannot leave this computer appear dimmed under
   **Unavailable on other machines** with the reason.

   ![Share sign-ins with a machine dialog: Machine set to Ares, Anthropic and GitHub checked under Sign-ins to share, Claude Code listed under Unavailable on other machines, Share until set to 4 hours, How each sign-in behaves showing Anthropic Works on any machine and GitHub Renews through this computer, and Share sign-ins button](plugin-asset://guide/captures/share-dialog.webp)
*Choose the target machine, which sign-ins to send, and when access ends. Before sharing, How each sign-in behaves summarizes how each selected credential stays working.*

   ![The Share sign-ins with a machine sheet on a phone screen with Ares, Anthropic and GitHub selected, Share until 4 hours, and Share sign-ins](plugin-asset://guide/captures/share-dialog-phone.webp)
*The same dialog on a phone.*

3. **Check how rotating sign-ins renew.** Under **How each sign-in behaves**, a
   rotating account such as GitHub reads **Renews through this computer** as neutral
   information. Hover or focus the info icon to see the renewal window.

   ![Share sign-ins with a machine dialog with the info tooltip open over GitHub Renews through this computer: The shared copy stays working while this computer can reach the machine to renew it (each renewal lasts about 6 hours)](plugin-asset://guide/captures/share-renew-tooltip.webp)
*The info tooltip explains that this computer renews the rotating sign-in and pushes each fresh token to the remote machine.*

4. **Send the copy.** Choose **Share sign-ins** (check **Don't ask again for Ares** if
   you want future runs to reuse this approval on that endpoint). CLIO delivers the
   scoped secrets over the endpoint's [relay](docs/compute/overview.md) connection into a private
   vault folder on that machine (`0700` directory and `0600` files, written
   atomically). Secrets are never passed on command lines or in job environment
   variables.

## How one remote CLIO or a multi-node job uses the copy

Once shared, the machine row under **On other machines** reads **Working**. Choose the
row to expand which sign-ins are on that machine and the exact time access ends.

On the remote machine, only the current access token and its metadata are stored —
never your refresh token. That design handles both ways you run remote work:

- **A single CLIO or tool run on a cluster or cloud host** reads the credential from
  the machine's private vault folder just as local tools do, including `gh` commands
  using your GitHub sign-in and model calls using your chosen provider.
- **Many agents across compute nodes** (such as a Slurm job spanning several nodes that
  share a home filesystem) all read the same current access token from the site vault
  without racing to refresh OAuth tokens or invalidating your sign-in on this computer.

## Renewals and unreachable machines

While a share is active, this computer checks token lifetimes in the background. Before
an OAuth token expires — or whenever a rotating token such as GitHub renews — this
computer refreshes the credential once in your local vault and pushes the renewed
access token to every machine holding a copy.

If a machine is offline, behind a disconnected VPN, or otherwise unreachable when a
renewal needs to be delivered, CLIO leaves your other machines running and marks only
the affected row **Needs this computer**, naming what could not be delivered.

![Settings, Security: under On other machines, Ares shows Working, while Cloud Host shows an amber warning Needs this computer with the detail Could not reach Cloud Host to send the renewed GitHub sign-in](plugin-asset://guide/captures/needs-this-computer.webp)
*When a machine cannot be reached to deliver a renewed token, its row turns amber with Needs this computer and states the reason, while reachable machines keep working.*

![Settings, Security on a phone screen showing Ares Working and Cloud Host Needs this computer on single status lines](plugin-asset://guide/captures/needs-this-computer-phone.webp)
*Status labels stay compact on narrow screens as well.*

As soon as this computer can reach that machine again, the next renewal push updates
the remote vault and clears the warning.

## Take access back or let it expire

Every shared copy ends automatically at the **Until** time shown on its row. When that
time arrives, CLIO stops renewing the share, deletes the shared entries from the remote
machine's vault folder, and moves the row into the collapsed ended list.

To end access early, choose **Take back** on the machine's row:

- **When the machine is reachable**, CLIO deletes the remote copy immediately and moves
  the record to **Ended** under the collapsed ended sharing records summary.
- **When the machine cannot be reached right now**, CLIO stops sending renewals at
  once, marks the row **Taking back**, and deletes the saved copy on that machine the
  next time it becomes reachable.

A machine you chose **Don't ask again** for has a row of its own, **Ares does not ask**.
Choose **Ask again** there and its next run asks you before it gets sign-ins. What is
shared with it now stays until you take it back.

![Settings, Security after choosing Take back: Cloud Host reads Taking back with an explanation that renewals stopped and the remote copy will be removed when reachable, while 1 ended sharing record expands to show Ares Ended](plugin-asset://guide/captures/after-takeback.webp)
*After Take back: Ares was reachable and moved immediately to Ended; Cloud Host was offline, so renewals stopped immediately and Taking back queues remote deletion for when it reconnects.*

> **Tip: Signing out locally**
>
> Signing out of an account or deleting an API key on this computer also ends its shared
> copies: CLIO stops renewing that credential and removes it from reachable machines.

## Next steps

- [The Compute page](docs/compute/overview.md): Add and test the clusters and cloud hosts you share sign-ins with.
- [Choose a model](docs/connect-a-model.md): Connect cloud APIs, subscriptions, or research computing models.
- [Connect a data source](docs/working-with-files.md): Sign in to Google Drive, GitHub, Globus, or NDP.
- [Approvals, limits and network](docs/compute/approvals-and-limits.md): See how relay handles endpoint logins, approvals and the clio-relay CLI.
