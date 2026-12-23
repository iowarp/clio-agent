---
title: "Another machine over SSH"
description: "Have a Python script use the CLIO on a Linux machine you reach with ssh, and start one there when there is none."
source: https://clio.iowarp.ai/docs/python/remote-ssh/
---

# Another machine over SSH

Have a Python script use the CLIO on a Linux machine you reach with ssh, and start one there when there is none.

CLIO works where the files are. When they are on a cluster's login node or a lab server, `Remote(Ssh(...))` runs your agent there: the script stays on your machine, and the agent reads, writes and runs commands on the other one. If a CLIO already runs there, the script connects to it. If none does, the script installs and starts one.

Needs CLIO newer than 0.9.7.8 ([check your version](docs/versions.md)). [Where CLIO runs](docs/python/where-clio-runs.md) has the other places.

## A complete script

```python
from clio import Anthropic, Provider
from clio.deploy import Remote, Ssh
from clio.marketplace.default import Standard

class RunReader(Standard):
    """A reader of simulation runs that says what a run did and whether it finished."""

    model = Anthropic("claude-sonnet-5-5")  # reads ANTHROPIC_API_KEY on this machine
    max_turns = 30
```

```python
    machine = Remote(
        Ssh(args.host),
        port=args.port,
        install_root=args.install_root,
        keep=args.keep,
    )
    result = RunReader.run(
        "What did the run in this folder do, and did it finish?",
        on=machine,
        workspace=args.folder,
        model=args.model,
    )
    print(result.text)
```

The whole script is [`remote_ssh.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/remote_ssh.py):

```bash
python remote_ssh.py polaris /lus/grand/projects/wx/run12
```

`polaris` is a `Host` in your `~/.ssh/config`. You can also write the address out: `Ssh("node7.example.org", user="jane", port=2222, jump="gateway.example.org")`.

## Before the first run

`ssh polaris` must work without asking you anything, because a script never answers for a password or a code. Use a key that is loaded in your agent, and connect once by hand so that ssh knows the machine's host key.

If the machine asks for a code on every connection, let ssh share one. Add this to its entry in `~/.ssh/config`, sign in with `ssh polaris`, and run the script while that connection lasts:

```text
Host polaris
  ControlMaster auto
  ControlPath ~/.ssh/cm-%C
  ControlPersist 8h
```

The machine must run Linux and have `bash` and `curl`. The first run also needs to reach PyPI and GitHub from there.

## What the script does there

1. It looks at the port on that machine, 17800 unless you set `port`. A CLIO of the script's version is used as it is. Anything else on the port is an error, and is left alone.
2. If nothing is there, it installs the script's own CLIO version from PyPI in `install_root`, `~/.clio` by default. That takes a few minutes the first time; later runs use what is there. Another version in that folder is replaced, and its data stays.
3. It starts CLIO on that machine's loopback, so nothing is opened to the network, with a token made for this run. The key of the model your script names goes with it, over the SSH connection and never on a command line.
4. It forwards a local port to it, for as long as the script holds the connection.
5. When the script ends, the CLIO it started stops, unless another script is still using it. The installation stays. It also stops if the script is killed or the connection is lost.

The banner says which of the two happened:

```text
clio: started a CLIO server on polaris, port 17800 (this script owns it) in 14.2 s.
clio: attached to the CLIO server on polaris, port 17800 (this script does not own it).
```

| `Remote(Ssh(...), ...)` | Meaning | Default |
|---|---|---|
| `port` | The port on that machine's loopback | `17800` |
| `install_root` | The folder CLIO is installed in. Its settings, sessions and sign-ins are in there too | `~/.clio` |
| `keep` | Leave a CLIO this script started running, so the next script connects at once | `False` |
| `token` | The bearer token of a CLIO that already runs there and asks for one | none |

## Files

`workspace` is a folder on that machine. Without it, the agent works in that CLIO's default workspace. A file you pass with `files=[...]` is uploaded when it is only on your machine, and `result.artifacts` and `result.changes` are read back over the connection.

Your sign-ins are not copied there. A model that takes a key works from your machine's environment when the script starts the CLIO; one that signs in through an account, such as Claude Code, needs that sign-in on the machine itself.

## Errors

Each is raised before the run, and says what to do.

| Error | When |
|---|---|
| `SshUnavailable` | ssh could not get in. Its `reason` is `ssh_sign_in_needed`, `ssh_host_key_unknown`, `ssh_connection_failed` or `ssh_not_installed` |
| `ServerClaimFailed` | The port is held by another program, by another user, or by a CLIO of another version |
| `ServerStartFailed` | CLIO could not be installed or started there. A development build cannot be installed this way, because PyPI has only releases: start it there yourself |

A CLIO that is reachable at a URL needs no SSH: `Remote("https://clio.lab.example", token=Secret.env("CLIO_TOKEN"))` connects to it.
