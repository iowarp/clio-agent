# Permission system

CLIO ships with an interactive permission gate for destructive tools. This
doc describes what's wired, how to use it from the TUI, and how the
auto-resolve paths work.

## Backend surface

| Endpoint | Verb | Purpose |
|---|---|---|
| `/v1/permissions` | GET | List pending + recent permission rows |
| `/v1/permissions/{pid}` | POST | Resolve one (`{"action": "allow"}`, `"deny"`, `"allow_session"`, or `"allow_workspace"`) |
| `/v1/policies` | GET/PUT | List or replace declarative allow/deny/ask policy rules |
| `/v1/policies` | POST | Add one rule (the body is the rule); 201 `{"policy", "created"}`, 200 when it was there |
| `/v1/policies/{id}` | DELETE | Remove one rule by the `id` the list serves |

Each row carries `id`, `session_id`, `tool_call.{tool_name, input}`,
`summary`, `created_at`, `status`, `action`, optional `resolved_at` +
`reason`.

The card is titled with the human action (`interaction.title`, and `title` on the
`permission.requested` event): the row's own `title` ("Connect to pypi.org"), else a
summary that is already a sentence, else the tool's declared title ("Run command"),
else "Use a tool from <server>". It is never a tool id. `payload.summary` keeps the
technical line.

A person may write a comment with either answer: `answer` on
`POST /v1/sessions/{sid}/interactions/{iid}/respond` (or on `POST /v1/permissions/{pid}`).
It is kept on the row as `comment` and reaches the agent with the decision. With Deny the
agent reads "The person denied <tool> and said: …" in place of the generic refusal; with
Allow it reads "The person allowed <tool> and commented: …" before the tool's result (a
`run_code` script's and a built-in tool's result too, and a call a hook held).
An MCP elicitation answer's comment (any `answer` that is not a form field's own value)
reaches the server in the `ElicitResult` as `_meta["io.iowarp/approval"].comment`.

`allow_session` and `allow_workspace` store a policy for the tool in that scope.
For a call that names a file (`path`, `output_path`, `target_path`), the policy
covers the folder holding that file and everything below it, so the next file
written there does not ask again and a waiting question for that folder is
answered with it. Other folders still ask. The pending row and its interaction
carry `standing_scope.folder`, the folder such an answer covers, before the
person answers.

"For this conversation" is one conversation as the person sees it: the agents it starts are
part of it. An answer covers them, those already at work included, and an answer on the card
of one of them is kept for the conversation, for the same tool in the same workspace. An agent
that works in another workspace is not covered by what was allowed, and is still held to what
was denied or set to ask. "Approve once" covers that one call. A branch is a conversation of
its own (`gact/runtime/conversation_rules.py`).

Policy updates are atomic. `PUT /v1/policies` rejects malformed rows with a
structured `422 invalid_request` and leaves the previous policy set unchanged;
the backend never silently drops typoed scopes/actions or stores rules that it
cannot enforce. A field no rule has is refused too, with the field that was meant: a
`domain` rule written with `pattern` instead of `host_pattern` would match nothing.

A stored rule with a field this CLIO does not know was most often written by a newer one. What
is not known can only have narrowed the rule, so one that allows is not in force and the person
is asked; one that denies or asks applies without the field. A stored rule of an unknown scope,
action or kind is not in force either. `GET /v1/policies` lists those apart, in `not_applied`,
each with an `id` of its own, why, and the
names of the fields that are `unknown`. Every save keeps them in the file as they were written.

`POST` and `DELETE` change one rule without racing another writer of the list. A rule's
`id` is computed from what it says (scope, action, patterns, modes), not from its
priority or who granted it, so it is the same after a restart and is never stored.
Without a `priority` of its own, an added `deny` goes above every rule and an added
`allow` or `ask` below every rule, so adding one never loosens what is in force.

## What triggers the gate

`_make_permission_gate` (in `gact/permission_gate.py`) classifies **positively**:
a provable *read* inside permitted file territory needs no action approval, and everything the gate cannot prove is a
read proceeds to the resolution paths below. There is no tool-name
"destructive" substring list and no shell-command safety parser — both were
deleted (#1032). Writes and network egress are governed by the OS sandbox fence
(codex), not by name matching, so the gate no longer tries to guess
destructiveness from a tool name.

The gate decides in this order:

1. **Read fast-allow (first branch, no mode can override).**
   `grant_resolver.is_read_only(kind, name, args, context)` returns true when a
   tool call is provably read-only — an MCP `readOnlyHint=true` annotation, or a
   static tool-catalog `read` tag with no `write` tag (e.g. `fs_read_file`,
   `fs_search_text`), or a fenced `shell_bash` command made only of listing and
   reading commands (`Get-ChildItem`, `Get-Content`, `Test-Path`, `Select-String`,
   `ls`, `cat`, `grep` and their aliases, optionally piped through `Select-Object`,
   `Sort-Object`, `Format-*`, `Measure-Object`, `head` or `wc`) with no redirection
   other than discarding stderr, no subexpression, script block, grouping or call
   operator, and no pipeline stage outside that list
   (`clio_agent/tools/shell_read_only.py`). Anything the classifier cannot prove
   stays a non-read. A read returns `allow` **before** the mode lock and
   records no tool-action permission row, in every `session.mode`. The durable
   task check that accepts the call (`task_runtime.authorization_mode`) agrees:
   a read is accepted with no plan lock, so a plan-mode shell read is not revoked
   after the gate allowed it; person policies still apply.

   **One read rule set.** What any tool may read is decided by ordinary
   permission rules of kind `fs_read`, in the same store Settings > Permissions
   shows (`permission_policies.json`; owner `clio_agent/runtime/read_rules.py`).
   CLIO seeds four of them once, in the shipped priority band, recorded under
   `seeded_default_rules` so an edited or removed one is never re-added
   (`gact/runtime/default_read_rules.py`):

   - **Allow: read anywhere** (`read-anywhere`, path `*`). On by default.
   - **Block: read stored secrets** (`read-stored-secrets`, path
     `:stored_secrets`): sign-in tokens and API keys. Block wins over Allow.
   - **Ask: read CLIO's own folders** (`read-clio-folders`, path
     `:clio_folders`): the person is asked before CLIO's settings, trust
     records, conversations or logs are read
     (`runtime/protected_folders.py` has the list). What tools run from or are
     handed stays readable: installed plugins, caches, connected copies, a
     workspace's own state, plans and scratch.
   - **Ask: read your keys and sign-ins** (`read-sign-ins`, path `:sign_ins`):
     the person is asked before a tool or a command reads a file that signs in
     as them, such as `~/.ssh` or `~/.netrc` (the table below,
     `runtime/sign_ins.py`).

   A read is decided in order: a Block rule that names the path refuses it with
   the typed code `read_blocked` (never a card: no grant opens it); an Ask
   rule that names it asks for that path, unless an Allow rule names it too or
   the person permitted a folder inside what the rule is about; the
   caller's permitted folders (its workspace, the workspace's state and cache,
   its scratch and grants, a fleet server's write roots) and what tools run
   from (CLIO's interpreter, the cache tree with `mcp-runtime`, the ParaView
   client and fleet environments, installed plugins, connected-source copies) are readable; then an Allow rule allows it without
   asking; otherwise the read asks for the folder. A Block rule with path `*`
   turns reading anywhere off.

   **Being asked about a read.** The question is a `kind="folder_access"`
   request with `access.access` = `read`, titled "Allow reading config.yaml?".
   It names the exact path and offers **Decline**, **Approve for this
   conversation** and **Approve for this workspace**. A yes is kept as an Allow
   read rule for that path, scoped to the conversation or the workspace and
   listed with the other rules; it gives no write access. A file tool's call
   waits for the answer, and so does a shell command that names such a path in
   its text (`runtime/command_paths.py`): it is asked about before it runs, by
   the files it names, or by the folders when it names no file. Allowing the
   read is not approving the command, which is then judged as any other.
   A path a command only puts together while it runs meets the sandbox, which
   hides it. The result then carries a `read_denied` diagnosis whatever the exit
   code and whichever stream the error went to, and the same question is
   raised. The agent reads that the path exists and that "No such file or
   directory" is the sandbox's, so it does not report the file as missing. A
   command that only came across a closed folder (a search of the disk) is told
   what its results leave out, and nobody is asked. A no reaches the agent with
   the path, CLIO's reason and the person's comment. An unattended script run
   approves it, as it does every permission. A search over a folder that holds
   closed paths leaves them out and lists them (`not_searched`).

   Stored secrets are blocked because a fenced shell or a third-party tool that could
   read them could send them out. The
   fence blocks paths, not parts of files, so every stored secret lives under
   the secret store `storage-auth` (`paths.secret_store_dir()`): the connected
   storage vault (the GitHub account Copilot signs in with), provider API keys,
   CLIO's Codex sign-in and MCP sign-ins. `:stored_secrets` covers both the
   local `storage-auth` and any `CLIO_HOME_VAULT_DIR` override, token vaults,
   the Globus and Obsidian sign-ins CLIO relies on, and the plain files below. On Windows, discovering
   these paths leaves their permissions unchanged. Accessing the stores still
   applies their private ACLs. Checking tool read access does not provision
   Windows short paths for caches, plugins or services.

   **Sign-ins in plain files** (`runtime/clear_secrets.py`). Some programs CLIO
   starts can only read a sign-in from a file. No file tool, command, kernel,
   plugin worker or other server may read one; the fence opens a folder to the
   program it is for (`handed` of `sandbox.wrap_confined`). Files are the user's
   alone (0600, in folders of 0700 on POSIX).

   | What | Where | Who reads it |
   | --- | --- | --- |
   | An account a plugin declares (`accounts`): the access token, renewed while the server runs | `plugins/<plugin>/<provider>.json` in the handed folder (below) | That plugin's own MCP servers |
   | A copy of the person's Kerberos ticket, for a plugin that says it signs in with it | `plugins/<plugin>/kerberos/` there | That plugin's own MCP servers that name it |
   | The credentials relay takes to a site, deleted on delivery | `plugins/clio-relay/` there | Relay's server |
   | The person's own `gh` sign-in | The `gh` configuration folder | CLIO, and the person's `gh` outside it |
   | Passwords of the monitoring databases CLIO set up | `services/<host>/<name>/credentials.json` | The service, and a server given `${CLIO_PROVENANCE_CONFIG}` |
   | Sign-ins a plugin keeps itself, such as relay with no keyring | A `credentials.json` in the plugin's data folder, or in a folder in it | That plugin's servers, worker and hooks |
   | The access token of a running CLIO server | `gact-servers/` in the handed folder on Linux, else in the machine's state folder | The desktop app and `clio` |

   **The handed folder** is the secret store (`storage-auth`) on Windows and macOS. On Linux
   it is `/var/tmp/clio-agent-<uid>`, with a folder for each home
   (`clear_secrets.protected_folder`): Landlock, where it is the only sandbox, cannot close a
   folder inside a workspace, and a workspace may hold the home folder. CLIO uses it only
   when it is the account's alone, and says so in its log otherwise
   (`protected_folder_not_own`); it then keeps these files where the other systems do, as
   where `CLIO_RUNTIME_STATE_DIR` names a folder. What is in it can be made again, and
   `uninstall.sh --purge` removes the plugins' part.

   **What plugins and services keep** is closed by folder, whatever is in it when
   a child starts, so a sign-in written later is closed to the shells, kernels
   and servers that already run (`program_folders`). `plugins/data` and
   `services` are closed whole, and so is the folder of a service the person put
   elsewhere on this computer. A plugin's server, worker and hook command gets
   `plugins/data/<its plugin>` to read and write, and no other plugin's. The
   agent is asked about such a folder like CLIO's own (`read-clio-folders`), and
   a yes opens it to shells but to no other plugin's server. A folder with a
   `credentials.json` is blocked and never asked about.

   Every fence applies this. Four cases remain. Landlock cannot close a folder
   inside one the child may write, so with CLIO's home inside the workspace or
   the system's temporary folder its record says `read_rule_unenforced`. Windows
   without MXC is the next limit. Where no fence is
   active nothing can keep a command from these files; the file tools still
   refuse them.

   **On Windows without MXC a plugin's sign-in is for its own container, or is
   told to be shared.** There each of a plugin's programs runs in a container
   (see below), and only it reads the sign-in it is given. One that cannot runs
   under the same Windows accounts as the agent's commands, where a file cannot
   be opened to one process alone. Its sign-in is opened there while it runs, a
   renewed one too, and closed when it ends; until then those commands and the
   other programs there can read it. The plugin's card says so on that part, and
   accepting the card is the yes. A plugin accepted before its card said so is
   asked about once (`plugin_shared_sign_in`), before the agent of the next
   message has its tools, and until then the part waits
   (`sign_in_not_answered`). A no leaves that part out. Where nobody is there
   `trust.unattended` answers. The spawn records `sign_in_shared` with the
   folders and the parts. The card also says, of each such part, that what the
   plugin keeps in its data folder can be read there while it runs, sign-ins
   included: CLIO cannot know from a plugin whether it keeps one.

   **A connector's key is asked about the same way**
   (`connectors/shared_sandbox.py`). Where its server would run under those
   accounts with a key in a variable, CLIO asks where the person turns it on in
   a conversation, next to the question about running outside the sandbox
   (`consent.scope: connector_shared_sign_in`). For one turned on before, or in
   Settings, it asks with the next message that uses it. The server does not
   start before the yes, which is kept in `connectors.yaml` for that server
   declaration. After a no it is asked again only when the person turns the
   connector on again. `DELETE /v1/connectors/{id}/outside-sandbox` takes the
   answer back.

   A server the person wrote into `mcp.yaml`, theirs or a trusted workspace's,
   always runs under those accounts. Where it has an `env`, CLIO asks the same
   question with the next message, once, and names the variables: it cannot tell
   which of them are keys. Another value asks nothing, another variable or
   command asks again. Its name there is `mcp.yaml:<scope>:<server>`, also to
   take the answer back. A key in its `args` is not asked about. A server
   installed through `POST /v1/mcp/servers` has no conversation to ask in, and
   its start records `sign_in_shared`.

   Under those accounts nothing can be closed to one process alone. What CLIO
   closes is closed to all: its settings and records, stored sign-ins and what
   services keep. What the person allowed, and what one external agent is given,
   is open to all of them while the process it is for runs.

   Nor is the memory of one fenced process closed to another there. Windows puts
   the person's logon session in the token of each, and their processes are open
   to it. Accounts of their own would not change that.

   CLIO's own memory is closed to them. An ordinary program of the person's is
   open to the logon session, so a command could read the keys a running CLIO
   holds, or end it. CLIO takes the session off its own process, its launchers
   and all it starts when it picks the fence (`runtime/windows_own_memory.py`),
   reads the result back and records it: `details["own_memory"]` of the sandbox
   row says `own_memory_closed`, or `own_memory_open` with the reason. Where it is
   open, the row says so and a plugin asks before it starts. The conformance
   sweep has a command try it (`memory`). Programs the person starts themselves
   are not CLIO's to close; CLIO Desktop closes itself the same way.

   **A plugin's worker, its MCP servers, its hook commands and the programs it
   starts with `host.processes` run in Windows containers**, one for each
   (`runtime/windows_containers.py`); so does CLIO's documents helper. Such a
   process reads the folders it is given: its plugin, its packages, its program,
   its data, its sign-in and its workspace. It also reads what its command line
   names, except what is closed to plugins: the nearest folder around a named
   path decides, so a closed folder inside an open one stays closed. A script
   is opened with the folder it is in, unless that folder holds closed ones, as
   the person's home does. No other fenced process opens its memory, and its one
   way out is its channel of CLIO's proxy. CLIO tries a container at each start
   (`details["containers"]`) and each program before its first use. Python, Node,
   PowerShell 7 and `cmd` work there. A server declared with `npx`, `uvx`, `uv
   run` or `clio-kit` starts from the environment CLIO had that launcher prepare
   (`tools/prepared_launch.py`), since the launcher itself works in none.

   Git, Git's shell, Windows PowerShell, other `.cmd` and `.bat` launchers, a
   launcher whose environment CLIO could not find, and a program CLIO has no way
   to try stay under the accounts, and the spawn's `container` says why. Node 22
   makes a child's pipes where no container may; CLIO has it make them where one
   may (`runtime/_container_site/child_pipes.cjs`). CLIO tries
   that once. On a Node where it does not work, a program whose code, or that of
   its packages, may start others runs under the accounts from the start. What
   starts a child with a channel (`fork`) says so (`ERR_CLIO_CONTAINER_PIPES`)
   and ends, and CLIO starts it under the accounts. At its start that happens at
   once and nothing fails. During a call that call fails, as one does where the
   program runs Git: the agent is told what the container cannot do, that the
   server runs outside it from now on, and that the call was not repeated since
   it may have done part of its work (`container_left_during_call`). Where the
   server signs in with something, the person is asked before it starts there.
   CLIO writes it in the setup receipt
   (`runtime/windows_container_findings.py`), so it does not happen again, also
   after CLIO is started again, until the program, its Node or the code of its
   package changes. Of a shell CLIO tries what its line names. A hook whose
   script runs such a program fails once in the same way, with the reason, and
   then runs under the accounts. There it can reach what one in a container
   cannot:

   - every file the agent's commands read: the person's own files, and CLIO's
     caches and the code of other plugins. Not CLIO's settings and records, not
     the person's keys, and not a stored sign-in it was not given;
   - what is open to another process of these accounts while that runs: the data
     folder and the sign-in of another plugin whose program is there too, and a
     sign-in of the person's that they allowed the agent or an external agent is
     using;
   - the memory of those other processes, so also a secret one has in a variable;
   - this computer's own ports, and the name service, by which something can be
     carried out. Connections to other computers are refused.

   The plugin's card names such a part ("runs in the same sandbox as the agent's
   commands"), and says nothing of the kind where all have containers. Where
   Windows starts no container at all, it says that the plugin runs with the
   person's own access.

   **GitHub: `gh` and Git work without having the token.** The agent's `gh` and
   Git use a GitHub account that stays in CLIO's process. They send a
   placeholder or nothing, and CLIO adds the sign-in outside the fence
   (`runtime/github_forward.py`). `gh auth token`, `gh auth git-credential` and
   `git credential fill` print the placeholder in a command; no file or variable
   there has the token.

   - The account is, in this order: `GH_TOKEN` or `GITHUB_TOKEN` of CLIO's own
     environment, the person's GitHub link in CLIO, the person's own `gh`
     sign-in. No command sees those variables, unless a session's `sandbox.env`
     names one. The folder of the person's `gh` is a stored secret like the
     others here, also when its token is in the system's keyring. Their `gh`
     and Git outside CLIO are untouched, and so are Git's SSH remotes and its
     sign-ins for other hosts.
   - `gh` sends its requests to a Unix socket (`http_unix_socket`) in a
     configuration folder made for the command. Git's connection to
     `github.com` ends in CLIO, which answers with a certificate of its own.
     That Git alone trusts it, for GitHub's addresses alone
     (`http.https://github.com/.proxy` and `.sslCAInfo`, set in its
     environment). The key is made for each run of CLIO and kept in its memory.
     (To show a certificate CLIO writes it for a moment to a file in memory, or
     in `storage-auth/github-tls` on Windows and macOS, closed like the vault.)
   - Each of the agent's commands is a login shell, and a site's profile may
     export its own proxy, `GH_CONFIG_DIR` or `GIT_SSL_CAINFO`. The command has
     the fence's settings back once the profile has run
     (`net_udp_client.after_profile`); the site's certificates stay Git's for
     every other host.
   - Both reach CLIO through the child's own proxy, in a tunnel to
     `[2001:db8::c112]:443`, on every system the same way
     (`runtime/net_github.py`). A connection has to show a key that only this
     child was given. CLIO puts each host to the network policy, records it as
     `net.egress`, and connects over TLS that it verifies, through the proxy it
     was given itself when there is one.
   - The token goes to the hosts of its account alone: `github.com`,
     `api.github.com`, `uploads.github.com` and `gist.github.com`, or the same
     names of a GitHub Enterprise host the person's `gh` knows. A repository the
     account cannot reach is tried with the person's own Git sign-in for GitHub,
     which CLIO asks Git for outside the fence, and then with none.
   - Shells and kernels use all of these accounts. An MCP server, a hook and an
     external agent use the person's own `gh` sign-in, as they would outside
     CLIO, and never CLIO's link. A plugin's worker has none.

   A command can use the account while it runs, as it is meant to. It cannot
   take the token along. With CLIO's GitHub App the account reaches the
   repositories the app is installed on, and no other.

   Nothing falls back to handing the token out. The answer to `gh` or Git says
   what is wrong, with a reason: `github_forwarder_unavailable` (CLIO does not
   answer), `github_unreachable`, `github_blocked_by_network_policy`,
   `github_sign_in_refused` (GitHub no longer takes the account) or
   `github_not_for_this_program`. What concerns CLIO's link is also on the
   GitHub row of `GET /v1/storage/providers`, until a request succeeds.

   The sign-in of the person's own Git holds other hosts too, so it is asked
   about like a read of its file (`~/.git-credentials`, also where their Git
   keeps it in a keyring): without a yes the forwarder answers
   `github_own_git_sign_in_asks` where CLIO's account does not reach a
   repository, and the agent is told what to ask for. Everything else with
   GitHub works without it.

   **The person's own keys and sign-ins** (`runtime/sign_ins.py`). None is
   readable by default, by a file tool or by any process in the fence. A yes is
   for the conversation or the workspace, as for CLIO's own files.

   | What | Where | Open without asking |
   | --- | --- | --- |
   | SSH keys | `~/.ssh`, what its links lead to, and for a command the SSH agent | `config`, `config.d`, `known_hosts`, `authorized_keys`, `*.pub` |
   | Git's sign-ins for other hosts | `~/.git-credentials`, `~/.config/git/credentials`, a `store --file` in Git's settings, `~/.gitcookies`, `~/.gcm`, the credential cache | |
   | Saved sign-ins for other hosts | `~/.netrc`, `_netrc`, `~/.authinfo`, `NETRC` | |
   | GitHub | `gh`, `hub` and `glab` in `~/.config` (the person's `gh` is never open) | |
   | Cloud | `~/.aws`, `~/.azure`, `~/.config/gcloud`, `~/.boto`, `~/.oci`, `doctl`, OpenStack | |
   | Kerberos tickets | `/tmp/krb5cc_<uid>` and those other logins have beside it, `/run/user/<uid>/krb5cc`, `default_ccache_name` of `krb5.conf`, `KRB5CCNAME`; the KCM service's socket, and the kernel's keyring (`/proc/keys`) where they name it | |
   | Clusters and registries | `~/.kube`, `~/.docker`, `containers/auth.json`, Terraform, Vault | Docker's `cli-plugins` and `contexts/meta`, Terraform's plugins |
   | Packages and models | `~/.pypirc`, `~/.npmrc`, Cargo's `credentials`, Hugging Face, Kaggle | |
   | Data | Globus, rclone, `s3cmd`, `~/.pgpass`, Databricks, Snowflake | |
   | Passwords and keys | `~/.gnupg`, `~/.pki`, `pass`, keyrings, the macOS keychains, Windows' credential and key stores, 1Password, Bitwarden, KeePassXC, sops | |
   | Coding agents | `~/.claude`, `~/.claude.json`, `~/.codex`, `~/.gemini`, `github-copilot` | Their skills, prompts, commands, plugins, installed programs and worktrees |
   | Browsers | Their profiles | |

   A variable that moves one (`AWS_SHARED_CREDENTIALS_FILE`, `KUBECONFIG`,
   `NPM_CONFIG_USERCONFIG`, ...) moves the rule with it.

   | Who | What they read of these |
   | --- | --- |
   | A command or kernel of the agent, a server the person declared | What the person allowed |
   | A plugin's worker or hook | Nothing, whatever was allowed |
   | A plugin's server | Nothing. One that names `${CLIO_SSH_AGENT}` has the SSH keys, one that names `${CLIO_KERBEROS_TICKET}` the ticket of `KRB5CCNAME`: its card says it signs in with them |
   | An external agent | The sign-ins of coding agents, and what the person allowed |

   A program without its sign-in seldom names the file: Git says it has no user
   name, ssh that no key was accepted. `sign_ins.missed` reads that from the
   output, and for a Git host only when the closed file has a sign-in for it, so
   the result names the file and the `access_paths` to ask with, and the
   question is raised. A search that only came across one asks nobody. An error
   of a declared server that names such a file says how to ask; a yes for the
   workspace restarts the server with it.

   The places are closed, whether or not anything is there yet, so a key the
   person makes while a program runs is closed to it too. On Linux both fences
   do that with a Landlock list of what may be read
   (`runtime/sandbox_linux_reads.py`), worked out when the program starts. What
   appears later beside such a place, a new folder at the top of the home folder
   for one, is not on it: a running kernel or server cannot read it, the next one
   can, and a script's result says so.

   Certificates are no secret: what `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`,
   `GIT_SSL_CAINFO` and the like name, and the system's bundles, stay open in a
   closed folder too, and under strict reads. Of a file that lies beside sign-ins,
   such as one at the top of the home folder, a program on Linux is given a copy
   CLIO keeps current, so that it can read the one a network renews.

   **Where the sandbox cannot close them, the person is asked first**
   (`runtime/workspace_limits.py`). Once for the workspace, before the first
   command, script, server, hook, plugin or external agent there starts
   (`workspace_beside_sign_ins`). The card has each case that applies, with what
   to do instead:

   | Case | What a program could read |
   | --- | --- |
   | Landlock is the only sandbox, and the workspace holds the home folder | Their keys and sign-ins, and CLIO's settings and records |
   | The workspace holds the home folder, under Codex | A key made or saved again while it runs |
   | A Kerberos ticket is a file in `/tmp` | The one a renewal puts there while it runs; with Landlock alone, each |
   | A Linux kernel older than 5.19 | A key made or saved again while it runs |

   A yes is a row among the permission rules (`:beside_sign_ins`), which the
   person can remove, and covers what the card named: another sign-in there asks
   again. After a no nothing of the kind runs there, each says so with
   `workspace_not_answered`, and that conversation is not asked again.
   Each conversation that waits for it shows the card; the first answer in any
   of them is for all, and no other workspace waits (`gact/shared_question.py`).
   What CLIO starts itself, with no workspace, such as a picture of a commented
   page or a plugin's installation, is no program of the folder the server was
   started in, and may not write it. In a
   script's run `trust.unattended` answers. The spawn's record has
   `read_rule_unenforced` or the places in `read_rule_at_start`. Where no fence
   is active only the file tools ask.

   **No yes opens what CLIO keeps.** With Landlock alone and a workspace that
   holds CLIO's folders, no program starts there while one could read a stored
   secret. The reason is `stored_secrets_unprotected`. What still causes it, and
   why it is not kept in `/var/tmp` like the handed folder:

   | What | Why it stays |
   | --- | --- |
   | A vault in plain files: `storage-auth`, a site's vault (a server with no system keyring and no passphrase) | It is the only copy. `/var/tmp` is of one computer, is not kept with a container, and a system may empty it, while a home folder, its vault included, is often shared by the nodes of a cluster |
   | A `credentials.json` of a plugin or a service | The program that owns it keeps it there, and nothing can make it again |
   | The handed folder and the server's access token, where `/var/tmp` cannot be used or `CLIO_RUNTIME_STATE_DIR` names a folder | That setting, or that computer, says where |

   The command waits (`stored_secrets_open`), and its card has the command itself
   to copy or, in CLIO Desktop, to run in the terminal as the person, and each
   thing that helps on this computer with its control: another workspace, the
   encrypted vault, or the command that gives the stronger sandbox
   (`runtime/stronger_sandbox.py` reads which setting of Linux is in the way and
   names only that one). **Try again** looks at the workspace and at the sandbox
   anew and lets the same call go on once nothing is open; nothing else does. A no
   is for the conversation. Where nobody is there the command is refused at once.
   The facts are typed (`secrets`, `elsewhere`, `encrypt`, `stronger`,
   `stronger_settings`, `stronger_command`) and the app writes the sentences.
   macOS and Windows have no such case: their fences close a path wherever it is.

   **Kerberos.** A ticket in the kernel's keyring is closed by refusing the
   keyring's system calls, where Kerberos is set to keep it there, and the KCM
   service by its socket. A plugin's server that names `${CLIO_KERBEROS_TICKET}`
   reads a copy of a ticket kept in a file, which CLIO writes again within a
   second of each renewal and removes with the ticket
   (`runtime/kept_copies.py`).

   Releases up to 0.9.7.9 kept the first two in `plugins/grants` and
   `plugins/handoff`, and the GitHub link in the cache or in `storage-auth/gh`.
   Those copies are deleted when the server
   starts (`old_sign_in_copy_removed` in the log), and the current sign-in is
   written from the vault, so nobody has to sign in again.

   A credential written inline in the user `mcp.yaml` (an `env` or `headers` value under a
   key, token or `Authorization` name) is moved into the store on every write
   and once at boot over an existing file, and the declaration keeps
   `${secret.<key>}`, filled only when the server starts
   (`tools/mcp_secrets.py`). Files from older releases move into the store when
   first read. A workspace `.clio/mcp.yaml` and secrets in `args` are not moved.

   The same rules feed every reader: the file tools (`file_policy`,
   `storage_access`), the Codex fence on every OS and backend (Windows MXC and
   elevated, Linux bwrap, macOS Seatbelt) and boundary diagnosis. With reading anywhere on, a fenced child reads the whole
   computer minus the blocked paths and those it must ask for, carried as
   `deny` entries. With it off, its
   read roots are its permitted folders plus what its command needs to run (its
   program's folder and a venv's base interpreter, each folder on `PATH`, and
   the OS's own `:minimal` set), not a fixed list. The spawn record names the
   outcome (`read_anywhere`, `read_rule: enforced`); a fence that does not
   enforce it records `read_rule: read_rule_unenforced` (the floor; Landlock when the writable territory
   contains a blocked folder, which then stays readable and the others closed), and a Block pattern no fence
   folder expresses (a wildcard mid-path) is listed under `read_rule_unfenced`
   while the file tools still apply it. Deny entries cover what exists at
   spawn, and on macOS and Linux the person's sign-ins that do not exist yet.
   Landlock can only allow, so there the rules are applied as an allow
   list of everything beside the blocked paths, worked out at each start;
   names can still be listed, contents cannot be read.

   A folder of CLIO's is denied whole, never file by file: CLIO saves a file by
   replacing it, and a rule about the old file would not cover the new one. On
   Linux Codex can only reopen a folder inside a denied one as writable, so the
   child also runs behind Landlock there, which allows writing its own
   territory and nothing else. Two cases are closed entry by entry instead, and
   recorded as `read_rule_unenforced`: every such folder on a kernel whose
   Landlock is older than ABI 2, and a folder in which the person opened one
   file while it lies inside what the command writes (a CLIO home under `/tmp`).
   Those lists leave out the profiles CLIO writes for Codex and files that are
   being replaced: a fence does not start when a path it names is gone. A child of a
   root server also gives up `CAP_SYS_PTRACE`, `CAP_SYS_ADMIN` and
   `CAP_PERFMON`, with which it could read the server's environment.

   **Strict reads.** `sandbox.strict_reads` turns reading anywhere off whatever
   the rules say. An organization locks it in a managed policy; a workspace's
   file cannot set it.

   **A plugin's worker reads less** (`runtime/read_profiles.py`). It is started
   with a `ReadProfile`: stored secrets, every CLIO folder (other plugins' data
   included) and the person's keys, sign-ins and browser profiles are closed to
   it, whatever the person's rules say, while its own folder, environment and
   data and the folders it writes stay open. `sandbox.protected_folders` adds
   folders; `sandbox.strict_reads_plugins` names plugins that read only their
   own folders. A Linux Codex fence applies such a profile through Landlock
   inside it. A spawn whose fence cannot apply it has `reads_enforced` false,
   and the caller decides whether to start it. For a plugin that is the person:
   where nothing can confine it, it runs only once they allowed it to run with
   their own access, and `sandbox.unconfined_plugins` turned off forbids that.
   Its tools then ask at every call, with the reason `plugin_unconfined`.
   `python -m clio_agent.runtime.sandbox_conformance` proves the profile on
   this computer with a real child under each fence it has.

   Folder requests: a managed built-in write (`fs_write_file`, `fs_edit_file`)
   outside permitted roots parks on a `kind="folder_access"` request first.
   With reading anywhere off, a file-tool read outside them does the same, with
   CLIO's reason ("reading outside the permitted folders is turned off"); where
   nobody can be asked it fails with `outside_allowed_roots`. A fenced command
   whose read is refused gets a `read_denied` boundary diagnosis
   (`runtime/sandbox_read_denial.py`) and the same card as a blocked write
   (`gact/sandbox_folder_offer.py`); the call reruns after the grant. A shell's
   working directory needs no request and, outside the permitted folders, is
   not writable.

   Folder requests show the exact operation, command, computer, paths, reason,
   and workspace duration. Only a human `allow_workspace` applies the existing
   persisted root grant and wakes the original call; `deny` returns an actionable
   refusal. No broad tool allow policy is derived. The Files browser includes
   granted folders; actual consumed/produced files use the artifact identity and
   version pipeline without bulk indexing. `shell_bash` declares `access_paths`
   (the paths it writes, moves or deletes outside the permitted folders,
   including both ends of a move) and `access_reason`. Built-in calls and newly
   spawned shell children see grants immediately; leased external server fleets
   retain the existing drain-aware restart.

2. **Policy resolution** — `grant_resolver.resolve(kind, pattern, …)` (which
   `_policy_action_for_tool` and the egress `_host_action_for` both delegate to)
   consults the declarative `/v1/policies` rules. A matching `deny` blocks; a
   matching `allow`/`allow_session`/`allow_workspace` fast-allows (recorded as a
   resolved audit row).

   Plan/architect enforcement lives here too, not as a separate lock step: when
   `session.mode` is `plan` or `architect`, `resolve()` also consults a pair of
   built-in, never-persisted `plan_acl` rows — deny every non-read tool in
   plan/architect, with the sole `<plans>/*.md` write carve-out in plan mode.
   These rows carry a **dynamically computed priority**, raised above every
   matching user policy row for that call (so a permissive `/v1/policies` entry
   — however it was prioritized or migrated — can never outrank the mode lock;
   the carve-out is raised one band above the deny so it still wins for the
   plan file itself). A resulting denial is recorded exactly like any other
   policy denial: `status: auto_denied`, `action: deny`, `reason: policy_deny`.
   There is no `session_mode_readonly` reason and no separate predicate — this
   is the same one-matcher path every other policy row resolves through.

3. **Interactive** — for an un-resolved non-read call (e.g. an LM-driven ReAct
   loop calling `fs_write_file` or `shell_bash` mid-turn), the gate
   publishes a `permission.requested` event and waits for the answer with no
   expiry: the wait counts as the turn's progress, and only the answer or
   cancelling the work ends it (`gact/permission_timeout.py`; the old 600 s
   timeout is removed, taskable `run_code` CT13). A caller given an explicit
   deadline (the PreToolUse hook defer, `hooks.defer_timeout`) is denied with
   `permission_request_timeout` when it passes, which is not the same as the
   person refusing. A call with no driving session fails closed to `deny`
   immediately. The TUI
   renders a banner; the user resolves with a/d/s/w; the backend POSTs the
   resolution back; the gate returns `allow` or `deny`.

> Note: because classification is positive, a tool that is read-only *in fact*
> but declares neither a `readOnlyHint` annotation nor a catalog `read` tag is
> treated as non-read and routes to steps 2–3. Closing the headless case (no
> interactive approver) for such calls is the job of the approval-mode work
> (#1034); until then, give such tools a `read` tag or `readOnlyHint`.

### MCP servers that confirm calls themselves

A person sees one ask per call. When a server also asks during a call, CLIO
settles the two asks into one:

- **Plain confirms are answered by the person's own permission.** A server's
  confirm with nothing to choose (no fields, or one boolean) that is correlated
  to a call a *person* allowed is answered from that permission and recorded as
  `mcp_confirm_covered_by_host_permission` (`gact/mcp_confirm_coverage.py`).
  The server's message shows as a note under that call. A confirm with fields,
  choices or numbers, one carrying typed `_meta` (such as a job plan), or one
  for a call only a policy allowed still asks.
- **Server-confirmed tools get the server's card, not CLIO's yes/no.** A tool
  whose `tools/list` entry declares `_meta["io.iowarp/confirm"] = {"version": 1}`
  confirms itself. When CLIO would ask a person directly about such a call, it
  records the call as `mcp_confirm_deferred_to_server` and sends it with
  `params._meta["io.iowarp/confirm"] = "server"`. The server then asks exactly
  once before any side effect, or refuses `needs_approval` when it cannot ask
  (`gact/mcp_server_confirm.py`, `tools/server_confirm.py`). Unattended runs,
  the ai-review reviewer, `always_ask` decisions and any rule or mode that
  already decides keep CLIO's own path. A tool without the declaration, or
  with another version, is never deferred to.
- **A server that skips its card stops being trusted.** A flagged call that
  completes without an ask, and without result `_meta["io.iowarp/confirm"] =
  "not_needed"`, is recorded as `mcp_server_confirm_missing`. A deferred call
  whose server stopped declaring the confirm is not sent and is recorded as
  `mcp_server_confirm_undeclared`. Either way CLIO asks about that server's
  calls itself for the rest of the session. Failed or refused calls report
  their own error and are not counted. The check is held in memory, so a call
  that settles after an agent restart is not checked.

## Trust when nobody is there

A question of trust is one a person answers about a plugin. Nobody is there to
answer it in a script's run, and in a conversation whose approval mode accepts everything
(`bypass`). One setting then decides for all of them, `trust.unattended`:

| Value | A question of trust with nobody there |
| --- | --- |
| `accept` (the default) | It goes on, and the yes is recorded on the run |
| `refuse` | It does not go on. The agent, or the plugin, reads why (`unattended_trust_refused`), and that is recorded too |
| `ask` | It waits for a person, as when one is there: the run stops at the question until somebody answers it in CLIO |

These questions go by it. Each is asked where a person is there.

| About (`about`) | The question |
| --- | --- |
| `hook` | What a plugin's behavior asks (`hook.ask`), and a yes or no a plugin asks with `host.questions` |
| `plugin` | A plugin nobody accepted, whoever wrote it: used in the conversation, given to a subagent, its flow run, a plugin file that waits |
| `own_access` | A plugin's process where nothing on this computer can confine it |
| `host` | A host a plugin's code or page tries and its card does not name |
| `method` | Another request than `GET` and `HEAD` from a data function or a read-only tool |
| `capability` | What a plugin's page wants that the plugin does not list: live connections, the microphone, the camera, the agent's answer or thinking |
| `sign_in` | The person's sign-in at an endpoint they did not connect, used by a plugin whose card nobody has read. Accepting a card approves the endpoints it names |
| `file` | In a script's run: reading a path a read rule asks about, CLIO's own files and the person's keys and sign-ins included, and a file tool's write where plugins and CLIO's settings are |

**A behavior's own word.** The setting is the default for a question that says nothing. A
behavior can make the answer stricter, never looser: `always=True` asks wherever a person can be
reached, so on `bypass` too ("ask me before you delete anything" goes on asking), and
`unattended=Unattended.deny` refuses in a script's run. There `always` alone follows the setting.
`refuse`, and a managed policy's value, hold over a behavior.

**Where it is set.** In a script, `unattended_trust=UnattendedTrust.refuse` on the agent or the
run. For a conversation, `trust.unattended` in `PATCH /v1/sessions/{sid}/settings`, also while
the agent works. For the server, `trust.unattended` in the user `config.yaml` or
`CLIO_TRUST_UNATTENDED`; a project's file cannot set it. A managed policy can lock it.

**How long a yes lasts.** On `bypass` the yes is the person's own standing one: a plugin or a
host is kept as if they had pressed Allow without choosing more, so a plugin CLIO made is used
in that conversation alone. What a script's run was given ends with the run.

**What was accepted.** `GET /v1/sessions/{sid}/unattended-answers` gives the run's list, over
its whole session tree: `about`, `subject`, `question`, `plugin`, `hook`, `answer`, `reason`
(`unattended_no_person` in a script's run, `approval_mode_bypass`), `session_id`, `at`,
`last_at` and `times`. A script has the same rows in `result.unattended_answers`. The
conversation's trace has a `trust.answered_unattended` event for each row.

**Always closed, whatever it says:** the stored sign-ins (their files, and a sign-in at a host
that is not its own) and CLIO's own server. Neither is a question. A rule that denies still
denies.

**Not covered by this setting.** These are no trust in a plugin, and do the same on every value:

| What | On `bypass` | In a script's run |
| --- | --- | --- |
| A command outside the sandbox (`outside_sandbox`) | Asks, for that command | Refused: nobody is there |
| A connector's server outside the sandbox | Asks once; the answer is kept for the connector | Not asked. The server stays in the sandbox, and the agent is told |
| Writing outside the workspace, and reading there when reading anywhere is off | Asks for the folder | Granted until the run ends, and listed in `result.approved` |
| Reading CLIO's own files, or a path a read rule asks about | Asks | Covered (`file` above) |
| A host the network rules ask about: a rule set to ask every time, a private address, unknown hosts in deny mode | Asks | Refused (`egress_not_allowed`), unless the run lists it |
| The browser opening a new host | Asks | Allowed when the workspace is open and the address is public, else refused |
| Delegated work on another model account | Asks once in a conversation | Refused (`model_spending_not_allowed`) |

**Not a question of trust.** What an agent is made of is its script's to say: the person's
plugin files do not join a script's agent, also on `accept`. The tools and behaviors the script
itself defines run on every value; a plugin class it imports from a file is a question like any
other plugin (`plugin` above). A value only a person has, such as a key a connector needs, is refused with
`unattended_no_person`; a plugin's request that needs a key nobody gave fails with `sign_in_missing`
(on `ask` it waits for one, and on `bypass` the person is asked). Before a session exists nobody can be asked, so without `accept` an
agent or a flow that needs a plugin nobody trusted does not start, and the error names it.

The rule is one function, `gact/unattended_trust.py::answer_alone`. A new place that asks a
person to trust something calls it first and has no rule of its own.

## Scripts and per-tool settings

**A script is approved before it runs.** `run_code` is one non-read call: it asks the
gate itself, with the script shown ("Run a Python script (N lines): ..."), in every
approval mode except `bypass` (`gact/code_mode/tool.py`). That approval covers what the
script does directly (`open()`, subprocesses) inside the write fence, as a shell
approval covers its command.

**Each call a script makes still meets the gate** with its own annotations
(`gact/code_mode/grants.py`). Reads do not ask unless a rule or a default says so;
denies hold. A nested non-read call that would ask is decided by the approval mode the
script was accepted with (a change of mode while it runs does not change it):

| Approval mode | Nested non-read calls |
| --- | --- |
| `bypass` | Run |
| `auto-edits`, `ai-review`, `spotter-ai`, `spotter-watcher` (`code.covering_postures`) | Covered by the script's approval, recorded with `run_code_script_grant` |
| `ask` | A person's "Allow once" on the script covers the calls its code names (`tools.<group>.<tool>` or `tools.call("<name>")`), including the tools a kernel binding the script uses names in its own source (`browser.open(...)` names `browser_open`), recorded with `run_code_script_grant`. Any other call asks, one question per script at a time, showing the script; denial raises in the script |

In `ask` mode the question offers "Allow for the rest of this script"
(`allow_script`), which covers that script's remaining calls, named or not; the next
`run_code` asks again. "Allow once" on a nested call covers that same subject for the
rest of the script: the same tool with the same arguments, or the same browser host
(its next calls on that page do not ask again). It covers nothing in the next script,
and a rule set to "Ask every time" still asks each time. A script approved by a rule or the reviewer rather than a person
covers nothing in `ask` mode. A tool whose rule or default is `ask` asks even under a
covering mode or a person's approval of the script. A
background script's question belongs to its task: it is asked in the owner's
conversation with the task's handle, and only an answer or cancelling the task ends
the wait. In plan mode a script runs only where the sandbox enforces the write fence:
its kernel may write only the session's scratch folder and temp, and its nested calls
meet the plan-mode rules like direct calls; elsewhere `run_code` refuses with
`code_plan_mode_unconfined`.

**Every tool has a default permission** (`allow`, `ask` or `deny`), declared by its
plugin (`native_tool(permission=...)`, `tool(permission=...)`,
`servers.<name>.permission`, `servers.<name>.tools.<tool>.permission`) and replaced by
the deployment's `tools.permissions` (tool name to permission; `CLIO_TOOLS_PERMISSIONS`
as JSON). Undeclared, the tool's annotations and the approval mode decide. The gate's
order lives in one place (`gact/runtime/tool_permission_layers.py`): a deny from any
layer wins; then the person's rules (`/v1/policies`); then the tool's default; then the
approval mode and a script's grant. So a plugin can keep `send_email` on `ask` in
`auto-edits`; `bypass` skips a default's question but never a deny.

**A built-in that acts outside CLIO follows the approval mode like an MCP tool.** A
native tool declares it with `native_tool(outside=True)`: it drives a server, a view the
person sees or a connector's state, and does not ask by a card of its own. Today a
view's own tools (`app__<server>__<tool>`) and `set_connector_value` declare it. Their
calls pass the whole gate (`native_gate` in `gact/runtime/tool_permission_layers.py`):
in `ask` each asks, titled with the tool's title, with allow once, for this session or
for this workspace (a rule for that exact tool name, so once per tool); in `bypass` none
asks; a view tool annotated `readOnlyHint` asks nothing unless a rule or default says
so. Other built-ins (`search_tools`, `load_skill`, plans, todos, memory) are CLIO's own
bookkeeping: only a rule or default makes them ask or refuses them. Built-ins that act
outside but ask by their own gate call or card keep doing so without the declaration
(`connected_data_connect`, `run_code`, `offer_plugin`'s card).

**Deny hides the tool.** A tool whose default is `deny`, or that a person's rule names
exactly and denies, is left out of the agent's tools: the tool list, the deferred
catalog and the `run_code` stubs, traced `tool_permission_deny`; a call to it by name is
refused with that reason (`gact/agents/tool_settings.py`). A wildcard deny rule keeps
denying at the gate, call by call.

**The plugin's Tools settings page** (`GET`/`PUT /v1/settings/tools`,
`POST /v1/settings/tools/rules/remove`; `gact/tool_settings_page.py`) lists a plugin's
tools grouped into read-only and write tools by their flags, with each tool's plugin
default, the deployment value, the person's saved rules and their scope, and what
happens in each approval mode for a direct call and for a call from a script. The
person's permission is saved as a policy rule in `/v1/policies`; the I/O choice
(`callers`: `direct`, `code` or `both`) is saved as `tools.callers` in the user
`config.yaml`. `?server=<name>` gives the same page for one MCP server that no plugin
brings (a person's or workspace's own); its tools have no plugin default, so their
default comes from the server's MCP annotations.

## TUI surface

- **Banner**: rendered above the conversation pane when
  `len(a.pendingPermissions) > 0`. Source: `app.go:4665`. Style: yellow
  background, bold "⚠ Permission needed: <summary>".
- **Keybindings** (focus must NOT be on input or any open modal):
  - `a` — allow
  - `d` — deny
  - `s` — stop (deny-and-cancel-turn)
  - `w` — always-allow-this-session (whitelists the tool)
- **Handler**: `handlePermissionKey` at `app.go:1918`. Pops the
  oldest pending permission, POSTs the resolution.

This is the current wired behavior. The broader TUI surfacing plan for durable
policy rules, audit visibility, and discoverability is tracked separately in
`archive/PERMISSION_SURFACING_DESIGN.md`. The important distinction is:

- CLIO already has the backend permission system.
- The remaining work is making that system understandable and manageable from
  GACT/TUI without implying permissions are missing.

## The agent writes files itself

The agent changes files with two tools shaped like Claude Code's Write and Edit:
`fs_write_file` (create a file or replace its content) and `fs_edit_file`
(replace an exact string; a missing or ambiguous `old_string` is refused with a
typed error, never fuzzy-matched). Both change the file on disk when they return.
They declare a destructive, closed-world write, so they carry the catalog `write`
tag:

- the gate never fast-allows them; the session's approval mode decides. In `ask`
  mode the person is asked; in `auto-edits` mode the write is allowed and an
  audited `auto_approved` row is still recorded; a deny policy or the
  plan/architect lock refuses it (in plan mode only the recorded plan file may be
  written);
- PreToolUse hooks run on every write, including a Claude Code plugin's guard on
  `Write|Edit`: the hook sees `tool_name` `Write` or `Edit` and Claude Code's
  `tool_input` keys (`file_path`, `content`, `old_string`, `new_string`,
  `replace_all`). A hook deny blocks the write, and its reason is what the agent
  reads and what the `hook_deny` audit row carries.

### Git repositories

Neither the agent's commands nor its file tools can change a repository's
`.git`. Under the OS fence, codex mounts `.git` read-only in every writable
folder (and an empty placeholder where none exists). The file tools run in
CLIO's own process, outside the fence, so their policy refuses any path with a
`.git` component, including a `.git` file, with the typed code
`git_metadata_protected`. Both rules exist because hooks and config in `.git`
run later, unsandboxed, whenever the person uses git.

Recording changes goes through `fs_git_commit` instead. CLIO runs git itself.
The tool is a closed-world write: it asks in `ask` mode and is allowed in
`auto-edits` mode, like an edit. It stages and commits the changes under the
folder, or exactly the named files, and creates the repository only when called
with `init`. Every git step runs with `core.hooksPath` set to an empty folder,
fsmonitor and automatic maintenance off, and no editor or terminal prompt, so
nothing in the repository executes. An enclosing repository is used only when
it lies inside the conversation's workspace. With `init`, a folder inside
someone else's repository gets a repository of its own; without `init`, the
call is refused with `repository_outside_workspace`. The commit uses the
person's git identity. If git has none, the call is refused with
`identity_unknown`, and `author` supplies one only from a name and email the
person gave.

## The record of changes, and Undo

Each successful write is recorded as an applied `file_diff`: a part in the turn's
transcript where the change happened, and a row on the session's change ledger
(`diffs`) listed by `GET /v1/sessions/{sid}/diffs`. The diff panel shows that list with an
Undo action, `POST /v1/sessions/{sid}/diffs/revert` with body `{"id": ...}`. Undo
restores the previous content (or deletes a file the write created) only while the
file is still exactly what the agent wrote. It goes through the same boundary as
any write: the session's workspace root, the file policy, and the policy resolver
(as an `fs_write_file` call, so a deny policy or plan mode refuses it). It records
an audited permission row (`reason: user_requested_revert`) and publishes
`file.diff.reverted`. Every refusal is typed:

| Error | Status | Meaning |
|---|---|---|
| `file_change_not_found` | 404 | No recorded change with that id in the session |
| `already_reverted` | 409 | The change was undone before |
| `undo_unavailable` | 409 | No previous content was kept; `details.reason` says why (for example `previous_content_too_large`, over 256 KiB) |
| `file_changed_since_write` | 409 | The file changed after the write; Undo would overwrite that change |
| `path_outside_workspace`, `file_policy`, `policy_denied` | 403 | The write boundary refused the restore |

The previous content is captured at the call boundary and kept on the server, not
in the tool result the model reads. That ledger (`diffs`) lives in memory and covers the
two file tools only.

The same response has `changes`, the whole record: created, modified and deleted files,
whichever tool or command changed them. It is kept with the session's artifact record, so
it outlives a restart. Nothing scans the workspace: CLIO looks at the files a call names
and at the files the session already knows, before and after each call. A row has the
`diffs` fields and:

| Field | Meaning |
|---|---|
| `kind` | `created`, `modified` or `deleted` |
| `detected_by` | `content_hash`, or `metadata_hash` (size and modification time) for a file over `artifacts.hash_max_file_bytes` (64 MiB) |
| `made_by` | `agent`; `person` for a file they saved from a plugin's view; or `unknown` when a known file changed while no call of the session ran, or while another session was working in the same workspace |
| `before`, `after` | The file's versions: `sha256` or `metadata_hash`, `size_bytes`, `mtime`, and `artifact_id` when the version is registered. `null` when there was no file |

Undo takes the `id` of either list. It can undo a command's change, a deletion included,
and works after a restart, when the earlier bytes are in the artifact store: the file was
an artifact, or is of an artifact type and was at most 256 KiB, or the person saved it from a view. Otherwise the row has
`undo_available: false` and says why: `previous_content_too_large`,
`previous_content_not_captured`, `earlier_version_unknown` (registered after the fact) or
`not_made_by_this_session`.

To see the interactive path, ask the agent to edit a file in a session in `ask`
mode:

```bash
SID=$(curl -s -X POST http://127.0.0.1:17800/v1/sessions \
  -d '{"title":"perm-interactive"}' | jq -r .id)
curl -s -X POST http://127.0.0.1:17800/v1/sessions/$SID/messages \
  -d '{"parts":[{"type":"text","text":"edit /tmp/perm-test.txt to say bye instead of hello"}]}'
```

When the model calls `fs_edit_file`, the gate publishes `permission.requested`,
the UI asks, and the person's answer resolves the call.

## OS write fence (sandbox) — enforcement below the advisory gate

The permission gate + `file_policy` are the **advisory** layer: they produce
typed, model-actionable errors at the tool boundary on every platform. Beneath
them, the **OS write fence** (`runtime/sandbox.py`, campaign #974) confines
every process the agent spawns so a child cannot write outside its territory
even if it bypasses the tool boundary (`> /etc/x`, a subprocess `open().write`).
The primary fence is the Codex sandbox; Linux can fall back to Landlock.
The advisory `allowed_roots` and fence `write_roots` share the same territory
resolver. Windows uses verified native MXC when available or the legacy
restricted-account backend. A runtime upgrade invalidates version-specific proof.

### Start-up acknowledgement when the fence is off

CLIO fails open: when no fence resolves, the agent still runs, with only the
advisory layer. Because that is a security risk, every start that leaves the
fence off must be acknowledged by the user. `clio`, `clio web`, `clio start`
and `clio restart` print a security warning once the server has resolved its
backend. On an interactive terminal they ask
`Continue without protected execution? [y/N]`; anything but yes stops a server
the command started and exits 1. Runs without a terminal only warn, and
`CLIO_ACCEPT_UNSANDBOXED=1` acknowledges without the prompt. A Python script that
asks for `sandbox=False` gets a server of its own started without the fence, with
that variable set; a server that already runs refuses it (`SettingRefused`). Desktop and Web
show the same verdict as a banner.

`GET /v1/system/sandbox` carries the verdict. It answers during start-up,
before the other `/v1` routes stop returning 503:

| Field | Type | Meaning |
|---|---|---|
| `active` | bool | Agent tools run inside an OS write fence now. False on the floor, and while a just-activated fence still needs a restart. |
| `resolved` | bool | The backend verdict is final. While Windows automatically rechecks a missing or stale verification receipt, this is false. Wait and ask again; do not warn yet. |
| `mechanism` | string or null | `codex`, `landlock` or `none`; null before backend selection. |
| `reason` | string | Typed reason token, for example `codex_not_installed` or `sandbox_fence_pending_restart`. |
| `acknowledgement_required` | bool | `resolved and not active`: show the warning and require acknowledgement. |
| `warning` | string or null | Banner text, present exactly when `acknowledgement_required` is true. |
| `weaker` | list | The parts of the sandbox that are weaker than they could be (below). |
| `summary` | string | Technical one-line description of the row. |
| `next_action` | string | The step that turns protection on, for example reinstalling CLIO Desktop. |
| `status` | `ready`, `degraded` or `unavailable` | The doctor row's state, as in `/v1/health`. |

The same row in `GET /v1/health` `integrations[]` (`name: "sandbox"`) carries
`active`, `acknowledgement_required`, `warning`, `reason`, `summary` and
`next_action`. When present, the sandbox row reflects current verification and
setup state even if the rest of the doctor report is cached.

### A sandbox that is weaker than it could be

CLIO goes on with less when the check of something stronger does not come out, and says so
(`runtime/sandbox_weaker.py`). Each such part is an entry of `weaker`, in the row above and in the
row's `details` in the doctor: `part`, `check` (the typed reason of the check), `detail` (what it
said), `before` (what an earlier start of this home used on this computer, when that was
stronger), `text`, and the `reason`:

| `reason` | Meaning | Shown |
|---|---|---|
| `sandbox_check_failed` | The check failed, and nothing says that this computer cannot have it. | warning |
| `sandbox_weaker_than_before` | This computer cannot have it now, and an earlier start had it. | warning |
| `sandbox_proxy_failed` | The network proxy could not open a port for the last program that needed one. | warning |
| `sandbox_stronger_unavailable` | This computer has nothing stronger: no user namespaces, no Codex, an old kernel, a Windows without MXC (`codex_mxc_not_on_this_computer`, which is what Codex says before it starts anything). | details |

A warning makes the row `degraded` with that reason while `active` stays true. It is one
`sandbox weaker` line at warning level in the server's log, a notice in Desktop and Web, and a line
of `clio start`. The parts:

| `part` | Weaker when |
|---|---|
| `fence` | Linux uses Landlock in place of Codex; Windows the restricted accounts in place of MXC |
| `network` | a program that ignores the proxy variables is not stopped |
| `plugins` | Windows' containers do not start |
| `own_memory` | on Windows, CLIO's own processes could not be closed to commands |
| `proxy` | the proxy gave a program no port |

On Linux `codex_linux_fence_unavailable` is the check's reason only where a program may not make
user namespaces, which CLIO tries by itself; any other failure is
`codex_linux_fence_check_failed`. The strongest sandbox of a home's starts is in
`state/sandbox-strongest.json`, for each computer that uses the home.

### Windows preparation and progress

The backend prepares Windows protection off the event loop before constructing
its agent and tool fleet, including developer and headless launches. Startup
qualifies native MXC or checks existing restricted accounts without requesting
UAC. Packaged installation and explicit **Set up protected execution** can request
administrator approval for first-time legacy account creation. Missing or failed
verification stays degraded; protection is never inferred from account presence.

For the elevated Windows backend, CLIO requests a writable folder only once
when nested folders already inherit that grant. This avoids concurrent setup
rewriting the same cache subtree. Read and deny rules, separate folders, and
folders behind junctions or protected permissions keep their own entries.
This does not change the workspace's saved grants or which account owns files.

MXC refuses to launch packaged (MSIX) apps, so CLIO cannot qualify it while it
runs on Microsoft Store Python, including a virtual environment built on it. Setup
then reports `codex_mxc_packaged_python` at once instead of a launch failure. CLIO
and `install.ps1` set `UV_MANAGED_PYTHON=1` on Windows so uv builds environments on
its own Pythons. For a source checkout already built on Store Python, run
`uv sync --managed-python`. When Codex no longer accepts the existing legacy
accounts' setup, it waits for administrator setup instead of starting commands.
CLIO reports this as `codex_windows_setup_required` and stops repeating that check
at startup. Explicit **Set up protected execution** requests UAC to refresh the setup.

Startup, installer, button and CLI call the same provisioning engine. Its shared
runtime-access cache checks directory identity and the root ACL before reuse;
changed roots are repaired with one traversal for both restricted users. Allowing
UAC does not force a fresh native probe. A failed access grant is unsuccessful
for every entry point.

The setup receipt records the Codex version that was verified. After a Codex
update the receipt is stale: status reports `codex_setup_stale_version` and names
both versions. The next server start verifies the new version again without UAC
and rewrites the receipt.

Open **Infrastructure > CLIO hosts > Protected execution**, or run:

```powershell
clio sandbox setup
clio sandbox status
```

On Windows without MXC setup says what it adds before Windows asks for approval: two local
accounts for the agent's commands, firewall rules for one of them, and access for both to read
CLIO's programs. An entry on a folder that is not CLIO's, made then or when a process starts, is
written in the setup receipt (`entries` in `sandbox\codex-windows-provisioned.json`), and the
uninstallers take it off. The accounts are Codex's and may serve Codex itself, so they stay.

The service retains the current setup step, start time, elapsed time and outcome
in `GET /v1/system/sandbox`'s `setup_progress`. The UI follows progress across route
changes. A successful setup after MCP processes already connected reports that a
restart is required; an HTTP timeout does not imply the setup worker stopped.

**Bypass checks** changes action approvals only. Connected-source exclusions
(`runtime/storage_access.py`) refuse shell/MCP spawning when the active fence
cannot protect source credentials or read-only source roots. The advisory floor
is therefore not an unconditional permission to spawn arbitrary processes.

Approved downloaded source copies are readable by file tools and fenced shell
commands, including Python analysis. Declaring a source in `access_paths` does
not request write access or add a writable folder grant. The OS fence keeps the
source read-only; save derived tables, plots and reports in the workspace.
File edit tools still reject writes to protected source copies before dispatch.
Private credentials remain excluded from both reads and writes. If the host
cannot enforce these exclusions, shell execution fails before starting a child.

### Files the fence creates

On Windows, fenced commands run as a restricted sandbox account, which owns what they
create. A folder made owner-only (Python 3.13+ `tempfile.mkdtemp` and `mkdir(0o700)`
set a protected ACL) can't be listed, taken over or deleted by the person without
administrator rights. CLIO's removals go through `runtime/fenced_removal.py`:
- Scratch, spawn folders, garbage collection and the short-root sweep first try to
  delete as the person.
- If that fails, CLIO deletes through the fence's own identity.
- Each outcome is traced as `fenced_removal_done` or `fenced_removal_failed`, with
  both errors.

Folder removal never fails silently. Codex can run a command as either sandbox
account (offline or online), so a folder owned by the other account can survive.
That case is traced as `fenced_removal_failed`.

For such files in a workspace, run `clio sandbox reclaim` in the folder. It grants the
person full control through the fence (`fenced_grant_done` or `fenced_grant_failed`).

Deep caches need short roots on Windows. Native-package DLL loads resolve real
paths, so a junction doesn't keep them inside MAX_PATH. On Windows the shared uv cache
therefore lives in `%LOCALAPPDATA%\clio-u\<hash of its home path>`, which lasts as long
as the home, instead of a stand-in in the system temp. At startup the
short-root sweep removes any of these:
- stand-ins and links whose home, session or target is gone
  (`short_root_owner_gone`, `short_root_target_gone`);
- an old temp stand-in that a home's `clio-u` root replaced (`short_root_superseded`).

A root whose hash doesn't match the path it names isn't CLIO's, and both startup
sweeps leave it alone. A separate CLIO home or a private `CLIO_RUNTIME_STATE_DIR`
limits cleanup to roots representing that instance's configuration, data, state,
cache, scratch and pinned runtime directories. The default install (including
Desktop with its normal host pin) still retires stale roots for deleted homes.

### Network chokepoint + deny mode (#978/#979)

**SSH from the shell.** Remote work uses the ordinary `ssh`, `scp`, `sftp` and
git-over-SSH commands in `shell_bash`; CLIO has no separate SSH tool. Inside an
enforced fence the shell's `ssh`, `scp` and `sftp`, and those of fenced MCP servers,
resolve to small shims
(`runtime/fence_ssh.py`) that run the real program with CLIO's CONNECT helper
(`runtime/net_connect.py`) as its `ProxyCommand`. Git reaches the same shim through
`GIT_SSH_COMMAND`, which outranks the person's `core.sshCommand`. The person's own
`GIT_SSH_COMMAND`, `core.sshCommand` or `GIT_SSH` program is kept and run through the
helper, so their options and keys still apply. A `ProxyCommand` from the
person's ssh config is kept, and a `ProxyJump` chain is rewritten so every hop goes
through the helper. The connection therefore crosses the chokepoint below like any
other egress: it is recorded as `net.egress` with its host and port 22, and a host
outside the workspace's network policy is refused with an explicit message instead
of a hang. In deny mode a host with no grant raises the same `network_egress`
request as any other domain, and the connection waits open until the person allows
it once or always (the helper says it is waiting) or declines it. The person's keys,
agent and `known_hosts` are used as they are; nothing is copied into the workspace.
Remote commands run with the SSH account's permissions, and the local write fence
does not constrain the remote filesystem.
On Windows each shim is an `.exe` console launcher (distlib's, as pip uses) with a
`.cmd` beside it. `CreateProcess` — Python's `subprocess` with a list, Node's `spawn`
without a shell — tries only `.exe` for a bare `ssh`, so without the launcher such a
spawn reaches System32 OpenSSH, whose direct connect the fence blocks. The launcher
also passes arguments verbatim; the `.cmd` goes through `cmd.exe`, which expands
`%VAR%` and strips `^` in a remote command, so `GIT_SSH`, `scp -S` and `ProxyJump`
hops use the `.exe` too.
On the floor (no fence) the shims are not installed and `ssh` connects directly.

Results recorded by the former built-in SSH tool in old sessions keep their
recorded presentation and render through the generic tool view.

Child egress defaults to **ALLOW + RECORD**: every spawned child routes through one
clio-owned CONNECT-only proxy (`runtime/net_chokepoint.py`), which opens no TLS but that of
the agent's Git to GitHub (see "GitHub" above), and each connection is
recorded as a trace-only `net.egress` event and joined into provenance as a
`used web:<domain>@<time>` ingest edge. On Windows without MXC a command runs under the
account whose firewall rules refuse every connection to another computer
(`details["codex_net"]["firewalled"]`), so it connects only through the proxy. It can still
look a name up: Windows' name service does that for every account, no rule of the account's
holds it, and a name can carry data out. So egress is labelled `env-cooperative` with the
reason `codex_windows_names_open`. `clio sandbox setup` tries both with a fenced program, and
only where both are refused is the label `proxy-external`. Where the accounts were set up by an
earlier CLIO, commands connect directly (`codex_windows_net_open`) until setup runs again. A
plugin's process in a container has neither way. Native MXC records external proxy enforcement and
direct host loopback separately, as the macOS fence and Linux's Landlock rung do; on the floor,
and where a probe proved nothing, egress is proxy-ENV cooperation only
(`env-cooperative`, raw sockets bypass) — the per-edge label never claims enforcement the
tier can't provide.

**A fenced child cannot use CLIO itself.** CLIO's API answers every caller only with its
access key, one on this computer too, because a fenced child shares the computer's loopback on
some systems and could otherwise answer its own permission requests. The key is the configured
`gact.auth.bearer_token`, else one CLIO makes for its home and keeps in the vault. The running
server publishes it in `gact-servers/<port>.json` (on Linux in `/var/tmp/clio-agent-<uid>`), readable by its account and closed to every
fence like the other stored secrets (`runtime/clear_secrets.py`). The desktop app, the `clio`
launcher, the SDK and the CLI read it there. A browser gets it from a one-use link
(`clio web`, `clio-agent web-link`): the link carries a code for five minutes, not the key, since
an address is an argument of the browser's process, which others may list. Without the key these
answer and nothing else does (`gact/auth.py`; `tests/test_gact/test_access_key.py` holds the
list):

| Route | Why |
| --- | --- |
| The web app's own files (outside `/v1`) | The same for everybody; the app then asks for the key |
| `GET /v1/health`, on this computer | Says only `{"status": "answering"}`; launchers wait for it |
| `POST /v1/sign-in` | Gives the key for a one-use code |
| An MCP App's sandbox document and service, a plugin page's files (`/v1/views/{opening}/frame`, `/page/...`, `/report`), a linked file's byte ranges (`/v1/sessions/{sid}/source-ranges/{handle}`, on this computer) | The address carries an unguessable, short-lived secret; a frame or a data library cannot send a header |
| A session export just prepared | One download by its one-use address |

A hub's telemetry routes also take the ingest token the hub issued. WebSocket routes
check the key themselves. An app in a script's own process serves no port and has no key.

**Nor another child's proxy.** Each child's chokepoint port takes only requests with that
child's secret, which is the password in the proxy URL the child is given
(`http://clio:<secret>@127.0.0.1:<port>`); Codex's own proxy sends it on with `CONNECT`.
Anything else is answered `407`. Codex leaves it off plain HTTP requests: those are taken
without it only on Linux's Codex fence, where no fenced program reaches another's port. The chokepoint also refuses, with `403`, whatever would land on a port CLIO
itself listens on, except the model proxy and the MCP bridge it runs for an external agent: each
answers only to the token of that agent's conversation.

**Landlock.** Landlock knows TCP ports and no addresses. On that rung a seccomp filter beside it
(`runtime/landlock_net.py`) makes every `connect` wait for a helper outside the fence, which
copies the address once, decides, and makes the connection itself on the program's socket. It
lets through loopback, except the name service (port 53) and any CLIO server, the endpoints
declared in `sandbox.forward_tcp`, and Unix sockets other than the host's control sockets and
abstract ones from outside the fence. UDP, raw sockets, TCP fast open and io_uring are refused,
so there is no `UDP_PROXY`. It needs Linux 5.9 on x86_64 or arm64. At startup a probe child must
be refused; otherwise `details.landlock_net` says `landlock_net_unsupported` with what happened,
and egress is labelled `env-cooperative`. An `sbatch` that dials a controller on another machine
needs that endpoint declared, as in the Codex fence; here it is dialed directly and not recorded.

On Linux the Codex fence runs each child in its own network namespace whose only
route out is Codex's managed proxy (`[features] network_proxy`, SOCKS and local
binding off), and that proxy chains every connection to the child's CLIO chokepoint
port. An `ssh` called by absolute path, `curl --noproxy '*'` and raw sockets
therefore fail, and everything that does connect is recorded and subject to deny
mode. The fence probe (`sandbox_codex_probe.probe_codex_linux_fence`) proves this at
startup: its child must fail to reach a listener on the host's loopback. Only then
is the tier labelled `proxy-enforced`; if the child can still reach the host network,
CLIO keeps the write fence, reports `codex_linux_net_unisolated` in
`details["codex_net"]` and labels egress `env-cooperative`. If the per-child
chokepoint port cannot be opened, the child's proxy is pointed at a closed port, so
it stays offline rather than connecting unrecorded. Codex's proxy passes only public
hosts on to CLIO, so for everything else the fenced `ssh`, `scp`, `sftp` and Git over
SSH use a relay: the CONNECT helper (told by `CLIO_EGRESS_RELAY`) first opens a
tunnel to the never-routed documentation address `[2001:db8::c110]:443`, which Codex
forwards to the child's chokepoint port, and CLIO's proxy answers that tunnel itself
and reads the real `CONNECT` from inside it. A private, link-local or loopback host
reached this way (an SSH login node on a cluster network, say) always needs consent,
in or out of deny mode: unless a workspace `host_pattern` policy already decides it,
the person gets a `network_egress` request naming the address kind and can allow it
once, allow it for the workspace, or decline. An allow is held too: "once" covers that
host and port for the rest of the turn (a scheduler client opens one connection per
command), and an allow for the session covers it until the session ends; another port
asks again. An allow also covers the child sessions the session starts (a delegate, or
the agent that answers a plugin's question). A decline holds for the rest of the turn
it was given in: a client that retries the same host fails at once without asking
again, and the next turn asks afresh (a workspace policy the person adds still
decides first). The same holds for any `network_egress` request. A connection a
plugin's page opens (a Test on the Compute page) runs in no turn, so there an allow
once or a decline holds for 60 seconds instead. When the person picks a computer on
that page and presses Test, the click is the approval: the plugin's button names the
hosts and ports the Test connects to (a `reaches` list of `{host, port}` in its event
context, for an SSH host its address and any jump host as `ssh -G` resolves them), and
CLIO lets connections to exactly those through for two minutes without asking,
recorded as `permission.resolved` with reason `person_picked`. A host the person typed
into the form counts the same way: the button then names a plugin tool
(`reaches` is then the tool's name) that CLIO calls at the click with what the person
entered, and the plugin answers with the destinations `ssh -G` resolves. A resolver
that fails or takes over ten seconds approves nothing, so the Test asks as usual. CLIO
reads the declaration from the button it drew (matched to the click by its single-use
token), never from what the browser sends, and ignores a `reaches` bound to the page's
data. Only a click on a page served by CLIO's local API counts; an agent's or a tool's
call never does. Any other destination still asks. A request whose programs have all
closed their connections (their own connect timeout gave up) is withdrawn as
cancelled ten seconds later, unless a new connection to the same host rejoined it,
so no card waits for an answer nobody will use. The connection is recorded as
`proxy-enforced` with its `network` kind. CLIO resolves the name once and dials the
addresses it classified, and refuses any relayed connection that would land on a port
CLIO itself serves. Other programs (`curl`, Python clients) keep Codex's rule:
loopback, private and non-public names are refused, and the CONNECT helper says so
when it happens. Fenced MCP servers get the same `ssh` shims as the shell, so a
server that runs `ssh` (a remote-site adapter, say) takes the same route and asks the
same question.

Raw TCP clients that ignore proxies and are not `ssh` (Slurm's `sbatch`, `squeue` and
`scontrol` dialing `slurmctld`) reach only the endpoints a site declares in
`sandbox.forward_tcp` (`CLIO_SANDBOX_FORWARD_TCP`, comma-separated `host:port`, for
example `ares:6817,ares:6819`). Every Linux-fenced child (shell, MCP server, kernel)
then starts behind the CONNECT helper's forwarder (`runtime/fence_forward.py`), which
listens inside the sandbox and carries each connection through the same relay, so it
is recorded and asks the same `network_egress` question. A host that resolves to a
loopback address on this machine (a login node that is also the controller) is
forwarded at that address. Any other host gets its own `127.0.0.N` address (N from 2),
and a host given by name is renamed for the child: the forwarder runs the program in a
user and mount namespace of its own (same uid and gid, no added privilege, the fence's
read-only mounts stay read-only) with a private `/etc/hosts` in which the name points at
that address, so `sbatch` resolving `ares` reaches the forwarder unchanged. Every such
endpoint is also listed in the child's `CLIO_FORWARDED_TCP` (`host:port=address:port`),
for a client given an IP address or a kernel that refuses the namespace. Nothing is
forwarded without a declaration. A client with a
short connect timeout (Slurm's `MessageTimeout`) may give up while the person is
deciding; its retry goes through on the held answer.

**Byte pump.** CLIO reads the `CONNECT`, decides, dials and records each tunnel itself,
then hands the two connected sockets to a separate pump process
(`runtime/net_pump.py`) that copies bytes with one `selectors` loop. A long or busy
request in CLIO (a large provenance read, a full message list) therefore doesn't slow a
live link such as a ParaView view over a relay forward. Windows hands sockets over with
`socket.share`, other systems pass descriptors over a Unix socket. The pump reports each
close (why, and the bytes each way) back to CLIO, which keeps its records and closes;
closes CLIO starts (stopping a chokepoint, shutdown) are sent to the pump. The
response-then-1-second grace a tunnel gets after its upstream ends is unchanged. The pump
starts on the first tunnel, and exits when CLIO stops or its link to CLIO closes. If it
dies, its tunnels close with `reason=net_pump_exited` (logged, and on the stream audit)
and the next tunnel starts a new one. If a pump can't be used at all, the tunnel is
copied inside CLIO and the log says `reason=net_pump_in_process`.

**UDP.** No fence has a direct UDP route out: MXC drops it, Seatbelt and the Landlock rung
refuse it, the Linux fence's namespace bridges only TCP to the proxy, and Codex's own SOCKS5 UDP relay (`enable_socks5_udp`)
sends from the Codex process with no upstream, so it would bypass the chokepoint and
stays off. UDP instead crosses the chokepoint like TCP, on every OS through one code
path. A fenced child opens `CONNECT [2001:db8::c111]:443` through its proxy (inside the
relay tunnel when `CLIO_EGRESS_RELAY` is set); that never-routed documentation address
reaches the child's chokepoint port, which answers it itself (`runtime/net_udp.py`) and
gives the tunnel ONE UDP socket, so every destination sees one source address and port
(what STUN reports and a UDP hole punch needs). The socket is bound at the tunnel's first
allowed destination to the address the host's routing table sends from toward it, so on a
split-route host (a VPN beside Wi-Fi) a later destination on the other route still leaves
from that address; toward loopback, or with no route found, it keeps the wildcard. The
tunnel then carries SOCKS5 UDP
datagrams (RFC 1928 section 7), each behind a two-byte length. Each new destination
is decided by the same egress gate as a TCP connection (workspace host policies, deny
mode, the person's `network_egress` approval; a private, link-local or loopback address
always needs consent) and recorded once as `net.egress` with `transport: "udp"` and the
address it resolved to. Only datagrams from addresses the tunnel has sent to come back.
A destination is decided apart from the others: while it waits for the person, its newest
few datagrams are held for it alone (older ones are dropped, as UDP allows) and every
other destination keeps flowing, so a hole punch's public candidate and its reply are not
stuck behind a consent question about a peer's private address. A grant sends the held
datagrams in order; a refusal drops them. The destinations of one association that wait
at the same time reach the person as ONE ask (`gact/runtime/egress_group.py`): the first
opens it, later ones are added to its list while it is open, and the answer covers each
listed destination (an "Allow for this workspace" answer adds a host rule for each). A
destination that arrives after the answer is asked about anew. Nothing is decided by
address class; each destination still needs the person unless a rule or held answer
already covers it. The pump process above carries the tunnel and its UDP socket; it holds
a new destination's datagrams and asks CLIO, which decides and records as described, and
an allowed destination's datagrams then flow without going back to CLIO.
An egress ask (TCP or UDP) goes to the root of the conversation whose call caused the
egress (`runtime/egress_origin.py`). One server's channel serves every conversation that
calls it (a proxied fleet server is launched once), so each tool call records its
conversation on the channels it uses (`runtime/net_refusals.py`, including work that
outlasts the call), and a UDP association remembers the calls using its channel when it
opened, so its punch keeps the call that started it. With calls from two conversations
on one channel at once, the gate cannot tell which one sent the packet: the earliest call
is chosen, with the typed `egress_origin_calls_overlap` reason and the other
conversations as `candidates`. With no call involved (a detached program's later TCP, or
a flow it opened after its call returned) the conversation that launched the channel
hears it, with `egress_origin_no_call`; a launch made outside any turn (boot discovery, a
probe) borrows the conversation of another launch of the same MCP server. The browser's
deny-mode channel records the conversation driving it at launch and at each agent call.
Concurrent asks about one TCP host coalesce only within one conversation. When no
conversation is known, or it is gone or in another workspace, the ask goes to the
workspace's newest session and the server logs why. The ask's `attribution` field says
which: `via` is `flow`, `call`, `channel`, `server` or `newest_session`, with the typed
`egress_origin_*` `reason` when it was not one call's.
Every fenced child gets `CLIO_UDP_EGRESS` (the tunnel's authority) and
`CLIO_UDP_HELPER` (the path of `runtime/net_udp_client.py`), and starts behind its own
SOCKS5 endpoint: the fenced launch (`sandbox_net.wrap_udp_proxy`, on every OS) runs the
program through `net_udp_client.py socks5`, which listens on an ephemeral
`127.0.0.1` port inside the child's fence (its network namespace on Linux, its container
on Windows) and gives the program `UDP_PROXY=socks5://127.0.0.1:<port>` and the same URL
in `CLIO_UDP_SOCKS5`. Any SOCKS5 `UDP ASSOCIATE` client (RFC 1928 section 7) that reads
`UDP_PROXY` then needs no wrapper; each association opens one tunnel through the child's
own proxy, so the gate and the `net.egress` record name that child. `ALL_PROXY` keeps the
HTTP proxy that carries TCP. The endpoint lives exactly as long as the program: on Linux
and macOS a forked process serves it and the program replaces the helper (same pid,
streams and signals); on Windows the program runs as its child in a kill-on-close Job. A
program can also import `UdpAssociation` from the helper, speak the framed tunnel itself,
or run the helper's proxy explicitly (`python -I "$CLIO_UDP_HELPER" socks5 -- PROGRAM
ARGS`; `CONNECT` there takes the same route as SSH).
`python -I "$CLIO_UDP_HELPER" stun HOST:PORT` checks the route and prints the address
the STUN server saw. A program that sends raw UDP without one of these still has no
route out under an enforcing fence.

The Linux fence allows Unix-domain sockets, because `ssh -o ControlMaster`, munge and
other local IPC need them and they carry no route off the machine (abstract sockets
belong to the child's own network namespace). A child can bind a socket only where it
can write (its workspace, data directories and temp). Connecting is not confined by
path, so CLIO denies the known host control sockets inside the fence: the session's
runtime directory (`$XDG_RUNTIME_DIR`, which holds the user bus and agent sockets),
D-Bus, systemd and nscd (a resolver path that would bypass the proxy), Docker,
containerd, Podman, libvirt, snapd and LXD, and X11, tmux and screen sockets. A socket a
host service opens elsewhere stays reachable, so treat Unix sockets as local IPC the
child can use, not as part of the network barrier.

A socket path holds at most 107 bytes. When a fenced shell's, kernel's or plugin
server's `TMPDIR`, `TEMP` or `TMP` is deeper than 64 bytes (a session scratch folder or
the fence's per-workspace cache under a long `CLIO_AGENT_HOME`), CLIO points it at a
short alias instead: a symlink `/tmp/clio-<uid>-<hash>` owned by the user, which leads
to the same folder. Files and sockets still land in that folder, and deleting or
sweeping a session removes its scratch alias. A name already there that is not the
user's own link is never used.

Windows' MXC AppContainer replaces a fenced child's `LOCALAPPDATA`, `TEMP` and `TMP`
with a per-launch `Packages\sandbox.{GUID}\AC` profile that the fence does not grant and
that is discarded on the next launch (uv failed there with *Access is denied*). Setting
them before the container starts breaks MXC's own bootstrap, so the child runs under a
small in-fence shim (`runtime/fence_container_env.py`) that sets them inside: to the
child's cache folder under `CLIO_AGENT_HOME` (`cache/sandbox/<hash>`, `Temp` beneath it),
which is granted and the same on every launch. On Windows, a confined stdio peer gets
only its first write root's disposable cache for this purpose, not the whole cache or
user profile. A fenced shell keeps its session scratch
`TEMP`. `APPDATA` stays the real roaming folder, which holds uv's tools, Pythons and
credentials and other tools' settings: a fenced child reads it but does not write it, as
`~/.config` elsewhere. Python's `platformdirs` asks Windows' Known Folder API rather than
these variables, so inside MXC it still names the per-launch profile; tools built on it
need their own override (`FASTMCP_HOME`, `CLIO_KIT_CACHE_DIR`).

The MXC token also cannot open the person's CurrentUser PowerShell policy key
(`HKCU\...\PowerShell\1\ShellIds\Microsoft.PowerShell`). Windows PowerShell reads it
before it runs any `.ps1`, so every script and `.ps1` shim (`npm`, `npx`, `pnpm`, `yarn`,
which PowerShell prefers over their `.cmd` siblings) failed with *AuthorizationManager
check failed*. The same shim gives the child the person's own effective policy (CLIO asks
`Get-ExecutionPolicy` as the person) as `PSExecutionPolicyPreference`, the Process scope.
It ranks above CurrentUser, so PowerShell stops there, while Group Policy still outranks
it. A policy the person already set for the process is inherited unchanged, and CLIO
never widens it (for example to `Bypass`) (`runtime/fence_powershell.py`).

A fenced MCP server's loopback is its own network namespace's, so a port an MCP App
declares for its live service (MA23) is not on the host's `127.0.0.1`. CLIO reaches it
from inside instead: each Linux-fenced child carries `CLIO_FENCE_CHILD` (its egress
channel), and the probe and both service proxies find the one namespace among CLIO's
own descendants that carries the serving child's mark and listens on the declared port.
A short helper joins that namespace (through the user namespace that owns it, which
this user created, so no privilege is added), connects to `127.0.0.1:<port>` and hands
the connected socket back (`runtime/fence_service.py`,
`gact/mcp_app_service_dial.py`). Nothing listens for it on the host, and no other port
in the namespace is dialed, so the fence gains no inbound path. When two namespaces
could be the server's, CLIO refuses to guess and the view reports `service_unreachable`.

On Windows the Codex fence runs a fenced MCP server in an MXC AppContainer. The
container shares the host's port space, but the desktop (a browser, the ParaView
client, CLIO itself) cannot connect to a port the server listens on inside it: the
loopback SYN is dropped. CLIO adds no firewall rule or loopback exemption. Instead each
fenced stdio server runs under a small in-fence agent (`runtime/fence_loopback_agent.py`,
marked by `CLIO_FENCE_LOOPBACK`), and a host publisher in CLIO
(`runtime/fence_loopback.py`) carries traffic for that one container:

- When the server writes a `127.0.0.1`/`localhost` address or URL to its stdout, the agent
  asks the publisher to publish that port. The publisher answers only a CLIO descendant
  holding that spawn's token, and only for a port the server listens on, on loopback: in
  that agent's own tree, or in a fence (AppContainer) that another launch of the same
  server had (see the ownership rule below).
- It opens a host listener on `127.0.0.1:<new port>`, plus `[::1]:<same port>` when the
  server bound only IPv4. Each accepted connection is spliced to a connection that the
  agent dials from inside the container (outbound to host loopback is allowed). The
  bytes are copied by the chokepoint's pump process, not by CLIO itself.
- The agent rewrites the address in the server's output, a URL or a bare address alike, to
  `127.0.0.1:<new port>`: the socket CLIO bound. It never gives out `localhost:<port>`. On
  Windows the container shares the host's port space, so `127.0.0.1:<port>` is the
  server's own in-fence listener, which the host cannot reach, or another program's
  socket; a browser that resolves `localhost` to it would time out or reach the wrong
  page. The `[::1]:<same port>` listener is not given out: it catches a `localhost:<port>`
  the agent never sees, such as a page's own redirect. On Linux, when the host had the
  port free, the address stays as the server wrote it, since CLIO holds it.
- On the way in, published addresses are mapped back to the server's own port.
- Every request to publish is answered, and the agent waits for that answer rather than a
  clock, so a slow publish is still a publish. If publishing fails (the host listener
  cannot be bound, the socket table cannot be read), the address is never handed out as
  the server wrote it, a link that would only time out. CLIO opens a page on a fresh
  `127.0.0.1` port that says which address it could not publish and the real error (HTTP
  502), and the address becomes that page's. CLIO's words are added to the message's text
  (a tool result's `content`, an elicitation's `message`), so the agent and the person see
  why, and the log records `fence loopback publish failed reason=publish_error`. If the
  agent cannot reach the publisher, or the publisher refuses it (its token is not one this
  CLIO issued) or its connection ends, the address is kept and the same words are added.
  The next mention of the port, five seconds later, asks again.
- A published port listens only while the server's launch listens on it. When that listener
  closes (a forward ended with its job, say), the host port stops listening within about a
  second, so a connection is refused at once, as to a closed port. If the launch listens on
  the same port again within 45 seconds, the same host address listens again; otherwise it is
  released, and the agent publishes the port afresh the next time the server names it.
  When the server exits, its ports wait for a relaunch of it, and close if none starts within
  two minutes. A published port belongs to the server (its name, connector and folder), not
  to one launch: a respawn, a new connection that supersedes the old one or a re-add of the
  same server takes the port over as soon as its launch listens on it, even while the old
  launch is still running, so an address handed to a client (a ParaView forward, say) keeps
  working across the relaunch. A port no launch of that server listens on is never
  published, so the fence gains no general inbound path.
- A listener belongs to a server, not only to the launch that asks. Each launch has its own
  fence (an AppContainer SID on Windows, a network namespace on Linux), and a listener
  belongs to a server when it is in a fence some launch of that server has had: a live one,
  or one seen in the last two minutes, or one still behind a published port. That covers a
  host-wide forward one launch spawned and left running (relay shares one forward per site
  across every conversation's launch) when another launch prints its address. Its
  connections are dialled through a live launch in that fence when there is one. On Windows,
  whose containers share the host's port space, every launch of the server that names the
  listener gets the same host port, whichever folder it was launched for (a plugin's
  navigation page and a conversation each launch it): the second launch is handed the first
  one's published port rather than refused, and when that port is released every launch it
  was handed to forgets it. A fence
  seen under two different servers belongs to neither, and is logged
  (`reason=ambiguous_fence`). "The server" is its source, name and connector; a server
  declared in a project's own `mcp.json` is also scoped to that folder, while a user or
  plugin declaration is the same server in every folder.
- The MCP App service probe and proxies use the same publisher (`fence_service.py`).

`inbound_loopback: "published"` in the fence details reports this.

On Linux the same publisher covers a fenced stdio server's loopback listeners, so a desktop
client reaches any port the server (or a forward it started) listens on, not only an MCP
App's declared one. The agent runs outside the fence there, around the whole fenced argv,
since the server's namespace cannot reach the host's loopback; the publisher finds the
listener in the network namespace the fence started under that agent (every process of the
launch, detached ones included, stays in it) and dials it through the same namespace join
as above. The host listener takes the server's own port on `127.0.0.1` when the host has it
free, so the address the server gives out works unchanged; when the host port is taken it
gets a fresh one and the agent rewrites the address, as on Windows. The lineage, the
refusal of a closed listener, the 45-second rebind and the takeover by a relaunch are the
same, so a relaunched server keeps its host addresses.

Fenced `shell_bash` commands use the same loopback publisher scoped to their workspace
(`runtime/fence_loopback_resolve.py`), with both stdout and stderr inspected for local
addresses. Active workspace listeners are also resolved to their published `127.0.0.1` host
port by the shared browser (`browser_open` / `browser_navigate`) and, on Windows, by subsequent
fenced shell commands in the same workspace and `run_python` scripts, even when the caller
passes the original inner port directly. On Linux a command or script has a loopback of its
own: a port there is its own listener or its proxy, and is never rewritten. The proxies the
fence serves a child on its loopback are not listeners of the child and are never published
(`fence_service.is_fence_proxy`).

Known limits:

- Only addresses in the server's text output are translated. A port sent as a separate
  JSON number is not.
- A sign-in that sends an identity provider straight to the server's own loopback
  callback is not translated.
- A desktop CLI that reads the server's state files, such as `clio-relay asks answer`,
  sees the unpublished port.
- A page that checks `Origin` against the port it bound sees the new port and may refuse
  its form posts. Relay's ask page (2.0.0a103 and later) accepts its own loopback `Host`.

**macOS.** Codex's managed proxy is switched on in the profile for what it does to Seatbelt:
a fenced child then connects to this computer's own loopback and nowhere else, over TCP or
UDP. A client that ignores the proxy variables (an `ssh` called by absolute path, raw
sockets, some Node `fetch` clients) is refused with `Operation not permitted`. Codex's proxy
itself passes nothing on there: no domain is allowed and SOCKS is off. CLIO sets the child's
proxy variables inside the fence to the child's own chokepoint port, which is on loopback, so
tools that honor them (curl, Python, pip/uv, git over HTTPS) and the shell's
`ssh`/`scp`/`sftp` shims are recorded, held to the child's hosts and asked about, a private
address included, as on Windows. If that port cannot be opened the child stays offline.
At startup a probe has a fenced child connect directly to an address reserved for
documentation; only a refusal by the system earns the label `proxy-external`. Otherwise the
write fence is kept, egress is labelled `env-cooperative` and `details["codex_net"]` says
`codex_macos_net_unproven` with what happened.
With strict reads a program on a Mac passes a link only when it may read the folder the link is in.
For a program behind links CLIO therefore lists that folder too where it holds nothing but links
and programs: Homebrew's `opt` (and `Cellar`, whose programs load libraries from each other) and
`uv`'s folder of Pythons. A program behind a link in any other folder is refused with the link, the
folder and the file to use instead, because that folder may hold your files. Node.js gets
`--preserve-symlinks` and no OpenSSL settings of the computer there, so packages laid out as links
into a shared store (pnpm) do not work in a plugin under strict reads on a Mac; npm's do.
Unix sockets work only in the folders the child writes, and for the person's ssh agent
unless it is closed to the child, as it is to a command until the person allows their SSH keys. The system resolver's socket is closed, so a program
cannot look a name up by itself, and so is Docker's.

**What "enforced" means, by fence** (`sandbox.NET_NO_WAY_AROUND`). A plugin counts as
confined where a child has no way to another computer but CLIO's proxy:

| Fence | `net_enforcement` | Where the guarantee comes from |
| --- | --- | --- |
| Linux, Codex | `proxy` | a network namespace of the child's own, seen by the startup probe |
| Windows, restricted accounts | `env-cooperative`: not confined | the account's firewall rules refuse a direct connection, but names can still be looked up. `proxy-external` if `clio sandbox setup` saw both refused |
| Windows, a plugin's container | `proxy` | a container without network access, whose one way out is a pipe to its channel |
| Windows, MXC | `proxy-external` | the container; its qualification saw a direct connection refused |
| macOS, Seatbelt | `proxy-external` | the profile; the startup probe saw a direct connection refused |
| Linux, Landlock | `proxy-external` | the seccomp filter and its helper; the startup probe saw a direct connection refused |

`python -m clio_agent.runtime.sandbox_conformance` proves it under `network`, on every
fence of the computer: a child that ignores the variables does not get out, does through
the proxy, does not through the proxy when it may reach no host, and never through another
child's. With `--confined` it
fails where no fence holds the network; CI runs it so on Linux and macOS. Its Windows runner has
only the restricted accounts, so there it runs without: a fence that says the network is open
passes, and one that claims it while the child got out fails. In MXC Codex's
SOCKS proxy is off for the same reason: Codex dials what a SOCKS client asks for itself,
past CLIO.

With `proxy-external` the child reaches programs that listen on this computer's loopback: its
own local servers, and any other that asks a local caller for nothing.

On Windows, the system's own clients (WinHTTP, WinINet, and so CryptoAPI's revocation
fetches, .NET Framework and many installers) do not read those variables. They take
their proxy from the machine's WinHTTP setting or from the registry of the current user
(HKCU). MXC blocks their direct connections, so they fail closed: nothing leaves
unrecorded, but no ask appears either. Under the restricted accounts nothing blocks them, and
what they reach is not recorded. The visible case is the
certificate revocation check of the `curl.exe` that ships with Windows (schannel). It
fails with `CRYPT_E_REVOCATION_OFFLINE`, although the download itself would have gone
through the proxy. Go-based tools such as `gh`, and Python, pip and uv, honor the
variables and work. The tool's own error reaches the agent.

CLIO cannot hand these clients a proxy:

- Codex runs the fenced child without loading the sandbox account's profile, so the
  child's HKCU is the machine's default hive, `HKU\.DEFAULT`.
- The child's restricted token cannot write HKCU.
- Writing `.DEFAULT` or the machine's WinHTTP setting needs administrator rights and
  would redirect every profile-less process on the machine.
- Concurrent children each get their own proxy port, and one shared registry value
  cannot tell them apart.

Such a download runs outside the sandbox with the person's approval, or through a tool
that honors the variables.

CLIO's own shell is the exception, since CLIO starts it. Windows PowerShell 5.1 runs on
.NET Framework, so `Invoke-WebRequest`, `Invoke-RestMethod` and `WebClient` would
otherwise take the registry proxy and be refused. The shell tool starts every PowerShell
command with a preamble that sets `[System.Net.WebRequest]::DefaultWebProxy` to the
`http://` proxy in `HTTPS_PROXY`, `ALL_PROXY` or `HTTP_PROXY` (the chokepoint, inside the
fence), bypassing local names. Those requests are then recorded, asked about and subject
to deny mode like curl's. PowerShell 7 reads the variables itself and is left alone. The
preamble covers requests made inside that shell process. A nested `powershell.exe`, BITS
and CryptoAPI's own fetches still use the system settings above.

**Deny-by-default** is an opt-in per-workspace mode: egress is refused unless the
domain is granted, and the first connection to a new domain raises a
`network_egress` permission request (grant-on-first-domain). The `host_pattern`
vocabulary scopes a domain grant. Deny mode is decided at CLIO's proxy, so on an
`env-cooperative` tier it cannot stop a client that ignores the proxy
variables; treat it as a policy for cooperating tools, not a network barrier there.
Where the fence leaves no way around the proxy, deny mode is a real barrier.

**Network rules: ports, every workspace, and the rules CLIO ships.** A domain rule's
`host_pattern` may name a port: `github.com:22` matches only connections to port 22,
and `[::1]:8080` works for an IPv6 literal. A rule with no port matches every port. A
connection whose port is unknown never matches a rule that names one, so it asks.
`scope_id: "*"` on a workspace rule means every workspace. An empty `scope_id` on a
domain rule matches no workspace: a session with no workspace leaves that value, and
it must not widen into "all". Validation rejects a non-numeric or out-of-range port,
and `"*"` on a session rule.

At its first boot, the server seeds the rules in
`gact/runtime/default_network_rules.py`. They are ordinary `allow` rules in
`permission_policies.json`, so they appear in Settings > Permissions and the person
can edit or remove them there. Each carries `metadata.source: "clio_default"`, an id,
a reason and a protocol. `permission_policies.json` records each id it seeds under
`seeded_default_rules`, so a removed or edited rule is never seeded again, and a later
release seeds only the ids it adds. The rules share the bottom priority band, so any
rule the person adds or answers wins over them. Protocol is a description only: the
chokepoint relays an opaque tunnel and doesn't check what runs inside it.

| Rule | Protocol | Why it ships |
|---|---|---|
| `github.com:22`, `ssh.github.com:443` | ssh | git and gh over SSH (gh's `git_protocol=ssh`) |
| `github.com:443`, `api.github.com:443` | https | git and gh over HTTPS, CLIO's GitHub storage |
| `codeload.github.com:443`, `objects.githubusercontent.com:443` | https | plugin and skill archives, release assets |
| `pypi.org:443`, `files.pythonhosted.org:443` | https | uv and pip installs |
| `registry.npmjs.org:443` | https | npm installs for skills and tools |

Every rule the person sets holds in every workspace mode: a `deny` rule refuses the
connection and an "Ask every time" (`ask`) rule asks each time, whether or not the
workspace is in deny mode. Deny mode decides only a host no rule covers: it asks,
while outside deny mode the connection is allowed and recorded. The ask's card is
titled "Connect to pypi.org" ("on port 22" when not 80 or 443). A connection served
from a local cache (a `uv` or npm cache hit) opens no connection, so nothing asks.
Other forges, conda-forge, crates and site mirrors are added the same way, as a rule
in Settings or with `PUT /v1/policies`.

### Local listeners

The CLIO server listens on `127.0.0.1` at the `gact.port` (17800 by default) unless
it is started with `--host`. The clio-core runtime it starts binds its RPC port
(`9413` by default) and data port to loopback: CLIO sets `CLIO_BIND_ADDR=127.0.0.1`
in the clio-core child environments only (`arc/clio_core_config.py`
`pin_loopback_bind`), and keeps an explicit value set by a hand-authored multi-node
setup. The server's own environment is not changed.

clio-core's runtime web dashboard (`viz`, fixed port 8080 by default) is off in
CLIO: `arc/clio_core_child_env.py` sets `CLIO_VIZ_ENABLE=0`, which wins over any `cte.yaml`.
CLIO does not use the dashboard, and with a fixed port, two homes or users on one
computer (and a common dev server) would share 8080. The dashboard has no
authentication, so `CLIO_VIZ_ENABLE=1` in the server's environment is overridden, with a
warning.

**Known gap:** clio-core's control channel, on the RPC port + 2 (`9415` by default),
binds `tcp://*` (all interfaces) and ignores `CLIO_BIND_ADDR`
(`ControlChannelLoop` in iowarp/clio-core `context-runtime/src/ipc_manager.cc`).
It needs an upstream clio-core fix to use the same bind address; until then, a host
firewall is the only control for that port.

### One run's folders, variables and hosts

A session may narrow or widen its own sandbox with three session settings
(`gact/session_settings.py`), sent when it is created and kept for its whole tree. The
Python SDK writes them as `Sandbox(write=, env=, network=)`.

- **`sandbox.write`** (`gact/run_sandbox.py`): folders that join the conversation's
  permitted folders for its shell commands, `run_code` scripts and file tools. They do not
  reach the workspace's shared MCP servers. A folder holding CLIO's own settings, one a
  Block read rule protects and one a person's `fs_root` rule denies are refused, and a
  managed lock on `tools.file_policy.allowed_roots` refuses them all.
- **`sandbox.env`** (`runtime/command_environment.py`): the variables commands and scripts
  see besides the basic ones. In every session, listed or not, a command sees none of
  CLIO's own credentials, and by default none of the model providers' key variables nor
  `GH_TOKEN` and `GITHUB_TOKEN`, which CLIO adds to what `gh` and Git send. A
  person who wants a command to use `OPENAI_API_KEY` from the server's environment has to
  give it another way, since only a session created with `sandbox.env` can name it.
- **`sandbox.network`** (`gact/run_network.py`): the only hosts the session reaches. It is
  decided before the workspace's rules and never lifts one. A shared server's connection
  counts for every conversation with a call running on it, so the strictest list wins.

The tools that connect from the server ask the same gate before connecting: web search and
fetch, the literature tools, the browser's pages and MCP servers given by address. So a
person's host rules and deny mode hold for them in every session. A tool whose hosts CLIO
cannot know beforehand (connected data, remote CLIO) is refused to a session with a list.

**An unattended run never waits.** Where the gate would ask a person, the connection is
refused at once. That refusal, and every host outside a list, has the reason
`egress_not_allowed`.

**A folder granted to an unattended run ends with it** (`gact/run_folders.py`): it is held
in the server's process, never written to the workspace, and revoked once no turn of the
run's session tree is running (`boundary.revoked`).

`GET /v1/system/sandbox` reports `network: {enforced, mechanism}`: whether a program can go
around these rules on this machine (`proxy`, `proxy-external`, `env-cooperative`, `none`).

### Grants on the record (#979)

A grant is a **user/model decision** (never a clio heuristic), recorded as a
`boundary.*` semantic event with grantor + sticky-policy provenance, reusing the
existing permission gate + policy store (a new request *kind*, not a new gate):

| Endpoint | Verb | Purpose |
|---|---|---|
| `/v1/workspaces/{wid}/grants` | POST | Grant a writable root (`{"root": "<dir>"}`) or a domain (`{"host_pattern": "<pattern>"}`) |

A root grant widens the fence `write_roots` and restarts the workspace's resident
fleet so an already-spawned, workspace-shared child picks up the new territory at a
safe boundary (a busy fleet is never torn down mid-call — the restart defers and is
reported as a typed `grant_restart_deferred_busy`, never silently — #1033). A denied
`policy_violation` carries the boundary diagnosis' message as its `next_action`, so
the model may *ask* and the user decides.

**CLIO's own folders are outside the shell's territory.** The shell writes the
workspace, granted roots, its scratch and temp, and the workspace's state and cache
folders, where its tool caches are redirected. CLIO's cache and config folders (the
servers' environments, settings, hook trust, credentials, the plugin store) are the
servers' only, so a shell command cannot break a running server, widen its own limits or
replace a credential (`runtime/sandbox_roots.py`; KiCad ledger FN-3). A connector's
server writes the cache, and of the config folder only what plugins keep and hand over.

**Nothing the agent starts writes where plugins live** (`runtime/plugin_places.py`): My
plugins, a project's `.clio-agent/shared/plugins`, and the store's versions, approvals and
drafts. Where one is inside a writable folder, Codex's fence closes it. Landlock and a
computer without a fence cannot, so a command that names it waits for the person. A file tool
runs in the server and always waits: a yes is for that one write, on every approval mode. A
refusal is `plugin_place_protected` and points to `make_plugin`, which shows the person the
change. `python -m clio_agent.runtime.sandbox_conformance` tries each place under each fence.

**Server launchers' homes exist before the fence starts.** A fence rules only on
folders that exist, and the launchers that start MCP servers create theirs on first
use (`uvx` locks `<uv data>/tools/.lock`, `npx` fills the npm cache). CLIO creates uv's
data, cache and tool folders (`UV_TOOL_DIR` when set), the npm cache and clio-kit's
folders before granting them, so a fresh machine or a fresh `XDG_DATA_HOME` starts a
plugin server on its first try.

On Windows, CLIO finishes a deferred environment build before taking the shared
launcher cache lock for server startup. The build takes that same lock itself.
Listing tools and connecting for a call both follow this order; neither changes
the server's sandbox permissions. If Windows reports a sharing violation while
uv renames the staged tool environment, CLIO retries the environment-only build
once under the same lock and deadline. The trace records `mcp_prepare_provision_retry`;
this does not retry server commands or tool calls.

**Boundary feedback in the result (#1905).** A denial is diagnosed once, in the
confinement layer (`runtime/sandbox_diagnosis.py`): a per-platform denial signature
in stderr (PowerShell "Access to the path … is denied", `UnauthorizedAccessException`,
`WinError 5`, `0x80070005`, errno 13/30/1, "Read-only file system", "Operation not
permitted"; numeric codes match localized text), any paths named in those denial
lines, and the territory check against the write roots that seam gave its fence.
Command text alone never identifies a denied path or a folder to request.
The shell and `run_code` attach the diagnosis to their result as a typed `boundary`
field (`kind`, `confidence`, `mechanism`, `paths`, `request_roots`, `message`,
`signature`) only when there is one, and the model reads its `message`: the folder
(nearest existing parent) and the retry with `access_paths` + `access_reason`.
`confidence` is `confirmed` with paths outside the roots and `possible` with none
found; a path inside the roots, or one the server's own account cannot write either,
gets nothing, as does the floor (mechanism `none`). Exit 740 or "requires elevation"
is `elevation_required`: no grant applies, and the agent tells the person the exact
file to run. A fence that did not start itself is `fence_start_failed`, whatever files
it names: nothing ran and nothing was refused. Its `signature` is
`fence_configuration_unreadable` (the layer CLIO wrote for Codex, or the person's own
`config.toml` of Codex), `fence_setup_failed` (the system refused it) or
`fence_helper_unreadable` (a program of CLIO's inside it). What CLIO's helpers in the fence
print about themselves (`clio: ...`) is no denial. A confined stdio MCP server's failed call is diagnosed by the observer
against the recomputed fleet roots at `possible` confidence, and its message is noted
on the error (or appended to the returned error result). A narrowed territory (plan
mode, a read-only task, a workflow step) names where the call may write instead of a
retry. A confirmed `write_denied` with folders to ask for also raises the folder-access
card (`gact/sandbox_folder_offer.py`, `origin: sandbox_boundary`): a pending permission
that parks no call, so the session needs the person; allowing grants the folders, and a
grant made another way (`POST /v1/workspaces/{wid}/grants`) settles the card (owner's
review, CT41). No automatic rerun; `artifact.policy_violation` reads the same diagnosis.

**Outside the sandbox, one command at a time.** Some blocks no folder grant lifts: the
fenced child runs without the server account's privileges, so a server running as root
still cannot replace files another account owns inside a granted folder (a package
manager's download folders). A denial inside the territory on a path a root server may
write is diagnosed as `privilege_denied` (`possible`); its message tells the agent that more
folders will not help and how to ask. The agent then calls `shell_bash` with
`outside_sandbox: true` and an `access_reason`. The gate always asks the person for that
call, whatever the approval mode, the person's rules or the AI reviewer would do (a deny
from a rule or the mode still wins); the card's title says the command runs outside CLIO's
sandbox, shows the exact command and the reason, and offers only **allow** (this command,
once) or **deny**, never a standing rule. An allow is recorded for exactly that command
(`runtime/sandbox_outside.py`) and the shell takes it once, within ten minutes, then runs
the command unfenced (mechanism `none`, reason `outside_sandbox_allowed`, logged). The
shell refuses `outside_sandbox` without a recorded allow (`outside_sandbox_not_approved`), so
a path that skipped the gate fails closed. CLIO never takes a password: a command that needs
one (`sudo` on a desktop) is still the person's to run, as `elevation_required` says.

**A connector's server outside the sandbox, once per connector.** Some connector servers
start a desktop app or a user-scope installer, and those keep the person's own settings
where the fence blocks them: the registry and Documents on Windows, `~/Library` on macOS,
`~/.config` and the display on Linux. Such a connector's catalog entry says so in
`outside_sandbox`. The first time an agent calls one of its tools under an active fence,
before the call reaches the server, the gate asks the person whether that server may run
outside CLIO's sandbox (`gact/connector_outside.py`). As with a command outside the
sandbox, only the person answers, whatever the approval mode, rules or AI reviewer; the
card states what the server starts and what running outside the sandbox means, and offers
only **allow** or **deny**. The row's `consent` (`scope: connector_outside_sandbox`,
`lasting: true`) tells the card the allow is kept, so it reads **Allow**, not "Allow
once". The answer is kept for that connector and its server
declaration (`connectors/outside_sandbox.py`, in `connectors.yaml`), so a new command or
pinned release is asked again. An allow starts the connector's server again, unconfined,
in every resident fleet (mechanism `none`, reason `outside_sandbox_allowed_for_connector`,
logged), so the call that asked already reaches it; a deny keeps it fenced. The call
itself then goes through the gate's other layers as usual. Nothing is asked in an
unattended run, when a rule or the mode denies the call, or when the question ends with
the turn. The person takes it back on the connector (`DELETE
/v1/connectors/{id}/outside-sandbox`), and the server runs fenced again. The same code
runs on every platform; only the fence it leaves differs (MXC AppContainer on Windows,
Seatbelt on macOS, Landlock or bubblewrap on Linux), and with no active fence nothing is
asked.

### Provenance tiers under the fence (#980)

The fence upgrades #966's honest-but-toothless floor into enforced guarantees, all
per-record and honestly labeled:

- an out-of-root write is a typed `policy_violation` (`prevented` / `detected`) under
  a fence, an honest `gap` on the floor;
- a generated (written) edge is marked **`fence_proven`** when the fence made this
  call's output territory exclusive by construction (its `write_roots` were disjoint
  from every other concurrent actor's during the window) — plain `lease-window`
  otherwise; a `contended` record (two fenced actors sharing a granted root) is never
  `fence_proven` (the fence narrows exclusivity, never fakes it);
- egress becomes a `used web:<domain>@<time>` ingest edge.

### Conformance (#980)

`clio doctor` reports a **`sandbox_conformance`** row: the zero-untyped-degrade
guarantee. It walks every child-spawn seam (the three wrapped seams + the three
verifiably-excluded seams — CTE daemon, provider links, `serve`) and asserts a TYPED
mechanism + reason on each, on whatever tier resolved. READY = every seam typed
(including on the honest floor); DEGRADED (loud) only if a seam ever resolved to an
`unknown` mechanism or a blank reason — the campaign-forbidden silent passthrough.
