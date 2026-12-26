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
Both direct sessions and delegated tasks use the installed `clio-coder acp`
worker, running in the dedicated guest on Windows. Missing scripts and
unexpected ACP identities stop startup.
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
CLIO archives the continuation and records the peer's recovery snapshot. If
CLIO receives a pre-write refusal, no recovery is needed. For a file
collision, move the conflicting file aside before retrying. A lost reply
or interrupted restore blocks turns and landing. To recover, POST
`{"mode":"recover","message_id":"<pending_rewind.message_id>"}` to the same
`/v1/sessions/{sid}/rewind` endpoint. Recovery requires the original plugin,
worktree and archive, and passes through the same destructive-action gate.
If the worktree's snapshot still shows that Code never started writing,
recovery leaves the checkout alone. Once writes may have begun, or for older
snapshots without that distinction, it restores the pre-rewind checkout.
If the recovery reply is lost, retrying completes the pending operation without
reapplying a finished restore over newer edits. Saved turn checkpoints remain
reusable.

Other live views receive the settled checkpoint state in `session.upserted`
(GACT 0.3). An interrupted rewind exposes `metadata.external_agent.pending_rewind`
with the target message ID. Recovery sends `session.rewind` with an empty
`deleted_message_ids` list so clients can reload the transcript without sending
its contents on the stream. If files still need recovery, the session remains
pending even after the transcript is restored.

For `files`, `paired` and recovery that restores files, CLIO requires the
connected Code runtime to advertise `_meta.checkpoints.idempotentRecovery: true`
alongside `supported: true` during ACP initialization. An older runtime can
still open sessions and use `summary` when no recovery is pending.

On Windows the guest receives its own copy of Code at import. Updating the
host does not update that copy. If you see `checkpoint_peer_incompatible`,
keep the original guest, worktree and pending recovery intact. Save any newer
edits separately: an older runtime may already have completed a restore without
recording that fact. Ask your administrator for a compatible runtime for the
original guest before retrying. A separate, newly provisioned guest works for
new sessions, but does not migrate an existing session or its history.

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
- **Windows (CLIO connection)**: provision a dedicated WSL2 distribution
  with the full CLIO installation. The protected Windows `clio-coder.exe`
  client connects to a per-worker guest peer over authenticated loopback TLS;
  the client never invokes WSL. The guest runs the pinned Linux engine under
  CLIO's Linux sandbox, with translated file grants and exclusions, network
  access through the Windows workspace's egress gate and a dedicated cgroup
  for cleanup. It requires WSL2 localhost forwarding and cgroup v2 with
  `cgroup.kill`. There is no unprotected or native Windows fallback.
  If Windows protection is not ready, select **Set up protected execution**
  in Infrastructure > CLIO hosts > Protected execution. Restart CLIO if
  prompted, then check Code availability. That check requires a protected ACP
  handshake; `check-wsl` alone only checks the guest prerequisites.

## Provisioning Pinned `fx`

```bash
clio-coder-fx --if-missing                               # Linux / macOS, fx 0.0.21
clio-coder-fx --wsl-import D:\clio-wsl-distro            # Windows, from the full CLIO installation
```

`--wsl-import <DIR>` downloads (or verifies via `--rootfs-archive <TAR_GZ>`) the
pinned Ubuntu 26.04.1 LTS `ubuntu-base` rootfs tarball, imports it as a WSL2
distro (`clio-coder` by default, override with `--distro <NAME>`), installs
`git`, `python3`, `python3-venv` and `ca-certificates` via `apt-get`, then
installs the pinned Linux `fx` binary and the guest runtime. Package repositories
and Python wheels must be reachable even with a local archive. An existing
distribution with only `fx` is not a coding runtime. To keep it intact, import
under a new name and directory and set `CLIO_CODER_WSL_DISTRO` to that name.
