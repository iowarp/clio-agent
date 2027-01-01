# Separating plugin processes on Windows without MXC

Status: research and choice, 2027-01-01. The choice stands or falls with the measurements of
`e2e/test_windows_process_separation.py`, a temporary journey for Windows CI. Lines marked
**to measure** have no measurement yet.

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
  `PROCESS_VM_READ`. A fenced command may so read the memory of CLIO's server. **To measure.**
  Whatever else is built, CLIO must take the session off its own process.
- **No other way to an account.** `CreateProcessAsUserW` with another account's token needs a
  privilege that ordinary users do not have; only
  ["a restricted version of the caller's primary token"](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-createprocessasuserw)
  is exempt.
- **The network.** Codex makes firewall and filtering rules for `CodexSandboxOffline` only
  ([firewall](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/setup_provisioning/firewall.rs),
  [filters](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/windows-sandbox-rs/src/wfp/filter_specs.rs)),
  and picks that account when the profile's network is off or its own proxy is enforced
  (`SandboxNetworkIdentity::from_permissions`). `codex sandbox` enforces no proxy, and CLIO's
  profile has the network on, so CLIO's children run as `CodexSandboxOnline`, which has no rule.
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
its page names no administrator.

**Its network.** Without `internetClient` Windows' own filters refuse every connection out, and the
name service answers only callers with a network capability
([Project Zero](https://projectzero.google/2021/08/understanding-network-access-windows-app.html)).
Loopback is dropped unless both ends have the same package SID (the same article, by its author's
test). An exemption takes an administrator and is
["a machine-local diagnostic setting, not a production deployment strategy"](https://learn.microsoft.com/en-us/windows/apps/develop/communication/interprocess-communication).
An undocumented capability SID lifts the limit too; CLIO does not use it.

**Named pipes.** A container may open a pipe outside it whose access list names it. It makes pipes
only as [`\\.\pipe\LOCAL\`](https://learn.microsoft.com/en-us/windows/win32/api/namedpipeapi/nf-namedpipeapi-createnamedpipew).
Python's `asyncio` and `multiprocessing` use other names; libuv's current source uses `LOCAL` in a
container, and a Node built on an older one would not start children. **To measure.**

**Less privileged AppContainer.** It also loses what is open to all containers: the registry needs
`registryRead`, COM needs `lpacCom`. What it adds here is little, because `Program Files` and
Windows are not secrets. **To measure:** which programs start.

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
| **AppContainer for each plugin process** | separated | separated from the start | refused by Windows | to measure; not Git's `bash` | nothing |
| Less privileged AppContainer | the same, and fewer system files | the same | the same | fewer | nothing |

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
- **The launcher** is a module of CLIO's, standard library only, that takes the place of
  `codex sandbox` in the argument list. `wrap_confined` and its callers stay as they are.
- **Removal.** The entries on CLIO's folders go with the folders. Entries on a person's folders
  name SIDs nothing else uses; the uninstaller removes them from a list in the setup receipt.
  Profiles, if they are needed at all, are deleted when the launch ends.

**The agent's commands stay in Codex's fence**, because they read what the person reads, and a
container would need an entry on all of it. They change in two ways, each only if it is measured:
they run under the account that has the firewall rules, with loopback left open for CLIO's proxy,
and CLIO's own processes take the logon session off their access lists.

## What is lost, and how CLIO says it

- A plugin's process reads the folders it was given, no longer everything that is not closed. A
  file elsewhere is refused. That is the existing read denial, which asks the person; the answer
  adds the folder's entry.
- Two of the agent's commands still run as one account and can open each other's memory. So can a
  command and an ordinary program of the person's that did not close itself. CLIO reports this
  under a name of its own, from a measurement in setup, and the conformance sweep disproves a
  false claim.
- Git's `bash` and other MSYS programs do not start in a container (known from MXC). A hook written
  for them fails with that reason.
- If the measurement shows a property does not hold, `no_way_around_proxy()` and its siblings stay
  false for it, and plugins keep asking before they run.

## What the journey measures

It starts a launcher **without administrator rights**, which makes two containers, gives each its
entries and has each try the other, CLIO and the person:

| Property | How |
| --- | --- |
| files | read, append, create and list in its own folder, the other's, a sign-in, keys and stores; again after Codex made its entries |
| memory | five rights on the other container, its child, an ordinary and a closed process of the person's; every process id, over and over, while twelve others start, from a container and from a command |
| network | TCP, UDP, a name, a share, a local server of the person's and of the other container; its own; the pipe and the other's pipe, with the speed of its own |
| programs | each with its seconds, Python's and Node's child processes, temporary folders, `uv venv`, a Git commit |
| start | four starts each of cmd and Python, from the call to the end |
| administrator | none for profiles, entries and starts; a start without a profile; an exemption, to compare |
| commands | the same attempts in Codex's fence; then under the account with the firewall rules, twice |
