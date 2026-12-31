# Source access and context recovery

## User behavior

`connected_data_status` reports the workspace's primary and additional folders,
saved sources, and GitHub/Google Drive/Globus account status. Empty remote sources
do not establish that workspace files are missing. Its Activity presentation is
the inventory the agent received, without an embedded setup button.

Promoting a permitted folder to primary removes its separate grant. Changing
the primary again does not keep access to the previous folder unless you grant
it again. Other distinct grants stay in place. Alternate spellings of the same
folder, including Windows short names, count only once.

An ordinary A2UI Button in the answer can use the returned
`data_source/login/{provider}` event. The server audits an owner-bound click as
`client_ui`; it does not start an agent turn or obtain credentials. The persistent
client host opens the existing private sign-in UI. It survives a surface moving
from the pending response into the transcript. Foreign CLIO/workspace contexts,
extra parameters, unknown providers and offline archives cannot perform sign-in.

Settings → Data sources reuses the account and source controls from Attach.
Accounts belong to the CLIO owner; sources belong to the selected workspace.
Switching workspaces resets source details without changing Attach's selection.
Accounts can be managed before any workspace is registered.

`connected_data_connect` validates a nonsecret source request before persisting
it. New connections pass through the existing native permission gate; bypass is
audited, and explicit deny/ask rules remain effective. Identical approved sources
are reused. Registration, sign-in and a completed linked index are separate
states. Linking produces source references, rather than an operating-system mount.
Existing read-only, working-copy review and write-enabled rules are preserved.

## GitHub through the normal shell

Ordinary GitHub work uses the full `gh` CLI through `shell_bash`, including
cloning, repository inspection, issues, pull requests, Actions and releases.
The shared editable `clio.runtime.github_shell` prompt is included at the common
GACT agent-loop request boundary whenever the agent declares a shell. It applies
to every provider and to root and child agents with that capability. It does not
attach a shell to agents without one. A repository URL does not request a source
connection. Public API/browser reads remain available when the CLI cannot read.

The shell keeps an existing `gh` on its PATH. When none is available, it adds the
already installed, verified managed CLI to the child process's PATH. This lookup
downloads nothing and mutates no global PATH. The ordinary shell permission gate
and filesystem boundary continue to apply. There is no `github_cli` agent tool or
restricted wrapper around ordinary shell commands.

### The agent's `gh` uses CLIO's one GitHub link

Once the person links GitHub in CLIO (Settings › Sources › GitHub, or the GitHub
Copilot row: the same device-flow sign-in), the agent's `gh` uses that link too.
The owner is `clio_agent.gact.storage.github_link`: Copilot, GitHub data sources
and the agent's `gh` all ask it for the token and get it, or a typed reason.

- The server writes the link's current **access token** (never the refresh
  token) to a `gh` config folder CLIO owns (`storage-auth/gh/account`,
  `hosts.yml` + `config.yml`), refreshes it at least five minutes before it
  expires, and deletes it on sign-out. Every shell and kernel names that folder
  as `GH_CONFIG_DIR`, so the token is in a file `gh` reads, not in the
  environment, and `env` in a transcript never shows it. Without a link nothing
  is set and the host's own `gh` account stays as it was.
- A CLIO GitHub App link (`ghu_` token) reaches only the repositories the app is
  installed on, within its permissions (Contents read/write, Metadata read).
  Code the agent runs in a shell or a kernel can read the file, so it can use that
  access directly; the file tools and MCP servers cannot read it.
  [Permissions](PERMISSIONS.md) says what would close that. The
  link is short-lived (8 hours) and bounded by the app installation.
- An OAuth-app link (custom `CLIO_STORAGE_GITHUB_CLIENT_ID`) is given to `gh`
  only when GitHub granted `repo` and `read:org` (`gh`'s minimum); otherwise the
  status names the missing access.
- `GH_TOKEN`/`GITHUB_TOKEN` in CLIO's environment win over any `gh` account;
  the status says so (`github_cli_host_token`) instead of overriding it.

`GET /v1/storage/providers` reports this on the GitHub row as `github_link`:
`linked`, `link_step` (`POST /v1/storage/accounts/github/auth/start`),
`account_url` (the app installations page) and `consumers.{copilot,sources,agent_gh}`,
each with `usable`, `reason` (`github_not_linked`, `github_link_expired`,
`github_app_changed`, `github_access_missing`, `github_access_unrecorded`,
`github_cli_host_token`), a plain `message`, `token_kind`, `missing_access`,
`access_limit` and `link_step`. GitHub source errors use the same messages.

Release guidance inspects live publication records, excludes drafts, and
distinguishes stable releases from prereleases. Local tags and the latest-stable
endpoint do not establish the newest published beta.

### Explicit connected-source validation

The normal document/runtime installation hook installs official `gh` 2.102.0
into CLIO's private cache. Version and archive SHA-256 values are pinned for
Linux, macOS and Windows on AMD64/ARM64. The executable is verified on reuse;
archive paths are not extracted wholesale. This does not add the CLI archives
to the Desktop installer payload.

For an explicitly requested source attachment, internal connection validation
resolves the current CLIO account privately and
enforces source ownership, workspace, repository, folder and revision. Inherited
host CLI authentication/debug variables are removed. CLIO supplies a private
process grant and a separate CLI config directory; it never runs `gh auth login`.
Sign-out prevents later authenticated calls.

These checks belong to connected-source validation, not the agent's tool catalog.
Connected-source writes continue through editing/review/publication.
GitHub app permissions determine upstream repository access independently of
CLIO's source approval. Existing linked-source filesystem adapters are retained.

## Context recovery and the OPAL observation

The OPAL transcript records a Desktop restart in the 13:36 follow-up, after the
13:22 response. The old recovery condition was an empty ARC scope; elapsed time
was not its trigger. The historical trace contains prior context operations but
does not record the old process/configuration/namespace identity, so it cannot
prove why that particular scope disappeared or identify a Codex timeout.

The earlier durability migration already made newly managed core configurations
durable. This change also rejects an effectively adopted volatile daemon
configuration, covering the shared-daemon first-configuration behavior.

Each step now records the actual process, context mode, scope, store configuration,
namespace and presence of context. When context is absent, recovery reads the
durable local journal through the default provenance dispatcher and restores
recorded segments, identities, order, tombstones and provider continuation. A
later restore snapshot replaces the prior plane. Fan-out copies are not combined.
Bounded staging chunks and the final index publication avoid a partially visible
restoration. A populated concurrent scope is not overwritten.

If operations are unavailable, the fallback reconstructs stored transcript parts,
including recorded tool inputs/results, loaded skill text and injections. Its
receipt explicitly identifies missing provider continuation. Missing result text
is identified as a gap; unresolved tool calls reject restoration before seeding.
Corrupt journal records fail explicitly instead of silently dropping context.

The transcript receipt exposes the exact restored content through Show what it
got and Open exact details. This does not paraphrase commands or skill contents.

## Retained acceptance evidence

Local evidence and untouched screenshots are archived under:

`D:/Libraries/Videos/clio_recordings/2026-10-05-source-access-runtime/`

The browser acceptance used the default agent with Codex/Luna and an explicitly
synthetic three-row dataset. It verified workspace inspection, an answer-level
Google Drive button, the private dialog, same-store Agent restart, and controlled
context loss followed by a 44-segment durable restoration. The live context
and historical context API views read successfully afterward. This Windows core
deployment reports `clio_core_search_indexer_absent` for semantic search; that
capability is distinct from context restoration.

The real authenticated managed-CLI check used Desktop's existing GitHub account
via production StorageAuth and source_cli, without copying credentials or changing
the account. It read the approved develop/docs scope and rejected outside-folder
access. That specific authenticated check was a production API invocation, not a
new agent conversation. The fresh Settings frontend showed the same Desktop
GitHub and Globus sign-ins.

The initial acceptance retained two malformed filesystem calls and an unavailable
catalog selection, which the agent recovered from with shell reads and a later
surface creation. An earlier recovery take exposed the provenance reader wiring
gap; it was repaired and the durable-journal path was rerun. These are retained
in the evidence, rather than replaced with fabricated successful interactions.

The source changes are intended for develop. They do not change the frozen beta-3
release tag, rebuild the native Desktop executable, or publish a new release.
