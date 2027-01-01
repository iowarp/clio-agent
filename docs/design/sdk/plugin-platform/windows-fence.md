# Separating plugin processes on Windows without MXC

Status: the choice was measured on Windows Server 2025 (build 26100) on 2027-01-01 and holds for
files, memory, the network and the time to start. Built so far: CLIO's own processes are closed to
its commands, a plugin's worker, its MCP servers, its hook commands and the documents helper run in
containers, and the agent's commands run in Codex's fence under the account that has the firewall
rules (measured with CLIO's own setup: connections are refused, names are not).

## What has to hold

1. A plugin's process does not read the person's keys, another plugin's folder or CLIO's stores.
2. A plugin server's sign-in file is readable by that server only.
3. The agent's commands keep what they have.
4. A fenced program reaches the network through CLIO's proxy only, and not through another
   child's port.
5. One fenced process does not open another's memory, also not at the moment it starts.
6. Python with a plugin's environment, PowerShell, cmd, Git, Node and `uv` run inside.
7. It starts in well under a second.
8. No service, no administrator beyond `clio sandbox setup`, and the uninstaller removes it.

## Why the accounts do not separate

Codex starts a fenced program with `CreateProcessWithLogonW` under one of two local accounts, then
gives it a write-restricted token
([runner](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/bin/command_runner/win.rs),
[token](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/token.rs)).

- **More accounts do not close memory.** Microsoft says `CreateProcessWithLogonW`
  ["uses the logon SID in the caller token"](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-createprocesswithlogonw).
  Every program CLIO starts that way, under whatever account, carries the person's own logon
  session. Codex's `set_default_dacl` opens each process to exactly that session; its comment
  expects each runner to have one of its own. Measured on CI: one session for all accounts, each
  process `(A;;0x1fffff;;;<logon session>)`, and processes under CLIO's own two accounts opened
  each other.
- **The person's programs are open too.** A process without an access list of its own gets the one
  in its creator's token
  ([process security](https://learn.microsoft.com/en-us/windows/win32/procthread/process-security-and-access-rights)),
  and an ordinary sign-in's list gives the logon session read access, which for a process includes
  `PROCESS_VM_READ`. Measured: a fenced command opened the memory of an ordinary program of the
  person's and could end it; the same program without the session on its list refused both. So a
  command could read the keys of a running CLIO. CLIO now takes the session off its own processes
  (`runtime/windows_own_memory.py`).
- **No other way to an account.** `CreateProcessAsUserW` with another account's token needs a
  privilege that ordinary users do not have; only
  ["a restricted version of the caller's primary token"](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw)
  is exempt.
- **The network.** Codex makes firewall and filtering rules for `CodexSandboxOffline` only
  ([firewall](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/setup_provisioning/firewall.rs),
  [filters](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/wfp/filter_specs.rs)),
  and picks that account when the profile's network is off or its own proxy is enforced
  (`SandboxNetworkIdentity::from_permissions`). `codex sandbox` enforces no proxy, and CLIO's
  profile had the network on, so CLIO's children ran as `CodexSandboxOnline`, which has no rule.
  Codex itself says its filters leave out the name cache of Windows.

Earlier runs reported error 87 for every token without the logon session. They reported it for an
unchanged token as well, so they say nothing about such tokens.

## What Windows offers

**AppContainer.** The token names a container. Access is
["the intersection of that granted by the user/group SIDs and AppContainer SIDs"](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer),
so a file the person owns is closed to the container until the file names the container or one of
its capabilities. Containers are
["isolated from accessing processes and windows belonging to other applications"](https://learn.microsoft.com/en-us/windows/win32/secauthz/implementing-an-appcontainer).
The process has this token from its first instruction. A capability is a SID derived from any name
([`DeriveCapabilitySidsFromName`](https://learn.microsoft.com/en-us/windows/win32/api/securitybaseapi/nf-securitybaseapi-derivecapabilitysidsfromname)):
a folder gets one entry for one capability, once, and a launch is given the capabilities of the
folders it may use. `CreateAppContainerProfile` makes folders
["for the current user"](https://learn.microsoft.com/en-us/windows/win32/api/userenv/nf-userenv-createappcontainerprofile);
its page names no administrator. Measured: an ordinary person makes one in 25 ms and removes it in
5 ms with nothing left behind, and without one the start fails (error 2).

**Its network.** Without `internetClient` Windows' own filters refuse every connection out, and the
name service answers only callers with a network capability
([Project Zero](https://projectzero.google/2021/08/understanding-network-access-windows-app.html)).
Loopback is dropped unless both ends have the same package SID (the same article, by its author's
test). Measured: TCP is refused at once (10013), a UDP datagram gets no answer, a name does not
resolve, a file share does not open, a server of the container's own answers, and the person's and
another container's do not. An exemption takes an administrator and is
["a machine-local diagnostic setting, not a production deployment strategy"](https://learn.microsoft.com/en-us/windows/apps/develop/communication/interprocess-communication).
An undocumented capability SID lifts the limit too; CLIO does not use it.

**Named pipes.** A container may open a pipe outside it whose access list names it. It makes pipes
only as [`\\.\pipe\LOCAL\`](https://learn.microsoft.com/en-us/windows/win32/api/namedpipeapi/nf-namedpipeapi-createnamedpipew).
Python's `asyncio` and `multiprocessing` use other names; libuv's current source uses `LOCAL` in a
container, and Node 22 waits for ever for a child it gives pipes: its libuv takes the refusal for a
name that is taken and tries the next. Where its try shows that, CLIO has Node say so at once. Measured for CLIO's own pipe: it opens in 0.2 ms, turns in 63 us and echoes 709 MB/s; another container's is
refused.

**The null device.** Its access list, `(A;;0x1201bf;;;WD)(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;RC)`,
names no container, so `NUL` does not open there (Microsoft does not say so;
[others](https://github.com/bound-agents/bound/issues/331) measured the same). An entry set by its
handle opens it, but Windows forgets that when it restarts, and `icacls` cannot name the device
(error 87), so no plain command of Windows' could set it at a start. CLIO therefore does without it:

- It hands each program pipes for its three streams, so a program meets the device only when it
  opens it itself.
- Python's own library does, for `subprocess.DEVNULL` and `os.devnull`. CLIO gives it files instead
  (`runtime/_container_site`), with the two other things that do not fit a container: the names of
  its pipes, and the access list of a folder made with mode `0o700`.
- Any other program that opens it fails, Git first among them. Where CLIO hands its output on, it
  says what the message means (`windows_containers.unfit_note`).

Measured with pipes alone: Python with its packages, its children, its pools and its temporary
folders, cmd, PowerShell 7, and Node. Not Git and `uv`, which open the device, Git's `bash`, which
makes objects outside the container, and Windows PowerShell, which does not find its own commands.
So no start-up task is needed for what plugins bring, and CLIO tries a program before it uses it in
a container (`windows_containers.settings_for`).

**Folders on the way.** A program that looks at each folder above its own is refused there. An entry
on the folder alone opens it, for its attributes only. `icacls` walks through all that is below to
add one, 246 s for a system drive. CLIO makes none: Python does without, and Node takes a script's
path as it is given (`--preserve-symlinks-main`), which its try shows to work or not.

**Less privileged AppContainer.** It also loses what is open to all containers: the registry needs
`registryRead`, COM needs `lpacCom`. What it adds here is little, because `Program Files` and
Windows are not secrets. Measured: cmd and Python start; Windows PowerShell and Git do not.

**Restricted tokens.** Chromium keeps only the logon SID and passes each handle from a broker
([design](https://chromium.googlesource.com/chromium/src/+/HEAD/docs/design/sandbox.md)). Programs
that were not written for it do not start, and such a token does not limit the network. Chromium
therefore adds the container's attributes to it.

**Job objects** end a whole tree at once and count it. They separate nothing:
["security limits must be set individually for each process"](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects).

**Firewall rules** can name an account or a package
([`New-NetFirewallRule`](https://learn.microsoft.com/en-us/powershell/module/netsecurity/new-netfirewallrule)),
take an administrator, and do not see what a system service sends for a program.

## The candidates

| | files | memory | network | programs | needs |
| --- | --- | --- | --- | --- | --- |
| Codex's accounts, as now | writes only | open | open | all but Git's shell tools | setup |
| More accounts, Codex's runner | separated | **open**: one logon session | firewall per account | the same | accounts at setup |
| More accounts, a runner of CLIO's | separated | the runner is open until it closes itself | firewall per account; the name service is not held | the same | a fixed number of accounts and stored passwords |
| A restricted token of the person's | separated by lists | separated | **open** | most do not start | nothing |
| **AppContainer for each plugin process** | separated | separated from the start | refused by Windows | Python, Node, PowerShell 7, cmd; not Git, `uv` or `bash` | nothing |
| Less privileged AppContainer | the same, and fewer system files | the same | the same | neither PowerShell nor Git | the same |

## The choice

**Every process of a plugin runs in an AppContainer that CLIO starts itself**, whether its server,
its worker or its hook. The container's name is the launch's own, so no two launches share memory,
pipes or loopback, those of one plugin included.

- **Files.** One capability for each folder, with an entry made once. The launch has the
  capabilities of its plugin's folders, its conversation's folders, the program folders and its
  own sign-in. Nothing is denied, so nothing meant for one process hits another. The sign-in names
  no account at all, and the agent's commands no longer read it.
- **Memory.** The process and all it starts get an access list with the person, the system and the
  container, without the logon session, so the agent's commands do not open it either.
- **Network.** No network capability. CLIO serves one named pipe for each launch, whose list names
  that container. CLIO's helper, already around each such program, listens on loopback inside the
  container and passes each connection to the pipe. There is no port of CLIO's to find and no
  secret to guess, and other local servers are reached through the proxy's rules only.
- **The launcher** (`runtime/windows_container_launch.py`) is standard library only and takes the
  place of `codex sandbox` in the argument list. `runtime/windows_containers.py` says what a launch
  is given; `wrap_confined` and its callers stay as they are.
- **A closed folder inside an open one** stops taking entries from above (`icacls /inheritance:d`)
  and loses those of CLIO's that came from there. An entry passes on to all below, and a denial
  does not hold for a capability (measured). One that may be read but not written, such as the
  plugins of a project, gets an entry of its own for reading.
- **Python's packages get entries of their own** (`runtime/windows_linked_files.py`). `uv` links
  them to its cache, and all links of a file share one access list, which the entry on the
  environment's folder does not reach (measured: a server saw `fastmcp` and was refused its first
  file). The first container of an environment pays for it; later ones look at one file a package.
- **A command of an environment** (`Scripts\name.exe`) is run by the environment's Python. `uv`'s
  starter looks up its own full path, which Windows refuses in a container (measured).
- **A launcher prepares, and the server starts without it** (`tools/prepared_launch.py`). `npx`, `uvx`,
  `uv run --script` and `clio-kit` build a server's environment before its first start, outside the
  fence, as before. CLIO now asks them which one it is and starts the server's program from there.
- **A program is tried once** for each version of it while CLIO runs, and a Python environment by
  the Python it was made from. CLIO's own Python is not tried: it is what starts in every
  container. CLIO's log says what a trial took (`sandbox container tried`).
- **Its temporary and profile folders** are made before its entries, since only a folder that is
  there can be opened. Windows names the profile folders of the container to a program that asks
  for them, so the launcher also sets the variables `platformdirs` reads first.
- **A program that does not work in a container** stays in Codex's fence. Its launch's record has
  the reason (`container`, `container_detail`), and the plugin's card names the part. Where it is
  given a sign-in, the card says that the others under the accounts can read it while it runs, and
  accepting the card is the yes (`plugins/shared_sign_ins.py`). A part without one says it of the
  plugin's data folder, where it may keep a sign-in of its own. A connector has no card: its
  question comes where the person turns it on (`connectors/shared_sandbox.py`). So does one for a
  server of `mcp.yaml` that is given values, with the next message.
- **A Node program that needs a child's pipes** gets them from a stand-in
  (`_container_site/child_pipes.cjs`), which makes them under `LOCAL` with Node's own `net`, and
  has a child that is waited for write to files. CLIO tries it once for each Node, with Node
  as each child, in a folder the container reads: libuv names the working folder when it starts a
  child, and `CreateProcessW` refuses one that cannot be opened (`ERROR_DIRECTORY`, shown as
  `ENOENT`). Where it does
  not work, a program whose code or packages name `child_process` starts under the accounts, so no
  call fails for it. A child with a channel (`fork`) has the program end and say so. At its start
  CLIO starts it again at once, under the accounts. During a call that call fails, since repeating
  it could do twice what it had done, and the agent is told so (`tools/container_left.py`). It is written in the setup receipt
  (`runtime/windows_container_findings.py`) with the program, its Python or Node and the code of
  its package, so it happens once, also after a restart, until one of these changes.
- **A launch that is not started yet opens nothing.** Composing one under the accounts opens its
  sign-in, so it is composed when the server starts, and closed when its connection ends.
- **What a command line names** is opened, except what is closed to plugins; the nearest folder
  around a path decides. The plugin wrote that line.
- **Folders Windows opens to every container**, its own and most installed programs', get no entry.
- **Removal.** The entries on CLIO's folders go with the folders. Entries on a person's folders
  name SIDs nothing else uses, or the sandbox's accounts. Each is written in the setup receipt when
  it is made (`runtime/windows_entries.py`), and both uninstallers take them off from that list.
  Profiles, if they are needed at all, are deleted when the launch ends.

**The agent's commands stay in Codex's fence**, because they read what the person reads, and a
container would need an entry on all of it. They change in two ways:
they run under the account that has the firewall rules, with loopback left open for CLIO's proxy,
and CLIO's own processes take the logon session off their access lists. `clio sandbox setup` has
Codex make the rules with loopback open, and asks for approval once more where an earlier CLIO set
the accounts up. Until then the commands run under the other account, as before. Codex tells
programs under this account that there is no network (`PIP_NO_INDEX`, stand-ins for `ssh`); the
shim inside the fence takes that back, since CLIO's proxy is there.

## What is lost, and how CLIO says it

- A plugin's process reads the folders it was given, no longer everything that is not closed. A
  file elsewhere is refused.
- A server whose program does not work in a container shares its sign-in with what else runs under
  the accounts, while it runs, and what its plugin keeps in its data folder. Its card says so, or
  for a connector a question, and nothing is given a sign-in that way before the yes.
- The agent's commands can still look up names, under either account: Windows' name service asks
  for them, and no rule of the account's holds that. What a name carries can leave that way, so
  setup tries it and the network is reported as not held, by the name `codex_windows_names_open`.
  Windows has filters for calls to a service, but
  ["RPC filters only apply to remote clients"](https://www.akamai.com/blog/security/guide-rpc-filter),
  and the access list of the name service's own port is made anew at each start of Windows. Closing
  it would take a service of CLIO's.
- Git, Git's shell, Windows PowerShell, `.cmd` launchers and programs CLIO cannot try still run under the
  accounts when a plugin starts them. `docs/PERMISSIONS.md` lists what such a program can reach.
- Where Windows starts no container, a plugin's worker and the documents helper run under the
  accounts too. A folder closed to one child there is closed to all, so they are closed off from no
  more than every child is (`windows_read_access.same_for_all`, which only they need).
- Two of the agent's commands still run as one account and can open each other's memory. So can a
  command and an ordinary program of the person's that did not close itself. CLIO reports this
  under a name of its own, from a measurement in setup, and the conformance sweep disproves a
  false claim.
- Whether a plugin is held to its card is read from composing its worker's launch
  (`plugins/own_access.can_confine`): true in a container, and false where Windows starts none, so
  the plugin asks there. For the agent's commands `no_way_around_proxy()` stays false.

## What was measured

The first run started a launcher without administrator rights, two containers and the agent's
commands beside them, and had each try the others.

| Property | Result |
| --- | --- |
| 1, 2: a plugin's process reads only its own | held: the sweep's worker reads its plugin, its packages and its data, and is refused fifteen other places, the vault, CLIO's settings, another plugin's data and the person's keys among them |
| 3: the agent's commands keep what they have | held: they are not changed |
| 4: the network | held for containers: the sweep's worker reaches the proxy and nothing else, and not another child's. For commands, connections are refused under the other account; names are not |
| 5: memory | held for containers, also while they started: of twelve, none opened in 289 rounds over every process id from a command and 284 from the other container. Not for two commands |
| 6: programs | held for Python, Node, PowerShell 7 and cmd; not for Git, `uv`, `bash` and Windows PowerShell, which stay in Codex's fence |
| 7: start | held: cmd in 0.02 s, Python in 0.04 s |
| 8: no service, no more than setup | held: a container needs neither |

The sweep has a command open two programs of the person's. The one with the access list a sign-in
gives, `(A;;0x121411;;;<logon session>)` beside the person and the system, opened for reading its
memory and its token and for ending it. The one that closed itself as CLIO does, without that
entry, refused everything.

`python -m clio_agent.runtime.sandbox_conformance` repeats this on each Windows run: `fences` with a
plugin's worker, server and hook command, `network`, `memory` and `programs`.
