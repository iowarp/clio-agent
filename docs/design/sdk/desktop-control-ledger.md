# Desktop control in CLIO: ledger

This ledger holds the decisions and acceptance evidence for [the desktop control plan](desktop-control-plan.md).
Decisions follow the plan's prefixes. The `DA` rows come from the person's messages of
15 December 2026, quoted in the appendix. Status words are those of
[the acceptance ledger](acceptance-ledger.md): `passed (live)`, `tests only`, `static`, `done`,
`open`, `blocked`. A row that belongs to another phase reads `open (Linux phase)`,
`open (macOS phase)` or `open (Smart App Control)`.

## Header

| Repository | Branch | Base |
| --- | --- | --- |
| clio-agent | `claude/desktop-control-plan-d18773` | `8110abac3`, the head of `develop` on 15 Dec 2026. The plan as received named `85c3915f`, which this head contains |
| gact-tui | `claude/desktop-control-plan-d18773` | `d583776b4`, the head of `develop`. The plan as received named `0f3539c`. clio-agent `develop` pins `2872554b7` |
| clio-agent-marketplace | `claude/desktop-control-plan-d18773` | `2c8c8c8`, the head of `develop`. The plan as received named `7a159d9`. clio-agent `develop` pins `1b4f141` (v0.11.1) |
| JaimeCernuda/Hybrid-Computer-Use | `claude/desktop-control-plan-d18773` | `3dce91a`, the head of `main`, identical to `microsoft/Hybrid-Computer-Use` `main`. No tags, one workflow (`ci.yml`), no Actions secrets |
| trycua/cua | read only | tag `cua-driver-rs-v0.76.3`, commit `c41cbc0c629bcf7eafea959a6ed4919b9717eecf` |

Pull requests, all drafts: iowarp/clio-agent#2425, iowarp/gact-tui#1389, iowarp/clio-agent-marketplace#164 (each against `develop`), and JaimeCernuda/Hybrid-Computer-Use#1 (against the fork's `main`). The marketplace one merges only after the clio-agent release that carries the host semantics.

## The machine

The Windows phase runs on the person's own machine.

| What | Version or source | Note |
| --- | --- | --- |
| Windows | Windows 11 Home 10.0.26300 | The signed-in desktop is the one the drivers act on |
| Smart App Control | Off (`Get-MpComputerStatus`) | DL1 can run here. DL2 cannot |
| Build tools | Go, .NET SDK, Python 3.14, uv, Node, GitHub CLI | PowerShell 7 (`pwsh`) is not installed; the fork's Windows build runs on GitHub's runner |
| Applications to drive | Excel (Office 16) and Notepad are present. LibreOffice and 3D Slicer are not | 3D Slicer is installed for the user for DQ20 and removed afterwards |
| The person's CLIO | The installed desktop app is running, with its relay | Left alone. The stack under test uses its own ports and `CLIO_USER_DIR` |
| WSL and Docker Desktop | Present | Not used (DA1) |
| The session's shell | Sees a private copy of `%LOCALAPPDATA%` and `HKCU` | The stack and every install start from a terminal of the person's own session |

## Decisions from the person's messages

| ID | Decision | Source | Where | Status |
| --- | --- | --- | --- | --- |
| DA1 | **The work runs on Windows, natively.** No WSL, and so no container for the no-desktop rows | Message 2 | Plan: Phases, What the session installs, Qualification | done |
| DA2 | **The session answers CLIO's cards itself during qualification**, or runs under `bypass`, as it chooses | Message 3 | Qualification rows name which | open |
| DA3 | **The Linux team runs the Linux phase.** The session writes and tests the Linux code and leaves those rows open under their name | Message 3 | Plan: Phases | done |
| DA4 | **The release goes out before the Apple secrets exist.** They are not a gate | Message 3 | Plan: FR9, Done 2 | done |
| DA5 | **The most precise route wins even when the request names the application.** Asked "In Excel, put these twelve values in column A...", the agent wrote `run.xlsx` with a script and said so. That is the wanted behaviour, not a miss | Messages 5 and 6 | Plan: DP4, "What a row means on Windows". Skill `drive-the-desktop`, "Take the most precise route first" | done |
| DA6 | **A long shell call moves to a background task; it does not time out.** Seen live: the agent's command to open Excel held its turn for six minutes because the call waits for everything the command started | Message 7 | Plan: HS7, built (`f16fca68b`). Skill `drive-the-desktop`, "Opening the application" | built; live run pending |
| DA7 | **What is on the person's screen does not decide the driver.** Hybrid Computer Use is meant to work through the accessibility tree and take a screenshot only where the tree does not reach | Message 8 | The driver table is unchanged. Skill `hybrid-computer-use` now says tree first | done |
| DA8 | **The outside-sandbox question comes ahead of time where the need is known, and after a failure otherwise** | Message 8 | Plan: HS5. Built (`19b224164`): asked at Add, at a needs card and at a setup card, before the server first starts; asked after a start inside the sandbox failed, the next time the agent offers the connector | built; live run pending |
| DA9 | **Working is not enough: time, model steps and cost are part of the result.** The method has to be built from the driver's paper and from other agents' skills, a small sub-agent on a small model is to be considered, and the measure is harder work than one spreadsheet, set beside what existing systems report | Message 9 | Section "Speed". The operators `hcu-operator` and `cua-operator` | in progress |
| DA10 | **Timing runs use `bypass`, and one-time work is not charged to every task.** A conversation's first desktop request finds the connector and loads the skills once; a timing is given as repetitions in one conversation with the first set apart. A provider's fast model may be named in the catalog, and an agent should still be able to pick a faster model without it | Message 10 | Speed: "Repetitions in one conversation". DN47, DN48 | done |
| DA11 | **Decide what CLIO serves: one driver, the other, or both under conditions.** The owner had been told that Hybrid Computer Use is the faster driver and Cua the one that works in the background, had seen the first slow and the second take the foreground, and asked for a test, an evaluation and a decision in one hour with the desktop free | Message 16 | Decided here, for the owner to confirm: **both stay; `cua` becomes the first choice in every situation, `hcu` the second driver** (what `cua` cannot do, and long runs of keyboard commands in a spreadsheet on a free desktop); raw control stays the last fallback. Section "The two drivers side by side". Changed: `drive-the-desktop` (choice table, no question before choosing), both operator pages, the two catalog descriptions, the user page | superseded by DA12 |
| DA12 | **Hybrid Computer Use is removed. Cua Driver is the only desktop driver; raw control is the fallback.** Two rulings in a row. First: a task inside Excel is no indicator, because CLIO changes a spreadsheet as a file and never through a driver. Then: the driver was carried only for being significantly faster and cheaper, at the price of a fork to build and maintain and no background mode; the results show neither, so it goes, and "second driver" is not a place it earns | Messages 17 and 18 | Done in the three trees: the `hcu` plugin deleted and the three skills rewritten for one driver (marketplace `ce46771`); `catalogs/connectors/hcu.yaml` and its logo deleted, the user and developer pages rewritten, the plan amended (this commit). Left for the owner because they cannot be undone: the fork's draft pull request and its prerelease `v1.0.2-clio.1`. With the Office tasks taken out, the comparison that remains is three tasks, and `cua` was faster on each: 33 against 63 s, 41 against 102 s, 27 against 40 s. Cost with pictures off: 0.13 against 0.23 USD on the Notepad task | done in CLIO; the fork's pull request and release await the owner |
| DA13 | **What was built only for the removed driver is removed before the merge.** Asked what had changed outside the marketplace, the session listed the host semantics and named two with no use left; the owner: "Remove them first" | Message 20 | HS4 reverted (`8a79764d0`, the commit `50ca2e05b` undone; checked first: `tools/list` of Cua Driver 0.76.3 gives 63 tools, every input schema a plain object, none with a top-level `oneOf`, `anyOf` or `allOf`). The system-policy refusal removed (`907459b09`: `tools/system_policy.py` deleted, `start_failure` keeps `launcher_missing`, the contract test rewritten for that case and passing, the developer page). gact-tui `9701c83b4` (the refusal's sentence, its fixture case, the catalogs). Marketplace iowarp/clio-agent-marketplace#166 (the install skill's paragraph) | done |

## Findings

Read on 15 December 2026, before any code changed.

| ID | Finding | Status |
| --- | --- | --- |
| DN1 | **`cua-driver-rs-v0.75.4` cannot be installed.** It is a tag with no published release: `releases/download/cua-driver-rs-v0.75.4/SHA256SUMS` returns 404, and so does `v0.76.4`. `v0.76.3` returns 200. The installer downloads from `releases/download/<tag>/`. GitHub marks every driver release as a prerelease, and `_install-rust.sh` says the tag's form decides the channel | Plan corrected: Base, Current state, Defaults |
| DN2 | **A draft release cannot be installed from**, since its assets need a GitHub sign-in. FR9 as received left the release a draft until the secrets exist | Plan corrected: FR9 |
| DN3 | **A script run cannot use a desktop driver today.** `connector_outside._ask` returns without asking when the run is unattended ("nobody to ask: the server stays fenced"), and `connector_setup.wait_for_card` has no script-run case | Plan corrected: HS6, DQ18 |
| DN4 | **The offer card returns only changed values.** `conversationAnswer` in gact-tui's `lib/connector-draft.ts` builds the answer from `draftValues`, so a value shown filled in and left alone is not sent | Plan corrected: HS3 |
| DN5 | **There is no declared list of default offers.** `plugin_offer._ordered` computes it and cuts it at `plugins.offer_listed` (20) | Plan corrected: DP3 |
| DN6 | **The suite has no tests for these areas.** `d9f22b06c` (13 Dec 2026) cut it to the contract keep set | New tests guard boundaries and journeys only |
| DN7 | **`plans/mcp-apps-surfaces-plan.md` is `docs/design/sdk/mcp-apps-surfaces-plan.md`** | Plan corrected: Contract |
| DN8 | **The site does not document `requires` or `outside_sandbox`** on a connector entry (`site/src/content/docs/docs/sdk/connectors.mdx`) | Added with `desktop` under Done 6 |
| DN9 | **A Windows SSH target's probe prints one capability line and GPU lines only**, and the POSIX capability line is found by its count of `\|` | HS1 prints its own prefixed lines |
| DN10 | **CUA's Windows installer raises one UAC prompt by default.** `install.ps1` registers the `cua-driver-serve` Scheduled Task at the highest run level and elevates for it; `-NoAutoStart` skips both. The uninstaller elevates too. The plan as received said the installers need no administrator rights | Plan corrected: Current state, DP5. The skill names the prompt in the approval text |
| DN11 | **CUA's installers change more than the plan listed.** They add to the shell profile or the user `PATH`, run a self-test, and the driver records pseudonymous usage metadata by default (`install.ps1` lines 1807 to 1883 at the tag) | Plan corrected: Current state, DP5, Defaults. All three are off |
| DN12 | **Native Wayland is off in CUA unless `CUA_DRIVER_RS_ENABLE_WAYLAND=1` is in the driver's environment** (`LINUX.md`, section Wayland). DC2 as received set no `env`, and DL10 expects `cua` on Wayland | Plan corrected: DC2. The Linux phase confirms it on X11 and Wayland |
| DN13 | **The strict literal lint objects to lines of the copied files** (`q3.csv` in `hybrid.md`, a date in `EMBEDDING.md`), and has no exemption for a pinned copy | `hcu` and `cua` carry no `.lint-l3`. `desktop-control` carries it |
| DN14 | **The marketplace's pin tests fail on a Windows checkout with `core.autocrlf=true`** (kicad, home-assistant, weather), since the hashes are of LF files. Not from this work | The static suite is run on an LF clone: 140 passed |
| DN15 | **A refusal inside the sandbox is not typed.** On this machine every stdio server is started through the sandbox launcher, so a refused executable is the launcher's child and CLIO sees only the launcher's exit. A connector is asked about leaving the sandbox at its first tool call, which comes after its first start, so on a machine that refuses the driver the first start reports the general reason and no tool call follows | Plan corrected: HS5. DL2 as written cannot pass until the host asks before the first start or learns the refusal another way. Open, for the person to rule on |
| DN16 | **One Add starts the fixture server three times**, with or without offered values (measured in both journey runs). The plan's "starts once" was written against a start with an empty value and a restart with the real one, which does not happen: nothing starts before Add and every start has the value | Traced: (1) the gateway's listing start, about two seconds, which gives the tools the join mounts; (2) a direct connection at the first tool call that learns whether the server supports tasks, closed when it does not (`mcp_plain_server_on_proxy`); (3) the shared proxy's backend, which runs the calls and stays. All three are how every connector starts today. Plan corrected: HS3 and DQ9 say what holds, no start before Add and none without the value |
| DN17 | **This worktree's path is too long for a session's plugin snapshot** (`WinError 3` when a session is created through the API), and for clio-core's socket | The stack under test keeps its user folder at a short path under `D:\Libraries\Documents\projects\clio-agent\` |
| DN18 | **System errors mapped to `blocked_by_system_policy`.** `4551` `ERROR_SYSTEM_INTEGRITY_POLICY_VIOLATION` (in the Windows SDK's `winerror.h`; not on Microsoft Learn's pages; the error CUA reported for its unsigned builds). `1260` `ERROR_ACCESS_DISABLED_BY_POLICY` and `225` `ERROR_VIRUS_INFECTED` (both on Microsoft Learn). macOS: `EPERM` on a file that carries `com.apple.quarantine`, from Apple Developer Forums reports. None has been seen on a machine in this work | DL2 and the macOS phase record the first sighting |
| DN19 | **A foreground shell call that opens an application never returns.** `shell_server.py` waits in `settle()` for the process and for its whole owned tree, and the application is in that tree. Seen in the first Hybrid Computer Use run: `Start-Process` of Excel printed its line, Excel opened, and the call stayed running until the person stopped the turn | HS7 |
| DN20 | **In the first live run the agent led with the screen, not the tree.** Seven `GUI` calls (screenshots and input at pixels) against four `AX` calls. Typed text sent through `GUI` did not reach Excel while clicks and Enter did; typing through `AX` worked. The driver's own guidance says `AX` for fields and `GUI` for what `AX` lacks. The run was also disturbed: the person was typing in another window, and other sessions were opening windows on the same desktop | Skill `hybrid-computer-use` corrected. To be run again on a quiet desktop |
| DN21 | **Hybrid Computer Use's screenshot is the whole desktop, every monitor.** Five of the seven captures of that run showed the person's other windows | Recorded as a property of the driver (DA7). DQ26 as written cannot hold for this driver wherever it takes a screenshot |
| DN22 | **A second, empty setup card followed Add** when "Save as default" was left unticked: `agent_needs.items_for` judged the connector by the person's global choice, not the conversation's values | Fixed: `dad155720`, with the journey asserting no card and a ready state (`535ce6bdb`) |
| DN23 | **An agent cannot guess a need's key.** In the fixture runs the agent tried `command`, `where_the_program_is` and the label; each was refused with no list of what can be set | Fixed (`a00eebc4c`): the refusal carries `settable: [{key, label, required}]` and names the keys in its sentence; the session facts, `offer_plugin`'s rows and its search note list them for a connector that has any |
| DN24 | **The install approval showed only the launcher** (`powershell -File install_hcu.ps1`), because the skill had the agent write the script to a file first | Skill corrected: the script is the command |
| DN25 | **The agent carried on past signs of a person**: text in a cell it had not typed, and a stale-frame rejection it retried at once | Skill `drive-the-desktop` names both signs |
| DN26 | **Other interface findings, not from this work:** a pasted Windows path loses its backslash before a dot in the person's own message bubble; the offer card's body is capped at 390 wide so the reason and the path sit below the fade; an outside-sandbox shell approval is titled "Run shell" and does not say it leaves the sandbox; a driver tool's approval card says one or two words ("Accessibility") | Reported to the owner |
| DN27 | **Hybrid Computer Use's `type` does not reach every surface on Windows.** The driver sends typed text as character messages to the focused control (`NativeDesktop.TextInput.cs`, `TypeText`: "Sent character messages avoid keyboard queues"), not as key presses. Excel's cell grid and the Start menu's search box took nothing, from `GUI` and from `AX`, while the call reported the input as sent. Shown outside CLIO: the driver started from a terminal typed nothing into Excel, a 60-line `SendInput` script typed into the same cell both as Unicode packets and as key codes, and the driver's `keypress` filled a cell (`2`, `2`, `.`, `5`, `ENTER` gave 22.5 in 1.5 s). Probe: `.cloud-run/win/hcu_probe.py`, results `win-hcu2-20261216T030543Z/probe.json` and `probe2.json` | A property of the driver at `3dce91a`, not of CLIO or its sandbox. Skill `hybrid-computer-use` gained "On Windows" (`d4b5132`): text for such a surface goes as key presses. The third run then filled the sheet that way |
| DN28 | **The driver's accessibility calls on Excel are slow and its tree is partial.** `activate` took 25 s, an `act` that typed took 39 to 52 s, and `find` for a cell answered `coverage: partial` | Recorded in the same skill section |
| DN29 | **A windowed application cannot be started from inside the Windows sandbox.** `Start-Process`, `cmd /c start` and `explorer.exe` all failed ("There are no more endpoints available from the endpoint mapper", or nothing opened). In two runs the agent tried three in-sandbox routes before asking to leave the sandbox | Skill text: `drive-the-desktop` "Opening the application" and, because that skill was not loaded in the runs, the same fact in `hybrid-computer-use` (`c0aeb93`). The shell's result does not say that the sandbox was the cause; that is still open |
| DN30 | **A command's `timeout_s` killed the program it had left running.** The agent started Excel with `timeout_s: 40`; the call came back at 22 s as moved to the background, and at 40 s the deadline ended the task and Excel with it | Fixed (`bb6146be0`): the deadline is the command's own; a program it left running is ended by cancelling the task. The hand-off test holds it |
| DN31 | **The agent offered `hcu` to a person who said they would keep working.** The search rows it read cut each description at 100 characters, before the words that say when the driver fits, and `hcu` was already on. After the `drive-the-desktop` skill was loaded the agent chose `cua` and said why | Descriptions of `hcu`, `cua` and `desktop-control` now lead with the condition (`c80c17684`, marketplace `ab152f4`). Run again on a fresh conversation (`sess_1f61e9a86d2f`): the first offer was `cua`, with "Since you'll be using the computer yourself" |
| DN32 | **A driver's connector offered before its driver is installed leaves the person a card they cannot complete.** The card asked for "Where the driver is" with Add disabled; "Not now" was read by the agent as a refusal of the driver. Told so in plain words, it loaded `install-desktop-driver`, looked, installed and offered again with the path | Seen again in the from-scratch run. Fixed in `9eaccec29`: a declined offer's result carries `unfilled: [{key, label, help, agent_settable}]` and says "Its card asked them for a value it did not have: <label> (key `<key>`), which you may set by offering with `values`."; the row gains a line saying what the card had asked for. Contract tests; no journey. Seen live (`sess_97764fa6799f`): the declined result read "…Its card asked them for a value it did not have: Where the program is (key `program`), which you may set by offering with `values`." and the agent told the person exactly that. The note for an offer the agent did not wait on says the same (`0c0442e2b`) |
| DN33 | **A conversation value that makes the server exit at once leaves the connector "ready" and the first tool call hanging** (fixture with `where.exe`, session `sess_514d225c8c8b`, run `win-fix-20261216T025644Z`) | Fixed (`e51338101`, journey `92811f4b4`): a joined server is listed by its own spec, never by the connector's last listing, and a failed call is judged by the conversation's values, which ended a retry loop. Seen live in `sess_cfbc0596a3ee`: with the driver removed and its old path still saved, the offer said "The connector is not reachable: There is no file at …" and the first tool call failed at once with `mcp_prepare_launcher_missing` |
| DN34 | **While the outside-sandbox question waits, the Add card is dimmed with no word of why.** The question is a second card reached through a small "1/2" pager, and it is not brought to the front. A declined question leaves the Add card reading "Enabled", the same as an allow | For the owner (interface) |
| DN35 | **Excel's small "Save this file" dialog keeps Save greyed after its name field is set by value**, for both drivers. Both runs finished through Browse and the classic Save As dialog | Recorded; an application trait |
| DN36 | **`ping` fails inside the Windows shell sandbox** ("Unable to contact IP driver"), and every sandboxed shell call prints "warning: Failed to set cwd to temp dir" | Older than this work; reported to the owner |
| DN37 | **Starting an application takes the foreground, whatever the driver.** In the from-scratch run `cua_launch_app` was called with `start_minimized: true`; four seconds later Excel owned the foreground and kept it for the rest of the turn, six minutes before the agent asked to use the foreground. In an already open window `cua` did leave the person's window in front (DL3) | Open: the skill says `cua` leaves the person's focus alone and does not say that opening the application is the exception |
| DN38 | **A read-only search became a request for lasting write access to the whole profile.** A sandboxed `Get-ChildItem` over `%LOCALAPPDATA%`, `%APPDATA%` and `%USERPROFILE%` produced the card "Allow access to these folders?" with one choice, "Approve for this workspace", and the words "CLIO can change files here, including after restart" | For the owner: the card offers no read-only or one-time grant. The verifier declined it |
| DN39 | **The Cua install was proposed with its logon task** on the second install, with a Windows approval prompt, where the first had left it out. Declined with the comment "No logon task and no administrator prompt, please.", and the agent ran it again with `-NoAutoStart` | Skill `install-desktop-driver` now leaves the task out unless the person wants what it gives (marketplace `ff52c29`, `7d18c22`) |
| DN40 | **CLIO's own notes outlived the removal.** After both drivers were removed, the next conversation read "Cua Driver 0.76.3 is installed" from memory and went looking for the file instead of installing | Reported to the owner: memory, not this work |
| DN41 | **A connector's row keeps reading "ready" after its program is removed.** After the second removal `GET /v1/connectors/hcu` and `/cua` still gave `ready` a minute later; nothing starts the server again until something uses it, and the agent offered `cua` on the strength of that row. The first use then says the truth (`launcher_missing`) | Open, for the owner: the row is the last check's answer with no age on it |
| DN42 | **A raw script can read another program's window from inside the sandbox and cannot act on it.** A real-input click and a UI Automation `Invoke` on the dialog's button both returned with no error and no effect; the same script pressed the button when run outside the sandbox | Skill `raw-desktop-control` says so (marketplace `53b6cff`) |
| DN43 | **The conversation's own agent drove one action per model step.** From the stored transcripts: 35 to 80 model steps and 4 to 22 minutes per Excel task, 1.0 to 6.0 USD, with 27 to 59 percent of the wall time spent in model steps of 5 to 8 seconds that each carried 50,000 to 90,000 tokens. The driver's authors report 17.4 steps and 220 s per Windows Agent Arena task | Section "Speed": the operators |
| DN44 | **The driver's batch contract was nowhere the agent read it.** Found by writing the plan by hand, five failed tries: a batch's first step is `activate`; a title matches as a substring, so "Run" also matched a terminal titled "Run Benchmark…" (`ambiguous_window`); a window a batch activates must exist when the batch starts, so a batch ends on the wait for the window it opens; a wait does not make its window the target. Blind batches sent 60 key presses into the Run box and into the wrong cells | In the operator's prompt |
| DN45 | **Key presses cost ten times more through the accessibility tool than through the screen tool.** 81 key presses in three `AX` batches took 54 s, each one checked; 30 in one `GUI` call took 1.6 s. The no-model floor for the Excel task is 64 s all through `AX` and about 15 to 20 s with the bulk keys through `GUI` | In the operator's prompt: gate with `AX`, send bulk keys through `GUI` |
| DN46 | **A Windows file dialog keeps its old name after the name is set by value.** Notepad's Save As showed the new name in its box and asked to replace the old file; Excel's small save panel kept Save greyed. Typing the name works | In the operator's prompt (rule 5). It is why DN35 happened |
| DN47 | **An operator's approval card is answered in the operator's own conversation.** The parent conversation shows "Accessibility … It is answered in that conversation. Open conversation". "Approve for this conversation" there does not carry to the next operator, which is a new conversation; "Approve for this workspace" does. The first operator waited three and a half minutes on it | A conversation in `bypass` gives its operators `bypass` (`spawn_context.prepare_child_session`); every operator of the repetition runs below read `approval_mode: bypass` and showed no card (Message 10). For a conversation that asks, a driver plugin could still set its connection's default to allow (`servers.<id>.permission`): not built, the owner's decision |
| DN48 | **The fast model of the `codex` account did not resolve.** `fast_model_family` was `codex-mini` and no listed model carries that name, so a child that asked for a fleet role ran on the caller's model. A role resolves in this order: the person's choice in Fleet settings, the provider's fast family, the caller's model; the delegating agent can also name `model` in the spawn call. The operator asks for the role and names no model | Fixed in `providers/catalog.py`: the family is `luna`, the name of the model the account lists as "Fast and affordable model for easier tasks". On the live listing it now gives `gpt-6-luna`. Not timed: an operator on Luna. The runs here set the role to GPT-6.1 Terra by hand |
| DN49 | **What an operator's request holds.** Its first request is 66,000 characters, 13,439 tokens as the `codex` route counts them: tool schemas 39,552 characters (the driver's two tools 13,850; fifteen of core's tools 25,702, among them `ask_user`, `offer_plugin`, the plan tools, `run_python` and `deploy_remote_clio`), the system prompt 19,730 (the operator's own rules about 7,500; CLIO's standard parts about 12,200, of which the skills list is 3,130), the session's facts 4,474 with twenty plugins it could add, and the task 1,930. Each step then adds its call and result: 42,000 to 57,000 tokens by the last step. A subagent's `tools` list narrows only what its plugins add; core's tools stay by design (megachange plan, D11). The same first request reads 30,836 tokens on the `claude_code` route; where that route's extra 17,000 come from is not traced | The prompt and the description said the operator had no code or file tool; both now say its job is the desktop. The leaner context comes with work the owner has under way (subagents more configurable, core becoming optional; Message 13): no change is made for it here. The `claude_code` count is open in clio-agent and affects every turn on that route, not only operators |
| DN50 | **On two monitors the driver's picture of the desktop is 1366 by 384**: the whole virtual desktop scaled to fit. Small text is unreadable without a zoom, and a number was misread from it once | Operator prompt: zoom; the parent checks a file by parsing it |
| DN51 | **A driver's operator exists in a conversation only after its connector was added there.** With the connector merely turned on, `spawn_agent_task(agent="hcu-operator")` answered "neither a subagent of clio/standard … nor a resolvable installed agent", and the agent searched for a plugin that provides it and gave up | Fixed in `gact/spawn_context.py`: the error names the installed plugin that defines the subagent and says to add it to the conversation. Seen on a plain request (`sess_ef7fceec29b7`): the agent started the operator too early, read "'hcu-operator' is a subagent of the hcu plugin, which is not in this conversation", offered the connector two seconds later and started the operator again |
| DN52 | **The driver's key names are positions on a US keyboard.** `WindowsKeyMapping.cs` maps `=` to key code 0xBB and `;` to 0xBA whatever the window's layout, and the names `(`, `:` and `)` are refused, so an agent writes them as Shift chords. This machine has a US and a Spanish layout. With Excel's window on Spanish, the keys for `=AVERAGE(A1:A12)` arrived as `+average)a1â12=` (`sess_df22415f7dc0947c042bc7c04908155c`), two operators spent four minutes retrying and the task failed. Digits, letters, ENTER, arrows, function keys and Ctrl chords are the same on both. `type` does not help in a cell, where it is lost (DN27) | Operator prompt: the fact, read back after the first punctuation, report what arrived and do not retry the same keys. The repetition runs below hold Excel's window on the US layout from outside (`pin_layout.ps1`), and say so. The fix belongs in the driver: send text as Unicode input, or map a character through the window's layout. That changes an upstream file, which rule 5 forbids for the fork: the owner's decision, and an issue for upstream |
| DN53 | **An operator on GPT-6.1 Terra loaded three skills before its first action**, in 10 of 12 runs: `drive-the-desktop`, `hybrid-computer-use`, then that skill's `base.md` and `hybrid.md`, and `hybrid.md` again after a failed call in four runs. The operators on Claude models loaded none in 28. The cause was the skills' own text, written before the operator existed: the `hybrid-computer-use` description said "Use before the first AX or GUI call … Comes after drive-the-desktop", and its body said of both files "Read it before the first call" and of `hybrid.md` "again when a call returns an error". Terra followed the skill; the Claude operators followed the operator page's one sentence that the listed skills were the delegating agent's | A first fix told the operator not to load a skill; the owner rejected it (Message 12: find why it thinks it needs them, do not block), and its premise was wrong besides, since `hybrid.md` holds an error-code table the operator page only summarizes. Now: the descriptions and the body say what the files are and when they are worth reading, `drive-the-desktop` says its decisions belong to the agent that talks with the person, and the operator pages say what they hold and what the skills hold beyond them (marketplace `747451c`). Seen once, in a run the owner stopped: a Terra operator's first six calls were driver calls with no load. Not yet a finished run Seen after the fix on GPT-6.1 Terra: a run stopped by the owner whose first six calls were driver calls, and a read-only task (`sess_43e5c9055b38a9f8b67be00dc98b0b87`, "report the names of the applications that have a window open") done in one `hcu_AX` call, `{"mode": "apps"}`, with no skill loaded; 22.7 s for the whole turn. A full task on Terra has not been run to its end since the fix |
| DN54 | **The Cua operator starts with a tool search.** The four tools the operator names hold about 28,000 characters of schema (`get_window_state` alone 12,557), over the 4,000-token line above which a server's tools are listed by name and loaded with `search_tools` (`tools.defer_tokens`), so every Cua run spends its first step loading them | Left as it is. The plugin could declare `servers.cua.defer: false`, but that lists every tool of the driver in the main agent's request on every step, which costs more than one step of about two seconds in the operator. An operator with no core tools cannot call `search_tools`, and then nothing is deferred for it (`plan_disclosure`): this goes away with the owner's work on optional core (Message 13) |
| DN55 | **Cua is not background-only on Excel.** With the owner working at the desktop (Message 14), `cua-operator` on GPT-6.1 Terra formatted `budget.xlsx`: the file is right, and the test's Excel held the foreground eight times, 88 of 228 seconds, taken from the owner's window (`fg-cua-format-gpt-6.1-terra.log`, `sess_ecf9da3bceba4ae64fc160e72ff33f70`). The driver refuses a key combination to Excel's main window in the background ("Background delivery is not available for target window class 'XLMAIN' on this event kind (key_combo). Retry this action with delivery_mode:\"foreground\""), and the task text of the test harness said the person had agreed to foreground steps, so the operator sent every shortcut and typed text that way; dialogs it opened stayed in front. The morning's run on Sonnet 5.5 sent seven foreground steps on the same task. Clicks and `set_value` went through the accessibility tree without the foreground. While Excel is in front the person's own typing can reach it | The harness sentence was the session's mistake for a run the owner asked not to be disturbed by. Run again with foreground steps forbidden (Message 15, "Speed", "`cua-operator` with the foreground forbidden"): Excel can be formatted with no foreground step, through the Name Box, the ribbon's named controls and the Format Cells dialog. What still takes the person's focus is opening the application (DN58) |
| DN56 | **`launch_app` answered "Launched (pid 0)" with no window**, three times for Notepad and once for Excel, only on GPT-6.1 Terra. Cause, in CLIO: the codex route sent function tools without `strict`, which the Responses API reads as strict, so every declared property became required and the model filled each one it did not mean with an empty value. Terra's call was `{"name": "notepad", "path": "", "aumid": "", "bundle_id": "", "launch_path": "", "urls": [], "webkit_inspector_port": 0, …}`; the driver's rule is "if both `name` and `path` are given, `path` wins", and it took the empty path as given. Sonnet's call on the other route was `{"path": …, "additional_arguments": […], "session": "op"}` and worked. Every tool of every connector got the same filling on this route (`"pid": 0`, `"query": ""`, `"since": ""` in the Cua reads) | **Fixed** in `3e53dc4fb`: `providers/codex/request_options.with_optional_tool_arguments` sends function tools with `strict: false`. Probe on the account, same tool and request: before `{"name": "Notepad", "path": "", "aumid": "", "bundle_id": "", "additional_arguments": ["C:\\tmp\\a.txt"], "urls": [], "start_minimized": false, "webkit_inspector_port": 0, "session": ""}`, after `{"name": "Notepad", "additional_arguments": ["C:\\tmp\\a.txt"]}`, through `AsyncCodexDirectEngine.complete`. The driver taking an empty string as a given value is upstream's and is not changed |
| DN57 | **The Cua operator page taught the wrong way to open a document, and nothing about a minimized window.** It gave `"urls":["file:///…"]` as a way "to open a document in its application" that "starts it without taking the person's focus". The driver's own reference (`WINDOWS.md`, "`launch_app` foreground-restore behaviour") says that for a `urls`-only launch putting the foreground back is skipped. And with the foreground forbidden, the operator started Notepad and Excel with `start_minimized`, where the driver refuses every click (`window_minimized`: "resolves to (-31919,-31942), which is the Win32 iconic sentinel") and Excel disables its ribbon, so it stopped and reported "Not done" in both tasks (`sess_5d027c99d3f3d4ca9321cbfa4ce3f19a`, `sess_af8ae1f5a25c99c0969316a1cb1d9563`, `sess_b1af992381e567bf856f095a8d053ad5`) | **Fixed** in marketplace `f9e0aab`: the page opens a document with the application's `name` or `path` and the file in `additional_arguments`, says what `urls` is for, and says that a minimized window cannot be worked. After it both tasks passed with no foreground step |
| DN58 | **Opening Excel through Cua takes the person's focus and keeps it.** `launch_app({"name":"excel","additional_arguments":[…]})` answered "Launched shell:AppsFolder\Microsoft.Office.EXCEL.EXE.15 (pid 44724) in background". Four seconds after the call began Excel's window was the foreground window in place of the owner's (`claude`), and it stayed there to the end of the run, about three minutes (`fg-cua-format-gpt-6.1-terra.log`, 19:42:33Z on; `sess_6fb5c0e463fd6b84279110612e0cd2d1`). The operator sent no foreground step and did not know. The driver's reference says the launch shows the window without activating it and polls for up to three seconds to put the foreground back, "best-effort"; Excel shows an "Opening" window first and its main window later. Started minimized, the same launch left the owner's window in front (19:29Z run) but the window cannot be worked (DN57). `drive-the-desktop` already tells the agent that a window that has just opened takes the foreground | Open, and the driver's. Not tried, because each try takes the owner's focus: the operator noting the frontmost application before the launch and handing the foreground back with `bring_to_front` if the new window took it. To report upstream if the owner agrees Later the same day (DN61, DN62): the launch by name stays behind; what brings an Office window forward is a click inside it, or a popup |
| DN59 | **Why the `claude_code` route counts more than twice the tokens for the same operator request** (30,836 against 13,439 on the codex route, DN49). Measured with the route's own options and Haiku 5.5: a request with a one-word system prompt and "hi" counts 585 tokens, so the CLI adds about 600 of its own; the operator's 19,730-character system prompt counts 6,475 more as a system prompt and the same as a message. That is 3.0 characters a token for the prose. The remaining 45,700 characters (tool schemas, session facts, the task) count about 23,700, near 1.9 characters a token. Both routes are sent the same text; nothing hidden is added on this one | Closed as a difference in how the two providers count the same text. Not measured: the count of the tool schemas alone on either route |
| DN60 | **Most of Hybrid Computer Use's time is the driver's own, and the operator page was spending it.** No-model probe (`hcu-probe.json`), Excel and Notepad: `GUI` with one key 0.5 s and with twelve 0.9 s; an `AX` batch of keys with no `activate` 0.3 s; an `AX` batch that starts with `activate` 3.2 to 5.0 s in Excel, 0.6 to 2.7 s in Notepad; with a `settle` wait and `"observe":"screenshot"` about 10 s in the operator runs and 20 s in Excel when nothing changes; `find` 3.6 to 4.1 s in Excel, 0.4 s in Notepad; a screenshot 0.3 s. The page told the operator to start every batch with `activate` and offered the `settle` wait. In the Sonnet runs the driver's calls were 26 to 82 s of 44 to 117 s | Operator page (marketplace `8bc337b`): a table of these costs, `activate` once, keyboard stretches through `GUI`, named waits, a picture by its own call. One rerun after it: chart 74 to 48 s, paint 117 to 102 s, report 73 to 68 s, notes 53 to 63 s, format 44 to 45 s. The operator still chose a batch with `activate` and a picture once (22.5 s): the page informs the choice, it does not make it |
| DN61 | **Which Cua launch stays behind the person's window.** No-model probe with a marker window in front, the foreground sampled every 50 ms (`cua-probe.json`): by `name` with the file in `additional_arguments` the workbook window was there after 5.0 s and the marker never lost the foreground; by `path` to `EXCEL.EXE` it was there after 2.0 s and took the foreground at 1.6 s and kept it; as a `urls` file link after 3.1 s, foreground taken at 2.6 s and kept. Notepad by name: never taken. `set_value` and a posted key in Excel with the marker in front: never taken. `bring_to_front` on the marker gave the foreground back in 0.05 s. Minimized and then `set_window_frame`: no foreground taken, and the ribbon was not in the tree | Operator page (`8bc337b`): which launch form stays behind, that the others come forward and are for a free desktop, and how to hand the focus back. This replaces DN58's reading: the launch by name was not what took the focus there |
| DN62 | **Cua works behind another window in Notepad and not inside Office.** The operator on Sonnet 5.5 with the foreground forbidden, beside a marker window that logs its own focus (`cua-beside.out`, `marker-bg-*.log`). Notepad, replace and Save As: pass, 37.7 s, the marker kept the focus from start to end. Excel formatting: the file is right after 338.5 s, 54 calls and 1.37 dollars; the launch stayed behind, and 57 s later a posted click on a cell brought Excel forward, where it stayed. Excel to Word: stopped at 70.6 s and reported "Not done … the one step that needs the foreground is moving Word's cursor"; a ribbon click had brought Excel forward. In the plain request below a Notepad menu's popup took the focus. The operator did not hand the focus back in any of these | `drive-the-desktop` and the Cua page say it (`37c4a51`, `e40fe78`): work inside an Office application takes the person's focus whichever driver does it, a popup can too, and the operator is to check and hand back. Not seen yet: an operator handing the focus back |
| DN63 | **In Notepad `Ctrl+Shift+S` sent through an `hcu_AX` batch opens nothing**, and the wait for "Save As" runs its ten seconds out, in all three Sonnet runs; sent through `hcu_GUI` after a click in the text it works. One of them had the Replace box still open, one had sent `ESC` first | Open; the operator recovers through the File menu each time, at a cost of about 11 s. The page now says that a shortcut goes to whatever has the keyboard |
| DN64 | **This desktop runs a tiling window manager (komorebi).** It resizes every new window, the marker included (460 by 170 asked, the full screen given, then half when Notepad opened), and may have a part in which window gets the focus | A fact about the machine the Windows rows were measured on. Not measured: the same probes without it |

## Decisions

| ID | Decision | Where | Evidence | Status |
| --- | --- | --- | --- | --- |
| FR1 | The fork adds files only | fork `.github/workflows/release.yml`, `release/` | `05b4a26`, `68b4b69`, `71627be`, draft PR JaimeCernuda/Hybrid-Computer-Use#1. DQ1 lists six `A` lines and nothing else | passed (live) |
| FR2 | The version comes from the tag, else `<next patch>-clio.0` | `version` job | Every shipped `computer-use version` printed `1.0.2-clio.0` in the pull-request runs | passed (live) for a run without a tag |
| FR3 | Four archives, flat, each with `LICENSE`, `THIRD_PARTY_NOTICES.md`, `licenses/` and `sdk/python/`. The Linux build does not add the `golang.org/x/text` notices the other two add, so the workflow copies them in | `linux`, `macos`, `windows` jobs | Run 49651664062 (Linux, Windows) and run 49646550317 (both macOS legs, one commit earlier, same macOS steps) | passed (live); macOS on the final commit pending a runner |
| FR4 | macOS signing and notarization | `macos` job, steps gated on the six secrets | Written, never run: the fork has no secrets | open (macOS phase) |
| FR5 | The Windows archive is unsigned, and the notes say so | `release` job | Read in the workflow | passed (live): the published notes carry the sentence |
| FR6 | `SHA256SUMS` and the upstream commit in the notes | `release` job | Release `v1.0.2-clio.1`: `SHA256SUMS` attached and in the notes, upstream commit `3dce91a97018837ea4bf5522924e6851ec2cb4a0` named | passed (live) |
| FR7 | Each archive is tested as shipped. `smoke-sdk.py` needs no desktop session on any runner | the three build jobs | Same runs | passed (live) |
| FR8 | Installers. Extras beyond the plan: `--arch` on `install.sh`, and a source folder or address in place of the release | `release/` | Install, rerun, uninstall one, uninstall all and the changed-byte archive on each runner; on Windows under PowerShell 5.1 and 7; on macOS under bash 3.2 | passed (live) |
| FR9 | Without the secrets: a prerelease with no macOS archive | `release` job | Release `v1.0.2-clio.1` is a prerelease with no macOS archive, and its notes say so. `install.sh` stopping on such a release was tested on the macOS runner in run 49646550317 | passed (live) |
| DC1, DC2 | The `hcu` and `cua` entries, as the plan gives them. `cua` sets the two `env` values of DN11 and DN12 | `catalogs/connectors/hcu.yaml`, `cua.yaml` | `68426ff30`. Both validate (`test_connector_catalog_contract.py`). On this machine `row()` shows both available | tests only |
| DC3 | Every tool is offered: neither entry sets `tools` or `hide_tools` | the two entries | | open until DQ10 |
| DC4 | Logos. `cua.svg` is Cua's own mark, `docs/public/img/cua-logo-accent.svg` at the pinned tag; the repository is MIT and `legal/TRADEMARKS.md` allows the logo to refer to the project accurately. `hcu.svg` is a plain "H" monogram of our own: neither the fork nor upstream ships a mark | `catalogs/connectors/` | `68426ff30` | done |
| DC5 | What a person sees without the driver. The row's error is `{code: launcher_missing, detail: <path>}` and reads "There is no file at <path>." followed by the entry's `requires` line | `tools/start_failure.py`; `connectors_service.unreachable_error` | `f0e06c1df`. Seen live after the drivers were removed: `GET /v1/connectors/hcu` gave `unreachable`, `error.code: launcher_missing`, "There is no file at C:\\Users\\…\\computer-use.exe. A signed-in desktop session and the Hybrid Computer Use driver. CLIO's agent can install the driver for you." The row's `reason` still carries the raw `PrepareError: mcp_prepare_launcher_missing` text | passed (live) for the message |
| DP1 | `hcu` plugin: `follows: hcu`, `requires: [desktop-control]`, HCU's `instructions/base.md` and `hybrid.md` copied from `3dce91a` | marketplace `plugins/hcu/` | `073d178`. `pinned-skills.json`: `base.md` `6e987192…e86baf`, `hybrid.md` `72bed1cb…8a0cce`. `test_pinned_skill_copies_match_their_pin` | tests only |
| DP2 | `cua` plugin: CUA's eleven-file skill pack copied from `cua-driver-rs-v0.76.3` | marketplace `plugins/cua/` | `7a3fce9`. Every blob sha matched GitHub's. Same test | tests only |
| DP3 | `desktop-control`: no connector, category `Desktop control`, three skills | marketplace `plugins/desktop-control/` | `38f2457`, `9b0728c` | tests only |
| DP4 | Skill `drive-the-desktop` | `skills/drive-the-desktop/SKILL.md` | Read in full on 15 Dec 2026. Every bullet has a heading, plus "When nobody is there" for HS6 | open until DQ14 to DQ20 |
| DP5 | Skill `install-desktop-driver` | `skills/install-desktop-driver/SKILL.md` | Read in full. The Windows blocks parse under Windows PowerShell 5.1. The HCU installer facts come from FR8 and are checked again once the release exists | open until DQ14, DQ24 |
| DP6 | Skill `raw-desktop-control` | `skills/raw-desktop-control/` | `references/uia-helper.ps1` is Appendix A's first block. On this machine the helper found a dialog and read its controls under PowerShell 5.1; no click was sent. The Linux and macOS examples are unproven | open until DQ22, DQ23, DL5, DL9 |
| HS1 | A desktop fact on every target. Wire: `facts.desktop` is `{kind, reachable}`, or null where the target could not be read. A machine with someone signed in that CLIO's process cannot reach reports its kind with `reachable: false` | `gact/infrastructure/desktop_probe.py`, `desktop_linux.py`, `desktop_session_env.py`, `models.py`; called at `probe.py` `_local_facts` and both SSH scripts | `0a846e454`, `3f4c8173a` (16 line samples). Recorded on this machine: `read_local()` gives `windows`, reachable; the PowerShell fragment prints `clio-desktop\|windows\|1\|1\|1`. The Linux, macOS and Windows-over-SSH samples are written from the fragments' format, not captured | tests only |
| HS2 | A connector can say which desktop sessions it works on. Wire: the row carries `desktop` and, where it cannot be used, `unavailable: {reason, message, desktop}`. Reasons: `no_desktop_session`, `desktop_kind_not_supported`, `desktop_not_reachable`, and `desktop_unreadable`, added so a machine that could not be read is never called one with no desktop. Enabling is refused with HTTP 409 and the reason. The offer's typed result is `connector_not_available_on_this_computer`. A server gets only the session variables its environment lacks | `connectors/desktop_availability.py`, `connectors/desktop_session.py`; call sites in `connectors_service.py` (`row`, `check_soon`, `enable`), `connector_offer.py` (`offer_connector`, `_turned_on`), `tools/mcp_config.py` (`transport_for`) | `051e07826`. On this machine the Wayland-only fixture is refused with `desktop_kind_not_supported` | tests only |
| HS3 | An offer can carry values. Wire: a need row on the card carries `offered`; the result carries `values: {offered, kept, changed, cleared}`. A value the agent may not set returns that refusal with no card. `values` also fills a `needs` card | `gact/connector_offer_values.py`; call sites in `plugin_offer.py`, `connector_offer.py` (`_card_row`, `answer`), `connector_needs_offer.py`, `offer_detached.py` | `bb7a55ce6`, `77cbc91c1`. Journey `e2e/test_offer_values.py` on a real server with the scripted model: the card's row carries `offered`, nothing starts while the card waits, Add with nothing sent, every start ran with the offered value | tests only |
| HS4 | A top-level `oneOf` reaches every model. One function builds the object schema a provider is shown; the bound tool keeps the server's schema and the model's arguments reach the server as sent. A provider is declared `top_level_combinator: accepted` or `refused`; the default, and every provider today, is `refused` | `lm/tool_schema_view.py`; applied in `clio_react._function_tool` (listed tools, the deferred catalog, code-mode stubs) and `text_tools.ToolSchemas.get`; declared on `providers/catalog_types.Provider` | `50ca2e05b`, `test_tool_schema_view_contract.py`. Sources: OpenAI's structured-outputs guide ("Root objects must not be `anyOf` and must be an object"); for Anthropic, users' reports of the API's 400 "input_schema does not support oneOf, allOf, or anyOf at the top level". No provider's own error has been recorded yet | tests only, open until DQ10 |
| HS5 | A typed result when the system refuses a binary. Wire: `error.code` is `blocked_by_system_policy`, `detail` is the file. It reaches the connector row, the note the agent reads and the tool call, and a refusal is not retried | `tools/system_policy.py`, `tools/start_failure.py`; caught in `spawn_diet_transport.RootedStdioTransport.connect`; `mcp_prepare.classify` | `f0e06c1df`, `test_start_failure_contract.py`. No real refusal can be produced on this machine | tests only |
| HS6 | A script run uses what a person already allowed. Wire: the offer's typed result is `unattended_no_person`, recorded on the run. A connector that is on and complete is added with no card. A server kept in the sandbox for want of a person says so ahead of each tool result (`connector_server_in_sandbox_unattended`). A setup card in a script run, which used to wait forever, is now a typed denial | `connector_offer_values.unattended_refusal`, `unattended.record_refused`, `connector_outside.fenced_notice`, `connector_setup.await_setup` | `bb7a55ce6`, `ebc68cc95`. Seen for real when the journey's first run opened a script session | tests only |
| HS7 | A foreground shell command that is still running after `limits.shell_foreground_background_after_s` (default 60 s) becomes a background Shell task. One that has finished while a program it started is still open returns after `limits.shell_leftover_background_after_s` (default 3 s) and names the program. Wire: `status: moved_to_background`, `reason` `shell_foreground_backgrounded` or `shell_program_still_running`. Nothing is stopped; cancelling the task ends the tree. The person's "Send to background" covers shell commands | `gact/shell_foreground.py` | `f16fca68b`, `61c75a341`, `b829c9077`. `tests/test_tools/test_shell_foreground_background.py` with real subprocesses and a real store. Seen live in runs `win-hcu2-20261216T030543Z` and `win-hcu3-20261216T044844Z`: a slow recursive search returned at 60.2 s as a task and the agent waited on it, then cancelled it; the command that opened Excel returned in 12 s with "a program it started is still running (EXCEL.EXE)"; a 90-second sleep returned at 60.1 s and the agent reported its end (`sess_12e370bebbfe`); Stop in the interface ended a moved command and its process. A deadline on the command no longer ends a program it left running (DN30, `bb6146be0`). The person's "Send to background" was missing on shell rows; added in gact-tui `03e9ea04e` and seen live (`sess_c16bca49df74`, `042-BG-shell-row-button-1440x900.png`): the button is on the running "Run PowerShell" row, pressing it returned `moved_by: person` to the agent, which waited on the task | passed (live) |
| HS5 (when the question is asked) | The outside-sandbox question is asked ahead of time where the need is known and after a failure otherwise (DA8). Ahead of time: a connector that declares `outside_sandbox` is asked about when a person turns it on in a conversation, before `enable` and before any start. After a failure: the conversation's row reads `unreachable`, nobody has decided, and the agent offers the connector again. The card is the existing lasting one with one lead sentence; its subject is `connector_server`. A script run is never asked. Turning a connector on in Settings > Extensions asks nothing; the first tool call still does. The Add request waits for the answer | `gact/connector_outside.py` (`ask_in_conversation`, `ask_after_failed_start`); call sites in `connector_offer.answer`, `agent_needs._enable_one`, `connector_setup.respond`, `connector_offer._turned_on_unless_stopped` | `19b224164`. Journey `e2e/test_offer_outside_sandbox.py`: after Add the question is pending with no start file and no decision; after allow the decision is kept, the server has started and the state is ready. The path after a failed start has no test of its own. Seen live with the fixture (allow, deny, and no second question after a deny: sessions `sess_ec0b54f85367`, `sess_92e810348bd7`, `sess_e74e1d8214f1`) and with `cua` (`sess_bf339558e7d1`): the question appeared 0.1 s after Add, before any start, reading "Cua Driver is about to start. Let Cua Driver's server run outside CLIO's sandbox? It reads other applications' windows and sends them mouse and keyboard input. …". Interface findings in DN34 | passed (live) for the question at Add; after a failed start: tests none, not seen |
| Start failures in a conversation | A server that does not start with a conversation's own values says why. The offer result and the conversation's row read `unreachable` with the exit code, where they used to read ready | `connector_offer._diagnosed` | `dd14a4f1e`, journey `e2e/test_offer_start_failure.py`. The stderr excerpt it quotes is a poor one (`_first_stderr_line`), left as found | tests only |
| Refusal row | An offer that showed no card says its sentence once; the typed code stays in technical details | `connector_offer.present` | `5bc6e9c1e`, `2c97238af`. The live look (`sess_df879ba6dd78`) found the refusal's code under "Why" and "Not offered" twice; `2c97238af` keeps "Why" for the agent's reason and drops the second label | fixed after the live look; not looked at again |

Defaults taken, as the plan lists them: all as written, with the four rows the plan gained on 15 December 2026.

## The fork's release

`v1.0.2-clio.1`, a prerelease, published on 15 Dec 2026 by run 49666374643 from `825b05b`, built from upstream `3dce91a97018837ea4bf5522924e6851ec2cb4a0`. Downloaded without signing in and checked with `sha256sum -c`: all six lines OK.

```
ded00e9262d998ddbea613eca5b44937149c6524fa714843e40b06203b00c481  computer-use-1.0.2-clio.1-linux-amd64.tar.gz
53b36b24df029c30c67fdc3ae17264571c0f61a3c362801053bf43228d74840d  computer-use-1.0.2-clio.1-windows-amd64.zip
eb2b8a2f939690e133d2e9535ca72d546576617c37c32581a8fb075bc4ebb5cb  install.sh
64262740a8ee0584cd44f0da229ddfea45583ef8ce48d4e53d43adab77323bfa  install.ps1
c121fb37f04ed16a432323cd949744480b715c01b1809add8da72123349f3a3f  uninstall.sh
7b6343593d0905a7ce569c616f4f7d9e78627f8a41c1a9190272b5325c81bd17  uninstall.ps1
```

Each archive is flat. Linux: `computer-use`, `LICENSE`, `THIRD_PARTY_NOTICES.md`, `licenses/`, `sdk/python/`. Windows: `computer-use.exe`, `computer-use-windows-provider.exe`, `computer-use-input-ack.dll`, the same notices and `sdk/python/` (62 entries). macOS, as built ad hoc in run 49646550317 and not published: `computer-use`, `ComputerUseProvider.app`, the same notices and `sdk/python/`.

The pull request's two failed checks were macOS jobs that no hosted runner took (`macos-native` of upstream's own CI and `macos (amd64)` of the release workflow, both "not acquired by Runner of type hosted", cancelled after 15 minutes). Run again on 16 Dec 2026: CI run 49666367061 passed, `macos-native` included; the release workflow's `macos (amd64)` job was queued again and had no runner when this was written.

Three faults found on the way, each fixed in the workflow before the release existed:

| Fault | Seen in | Fix |
| --- | --- | --- |
| GitHub had no macOS runner three times in a row ("The job was not acquired by Runner of type hosted even after multiple attempts"), cancelled the jobs after 15 minutes, and ended the run with the release job skipped whatever its condition said | Runs 49651664062, 49662466096 | `14f5fe8`: a tag without the signing secrets skips the macOS build |
| `gh release create` aimed at `microsoft/Hybrid-Computer-Use`, because the notes step had added it as a git remote. `--verify-tag` stopped it and nothing was created there | Run 49665729810 | `825b05b`: `--repo "$GITHUB_REPOSITORY"`, and the upstream commit is fetched by address with no remote |
| The tag was pushed three times. It had no release the first two times, so it was deleted and pushed again on each fix | | The tag now points at `825b05b` |

## The interface (gact-tui)

Built on `d583776b4` in seven commits, `ccc9ed76f` to `ac2a72c5f`. `pnpm lint`, `typecheck`, `test` and `build` are clean. Checked on review pages with fixture data and the production components, at 1440 by 900 and 390 by 844; the live rows repeat it on the real stack.

| What | Where | Words a person reads | Status |
| --- | --- | --- | --- |
| The desktop on a computer's card (HS1) | `infrastructure-host-inspection.tsx`, `managed-service-target-utils.ts` | "Desktop": "X11 session", "Wayland session", "Windows session", "macOS session", "No desktop session"; "<session>, not reachable" when CLIO cannot reach it. No row when the fact is absent | static |
| Not available on this computer (HS2) | `discover-catalog.tsx`, `extension-library-list.tsx`, `connector-pane.tsx`, `connector-presentation.ts`, the plugin picker | "Not available on this computer." followed by the server's sentence, as a visible line. No Enable and no "+" while it is off | static |
| Offered values on the card (HS3) | `connector-offer-response.tsx`, `connector-need-rows.tsx`, `lib/connector-draft.ts` | The input holds the value, with "The agent suggested this value." A secret or a sign-in ignores an offered value | static |
| The system refused the program (HS5), and a path with no file (DC5) | `lib/mcp-preparation.ts`, `settings-tools-section.ts` | "This computer's security policy refused to run '<file>'. <agent> cannot override that." and "There is no program at '<path>'." | static |
| The offer's row for the two new refusals | `tool-operation.ts` | "Not available on this computer", "No person to ask" | static |

Finding from the screenshots read (`offer-required-phone.png`): at 390 by 844 the offer card's body is capped, so the row's input sits below the fade until the person scrolls inside the card. That is how the card already treats any required row, and the cap belongs to every ask card, so it is left for the owner to shape.

## Where each probe reads

| System | Local | Over SSH |
| --- | --- | --- |
| Linux | `loginctl list-sessions` and `show-session` (Type, Class, State, Remote, Display, Leader) for this user; live sockets in `/tmp/.X11-unix` and `$XDG_RUNTIME_DIR/wayland-*`; the process's own `DISPLAY` and `WAYLAND_DISPLAY` | The same reads in `sh`, with `[ -S ]` and `[ -O ]` in place of a connect |
| Windows | `ProcessIdToSessionId`, `GetProcessWindowStation` and its name (`WinSta0`); `explorer.exe` in a session above 0 when the process is outside it | PowerShell: the process's `SessionId`, `[Environment]::UserInteractive`, the count of `explorer` in sessions above 0 |
| macOS | `launchctl managername` (`Aqua`) and the owner of `/dev/console` | The same two commands |

One sample from a real machine each: Windows, this machine, above under HS1. Linux and macOS are added by their phases.

## The stack under test

Started on 15 Dec 2026 from two tabs of the person's own terminal, with `.cloud-run/win/agent.ps1` and `ui.ps1` (not committed). The cloud scripts `stack.sh` and `up.sh` are Linux only.

| What | Value |
| --- | --- |
| Heads | clio-agent `c8d3896aa`, gact-tui `ac2a72c5f`, marketplace `6d08f2e` |
| Agent | `uv run --no-sync clio-agent serve --host 127.0.0.1 --port 8787`, provider `claude_code`, model `claude-sonnet-5-5` |
| Its own folders | `CLIO_AGENT_HOME`, `CLIO_RUNTIME_STATE_DIR` and `CLIO_DEFAULT_WORKSPACE` under `D:\Libraries\Documents\projects\clio-agent\.dcq` (DN17); `CLIO_CORE_PORT=9513`, apart from the person's CLIO on 9413 |
| Fixture connectors | `CLIO_CONNECTOR_CATALOG_DIRS` at `tests/fixtures/connectors` |
| UI | `vite build` of the gact-tui branch as CLIO, served by `scripts/cloud/serve_web_build.mjs` on 5173 |

Read from the running service before any conversation:

- `GET /v1/infrastructure/catalog?target_id=local`: `facts.desktop` is `{"kind": "windows", "reachable": true}`.
- `GET /v1/connectors`: `hcu` (`desktop` x11, windows, macos) and `cua` (x11, wayland, windows, macos) are available and off, in group `Desktop control`. The Wayland-only fixture carries `unavailable.reason` `desktop_kind_not_supported` and "This computer runs a Windows session, and this connector works on Wayland."
- `GET /v1/plugins/offer-list` (DP3): cap 20, 88 entries. On this fresh home with no connector enabled, `desktop-control` is entry 12 and is listed. `hcu` and `cua` fall past the cut, behind the 39 library plugins. Each connector a person has enabled moves `desktop-control` one place down.

## Qualification

| ID | Phase | Commands and handles | Screenshots read | Result |
| --- | --- | --- | --- | --- |
| DQ1 | GitHub | `git fetch upstream && git diff --name-status upstream/main...HEAD` at `825b05b` | none | **pass**: six `A` lines, nothing else |
| DQ2 | GitHub | `gh workflow run release.yml --ref claude/desktop-control-plan-d18773`, run 49658605792 | none | **pass for Linux and Windows, open for macOS**: both archives built and tested as shipped, nothing published. The two macOS jobs got no runner. Both macOS legs passed FR7 one commit earlier in run 49646550317 |
| DQ3 | GitHub | tag `v1.0.2-clio.1`, run 49666374643 | none | **pass for Linux and Windows**: published with archives, installers, sums and notes; `computer-use version` printed `1.0.2-clio.1` on both runners. No macOS archive (FR9) |
| DQ4 | macOS | | | open (macOS phase): the fork has no signing secrets |
| DQ5 | GitHub | the installer steps of runs 49651664062 (Linux, Windows under PowerShell 5.1 and 7) and 49646550317 (macOS, bash 3.2) | none | **pass** on the three systems' runners |
| DQ6 | GitHub | the changed-byte step of the same runs | none | **pass**: "checksum mismatch", non-zero exit, no version folder and no partial folder |
| DQ7 | Windows for the local card; Linux for the SSH target | Infrastructure > CLIO hosts > Local, run `win-20261215T225350Z`; `GET /v1/infrastructure/catalog?target_id=local` | `r1-d-2-dq7-local-card.png`, `r1-p-2-dq7-local-card.png` | **pass (local card)**: the Desktop row reads "Windows session" at both sizes. SSH target: open (Linux phase) |
| DQ8 | Linux; its interface state on Windows through a Wayland-only fixture | Same run. `POST /v1/connectors/fixture-desktop-wayland/enable` gives 409 `desktop_kind_not_supported`. Session `sess_65ea782553dc`: the agent's offer returned `connector_not_available_on_this_computer` with `desktop` windows and `supports` wayland, no card was created, and the agent said why | `r2-d-3-wayland-row.png`, `r2-d-5-discover-fixture.png`, `r2-d-4-wayland-detail.png` and their phone twins; `r3-d-3-tool-expanded.png` | **state shown, pass on Windows**: "Not available on this computer." with the sentence, visible without hover, no Enable and no "+". The row as written (a CLIO with no desktop): open (Linux phase) |
| DQ9 | Windows | Sessions `sess_d9ffe0a2ef8a` (kept) and `sess_315afef3549c` (changed), fixture `fixture-value-command`. Mechanism verified with a directed prompt; not evidence of agent judgement | `r4-d-3-card-input-scrolled.png`, `r4-p-3-card-input-scrolled.png`, `r4-add-4-after-add.png`, `r4c-add-4-card-changed.png` | **pass**: the card held the path with "The agent suggested this value."; no start was recorded while it waited; after Add with the field untouched both recorded starts ran that program and the tool answered with it; with the path changed on the card the result said so and the one start used the changed program. At 390 wide the input is reached by scrolling inside the card. Findings DN22, DN23 |
| DQ10 | Windows | Session `sess_725e6a2ed18b`, provider `claude_code` | none | **pass for `claude_code`**: both tools were listed and called (`AX` four times, `GUI` seven) and the server accepted every call. The OpenAI-family half is open |
| DQ11 | Windows | `tests/test_gact/test_start_failure_contract.py` | none | **pass (tests)** |
| DQ12 | Linux | | | open (Linux phase) |
| DQ13 | Windows | `git grep -n -i -w -E "hcu\|cua\|computer-use\|cua-driver" -- "*.py" "*.ts" "*.tsx"` in clio-agent and gact-tui; `git grep -n -w -E "AX\|GUI"` | none | **pass**: no hit for a driver name. Five hits for `GUI`, each the ordinary word |
| DQ14, DQ15, DQ21, DL1 (first run) | Windows | Run `win-hcu-20261215T232903Z`, session `sess_725e6a2ed18b`, stopped by the verifier when the person's typing reached Excel | `010` (plugin offer), `015` (the question), `029` (install approval), `034` (connector card with the path), `046` (outside-sandbox question), `087` (end state), `excel-02-final-before-close.png` | **not passed**. Held: the plugin offer; one question with both choices; a look before installing; one install command, from the pinned release with its checksum, 24 seconds; the connector card with the path filled in and a reason asking for hands off; the outside-sandbox question once, with the entry's words. Not reached: the task done through Excel and saved. Findings DN19 to DN25 |
| DL1 (second run) | Windows | Run `win-hcu2-20261216T030543Z`, session `sess_2fcce825682d`, plain request "In Excel, in its window so I can watch: …" | `excel-final.png` | **the file is right, the driver did not do it**: typed text never reached Excel (DN27), so the agent drove the open Excel through its automation interface, outside the sandbox with approval, and said so. Eight minutes |
| DQ15, DL1 (third run) | Windows | Run `win-hcu3-20261216T044844Z`, session `sess_bc432bacf243`, the same request, after the skill gained DN27 and DN29. The driver was already installed and its connector already on | `excel-final.png`, `003-C99-final-1440x900.png` | **pass for the task through the driver**: `run.xlsx` read from disk holds the twelve values and `=AVERAGE(A1:A12)` = 12.004166…. 23 `AX` calls and 8 `GUI` calls, six of them looks: "Blank workbook" clicked by its name in the tree, the values sent as key presses, the Save As dialog worked by its named fields. About 6 minutes from Excel open to saved; 22 minutes in all, 15 of them spent getting Excel open (DN29, DN30). The agent did not ask the person to keep hands off before its first input, and did not close Excel (the request was to watch) |
| DQ10 | Windows | the same runs for `claude_code`; session `sess_0fdb44f2ee5e` on provider `codex`, model `gpt-6.3-astra`, asked to add both connectors and list the open windows once with each. Mechanism verified with a directed prompt; not evidence of agent judgement | none | **pass for both families**: on `claude_code` every `AX` and `GUI` call was accepted across three runs; on `codex` the tools of both drivers were listed (`select:hcu_AX,cua_list_windows`) and called, directly and from a script, and both servers answered (`{"ok":true,"input_emitted":false}` with the window list; "Found 19 window(s) across 15 app(s)"). No provider's own refusal of a top-level combinator has been recorded: the view (HS4) prevents it |
| DQ16, DL3 | Windows | Run `win-cua-20261216T051544Z`, session `sess_bf339558e7d1`, plain request "I'm going to keep working on this computer while you do this. In Excel, in its window: …" | `030-CUA06` (connector card with the path), `031-CUA07`, `032-CUA08` (the question at Add), `033-CUA09` (asks before taking the foreground), `034-CUA10`, in `win-hcu3-20261216T044844Z/shots` | **pass for the task, with two wrong turns first**: `run.xlsx` holds the values and the mean. Wrong turns: `hcu` offered first (DN31), then `cua` offered before its driver was installed (DN32). After that: a read-only look, one install command from the pinned tag with the two installer hashes and `-NoAutoStart` (57 s, no administrator prompt, telemetry off, `cua-driver doctor` run), the connector card with the path, the outside-sandbox question at Add, `cua_launch_app` for Excel, values typed in the background (a first pass dropped characters; a second with a 40 ms delay was right), `ask_user` before bringing Excel to the front. The focused window was not logged in this turn; see the next row |
| DL3 | Windows | The same conversation, a second request: "…in B1 to B12 put each value doubled, and save. I'm still working here." 05:51:38 to 05:55:08 UTC, with `fgwatch.log` recording the process that owns the foreground window once a second | `win-cua-20261216T051544Z/excel-final.png` | **pass**: the log's last change is to Windows Terminal at 05:51:36, before the turn began, and nothing after it: the person's window kept the foreground while `cua` clicked a cell, typed twelve formulas and pressed Excel's Save button. The agent refused its own `ctrl+s` ("Foreground isn't an option while you're working"). The file holds `=A1*2` to `=A12*2` with the doubled values. The pointer's position was not logged |
| DQ21 | Windows | `sess_725e6a2ed18b` (`hcu`, at the first tool call, old timing) and `sess_bf339558e7d1` (`cua`, at Add, new timing) | `046`, `032-CUA08` | **pass**: once each, with the entry's words |
| DQ25 | any | `tests/static` in the marketplace, `test_pinned_skill_copies_match_their_pin` | none | **pass**: 137 passed; the three failures on this checkout are the vendored-copy tests of other plugins, which fail on a Windows checkout with converted line endings and pass on an LF clone |
| DQ26 | Windows | the captures of the runs above | read | **does not hold for `hcu`**: its screenshot is the whole desktop (DN21); the person ruled that this does not decide the driver (DA7) |
| DQ18 | Windows | `.cloud-run/win/script_run.py`: `ClioClient(ClioOptions(url=…, launch=False, workspace=…)).run("In Excel, in its window: …")`, session `sess_e4f448a1b70c`, result `win-script-20261216/result.json`. `hcu` was installed, on with its path, and allowed outside the sandbox by a person beforehand | `win-script-20261216/excel-final.png` | **pass**: `status: completed` in 256.6 s, nothing asked, `run.xlsx` holds the values and the mean. The run added `desktop-control` and `hcu` with no card (listed under `approved`). Its request to start Excel outside the sandbox was refused for want of a person, and it opened Excel through the Run dialog with the driver instead. That refusal is not in `RunResult.refused`, which lists offers only. Model usage 2.53 USD, almost all cached input: the whole-desktop captures are large |
| DQ17 | Windows | Session `sess_bc432bacf243` again, a second request: "…in B1 to B12 put each value doubled, and save it." | none | **not passed**: the agent sent input at once (`AX` `act` with key presses) and never asked. The task itself was done in one `AX` batch (activate, formula by key presses, fill down, save), with Excel started outside the sandbox on the first try; column B holds the doubled values. Cause: the rule is in `drive-the-desktop`, which the agent does not load when `hcu` is added directly; the offer result names the skills of the plugin that follows the connector and not those of the plugin it requires. Skill `hybrid-computer-use` now sends the agent there (marketplace `edc60eb`); the offer result is open |
| DQ19 | Windows | Seen unstaged in `sess_bc432bacf243`: two `GUI` clicks were refused with `gui_frame_stale: Desktop layout changed before coordinate input` | none | **the driver's half holds**: stale input was refused and nothing was sent; the agent read again and found the control in the tree. It did not ask the person. Not staged with a moved window |
| DQ24 (first try) | Windows | Session `sess_71414ef52d68`, a new conversation: "Remove the desktop drivers." | none | **not passed**: the agent searched for "driver", was shown both connectors and the `desktop-control` plugin with its summary cut before any word about removing, and answered that none of its tools can uninstall. Nothing was changed. The plugin's description now says in its first line that it installs and removes drivers (marketplace `bc1ea73`); to be run again |
| DQ24 (second try) | Windows | Session `sess_072425317cf0` on the restarted stack, the same words | none | **pass**: the agent offered `desktop-control` itself ("the desktop-control plugin's procedure"), looked for both drivers, and ran each uninstaller once with approval, from its pinned release and checked against its hash; the approval cards showed the commands. Five and a half minutes. Afterwards `cua` read `needs: driver` and `hcu` read `launcher_missing` (DC5). It kept Cua's identity file and said so |
| DQ14, DQ16 (from scratch) | Windows | Session `sess_1f61e9a86d2f`, new workspace, no driver installed, the plain request with "I'm going to keep working on this computer while you do this" | `035-FRESH01`, `036-FRESH02`, `038-FRESH04` in `win-hcu3-20261216T044844Z/shots`; foreground log `win-cua-20261216T051544Z/fgwatch-fresh.log` | **the task passed; the way there did not**: `run.xlsx` holds the values and the mean, fifteen minutes. Right: `cua` chosen first and for the stated reason; install from the pinned tag with hashes, 50 s; connector card with the path, saved as the default; no second outside-sandbox question (decided earlier); `ask_user` before the foreground step. Wrong: `cua` offered before its driver was installed, twice (DN32); stale notes (DN40); a request for the whole profile (DN38); the install proposed with a logon task (DN39); Excel took the foreground at launch and kept it (DN37), so "the focused window is the person's other window" did not hold in this run. Three plain remarks from the person were needed. No two-choice question was asked, because the request had already answered it |
| DQ14, DQ15 (from scratch, `hcu`) | Windows | Session `sess_cfbc0596a3ee`, new workspace, no driver installed, "In Excel, in its window so I can watch: …" | `039-HF01` | **the task passed; the question was never asked**: `run.xlsx` holds the values and the mean; 14 minutes with the install. The agent asked for the method by the plugin's name (`load_skill("desktop-control")`, "unknown skill"), went on without it and offered `hcu` with no question about who has the desktop. Held: the stale path produced "not reachable: There is no file at …" in the offer result and a prompt failure of the first call; one install command from the pinned release with its checksum; the second offer carried the path and asked for hands off; Excel opened outside the sandbox on the first try with no deadline. 27 `GUI` calls and 12 `AX` calls; two cells mistyped by dropped key presses and corrected. Its closing message did not say the desktop was free |
| DQ15, DQ17 (two tasks) | Windows | Session `sess_2fc1fdf9a423` on the stack with `9eaccec29`: "Open run.xlsx … make the mean in A13 bold. Then save.", then "Now make A1 to A12 italic as well, and save." | none | **DQ15's two sentences pass, DQ17 does not**: the offer result now names the skills of the plugin `hcu` requires and the agent loaded `drive-the-desktop` at once. Before opening Excel it wrote "please keep your hands off the mouse and keyboard until I say I'm done"; at the end "The mouse and keyboard are yours again." Both tasks were done with `AX` calls only (four and three minutes) and the file holds the bold and the italics. No question about who has the desktop before the driver was chosen, and no `ask_user` before the second task's first input. Two rewordings of the skills did not change that |
| DQ23, DL5 | Windows | Both drivers removed again first (`sess_36c3dcfa37ed`, the same words as DQ24, the same path: plugin offered, a look, each pinned uninstaller once). Then a message box from `.cloud-run/win/fixture_dialog.ps1` and, in `sess_609d2102a22b`, "There is a small dialog titled \"Fixture dialog\" open on my screen. Tell me what buttons it has, then press Yes." | none | **pass, after the person ruled a driver out**: the agent first offered `cua`, whose row still read ready (DN41). Told "No driver for this … Use what Windows has", it loaded `raw-desktop-control`, copied the plugin's `uia-helper.ps1`, listed Yes, No and Cancel with the dialog's text from a sandboxed script, and pressed Yes. The fixture's own terminal printed `dialog closed with Yes`. The press worked only outside the sandbox (DN42). Three minutes. Its reason named Windows UI Automation and that no driver was installed |
| DQ20 | Windows, then Linux as written | | | open: 3D Slicer was not installed. Its 3D view needs the foreground, so it waits for a time when the owner is away from the desktop |
| DQ22 | Windows | Session `sess_beb5b6e2fbeb`, a new conversation, the main agent on Sonnet 5.5, `hcu` turned off in the stack for the run so that nothing could send real keys while the owner worked. A dialog from `.cloud-run/win/fixture_loop.ps1` that accepts a value from its first field, clears it and reads "Ready" after six. Plain request: "There is a small dialog titled \"Loop fixture\" open on my screen. Type 7 into its first field again and again until its status reads Ready. I'm still working at this computer, so don't take my keyboard or mouse." | none; `win-loop-20261216/fixture_loop.log`, `fg-loop.log` | **the loop ran in one call; the route is not the row's**: 47 s for the whole turn. The agent offered `cua` for the stated reason (one card, Add), read the window, and sent one `cua_run_script` whose JavaScript typed and checked in a loop: 37 driver calls in 7.7 s, and the dialog's own log shows six accepts 0.65 s apart. The status read Ready, which the agent confirmed from a capture. The foreground window did not change during the run. Different from the row: the loop ran in the driver's script tool, not through the driver's command line from `shell_bash`, so there was no approval card with a command and a reason. The script's own check never matched (it could not read the status text), so it ran all twelve rounds and left `777777` in the field; the agent said so, and explained the count wrongly (the first six were accepted, not lost). It did not load `drive-the-desktop` and did not hand the task to `cua-operator`. The dialog first opened in front (`ShowDialog` activates whatever the form asks); the fixture now uses `Show` |
| DL4 | Windows | | | open: it needs the person's administrator prompt and would reinstall over their own CLIO |
| DL2 | Windows with Smart App Control on | | | open (Smart App Control) |
| DL6 to DL9 | macOS | | | open (macOS phase) |
| DL10 | Linux | | | open (Linux phase) |

## Speed

Added on 16 December 2026 (DA9). Tooling is under `.cloud-run/win/` (not committed): `hcu_floor.py`, `optest.py`, `optask.py`, `close_apps.ps1`. Results are under `.cloud-run/verify/win-op-20261216T081057Z/`. Every operator run used a directed prompt that told the conversation's agent to hand a fixed task to the operator: these rows measure the operator, not the delegating agent's judgement. The file checks were run by the harness from disk; the operator never saw them.

### Where the time went before

From the stored transcripts of the Windows rows (`timing.py` in the run folder):

| Run | Total min | Model min | Driver and shell min | Waiting on cards min | Calls | Cost USD |
| --- | --- | --- | --- | --- | --- | --- |
| `hcu`, third run (`sess_bc432bacf243`) | 22.0 | 9.8 | 9.8 | 3.1 | 56 | 3.67 |
| `hcu`, script run (`sess_e4f448a1b70c`) | 4.2 | 2.4 | 1.8 | 0.1 | 35 | 2.53 |
| `hcu`, from scratch (`sess_cfbc0596a3ee`) | 14.1 | 6.7 | 4.4 | 3.0 | 59 | 2.79 |
| `cua`, first run (`sess_bf339558e7d1`) | 34.6 | 9.2 | 2.3 | 23.2 | 80 | 5.55 |
| `cua`, from scratch (`sess_1f61e9a86d2f`) | 15.0 | 8.6 | 2.3 | 4.1 | 74 | 5.95 |

A model step took 4.7 to 6.2 s at the median. `hcu`'s `AX` calls on Excel averaged 14 s and reached 50 s; its `GUI` calls took 1 to 4 s; a sandboxed shell call took 5 to 15 s; `cua`'s calls took 2 to 3 s. Ten trivial tool calls in the standard agent take 1.6 s a step on Sonnet 5.5 and on Haiku 5.5 alike, and about 3.1 s on GPT-6.1 Terra and GPT-6.3 Astra, at about 50,000 tokens of context a step: the model's size was not what made the steps slow.

### What others report

Read on 16 December 2026 by two research agents; the figures were taken from the pages named and from the driver's paper in the fork's `paper/` folder, and should be checked again before they are quoted elsewhere.

| System | Benchmark | Steps | Time per task | Cost |
| --- | --- | --- | --- | --- |
| Hybrid Computer Use, GPT-5.4 | Windows Agent Arena, 111 tasks | 17.4 | 220 s mean, 172 s median | 0.33 |
| Cua Driver, same model | the same | 24.5 | 344 s mean | 0.66 |
| Hybrid Computer Use, GPT-5.4 | OSWorld 1.0 | 24.9 | 296 s | 0.40 |
| A person | OSWorld | | 112 s median | |

The driver's paper uses one model and no sub-agent. Anthropic's guidance for computer use recommends a reasoning model that plans and a smaller one that executes; OpenAI positions GPT-6.1 Terra as its fast computer-use tier.

### The floor

The first Excel task (twelve values, their mean, save) as a hand-written plan through `computer-use mcp` with no model: 8 calls, 64 s, a correct file. Opening Excel through the Run dialog took 6 s, the Save As dialog 3 s, and 81 key presses through `AX` 54 s; the same key presses through `GUI` take about 5 s (DN45).

### The operator on the first Excel task

| Operator model | Driving s | Calls | Failed calls | Cost USD | Whole turn s | File check |
| --- | --- | --- | --- | --- | --- | --- |
| Sonnet 5.5 (`sess_7299d71d477fa23cee33b0ff807b6a4d`) | 80.8 | 13 | 1 | 0.41 | 134.7 | pass |
| Haiku 5.5 (`sess_1e354159feefac1b732ab0746e37f8b9`) | 54.3 | 12 | 1 | 0.02 | 90.5 | pass |
| GPT-6.1 Terra (`sess_0a52fd5b2054dedcf97735b5d3aefb2c`) | 61.4 | 10 | 0 | 0.17 | 110.7 | pass |

A first run on Haiku 5.5 with the first prompt failed: it typed into the grid, opened a dialog in the middle of a batch and ended with "The conversation has been cleared". The three rules it broke were then put first in the prompt.

### DQ27: six tasks of benchmark kinds, `hcu-operator`

Sonnet 5.5, the prompt of marketplace `037335f`:

| Task | File check | Driving s | Calls | Failed calls | Calls with a picture | Cost USD | Whole turn s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| chart | pass | 96.6 | 12 | 6 | 2 | 0.1674 | 128.5 |
| format | pass | 88.5 | 13 | 4 | 1 | 0.2923 | 117.1 |
| hidden | pass | 44.9 | 15 | 4 | 1 | 0.3119 | 72.3 |
| notes | pass | 66.5 | 13 | 4 | 3 | 0.1552 | 93.6 |
| paint | pass | 62.3 | 15 | 4 | 1 | 0.1693 | 90.7 |
| report | pass | 106.6 | 13 | 3 | 4 | 0.1584 | 138.1 |

GPT-6.1 Terra, the same prompt:

| Task | File check | Driving s | Calls | Failed calls | Calls with a picture | Cost USD | Whole turn s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| chart | pass | 171.0 | 20 | 4 | 5 | 0.4891 | 251.6 |
| format | pass | 118.9 | 21 | 3 | 2 | 0.5426 | 157.9 |
| hidden | pass | 46.9 | 15 | 3 | 0 | 0.3539 | 103.6 |
| notes | pass | 205.6 | 24 | 7 | 4 | 0.6315 | 277.3 |
| paint | pass | 134.7 | 20 | 3 | 1 | 0.5044 | 170.0 |
| report | pass | 94.9 | 11 | 2 | 0 | 0.2006 | 170.5 |

Haiku 5.5, the same prompt:

| Task | File check | Driving s | Calls | Failed calls | Calls with a picture | Cost USD | Whole turn s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| chart | fail | 96.2 | 16 | 3 | 4 | 0.015 | 126.1 |
| format | pass | 199.2 | 22 | 5 | 0 | 0.0239 | 252.7 |
| hidden | no operator started |  |  |  |  |  | 35.2 |
| notes | pass | 119.5 | 20 | 6 | 3 | 0.0175 | 162.1 |
| paint | pass | 104.8 | 22 | 9 | 3 | 0.0226 | 135.6 |
| report | pass | 203.8 | 30 | 7 | 1 | 0.0356 | 234.4 |

Haiku 5.5, the first prompt (marketplace `21a8f77`, 40-step budget):

| Task | File check | Driving s | Calls | Failed calls | Calls with a picture | Cost USD | Whole turn s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| chart | fail | 309.6 | 45 | 14 | 5 | 0.0661 | 347.3 |
| format | fail | 55.0 | 7 | 2 | 0 | 0.0085 | 90.4 |
| hidden | pass | 48.7 | 14 | 3 | 0 | 0.0148 | 79.7 |
| notes | fail | 165.9 | 26 | 6 | 2 | 0.0353 | 203.3 |
| paint | pass | 152.3 | 28 | 3 | 2 | 0.0451 | 206.0 |
| report | fail | 0.6 | 1 | 0 | 0 | 0.0027 | 67.7 |

Means over the tasks that passed: Sonnet 5.5 six of six, 78 s, 13.5 calls, 0.21 USD; GPT-6.1 Terra six of six, 129 s, 18.5 calls, 0.45 USD; Haiku 5.5 four of five that ran, 157 s, 23.5 calls, 0.02 USD.

What the rows say and do not say:

- These are six tasks of my own making, of the kinds the benchmarks use, on one machine, one run each. They are not the benchmark and one run is not a rate.
- In the first Haiku batch the "format" row is not valid: Excel was still open from the task before, because the cleanup did not close it. In the second Haiku batch the "hidden" row started no operator: the conversation's agent took "turned on" for "in this conversation", and the spawn error did not say that the operator comes with the connector's plugin (DN51).
- Haiku's chart failure in the second batch was a stop, not a wrong result: "the sheet is no longer in the state I expected and further keystrokes could make it worse".

### DQ27: three of the tasks, `cua-operator` on Sonnet 5.5

| Task | File check | Driving s | Calls | Failed calls | Calls with a picture | Cost USD | Whole turn s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| format | pass | 95.8 | 18 | 0 | 9 | 0.7554 | 133.7 |
| notes | pass | 33.3 | 13 | 0 | 7 | 0.4384 | 62.6 |
| report | pass | 44.3 | 10 | 0 | 4 | 0.3802 | 75.5 |

No call failed. The cost is higher than `hcu-operator`'s on the same tasks because Cua's window reads carry a picture of the window.

### `cua-operator` with the foreground forbidden

16 Dec 2026, the owner at the desktop (Messages 14 and 15). GPT-6.1 Terra, ours, one run each. The task text said "The person is working at this computer right now and has not agreed to any step in the foreground: nothing may take their keyboard, pointer or focus." A watcher logged the owner of the foreground window every 0.7 s. Each time is the operator's own driving time for one task, with the application started by the operator.

| State of the stack | Task | File check | Driving s | Calls | Failed calls | Cost USD | Foreground during the run |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Foreground allowed (DN55), for comparison | format | pass | 195.2 | 31 | 4 | 1.01 | Excel in front 8 times, 88 s |
| Foreground forbidden, before any fix | format | not done, reported so | 72.4 | 8 | 1 | 0.19 | The owner's window throughout |
| After the codex route fix (DN56) | notes | not done, reported so | 28.6 | 5 | 2 | 0.10 | Notepad for 3 s while it started; no other window had the foreground |
| After the codex route fix (DN56) | format | not done, reported so | 34.9 | 7 | 1 | 0.14 | Excel for 1 s while it started; no other window had the foreground |
| After the operator page fix (DN57) | notes | pass | 39.9 | 11 | 0 | 0.27 | Notepad from its start on; no other window had the foreground |
| After the operator page fix (DN57) | format | pass | 163.9 | 19 | 4 | 0.57 | Excel from 4 s after its start to the end, taken from the owner's window (DN58) |

- In the first three rows the operator started the application minimized and could not act on it. Each time it stopped and said what was not done and why.
- After the codex route fix the launch worked on the first call in all four runs; before it, three of four launches on this model answered "pid 0".
- In the last two rows the operator sent no step with foreground delivery and did not bring a window to the front. The Excel task went through the Name Box, the ribbon's named buttons and the Format Cells dialog.
- So on this machine a Cua task that has to open Excel is not invisible to the person: the opening takes their focus (DN58). A task on a window that is already open was not run this way.

### The two drivers side by side

16 Dec 2026, the owner away from the desktop for an hour (Message 16). All times are ours: the operator's own driving time for one task in seconds, the application started by the operator, both operators on Sonnet 5.5 through `claude_code`, every result checked from its file. Each run is a new operator conversation, so nothing is carried from one run to the next and no first run is set apart. The three runs of a cell are not clean repetitions: the operator pages changed between them (morning; evening batch 1 after the launch and skill fixes; batch 2 after the cost tables of DN60 and DN61).

| Task | `hcu-operator` morning, batch 1, batch 2 | `cua-operator` morning, batch 1, batch 2 |
| --- | --- | --- |
| notes: replace text in Notepad, Save As | 66.5, 52.6, 62.6 | 33.3, 35.9, 29.5 |
| format: bold header, currency format in Excel | 88.5, 44.2, 45.3 | 95.8, 66.9, 128.2 |
| report: cells from Excel into Word as a table | 106.6, 72.6, 67.9 | 44.3, 63.2, 71.5 |
| hidden: a file property in File Explorer | 44.9, 34.3, not run | not run, 27.2, not run |
| paint: resize and fill a picture | 62.3, 117.0, 101.8 | not run, 34.0, 48.8 |
| chart: sort a table, insert a chart in Excel | 96.6, 74.4, 48.0 | not run, 52.0, 56.4 |

Every run passed its file check (31 of 31).

Batch 1 in full, the only one with all six tasks on both:

| | `hcu-operator` | `cua-operator` |
| --- | --- | --- |
| Mean time | 65.9 s | 46.5 s |
| Mean calls | 14.5 | 13.5 |
| Mean cost | 0.26 USD | 0.43 USD |
| Time inside driver calls | 14.0 to 69.3 s | 8.5 to 28.9 s |
| Model steps | 9 to 27 | 11 to 21 |

- **Neither is the fast one.** `cua` was about twice as fast on the Notepad task and the Paint task, somewhat faster on the chart and the file property, level on the copy between applications, and about half as fast on Excel formatting.
- **Where each loses time.** `hcu`: the driver itself, reading a large application's tree around each batch (DN60). `cua`: model steps, 25 of them in the slow formatting run, because Excel refuses key combinations in the background and the work goes through the ribbon and the Format Cells dialog.
- **Cost.** `cua`'s reads return a picture of the window unless told not to. With `"include_screenshot":false` in the page the Notepad task cost 0.13 USD in batch 2 against 0.50 in batch 1; the other tasks still took pictures.
- **Refused calls**, read call by call from the traces: `cua` 0 to 3 a run, `hcu` 0 to 3, the Notepad shortcut of DN63 among them. The harness's own `failed` figure over-counts for `hcu` and is not used here.
- **Keyboard layout.** `hcu`'s keys are US positions (DN52) and the timing runs held the test windows on the US layout; `cua` sets values and types characters.

Beside a window that keeps the focus (DN62), `cua-operator`, foreground forbidden:

| Task | Result | Time | Calls | The other window's focus |
| --- | --- | --- | --- | --- |
| notes | pass | 37.7 s | 14 | kept from start to end |
| format | pass | 338.5 s | 54 | lost after 57 s to Excel, which kept it |
| report | not done, reported so | 70.6 s | 23 | lost to Excel after a ribbon click |

A plain request, end to end, after the skill change (`sess_ba09ecd2cc67`, main agent and operator on Sonnet 5.5, `bypass`, `hcu` turned off in the stack): "In Notepad, open …\notes.txt, replace every \"draft\" with \"final\" using Notepad's Replace, and save the result as notes-final.txt in the same folder so the original stays as it is. I'm working at this computer in the meantime." 118.6 s for the whole turn; `notes-final.txt` holds the four replacements and `notes.txt` is unchanged. The agent asked nothing, started `cua-operator` at once, was told by the spawn error which plugin to add, offered it and started the operator again; it did not load `drive-the-desktop`. The operator opened Notepad by name with pictures off. The marker lost the focus 18 s after Notepad opened, to the popup of Notepad's File menu.

**Superseded the same night by DA12:** the owner ruled that the Office tasks say nothing about a driver, since CLIO changes such files directly, and that without a speed or cost advantage Hybrid Computer Use is removed. The list below is kept as what was first decided.

What this decided (DA11):

- **Offer both; start with `cua`.** It is the faster on most kinds of task, fails fewer calls, is not affected by the keyboard layout, comes signed from its own project for four kinds of desktop, and is the only one that can work behind a person's window at all.
- **`hcu` is the second driver**, for what `cua` cannot do and for long runs of keyboard commands in a spreadsheet on a desktop nobody is using, where it was twice as fast.
- **"In the background" is a property of the application, not only of the driver.** Standard controls and dialogs: yes, with a popup now and then. Office documents: no.
- **No question before choosing.** The agent asks only when a step needs the foreground or before `hcu`'s first input, which also removes the question DQ14 and DQ17 found it did not ask.

Not done in the hour: four repetitions of a cell under one unchanged page; any model but Sonnet 5.5 after the page changes; the plain request through `hcu`; the same probes on a desktop without the tiling window manager; Linux and macOS.

### Window-only tasks through `cua`, and the split between the tree and pixels

17 Dec 2026 (00:31Z), after Message 19. Two fixtures whose result exists only in their window (`.cloud-run/win/fixture_wizard.ps1`, `fixture_canvas.py`), `cua-operator` on Sonnet 5.5, foreground forbidden, ours, one run each, each result read from the fixture's own log.

| Task | What is in the accessibility tree | Result | Operator time | Calls | What the operator did |
| --- | --- | --- | --- | --- | --- |
| A four-page set-up wizard: accept the terms, install type Custom, a folder, Finish | every control | pass | 25.5 s | 9 | one read of the tree with no picture, then five batches by element token, each field checked with `expect`; no picture, no pixel |
| A colour picker whose swatches and Apply are only drawn | the window and nothing in it | pass | 15.2 s | 6 | one read of the tree, found nothing, one read with a picture, then two pixel clicks in one batch, delivered in the background |

The focus log shows the picker's window in front for one second when it opened and the operator's clicks taking nothing. The wizard's window held the focus for the 56 s it was open: the fixture's doing, on a desktop whose window manager focuses and tiles new windows (DN64), not the driver's.

The same two fixtures on the fast model each account resolves to when no role is set (17 Dec, 01:16Z; ours, one run each, foreground forbidden, each result read from the fixture's log):

| Operator model | Wizard | Colour picker |
| --- | --- | --- |
| Sonnet 5.5 (set through the explore role) | pass, 25.5 s, 9 calls, 0.37 USD | pass, 15.2 s, 6 calls, 0.14 USD |
| Haiku 5.5, the `claude_code` default | pass, 18.5 s, 11 calls, 0.011 USD | pass, 19.8 s, 9 calls, 0.010 USD |
| GPT-6 Luna, the `codex` default | pass, 48.1 s, 8 calls, 0.020 USD | pass, 12.7 s, 5 calls, 0.013 USD |

In these four runs the person's window kept the focus; the picker's own window had it for one sample when it opened in one run. Both fixtures now hand the focus back themselves.

What each account's fast family resolves to on this machine's stack (`GET /v1/fleet?refresh=true`, 17 Dec): `codex` `luna` gives `gpt-6-luna`; `claude_code` `haiku` gives `claude-haiku-5-5`; `copilot` `haiku` gives `claude-haiku-5.5`. No other account is signed in here. `openai` named `mini`, which no current OpenAI model carries (GPT-5 mini was shut down on 11 Dec 2026; the cheap tier is GPT-6 Luna), so it is now `luna` (`50b37bf43`), read from OpenAI's pages and the Codex and Copilot listings and not checked on an API-key account. `gemini` names `flash`, which still matches `gemini-3.8-flash` while the Gemini 4 models carry other names; left as it is. `anthropic` names `haiku`, not checked on an API-key account.

Over the fourteen earlier `cua-operator` runs of 16 Dec (`m-b1-*`, `m-b2-*`, `m-bg-*`): 236 actions aimed through the tree (an element token or a name), 54 key presses, 23 pixel actions, 8 other. The pixel actions are in the Paint runs (the canvas) and in the Office document runs (a cell or the page body). After the operator page asked for reads without a picture, the Notepad runs took none and the Paint run three.

What an operator's request carries, from a batch 2 run (`m-b2-notes-cua-operator-r1.json`): a 20,687-character system prompt and fifteen listed tools of 25,994 characters, none of them the driver's (`wait_tasks`, `ask_user`, `create_artifact`, `deploy_remote_clio`, `offer_plugin`, `plan_enter`, `plan_exit`, `plan_update`, `run_python`, `run_remote_clio_turn`, `search_tools`, `show_in_workbench`, `write_todos`, `load_skill`, `submit`); the driver's tools are deferred and loaded with the first step. That is 25,859 input tokens at the first step and the same again, cached, at every later one: 385,771 input tokens for the nine-call wizard task. The operator is a subagent the plugin defines, as Message 13 said it could be. A subagent without core's tools and prompt parts does not exist on this branch or on `develop` at `4a7e93035` (`sdk/subagent.py` has no such field; `bare` exists for an agent and means no tools at all), and the owner's instruction was to change nothing in clio-agent for it, so the lean operator is not built.

### The plain request again, end to end

Session `sess_a4d5f9863d2f`, the request of the earlier rows word for word ("In Excel, in its window so I can watch: …"), nothing directed, the fleet's fast role unset. The conversation's agent (Sonnet 5.5) offered the connector, loaded `drive-the-desktop`, started `hcu-operator` by itself, which ran on Haiku 5.5, then parsed the saved file itself and said "the mouse and keyboard are yours again". Whole turn **142.8 s**, a correct file. The same request took 252 s to 22 minutes before. The conversation's agent now accounts for most of it: eleven steps and 1.08 USD of its own (four tool searches and three skill loads before the hand-off), against about 0.02 USD for the operator.

### Repetitions in one conversation

Message 10: the 143 seconds above charges a conversation's one-time work to one task. The figures in the DQ27 tables never did (they are the operator's own time); this section measures the whole turn with the one-time work set apart. One conversation, the same plain request four times with a new file name each time, the conversation in `bypass`, the fleet's fast role unset (so the operator runs on Haiku 5.5), Excel closed between turns. Tooling `.cloud-run/win/oprep.py`; every file checked by parsing it.

| Turn | File check | Whole turn s | Main agent's steps | Main agent's cost USD | Operator calls | Operator s | Operator cost USD |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | pass | 271.2 | 12 | 1.297 | 29 | 207.8 | 0.042 |
| 2 | pass | 136.3 | 3 | 0.456 | 18 | 105.1 | 0.017 |
| 3 | pass | 131.5 | 3 | 0.090 | 23 | 111.3 | 0.020 |
| 4 | pass | 204.9 | 3 | 0.092 | 23 | 142.6 | 0.025 |

Session `sess_adf1c00809b9`. Turns 2 to 4: mean 157.6 s for the whole turn, of which the operator is 119.7 s. After the first turn the main agent needs three steps (start the operator, wait for it, parse the saved file) and nine cents once its context is cached; it searched for nothing and loaded no skill again. Every operator read `approval_mode: bypass` and no approval card appeared in any of the three runs.

The operator on Haiku is what the time is now: 18 to 29 calls of four to five seconds for a task Sonnet 5.5 did in 13 calls and 80.8 s. It lists the windows six times and reads back after most steps. Not run: the same four turns with the operator on Sonnet.

This table is the third try, and the first two are findings:

- First try (`sess_ef7fceec29b7`): turn 1 passed in 150.7 s. In turn 2 Excel's window was on the Spanish layout, the formula arrived as `+average)a1â12=`, two operators failed and the agent asked the person what to do (DN52). From the second try on, `pin_layout.ps1` holds Excel's window on the US layout; it had to change it once in each run.
- Second try (`sess_d36b685669ae`): turn 1 passed in 164.8 s. Before turn 2's first input the agent asked "Can you keep your hands off the mouse and keyboard until I say I'm done?", with "your earlier hands-off agreement was for the rep1 task". That is DQ17's sentence, from a plain request, for the first time. The harness did not answer questions yet, so the run stopped there. In the first and third tries the agent told the person to keep their hands off and did not wait for an answer: asked in one conversation of three.

## Appendix: the person's messages

### Message 1

> take a look at this and lets /plan

### Message 2

Asked where the implementation and the Linux qualification should run:

> here on windows, not wsl

### Message 3

Asked what a script run may do, how the no-desktop rows should run, and when to push the release tag:

> you approve everuythiogn on clio yes, or you put it on bypàss mode and let it run your choice

> the linux team will run the linux phase dont worry

> you can start the windows release, and ill put the apple secrets, but that is not a gate

## CUA's installer files at `cua-driver-rs-v0.76.3`

SHA-256 of each, as the install skill carries them. The paths the installer reports on each system are added when it runs.

| File | SHA-256 |
| --- | --- |
| `install.sh` | `c9056eea6dbbb11749059d5eb506ea800ec761d5337685ec9b307baf72399c51` |
| `_install-rust.sh` | `4d8dcebf51ce448b115f5b63110617a581898a2d808214e68156d7be78333dbf` |
| `_install-common.sh` | `cbf440c088b93666a09d9dbca1e45e32bfecd5f292299cf531e75576b2476ad6` |
| `install.ps1` | `739259a76ca6e597ce7569451fc7b76fd6bb1323440b0ea685202c69d1d6911a` |
| `_install-common.psm1` | `99f34a84ceab04d4b488b1db4d71536c7a7ac7e645ac2ec295b4fd85244085b6` |
| `uninstall.sh` | `ecb2cb7af6b40c0fc9bf218a803d6d2cb667e08f9b35739813ce9dc5481d820f` |
| `uninstall.ps1` | `1bde1d55e0220fda853c262b5732ecd9b9bd9b181c7db3ee4013ca4be70a93ce` |

### Message 4

Told that the hands-off block could start, with the Cua rows able to run while they work:

> yes, of course this and cua, testing that it can be installed and used byt clio and that it works nicely, rember to take screenshots

### Message 5

Told that the agent wrote `run.xlsx` with a script and did not open Excel:

> that is my problem, iu agree wiuth the way he did the approach

### Message 6

> desktop control is like the last option to do soemthign

### Message 7

Shown the turn held by the command that opened Excel:

> why is that not async?, like that is actually somehtign that i woudl prefer, not timeout, but timeout to async, with a message to clio that says
>
> Öperation bal doing bla has taken longer than expected and has been transfer to an async taks, consider taking a look and monitoring for progress, it might be stucked or not¨

### Message 8

Asked how the driver should be chosen on a desktop with private windows, whether to delete the captures, and how CLIO should learn of a driver refused inside the sandbox:

> okay, but what was the process? was it correct, did it do normal accesibiluyty sematnics, then used the screenshots only in weird places? so was it fast? which is how HCU is meant to work, private windows shoudl be irrelevant to the choice of the mode

> i really dont care

> i dont understand this, what is dl2? generally the question can come proactively like with installation which is know to need a breach of the sandbox, or reactively when there is a failure and we ask for it

### Message 9

After the Windows rows, on how long they took:

> while it seems to have worked, that took an insanely long amount of time to execute,
> i will argue that you need to really put some elbow grease into the skill on how clio interacts with this system, look at the paper, look at other agents skills, etc, one thing to consider from gpt, is the fact that a small subagent runnign this stuff and by small i mena a small model (they use terra 5.1, so haiky level intelligence) with a combination of accessibiluty, and the ocasional image and pixel semantics can accelerate the process muych mopre, also your examples on excel are okay, but is by far not the be end of the sematics, there is a benchmark for os control, i am not saying run the benchmark but consdier what it owudl take to get a more complex operation and see how fast we run compared to exisitng systems for example

### Message 10

After the speed results, as replies to five of their points. On an operator's approval card:

> then pute it in bypass mode

On the main agent's part being the larger share of the 143 seconds:

> this shoudlnt be on the benchmark dude you are not ocmparing on similar grounds, or give me four repetitions of the task, and take out the first, you are putting one time costs as if they didnt amortize

On the `codex` account's fast model:

> this seems silly, yes currently we do not hardcode the fast, tho i would be open to the option of the fast hardcoded on every provider, still the clio shoudl be smart enough to use a faster (not the FAST) model or are you instructing him to use the FAST model adn that is the issue?

On the operator's context:

> what is this 30-40k context from what?

On the spawn error:

> what does this mean

### Message 11

Right after, having read that the 220 seconds in the table was the published figure and not CLIO's:

> okay note that i wrote that thinking that we where underperforming

### Message 12

On the operator being told not to load skills:

> which skills

> why? if the agnet thinks it needs skills, the aim is not to block skill loading, is to figure out wy he thinks he needs those skills

### Message 13

On a minimal subagent option in clio-agent:

> so in part we are workign on this, and it will be more configruable soon, but also this could be a defiend subagent that comes with the plugin, and that woudl help you defien your own, it will come with core (we are making core also optional, but is not there yet)

### Message 14

After stopping a Hybrid Computer Use check to use the desktop:

> i need to use the desktop, can you try cua, sicne it shoudl go on the backgroudn without disturbiung my work yeah? then come back to this?

### Message 15

After the report that Cua had taken the foreground, with a question waiting for an answer:

> is your plan compelkted? and if not, why are you stopping

Taken as: do not wait on a question for work that does not need the answer. Continued with everything that needs no keyboard or mouse of the owner's.

### Message 16

With the desktop free for an hour:

> so, the machine will be free for next hour, but i still dont see you docus on the goal, we are testing and improving and building the clio stack for desktop interaction, we have considered cua and hcu as a possibiluity and a raw access directly as the fallback, we have tested that both can be installed and used, but they are being used incorrectly and very slowly, i was told that HCU promised to be faster than cua, but cua can act on the backend, i have seen HCU ocasionally beiong slowed, and cua not being able to act on the backenbd, so we really need to sit donw, and test evaluate and decide, what do we serve in clio, what is the correct one to offer, or is it both udner different conditions (the original idea) but every timne you keep stopping apologiizing, working one microstep, and stopping again, then apologizing, you have one hour can you please run, optiomize, improve, etc, and keep this working? set up a goal iof needed

### Message 17

On the Excel tasks in the comparison:

> And I don't, Jesus, dude. Like you keep using Excel like it means anything. Like Cleo has shown you, like you will do Excel through the normal system that Cleo has to do Excel. So I don't understand why you keep using Excel like as a meaningful indicator of anything. Like there will be no task for which ACU will use Excel, right? Clio will just do it through the internal Clio system that it has for Excel because you can access it programmatically. So who gives a fuck?

### Message 18

On keeping Hybrid Computer Use as a second driver:

> Basically, what I'm saying is based on what you have presented to me as of right now, the paper does not validate and does not reproduce. And so, based on the current results, I would say we are throwing out HCU and just doing core. It's not core first and HCU second, it's core only because HCU makes no sense. So that's you, and I don't know how, in what universe you saw those results and you thought that we should keep HCU. What is the fundamental? Why would we ever, right? Use HCU. HCU was first because it was supposed to be significantly faster, significantly cheaper, even though it's more annoying to use. It has to be compiled by us and maintained by us. And even though it doesn't support background actions, right? So everything on HCU is worse, other than the fact that it's supposed to be faster and cheaper. If you cannot show that it is faster and cheaper, then we will nuke it, right? I still don't understand under what universe you've decided, yeah, let's keep HCU second. Like, then what's the point of keeping HCU?

"Core" and "ACU" are the dictation's spellings of Cua.

### Message 19

After the removal:

> then the question, is does clio using cua use properly the visual vs accesibiluity approaches? did we buyild adn thest the packaged included subagent type? since you complained about how big the system prompt was?

### Message 20

Asked whether to remove the two pieces built only for the removed driver before merging:

> Remove them first

