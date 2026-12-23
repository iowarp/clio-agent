# clio-coder

Standalone Coding Agent package for CLIO, running `vercel-labs/fx` over ACP
with CLIO's vault-backed loopback model proxy, Git worktree isolation, diff
review, and branch landing.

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

Omit `--local-url` only when a host supplies `CLIO_MODEL_PROXY_URL` and a
short-lived `CLIO_MODEL_PROXY_TOKEN` in the environment (and
`CLIO_MODEL_PROXY_PROTOCOL` for non-chat endpoints). Do not pass provider
credentials. CLIO's plugin always uses the vault-backed connection and its
own confined launcher; it does not select a standalone local server.

## Ownership & Isolation

`clio-coder` is an independent Python package (`clio_coder`). CLIO core
(`clio_agent`) never imports `clio_coder` statically; instead, the thin
marketplace `coding` plugin declares `clio_coder.launcher:FxCoderLauncher`
and CLIO's generic `ExternalAgent` ACP runtime loads it dynamically.

## Platform Support

- **Linux / macOS**: runs the release-pinned `fx` binary natively.
- **Windows (interim)**: runs the release-pinned Linux `fx` binary inside
  WSL2 with `networkingMode=mirrored` and two-way host/WSL path translation,
  or a local `CLIO_FX_BIN` override when explicitly configured.

## Provisioning Pinned `fx`

```bash
python -m clio_coder.fx_packaging                        # Linux / macOS
python -m clio_coder.fx_packaging --wsl                  # Install pinned fx into an existing WSL2 distro
python -m clio_coder.fx_packaging --wsl-import D:\clio-wsl-distro  # Import pinned Ubuntu 26.04.1 LTS WSL2 distro (bootstraps Git >= 2.48 via apt + pinned fx)
```

`--wsl-import <DIR>` downloads (or verifies via `--rootfs-archive <TAR_GZ>`) the
pinned Ubuntu 26.04.1 LTS `ubuntu-base` rootfs tarball, imports it as a WSL2
distro (`clio-coder` by default, override with `--distro <NAME>`), installs
`git`, `python3`, and `ca-certificates` via `apt-get` (requires package repo
access even with a local archive), and installs the pinned Linux `fx` binary.
