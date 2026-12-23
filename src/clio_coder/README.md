# clio-coder

Standalone Coding Agent package for CLIO, running `vercel-labs/fx` over ACP
with CLIO's vault-backed loopback model proxy, Git worktree isolation, diff
review, and branch landing.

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
