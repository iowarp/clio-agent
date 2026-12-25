# clio-coder

Standalone Coding Agent package for CLIO, running `vercel-labs/fx` over ACP
with direct provider requests, Git worktree isolation, diff review, and
branch landing.

## Run without the CLIO application

Install this directory as a Python package (`uv pip install ./src/clio_coder`)
and provision the native binary with `clio-coder-fx`. To use a running local
OpenAI-compatible model without a login, run from a Git repository:

```bash
clio-coder --model MODEL_ID --local-url http://127.0.0.1:1234/v1 ask "Fix the failing checkout calculation"
clio-coder --model MODEL_ID --local-url http://127.0.0.1:1234/v1 acp --session my-project
```

`ask` starts at HEAD, prints the new branch and worktree to stderr, and leaves
them for review even if the engine fails. It requests permissions interactively;
it does not grant unattended write access. `acp` speaks JSON-RPC on stdio. Its
client supplies the working directory, permissions and MCP servers and must
provide its own isolation. Reuse the state key and the peer's session ID for
`session/load`. Standalone state lives under `CLIO_CODER_STATE_DIR` when set.

Standalone use requires `--local-url` and does not borrow CLIO's sign-in.
The installed Code plugin instead uses the session's provider and model,
or CLIO's configured selection when none is specified.

For both Code and delegated tasks the pinned engine sends inference directly
to the selected endpoint. CLIO resolves the current sign-in for each auth
request over the private ACP pipe. The engine's command helper receives a
short-lived result through a local socket after the supervisor verifies its
parent, executable and arguments. No provider key goes in the worktree,
engine settings, command line or environment. There is no model proxy fallback.

The engine supports anonymous and Bearer-authenticated Chat Completions,
Responses and Messages routes, including Copilot's model-specific protocol
and integration headers, and Vertex's model prefix. It supplies its own
User-Agent and Accept headers. Routes requiring other body rewrites (Codex),
API-key-only headers
(Azure OpenAI and direct Anthropic), or a non-HTTP SDK (Claude Code) cannot
use this engine. CLIO reports the incompatibility instead of changing providers.

There is no engine selector. Other ACP peers belong to their own plugins,
not to the Code tab or `clio-coder`.

## Ownership & Isolation

`clio-coder` is an independent Python package (`clio_coder`). CLIO core
(`clio_agent`) never imports `clio_coder` statically; instead, the thin
marketplace `coding` plugin declares `clio_coder.launcher:CoderLauncher`
and CLIO's generic `ExternalAgent` ACP runtime loads it dynamically.
Both direct sessions and delegated tasks start the installed `clio-coder acp`
console script. Missing scripts and unexpected ACP identities stop startup.
Only `clio-coder` starts the engine, negotiates asking mode, appends thread
instructions, and translates non-content hook events and steering receipts.

The installed worker carries CLIO's scoped MCP tools over the same ACP pipe.
The engine sees a private stdio server, not a host address or bearer token.
CLIO binds tool calls to the originating session, its worktree and its normal
permission gate. The worker still needs network access to the chosen provider;
CLIO does not relax the sandbox or switch to a different provider.
On Linux with an isolated network namespace, a provider on host loopback
needs its exact `host:port` in `sandbox.forward_tcp` and the workspace's
normal network approval. This forwards TCP, not model requests: the engine
still speaks the provider protocol and authenticates directly.

The connected agent writes Git objects in the linked worktree's private store.
The launcher promotes verified objects for review without moving the base
branch. `GET /v1/sessions/{sid}/external-agent/diff` compares the checkout
with its starting commit, including committed changes and untracked files.
An added file stays `A` after commit even when `dirty` is false. To land a
clean branch, POST `{"strategy":"ff_only"}` to
`/v1/sessions/{sid}/external-agent/land`. With `auto`, a conflicting merge
returns `landed: false` and the conflicting paths without changing the base.

A completed reply's `external_agent.checkpoint` metadata records which
rewind modes are available. `paired` restores files and a fork of native
history; `files` keeps the conversation; `summary` starts a new engine session
with excerpts of the kept conversation and leaves files alone. Before swapping,
CLIO archives the continuation and records the peer's recovery snapshot. An
interrupted restore blocks turns and landing. To restore the prior state, POST
`{"mode":"recover","message_id":"<pending_rewind.message_id>"}` to the same
`/v1/sessions/{sid}/rewind` endpoint. Recovery requires the original plugin,
worktree and archive, and passes through the same destructive-action gate.

## Thread profiles

In an idle local Code thread, the shared command menu offers:

- `/workspace list`, `add PATH`, `remove PATH` or `clear` for additional
  read-only directories. Adding a directory checks the host's file policy
  and does not extend the worker's write grants.
- `/skills list`, `path`, `show NAME`, `create NAME "instructions"` or
  `remove NAME`. Removal keeps supporting files. `install SOURCE [--skill NAME]`
  starts a coding turn with a policy-approved folder or credential-free HTTPS
  URL. Only a matching completed native installation counts as success.
- `/mcp list`, `add NAME URL`, `add NAME -- /absolute/program [args]` or
  `remove NAME`. Do not put credentials in URLs or arguments. The host
  does not supply credentials, headers or environment entries for these servers.

Workspace and MCP edits run through the installed `clio-coder profile` in
a disposable, network-denied profile. Changes apply on the next launch.
Registrations stay with the thread and are excluded from session exports.
WSL has no host profile management.

`CLIO_CODE_FX_PROFILE_MCP_SERVERS` optionally names individual servers in
`~/.fx/mcp.json` (override with `CLIO_FX_PROFILE_MCP_PATH`), separated by
commas. Only those entries are sent over ACP. Wildcards, missing entries,
credential-bearing configurations and duplicate names stop launch.

## Platform Support

- **Linux / macOS**: `clio-coder` runs the release-pinned `fx` binary natively.
  `CLIO_FX_BIN` must be an absolute path matching the platform's pinned digest.
- **Windows (interim CLIO connection)**: the Windows `clio-coder.exe` entry
  point starts the pinned Linux engine inside a confined WSL2 guest with
  `/usr/bin/python3` (also required with bubblewrap) and two-way path
  translation. CLIO also requires protected execution for the Windows process
  that starts the guest. If the guest is ready but host protection is not set
  up, select **Set up protected execution** in Infrastructure > CLIO hosts >
  Protected execution. Restart CLIO if prompted, then check Code availability
  again. CLIO runs `clio-coder check-wsl --distro NAME` inside the Windows
  sandbox as well. A check from your own terminal is not sufficient. Both
  native MXC and the elevated sandbox can report `Wsl/E_ACCESSDENIED` even
  when the guest works in your terminal. This means the protected launch was
  denied, not necessarily that the distribution is missing or belongs to a
  different account. Reinstalling the guest is not a remedy for that refusal.
  Neither sign-in nor CLIO's MCP tools
  require mirrored networking. A provider on Windows localhost still needs
  an address reachable from the guest. There is no pinned native Windows engine.

## Provisioning Pinned `fx`

```bash
clio-coder-fx --if-missing                               # Linux / macOS, fx 0.0.21
python -m clio_coder.fx_packaging --wsl                  # Install pinned fx into an existing WSL2 distro
python -m clio_coder.fx_packaging --wsl-import D:\clio-wsl-distro  # Import pinned Ubuntu 26.04.1 LTS WSL2 distro (bootstraps Git >= 2.48 via apt + pinned fx)
```

`--wsl-import <DIR>` downloads (or verifies via `--rootfs-archive <TAR_GZ>`) the
pinned Ubuntu 26.04.1 LTS `ubuntu-base` rootfs tarball, imports it as a WSL2
distro (`clio-coder` by default, override with `--distro <NAME>`), installs
`git`, `python3`, and `ca-certificates` via `apt-get` (requires package repo
access even with a local archive), and installs the pinned Linux `fx` binary.
