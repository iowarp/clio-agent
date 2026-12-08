---
title: "Bring your own machine"
description: "Add your lab's machines to the relay on a protocol it already speaks, or write a new adapter for an interface the relay does not know yet."
source: https://clio.iowarp.ai/docs/relay/bring-your-own-machine/
---

# Bring your own machine

Add your lab's machines to the relay on a protocol it already speaks, or write a new adapter for an interface the relay does not know yet.

The relay reaches a computer through an adapter: SSH, Tapis, Globus Compute, IRI,
SkyPilot or its own Worker. A new machine needs one of two things.

- **A machine on a protocol the relay already speaks.** If you can reach it with
  `ssh`, or it is behind Tapis, Globus Compute or IRI, add it as an endpoint. No code.
- **A new way in.** If the facility has its own API, such as a REST job service,
  write an adapter for it: one Python class in your own package. The relay's code
  does not change.

## Add a machine on an existing protocol

On the [Compute page](docs/compute.md), choose **Add endpoint**. For a machine you
reach with `ssh`, pick its host on the **Saved** tab, which lists the hosts in your
`~/.ssh/config`. The dialog shows where the host leads, worked out by OpenSSH itself,
so it connects exactly as `ssh <host>` does in a terminal. For another protocol, use
**Your own**. Then choose **Test**, which shows the scheduler and queues it found,
and **Save endpoint**.

From a terminal:

```sh
clio-relay adapters
clio-relay site add my-cluster --adapter ssh --config '{"ssh_profile": "my-cluster"}'
clio-relay describe my-cluster
```

`adapters` lists the protocols installed and the tools each one takes. `describe`
checks that the relay reaches the machine and prints what it found. Each protocol's
page lists its settings: [SSH](docs/relay/ssh.md), [Worker](docs/relay/worker.md),
[Tapis](docs/relay/tapis.md), [Globus Compute](docs/relay/globus.md),
[IRI](docs/relay/iri.md) and [SkyPilot](docs/relay/skypilot.md).

Use **Worker** instead of SSH when the login node asks for a code on every
connection. You sign in once, and the relay reaches the worker it placed there.

## Offer the machine to everyone

The catalog is the list under **Catalog** in **Add endpoint**, and
`clio-relay site catalog` in a terminal. To add a machine to it, add a file to the
relay's `src/clio_relay/catalog/sites/` with the same fields as an endpoint, plus a
name, a description and a link to the facility's own documentation. A catalog entry
describes the facility, not one person's login: each person's `~/.ssh/config` says how
they log in, and the site's own description gives its queues.
`clio-relay site catalog --schema` prints what the file may hold. A short skill page
beside it can tell the agent what is particular about the machine, such as its queues,
accounts and file systems.

## Write an adapter

An adapter is a subclass of `BaseAdapter` from `clio_relay.adapters.base`. It names
its settings, the tools it takes, how it describes the machine and how it signs in.
A tool it leaves out is refused with `verb_not_implemented`, so you can start with
`describe` and `run` and add the rest later.

The relay finds an installed adapter through the `clio_relay.adapters` entry point.
Its repository has a template adapter for a pretend facility, with a fake of its API,
and a conformance kit that checks an adapter means the same as the others. See
[Adding a machine or an adapter](https://github.com/iowarp/clio-relay/blob/develop/docs/adding-an-adapter.md)
in the relay's repository.
