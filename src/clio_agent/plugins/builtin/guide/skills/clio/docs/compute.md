---
title: "The Compute page"
description: "Add the clusters and computers the relay may use, test and save each one, sign in, set its spending rule, and edit or remove it from CLIO's Compute page."
source: https://clio.iowarp.ai/docs/compute/
---

# The Compute page

Add the clusters and computers the relay may use, test and save each one, sign in, set its spending rule, and edit or remove it from CLIO's Compute page.

The **Compute** page lists the endpoints [the relay](docs/relay/index.md) may use: the
clusters, supercomputers, cloud accounts and computers where the agent can run work
for your conversations. It is in CLIO's left bar once the relay plugin is installed.
See [Install the relay](docs/relay/install.md#in-clio).

The agent uses the endpoints you keep here. It never adds, changes or removes one.
The page and the relay's command line, `clio-relay site`, change the same endpoints.
A change made in a terminal shows on the page within a few seconds. The page follows
CLIO's language: English, Spanish, Japanese or Greek. It works before you choose a
model.

## The endpoints table

Each endpoint has one row. Under its name are its address and what the last test
found. The columns are:

| Column | What it means |
| --- | --- |
| **Protocol** | How the relay reaches it: **SSH**, **Worker**, **Tapis**, **Globus**, **IRI**, **SkyPilot** or **Local**. Each has a page under [The relay](docs/relay/index.md). |
| **Security** | **Secure** runs only reviewed [JARVIS packages](docs/relay/jarvis.md). **Open** runs what the agent writes. See [Guardrails](docs/relay/guardrails.md). |
| **Spending** | When the relay asks before it submits a job: **Ask every time**, **Ask above a limit** (a number of node-hours) or **Always allow**. A job's node-hours are its nodes times its walltime: 8 nodes for 2 hours is 16. |
| **Status** | **Ready** (answers and needs nothing from you), **Sign-in needed** (connect it from the row's menu), **Unavailable** (the relay cannot reach it now) or **Checking**. |

You can change **Protocol**, **Security** and **Spending** on the row. With **Ask
above a limit**, the relay also asks when a job sets no walltime.

The **Defaults for new endpoints** row sits at the bottom of the endpoints table and
sets the protocol, security and spending that endpoints you add later start with. Out
of the box they are **SSH**, **Secure** and **Ask every time**.

Below the endpoints table, **From `~/.ssh/config`** lists unadded hosts from your SSH
config in their own searchable, sortable group, collapsed by default and kept apart
from your saved endpoints. Picking a host opens **Add endpoint** with that host
selected.

## Add an endpoint

Choose **Add endpoint**. The dialog walks through four steps: **Site**, **Protocol**,
**Test** and **Save**.

1. **Choose a site.** Pick one of three tabs:
   - **Catalog**: facilities the relay already knows, such as **TACC Vista** or
     **ALCF Polaris**. The relay fills in the address, protocol and skill. Over SSH or
     Worker, it uses your own `~/.ssh/config` host for the site's address, and asks
     for one if you have none.
   - **Saved**: a searchable, sortable list of the hosts in your `~/.ssh/config`
     (collapsed by default) and any endpoints you removed earlier.
     Pick one, and the dialog shows where it leads, for example **Connects to
     jdoe@ares.cs.iit.edu, port 2222, through bastion**. OpenSSH itself works this
     out (`ssh -G`), so `HostName`, `User`, `Port`, `ProxyJump`, `Host *` and `Match`
     apply exactly as they do in a terminal, on every system.
   - **Your own**: a computer of your own. Give it a **Name**, an **Address** and a
     **Protocol**.
2. **Choose a protocol.** A catalog site starts with the one it suggests. Each
   protocol shows only the settings it takes. For Worker, **Link mode** picks how the
   worker's link is carried (`ssh` by default when no rendezvous is set). The protocol
   pages list every setting.
3. **Test.** The relay reaches the site with these choices and says what it found:
   the scheduler and its queues, for example Slurm with 3 partitions on Ares, or that
   the account has no allocation. If the site is on a private address, CLIO's
   [network fence](docs/relay/install.md#reaching-your-machines-through-clios-network-fence)
   asks whether the relay may connect there. The question appears in the dialog, and
   you answer it there.
4. **Save endpoint.** It stays off until a test of the same choices passes. If you
   change a choice after testing, the dialog says **Test it again before you save
   it**. A saved endpoint whose test passed reads **Ready**.

You do not type your login name or the site's queues into a catalog entry: your
`~/.ssh/config` says how you log in, and the site's own description gives its queues.

A site that needs a sign-in can still be saved. Its row then reads **Sign-in needed**,
and you connect it from the row's menu. If another endpoint already reaches the same
computer the same way, the dialog offers to update it instead of adding a copy.

## The row's menu

- **Connect** signs in. For SSH and Worker endpoints, sign-in runs inside the Compute
  dialog, and only asks you for input if SSH prompts for a password, passphrase or
  one-time code. Where CLIO holds the account, as with Globus, CLIO's own sign-in is
  used; other web logins open a sign-in page. See [Asks and sign-in](docs/relay/asks.md).
- **Test** checks that the relay can reach the endpoint and run there, and shows what
  it found: **Ready**, **Missing an allocation**, **Needs a sign-in**, **Unreachable**
  or **Not configured**.
- **Edit** opens the endpoint's settings in a dialog: its name, address, security,
  spending, skill, default account and queue, and one tab per protocol. On another
  protocol's tab, **Also reach it this way** keeps a second protocol ready, for
  example SSH as well as Tapis for a TACC system.
- **Remove** asks first: **Remove Ares from your endpoints? Its operations stay on
  record.** The message after removing it offers **Undo**.

If the relay cannot read one endpoint, that row reads **Unavailable** with the reason,
and the rest of the page keeps working.

## Where endpoints and sign-ins live

The relay keeps your endpoints in the plugin's own data folder. To change them from a
terminal, see [Use CLIO's endpoints from a terminal](docs/relay/install.md#use-clios-endpoints-from-a-terminal).

Sign-ins for reaching an endpoint go to your system's keyring. Where no keyring works,
such as inside CLIO's sandbox on Linux, the relay keeps them in a file only you can
read. Ask the agent to describe the relay to see which one it uses.

To let jobs or a remote CLIO on a saved endpoint use your model keys or data-source
accounts (such as Anthropic, ALCF, GitHub, or Globus), open **Settings → Security**,
**Providers**, or **Data sources** and choose **Share with a machine…**. See
[Sign-ins and other machines](docs/credentials.md).

> **Caution: The page is for you**
>
> The page's buttons and pickers work only from the page. The agent cannot press them.
> A button from an old view refreshes the page instead of acting, and says
> **That button was out of date, so the page has been refreshed.**
