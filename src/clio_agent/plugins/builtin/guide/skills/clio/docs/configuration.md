---
title: "Configuration"
description: "Where CLIO keeps its files, how config.yaml and environment variables combine, and the settings that matter most."
source: https://clio.iowarp.ai/docs/configuration/
---

# Configuration

Where CLIO keeps its files, how config.yaml and environment variables combine, and the settings that matter most.

CLIO keeps three kinds of files in three places: your user configuration folder, each workspace's `.clio` folder, and the install folder.

## Where things live

### User configuration folder

This folder holds what is shared across all your workspaces: saved provider keys, installed marketplaces and plugins, your saved agents, hooks, tool server settings, and your `config.yaml`.

| System | Location |
|---|---|
| Linux | `~/.config/clio-agent` (follows `XDG_CONFIG_HOME` if set) |
| macOS | `~/Library/Application Support/clio-agent` |
| Windows | `%LOCALAPPDATA%\clio-agent` |

Set `CLIO_USER_DIR` to use a different folder on any system. CLIO also keeps a regenerable cache (for example a model catalog) and durable data in the standard cache and data folders for your system; the cache is safe to delete.

```text
clio-agent/
  config.yaml Your settings
  vault_index.json Metadata for sign-ins saved in your system credential store
  mcp.yaml Tool servers for all workspaces
  hooks.json Hooks for all workspaces
```

### Workspace folder

Each workspace has a `.clio` folder in its root. It holds that workspace's own settings and the state CLIO records while working there.

```text
my-project/
  .clio/
    config.yaml Settings for this workspace
    mcp.yaml Tool servers for this workspace
    hooks.json Hooks for this workspace
    agent/ Sessions, traces, and memory for this workspace
    core/ Storage settings and file tiers
```

### Install folder

The install script puts the backend, interfaces, and logs in one folder.

| System | Install folder |
|---|---|
| macOS | `~/Library/Application Support/clio-agent/data/app` |
| Linux | `~/.local/share/clio-agent/app` |
| Windows | `%LOCALAPPDATA%\clio-agent\data\app` |

Installs made before 0.9.5 keep using `~/.local/share/clio` (`%LOCALAPPDATA%\clio` on Windows).

Set `CLIO_PREFIX` before installing to change it. See [Install](docs/install.md).

## config.yaml

Settings come from `config.yaml` in two places, and CLIO merges them. The workspace file `.clio/config.yaml` is merged over the user file `config.yaml`, so a workspace can override your defaults.

For every setting, CLIO uses the first value it finds in this order:

1. The config file (workspace, then user).
2. The environment variable.
3. The built-in default.

> **Caution**
>
> A value in a config file beats the environment variable. If you set a variable and nothing changes, check whether a `config.yaml` already sets that key.

Secrets are the exception: API keys and access tokens are read only from the environment (or saved through the app), never from a config file.

Keys are nested. For example, the model provider settings look like this:

```yaml
lm:
  provider: lm_studio
  model: ""
tools:
  file_policy:
    allowed_roots:
      - ~/projects
```

## Environment variables

These are the settings most people need. Each is read when the backend starts.

| Variable | Config key | What it does |
|---|---|---|
| `CLIO_LM_PROVIDER` | `lm.provider` | Model provider id. Default `lm_studio`. See [Connect a model](docs/connect-a-model.md). |
| `CLIO_LM_API_BASE` | `lm.api_base` | Override the provider's base URL. |
| `CLIO_LM_MODEL` | `lm.model` | Model id to use. Empty means use the provider's default or loaded model. |
| `CLIO_LM_API_KEY` | none | Fallback API key. Environment only. |
| `CLIO_PORT` | none | Port used by the `clio` command and the desktop app. Default 17800. `clio-agent serve` takes `--port` instead. |
| `CLIO_USER_DIR` | none | Replaces the user configuration folder. |
| `CLIO_ALLOWED_ROOTS` | `tools.file_policy.allowed_roots` | Folders the agent's file tools may use. Separate several with commas or your system's path separator. |
| `CLIO_MAX_FILE_SIZE_BYTES` | `tools.file_policy.max_file_size_bytes` | Largest file the file tools will read. Default 1 GiB. Accepts suffixes such as `K`, `M`, and `G`. |
| `CLIO_DASHBOARD_EXPORT_MAX_BYTES` | `artifacts.dashboard_export_max_bytes` | Largest HTML dashboard export, including the files it embeds. Default 2 GiB. A larger export is refused with its size. |
| `CLIO_ALLOW_SYMLINKS` | `tools.file_policy.allow_symlinks` | Let file tools follow symbolic links. Default off. |
| `CLIO_GACT_ALLOWED_HOSTS` | `gact.allowed_hosts` | Extra host names the backend accepts from clients without a token, for LAN or Docker use. Names only, comma-separated. |
| `CLIO_GACT_CORS_ORIGINS` | `gact.cors.origins` | Browser origins allowed to call the backend. See [Data and network](https://clio.iowarp.ai/docs/privacy/). |
| `SSL_CERT_FILE` | none | A PEM file of certificates to trust besides those CLIO ships and your system's. See [Certificate errors](docs/troubleshooting.md#certificate-errors-on-a-network-that-inspects-https). |
| `CLIO_NO_UPDATE_CHECK` | none | Set to `1` to turn off the `clio` command's daily update check (macOS and Linux). |
| `CLIO_ACCEPT_UNSANDBOXED` | none | Set to `1` to acknowledge the `clio` command's start-up warning when protected execution (the OS sandbox) is off, instead of answering its prompt (macOS and Linux). |

By default the file tools can use the workspace folder, the folder CLIO was started in, and your system's temp folder. A path outside the allowed folders fails with `outside_allowed_roots`.

## Settings an organization fixes

An administrator can fix some settings for every person on a computer, with a managed policy. A fixed setting comes before every `config.yaml` and every variable, and the app shows it as locked. The policy is a YAML or JSON file, or it comes from device management:

| System | File |
|---|---|
| macOS | `/Library/Application Support/IOWarp/CLIO/policy.yaml` |
| Linux | `/etc/clio-agent/policy.yaml` |
| Windows | `%ProgramData%\IOWarp\CLIO\policy.yaml` |

CLIO reads it when it starts. `GET /v1/policy/effective?reload=true` reads it again, and answers what is in force.

CLIO reads device management first, then the file. The permissions of the operating system protect the policy, so let only an administrator write the file and its folder. On Windows, a folder made inside `ProgramData` lets everybody add files until you change its permissions: change them, or use device management. When the person who runs CLIO can change the policy, CLIO still applies it and says that it does not hold that person to anything. A policy that CLIO compiled carries a digest of its content, which finds a damaged or half-edited file. It does not stop a person who can write the file, because that person can also write a new digest.

`CLIO_MANAGED_POLICY_PATH` names a policy file on a computer that has none of these, for example to try one. Where the computer has a managed policy, CLIO ignores the variable.

CLIO does not start under a policy it cannot use: a file that cannot be read, is not valid, or does not match its digest. `clio-agent serve` then ends with `CLIO cannot start (policy_not_loaded)`, the file, what is wrong with it, and what to do. The desktop app shows the same, and a script gets `PolicyNotLoaded`. The same holds for the file `CLIO_MANAGED_POLICY_PATH` names, when it is the one that applies. A policy that breaks while CLIO runs does not take the earlier rules away. The next start is refused.

`clio doctor` also works without a usable policy. With `GET /v1/policy/effective`, it says when the variable was ignored, when there is more than one policy, and when the person who runs CLIO can change it. A policy sets what CLIO does. It does not stop a person who can install programs from running another one.

### Allowed model providers

```yaml
profile_id: our-lab
name: Our lab
version: "1"
reason: Approved by the data office
models:
  require_approved_providers: true
  allowed_providers: [anthropic, vllm]
```

- **`allowed_providers`** lists the providers your organization approved, by id: `anthropic`, `claude_code`, `copilot`, `openai`, `vllm`, `argonne_sophia` and so on. `argonne` stands for every ALCF endpoint. A model server a person saved is allowed when `vllm` is, since it is reached as one.
- **`require_approved_providers`** makes the list a rule. Without it the list is information and refuses nothing.

With the rule on, CLIO runs no model of another provider: not for a conversation, a subagent, a title or any other helper work. It does not contact such a provider, and nobody can sign in to it, save its key or choose one of its models. Each of these is refused with the reason `provider_not_allowed`, which names the provider, the allowed ones and your `reason`.

What was chosen before the policy came:

- **A turn that runs is finished.** The next one is refused.
- **CLIO's own model** stays as it was set and runs nothing. `GET /v1/health` and `GET /v1/providers/lm` say that its provider is not allowed, until somebody chooses another.
- **A subagent or a helper role** with a model of such a provider goes on to the next model it would use, if that one is allowed. The conversation's trace records why.

The list covers providers, not addresses. An allowed provider can still be pointed at another address, so allow `vllm` and other local servers only where people may choose the server.

## Other files

| File | Purpose |
|---|---|
| `mcp.yaml` | Tool servers. See [Tools and MCP servers](https://clio.iowarp.ai/docs/mcp-servers/). |
| `hooks.json` | Hooks. See [Hooks](https://clio.iowarp.ai/docs/hooks/). |
| `vault_index.json` | Metadata for sign-ins and API keys saved in the app; the secrets themselves live in your system credential store (and any earlier `provider_api_keys.json` is imported automatically). See [Sign-ins and other machines](docs/credentials.md). |

## Next steps

- [Data and network](https://clio.iowarp.ai/docs/privacy/): What stays on your machine and what does not.
- [Permissions and sandbox](https://clio.iowarp.ai/docs/permissions/): What the agent may read, write, and run.
