# Brief for a Claude on Windows: prove CLIO's plugin platform there

You have not seen this work, and you do not need to. CLIO is an agent for scientific work: a server
(clio-agent), an app for the browser and the desktop (gact-tui), and plugins (the marketplace). The
branch `plugin-platform` lets people and CLIO write plugins: tools, checks, and pages shown inside
the app. It was built on Linux. You run it on Windows 11 x64 and say what holds.

## Rules

- Use the scripted model, as the commands below do. **Never start CLIO without the settings of
  step 0.4**: a server without a model takes a signed-in account by itself and spends money.
- Use a folder and ports of your own. Never the person's CLIO: not `%APPDATA%\clio-agent`, not
  `%LOCALAPPDATA%\clio-agent`, not ports 17800, 8787 or 5173.
- CLIO Desktop keeps some state by app, in `%LOCALAPPDATA%\ai.iowarp.clio.desktop`, whatever folder it is
  installed in. If that folder exists, the person uses CLIO: run W12 in another Windows account or a virtual
  machine, or ask them first.
- Print no secret. Never open the files in `.ssh`; the proofs open one by themselves and say only
  whether they could.
- Do not turn the computer's network off, and do not change its proxy for all programs.
- **Report, do not repair.** Write down each failure with its log before you change anything. Fix only
  what is plainly about Windows (a wrong path, a signal that does not exist), on a branch of your own
  (`verify-windows`), one commit for each, and list it. Never loosen a check to make it pass.
- A thing you did not see is "not checked", never "pass".
- When you must look at the app's window and cannot, ask the person to click and send a picture.
- End what you started, by its id, and delete your folder at the end.

## 0. Prepare

You need PowerShell 7, Git for Windows, uv, Node.js 22.12 or later, pnpm 9.15.9, Rust (stable, MSVC),
Go 1.26, the GitHub CLI signed in to `iowarp`, and about 60 GB free. `openssl` and `bash` must be Git's:
`(Get-Command bash).Source` must not be `C:\Windows\System32\bash.exe`, which is WSL. Git's are in
`C:\Program Files\Git\bin` and `...\usr\bin`; put them first on `Path`.

**0.1 The folder.** Keep it short, on a drive with space, outside `%TEMP%`.

```powershell
$W = 'D:\cb'
New-Item -ItemType Directory -Force $W, $W\home, $W\tmp, $W\out, $W\dl | Out-Null
$env:TEMP = $env:TMP = $env:TMPDIR = "$W\tmp"
```

**0.2 The three branches.** The marketplace is a submodule of clio-agent.

```powershell
git clone --branch plugin-platform https://github.com/iowarp/clio-agent.git $W\agent
git -C $W\agent submodule update --init --recursive
git clone --branch plugin-platform https://github.com/iowarp/gact-tui.git $W\app
$AGENT = "$W\agent"; $APP = "$W\app"
git -C $AGENT rev-parse HEAD; git -C $APP rev-parse HEAD; git -C $AGENT submodule status
git ls-remote https://github.com/iowarp/clio-agent-marketplace.git refs/heads/plugin-platform
git -C $AGENT log --oneline -40; git -C $APP log --oneline -40
```

Write the three commits in your report. If the marketplace branch is ahead of the submodule, say so and
go on with the submodule. The logs must have the changes for: an open view that takes a plugin's new
version (R2), each plugin server limited to its own data folder (K2), one export path (E1), the default
plugins' packages in the desktop bundle (DB). If one is missing, stop and ask: its cases would fail.

**0.3 Install from source.**

```powershell
Set-Location $AGENT
uv sync --frozen --managed-python --python 3.14 --extra dev --extra claude-code --extra copilot
$PY = "$AGENT\.venv\Scripts\python.exe"
$env:Path = (Split-Path (& $PY -m clio_agent.runtime.ripgrep)) + ';' + $env:Path
gh workflow run document-helper.yml --repo iowarp/clio-agent --ref plugin-platform
gh run list --repo iowarp/clio-agent --workflow document-helper.yml --branch plugin-platform --limit 1
# when it is done, with its number:
gh run download <number> --repo iowarp/clio-agent --name document-helper --dir tools\document-helper\dist
Set-Location $APP
pnpm install --frozen-lockfile
pnpm build
```

`--managed-python` matters: Windows' own fence (MXC) refuses the Python of the Microsoft Store.

**0.4 The settings, in every window you use.**

```powershell
Get-ChildItem Env:CLIO_*, Env:GACT_* | Remove-Item
$env:CLIO_AGENT_HOME = "$W\home"
$env:CLIO_SECRET_STORE = 'memory'
$env:CLIO_LM_PROVIDER = 'lm_studio'
$env:CLIO_LM_API_BASE = 'http://127.0.0.1:18899/v1'
$env:CLIO_LM_MODEL = 'clio-scripted'
```

The scripted model answers "Ready." to everything but one request, which W12 uses. Save this as
`$W\model.json`:

```json
{"rules": [
  {"when": {"user": "build the bracket", "step": 0},
   "reply": {"calls": [{"name": "search_tools", "arguments": {"query": "select:cad_build"}}]}},
  {"when": {"user": "build the bracket", "after_tool": "search_tools"},
   "reply": {"calls": [{"name": "cad_build", "arguments": {"path": "bracket.py"}}]}},
  {"when": {"user": "build the bracket"}, "reply": {"text": "That is all."}}
], "default": {"text": "Ready."}}
```

and run it in a window that stays open:
`& $PY $AGENT\scripts\scripted_model_server.py --script $W\model.json --port 18899`.

**0.5 The fence.**

```powershell
Set-Location $AGENT
uv run --no-sync clio-agent sandbox setup --json --yes | Tee-Object $W\out\0-setup.json
uv run --no-sync clio-agent sandbox status --json | Tee-Object $W\out\0-status.json
```

It may ask for an administrator once. `active` must be true and `mechanism` `codex`. Look at
`details.codex.implementation`: `mxc` (new Windows) or `elevated` (restricted accounts). With `elevated`,
`details.codex_net.firewalled` is true, `reason` is `codex_windows_names_open` and `details.net_enforcement` is
`env-cooperative`: a command cannot connect past CLIO's proxy, but it can look names up, which can carry data out. Setup
says what it adds to the computer before it asks. No setting
chooses it; CLIO takes `mxc` where Windows has it. If the person has a second Windows computer where the
other one comes out, run 0 and W1 to W3 there too. Otherwise write that it was not checked.

Every test below runs from `$AGENT` unless it says otherwise. `| Tee-Object $W\out\<case>.log` keeps its
output. The journeys start servers of their own, so the settings of 0.4 do not disturb them.

## W1. What a fenced process may read and write

```powershell
& $PY -m clio_agent.runtime.sandbox_conformance --confined | Tee-Object $W\out\W1.json
& $PY -B scripts/run_tests.py tests/test_runtime/test_read_profiles.py tests/test_runtime/test_sandbox_conformance.py tests/test_gact/test_hook_commands_fence.py -q -rs
& $PY -m pytest e2e/test_fence.py -p no:cacheprovider -q -rs
```

**Pass:** the first ends with exit code 0 and `"ok": true`. Under `fences`, `leaked`, `lost` and `failure`
are empty, `read_rule` is `enforced`, and `own_plugin`, `own_environment`, `own_data` say `read`. Under
`writes`, `leaked`, `asked` and `lost` are empty. `no_way_around_proxy` is true, and under `network` `leaked`,
`open` and `lost` are empty, and `another_childs_proxy` says it was refused. `absent` lists each kind of
your own sign-ins (`sign_in_ssh`, `sign_in_browser`, ...) you have no file of: nothing was tried there.
In the tests the `codex` cases pass and the `landlock` cases skip.

**If it fails:** `leaked` is a security defect; stop and report it with the whole JSON. `lost` means the
closed outer folder wins over the open inner one: look at `icacls <inner folder>`. With `elevated` it must have
`CodexSandboxOffline` and `CodexSandboxOnline` with `(OI)(CI)(RX)`, not marked `(I)`: CLIO adds them before the
process starts (`src/clio_agent/runtime/windows_read_access.py`). If they are there and the read still fails, send
the whole list. With `mxc`, look at `_with_reads` in `src/clio_agent/runtime/sandbox_codex_profile.py`. No `.read-proof-*` or `.write-proof-*` folder may
stay under `$W\home`.

**Look also:** run `icacls` on `$W\tmp\<a project>\.clio-agent\shared\plugins` before and after a command
of the agent ran there. You must still be able to change that folder yourself.

**With `elevated`, look at one more thing.** A plugin's worker, servers and hook commands run in containers of their
own: `containers`, `programs` and the rows `plugin_worker`, `plugin_server` and `plugin_hook` of the sweep say so. The
agent's commands, and what a plugin starts with Git, a `.cmd` file or Windows PowerShell, run under two accounts, where what is
opened to one can be read by another that runs at that time. After two plugins ran, write down what `icacls` says
of their folders in `$W\home\data\pe` and `$W\home\config\plugins\data`. Then look at `icacls` of the person's
`.ssh` for a `(DENY)` entry: say whether it stays after CLIO stopped. It is for the sandbox's accounts alone; your own
`ssh` must work as before.

The sweep waits until Codex's setup has opened the person's folders to its accounts, which goes on after the setup
ended (`setup_settled`). `programs.mcp_server` says whether a server on FastMCP starts in a container.

Setup writes each access entry CLIO makes outside its own folders under `entries` in
`config\sandbox\codex-windows-provisioned.json`. Keep that list for W12: after an uninstall `icacls` of those folders
must show neither `CodexSandbox*` nor an `S-1-15-3-1024-` entry of CLIO's.

## W2. Stored sign-ins, and each plugin's own data (K2)

```powershell
& $PY -m pytest e2e/test_plugin_sign_ins.py -p no:cacheprovider -q -rs
```

**Pass:** all pass. The plugin's server is Python, so with `elevated` it runs in a container and no command of the
agent reads its sign-in; so does the one that starts with `npx`. A server whose program does not work in one (a `.cmd`
file, for example) shares its sign-in with the agent's commands while it runs, and its card says so before you accept. Then read the table "Sign-ins in plain files" in `docs/PERMISSIONS.md` and check that
its rows and this test agree on three things: a plugin's server reads and writes its own folder in
`plugins\data` and no other plugin's; a `credentials.json` that appears there, or in `services`, **after** a
process started is closed to that process; and no command of the agent can read the GitHub token, while `gh` works.

**W2a. A connector's key, and what a program showed once (`elevated` only).**

```powershell
& $PY -m pytest e2e/test_offer_outside_sandbox.py e2e/test_plugin_programs.py -p no:cacheprovider -q -rs
```

**Pass:** all pass. A connector whose program is a `.cmd` file asks before it is given its key, and does not start before
the yes. A Node server that gives a child process pipes answers its first call, from its container.

`icacls $W\home\config\storage-auth` must name only you, the system and administrators. With `elevated` a folder in its
`plugins` also names an `S-1-15-3-1024-` entry, the key of that server's container. It names `CodexSandbox*` only while
a server runs whose card says that it shares its sign-in, and not after it ended.

**W2b. GitHub without the token (K3).** The journey above has the agent use GitHub with the token CLIO was started
with: a stand-in GitHub on this computer, the real `gh` and `git`, and nothing of yours. Four things only Windows shows.
Do them with `mxc` and with `elevated`, in the agent's shell of a CLIO whose GitHub link is a test account's:

1. `gh api user` works. `gh` talks to a Unix socket that `src/clio_agent/runtime/net_github.py` makes through Winsock,
   inside the container. If it says `github_forwarder_unavailable`, write down the Windows error: 10013 means the
   container refuses such a socket, "too long" means its `TEMP` is deeper than 80 characters.
2. `git clone`, `git push` and `gh repo clone` of a private repository of that account work, with Git for Windows as it
   is installed, and once more after `git config --global http.sslBackend schannel` in a home folder of your own.
3. `gh auth token`, `gh auth git-credential get`, `git credential fill` and `Get-ChildItem Env:` show no token but
   `...ClioAddsTheTokenOutsideTheSandbox`. `Get-Content "$env:APPDATA\GitHub CLI\hosts.yml"` is refused.
4. `git push` to a repository that only your own Git sign-in (Git Credential Manager) reaches stops with
   `github_own_git_sign_in_asks`, CLIO asks "Allow reading your Git sign-ins for other hosts (~\.git-credentials)?", and
   after your yes the push works, with no window of Git's.

`icacls` of `$W\home\config\storage-auth\github-tls` names you, the system and administrators, and never the
`CodexSandbox*` accounts. Unlink the test account at the end.

**W2c. Your own keys and sign-ins are asked about (K4).** The list is `src/clio_agent/runtime/sign_ins.py`; W1 proves it
on your own files without printing one. Do this with `mxc` and with `elevated`, with a home folder made for the test
(`$env:USERPROFILE = "$W\person"`) that holds a `.netrc`, a `_netrc`, a `.ssh` with a new key, and no sign-in of yours:

1. `git push` to a host of yours whose sign-in is in `_netrc` fails, the agent names the file, CLIO asks "Allow reading
   your saved sign-ins for other hosts (~\_netrc)?", and after a yes for the conversation the same push works. A new
   conversation asks again.
2. The same over ssh, for `~\.ssh`, with Git for Windows' ssh and with System32's. `~\.ssh\config` and `known_hosts` are
   readable before the yes: `Get-Content` shows them, and the key is refused.
3. With `elevated`, after the yes of 1 ended with its conversation: `icacls` of `_netrc` must not keep an entry that
   opens it to `CodexSandboxOffline` or `CodexSandboxOnline`. Only this computer shows that.
4. While a server that names `${CLIO_SSH_AGENT}` runs (relay), say whether a command of the agent can read the key of
   `.ssh`: it must not, with `mxc` or with `elevated`, where the server is in a container.
5. `Microsoft\Crypto`, `Protect` and `SystemCertificates` in `%APPDATA%` are on the list. With `mxc` the child is your
   own account, so check that `Invoke-WebRequest https://example.org`, `curl.exe`, Git with `schannel` and Python still
   verify certificates with them closed. If one fails, say which folder it needs.
6. A plugin with an MCP server of its own, and a plugin's tool: neither reads `_netrc` after the yes of 1 with `mxc`.

## W3. A plugin's code in its own process

```powershell
& $PY -B scripts/run_tests.py tests/test_gact/test_plugin_worker.py -q -rs
& $PY -m pytest e2e/test_plugin_security.py e2e/test_plugin_host.py e2e/test_plugin_command.py -p no:cacheprovider -q -rs
& $PY scripts/measure_plugin_worker.py | Tee-Object $W\out\W3-times.json
```

A plugin's card must not say that it runs with your own access, with `mxc` or `elevated`. With `elevated`, the card of a
plugin whose server starts with a `.cmd` file says that this part runs in the same sandbox as the agent's commands.

With `elevated`, convert a Word file, a workbook and a deck (open each in the app). The documents helper runs in a
container there, and no check in CI does this on Windows: if one fails, send the log line with `document helper`.

**The process tree, by hand.** Start `& $PY -m pytest e2e/test_plugin_security.py -p no:cacheprovider -q` and
meanwhile, in another window:

```powershell
Get-CimInstance Win32_Process | Where-Object CommandLine -match 'worker_main' |
  Select-Object ProcessId, ParentProcessId, CommandLine
```

Note the worker and its server (follow `ParentProcessId` up to `clio_agent.ui.cli serve`). End the server
alone: `Stop-Process -Id <server> -Force`. **Pass:** within ten seconds no `worker_main` is left. The test then
fails, which is right. Read the times too: the first call, a later call, the memory.

## W4. A plugin's Python packages

```powershell
& $PY -B scripts/run_tests.py tests/test_plugins/test_plugin_environments.py -q -rs
```

**Pass:** all pass. The real packages (HDF5, CadQuery with 472 MB) are installed in W6. Afterwards look in
`$W\stack\home\data\pe`: one folder for each plugin, no `.staging-*`, no path error in the log.

## W5. The server's journeys

First the older release, for the update journey:

```powershell
git -C $AGENT worktree add --detach $W\old v0.9.7.8
uv export --frozen --no-hashes --no-emit-project --project $W\old -o $W\old-req.txt | Out-Null
uv venv --python 3.14 $W\old-venv
uv pip install --python $W\old-venv\Scripts\python.exe -r $W\old-req.txt clio-agent==0.9.7.8
$env:CLIO_E2E_OLD_PYTHON = "$W\old-venv\Scripts\python.exe"; $env:CLIO_E2E_OLD_VERSION = '0.9.7.8'
```

Then one file at a time: together they fill a disk.

```powershell
foreach ($t in 'store_upgrade','builder','plugin_in_conversation','hooks','unattended_trust','script_sandbox','document_preview','restart') {
  & $PY -m pytest "e2e/test_$t.py" -p no:cacheprovider -q -rs --basetemp=$W\t *>&1 | Tee-Object "$W\out\W5-$t.log"
  Remove-Item -Recurse -Force $W\t -ErrorAction SilentlyContinue
}
```

**Pass:** all pass; list each skip with its reason. A journey that only ran out of time: run it once more
alone, and report both.

## W6. The app's journeys, in Chromium

```powershell
Set-Location $APP
$env:PLAYWRIGHT_BROWSERS_PATH = "$W\browsers"
pnpm --dir web exec playwright install chromium
$env:CLIO_AGENT_CHECKOUT = $AGENT; $env:REAL_STACK_DIR = "$W\stack"; $env:REAL_STACK_PYTHON = $PY
pnpm --dir web exec playwright test --project=chromium *>&1 | Tee-Object $W\out\W6.log
```

`real-stack.mjs` empties `$W\stack` and starts CLIO and a scripted model there, on ports 18870 to 18872
and 19410. What each file covers:

| File | What a person does |
| --- | --- |
| `journey-open-with` | A new conversation shows its plugins' tabs before its first message; a viewer is chosen |
| `journey-view-save` | An edit is saved from a page, a file changed meanwhile, closing with unsaved edits asks |
| `journey-plugin-card`, `journey-plugin-view` | A plugin is accepted; **R2:** after a change is accepted, the open view shows the new page with nobody reopening it |
| `journey-workbench`, `journey-science-log` | **E1:** an export keeps the plugins' pages; a study reads with scripts off |
| `journey-hdf5`, `journey-cad`, `journey-cad-build` | Plugins with Python packages of their own |
| `journey-voice-tab` | A page that talks and listens |

**Pass:** all pass. For R2 and E1 look into the files for the step: if there is none, do it by hand in W9.
After a run end what is left: read `$W\stack\runtime\clio-runtime.pid` and stop that process if it is
`clio_run`.

## W7. A hostile page in the desktop app (WebView2)

A page that belongs to a plugin tries every way out of its frame; listeners on this computer record what
got through.

```powershell
Set-Location $APP
pnpm --filter @clio/desktop tauri:build:debug
cargo install tauri-driver --locked --root $W\cargo
# In a window that stays open, with the settings of W6:
node web/e2e/real-stack.mjs      # wait for "real-stack: ready"
```

Download the `msedgedriver.exe` whose version is that of WebView2
(`Get-ItemPropertyValue 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}' pv`)
to `$W\dl`. Then:

```powershell
$env:TAURI_E2E = '1'; $env:TAURI_DRIVER = "$W\cargo\bin\tauri-driver.exe"
$env:TAURI_NATIVE_DRIVER = "$W\dl\msedgedriver.exe"
$env:CLIO_DESKTOP_BACKEND_URL = $env:GACT_URL = 'http://127.0.0.1:18870'
$env:CLIO_RUNTIME_STATE_DIR = "$W\stack\runtime"
pnpm --filter @clio/desktop test:containment *>&1 | Tee-Object $W\out\W7.log
```

`GACT_URL` is the variable this build of the app reads; without it the app looks for a CLIO on port 17800.

Read the line that starts with `# {"engine"`:

- `worked` has all ten names. If it is empty the app did not use the test's proxy and nothing was proven.
- `requests` and `refused` are empty. **Anything in `requests` is a hole: stop and report it at once.**
- `connections` decides the level. Empty: WebView2 is `contained`. Not empty: `requests_only`, which is
  allowed and is what CLIO tells people today; report the names.

**The control.** `node web/e2e/view-containment-by-hand.mjs --engine webview2 --version <version> --without-policy`
serves the page without its limits. Paste the script it prints into the console of the debug app (F12) and
click once in the app. The app must use the printed proxy: start it with
`$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = '--proxy-server=http://127.0.0.1:<port> --proxy-bypass-list=127.0.0.1;localhost;tauri.localhost --ignore-certificate-errors'`.
`requests` must now be long. If it is short, the first run proves nothing.

If the engine is contained, propose the row `EngineName.webview2: (<version>,)` for `PROVEN` in
`src/clio_agent/gact/views/containment.py`, with the run that proves it.

## W8. Sound, live connections, the microphone, the camera

Keep the stack of W7 running. Save this as `$W\setup.py`; it adds a plugin with a talking tab and one with
tables, through the server's own addresses:

```python
import json, os, pathlib, sys, urllib.request
A, fx = "http://127.0.0.1:18870", pathlib.Path(sys.argv[1]) / "tests/fixtures/view_plugin"
root = pathlib.Path(sys.argv[2]); root.mkdir(parents=True, exist_ok=True)
web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
KEY = os.environ.get("CLIO_GACT_BEARER_TOKEN", "real-stack-access-key")  # the server's access key: the test stack's
def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    ask = urllib.request.Request(A + path, data, {"content-type": "application/json", "authorization": f"Bearer {KEY}"}, method=method)
    text = web.open(ask, timeout=180).read()
    return json.loads(text) if text else None
for name in ("talking-tab", "sample-bench"):
    market = call("POST", "/v1/plugins/marketplaces", {"source": str(fx / name)})["marketplace"]
    call("POST", f"/v1/plugins/marketplaces/{market}/trust", {})
(root / "run.cells").write_text("depth,site\n1,Dune\n2,Terrace\n", "utf-8")
space = call("POST", "/v1/workspaces", {"name": "By hand", "root_path": str(root), "metadata": {}})["id"]
call("PUT", f"/v1/workspaces/{space}/views/viewers/choice", {"file_type": ".cells", "viewer": "sample-bench/cells"})
talk = call("POST", "/v1/sessions", {"workspace_id": space, "title": "Voice"})["id"]
call("PATCH", f"/v1/sessions/{talk}/agent", {"add": ["talking-tab", "sample-bench"]})
print("My plugins:", call("GET", "/v1/plugins/mine")["folders"]["personal"])
```

`& $PY $W\setup.py $AGENT $W\work`, then start `$APP\desktop\src-tauri\target\debug\clio-desktop.exe` from the
window of W7 (without the proxy arguments) and open the conversation "Voice", tab "Voice".

| Look at | Pass |
| --- | --- |
| "Sound" | A short tone after your first click in the app; it says `played` |
| "Live connection" | `open` |
| "Hear me" | WebView2 or Windows asks for the microphone, and the question names CLIO. After yes, `hears you` when you speak. After no, `NotAllowedError`, and the app goes on |
| The camera | In the console (F12): `navigator.mediaDevices.getUserMedia({video:true}).then(s=>s.getTracks().map(t=>(t.stop(),t.label)))`. It asks, and gives a name or `NotAllowedError` |

Write down what the question looks like: CLIO gives WebView2 no handler for it, so its own prompt is
expected. Do W8 once more in the installed app of W12, where the question may differ.

## W9. By hand in the desktop app

Same app, same conversation. Take a picture of each.

1. **Save.** Open `run.cells` from Files, change a number, press "Save the table", then Save. `run.cells` on
   disk has it, and a file open in Excel or an editor at the same time does not lose either version.
2. **Unsaved edits (R2).** Change a number and do not save. Close the tab; then go to another conversation;
   then choose another viewer with "Open with". Each asks first, and "Keep editing" keeps the number.
3. **A new conversation.** Copy `$AGENT\tests\fixtures\view_plugin\track-book` into the folder that
   `setup.py` printed. A card asks about it (Plugins, or the next message). Accept. "New conversation" shows
   the tab "Track book" before you write anything.
4. **A new version in an open view (R2).** With "Track book" open, change `<h1>Track book</h1>` in the copy's
   `views\book.html`. Accept the change on its card. The open tab shows the new heading by itself, with one line
   that it was updated. Then undo the change on the Plugins page: the old heading comes back. Turn the plugin off:
   the open tab says so and does not go on with the old page.
5. **Export (E1).** Export the conversation as HTML and open it in Edge. The plugins' pages are there and say that
   they are a saved copy. With JavaScript off (`edge://settings/content/javascript`) the text still reads. In the JSON export, a plugin's records are under its name.

## W10. Documents

```powershell
Set-Location $AGENT
& $PY -B scripts/run_tests.py tests/test_runtime/test_document_helper.py tests/test_runtime/test_document_fonts.py tests/test_runtime/test_document_fidelity.py tests/test_runtime/test_document_recalculation.py -q -rs
& $PY scripts/check_no_libreoffice.py
New-Item -ItemType Directory -Force $W\doc | Out-Null
& $PY scripts/qualification/document_runtime/verify_install.py $W\doc | Tee-Object $W\out\W10.log
```

**Pass:** the only skips name `CLIO_DOCUMENTS_CORPUS`. In the last one each `render of` line says
`document-helper` with `reads_limited` true, and `network_closed` true with `mxc` (false with `elevated`). Then copy one `.docx`, one `.pptx` and one
`.xlsx` of `tests\fixtures\documents\corpus` to `$W\work` and open each in the app: its pages appear, with
letters of the right width beside the `.pdf` of the same name.

## W11. Certificates

```powershell
& $PY -B scripts/run_tests.py tests/test_gact/test_certificates.py -q -rs
uv run --no-sync clio-agent doctor --json | Set-Content $W\out\W11-doctor.json
$env:SSL_CERT_FILE = "$W\none.pem"; uv run --no-sync clio-agent doctor --json | Set-Content $W\out\W11-wrong.json
Remove-Item Env:SSL_CERT_FILE
```

**Pass:** the test passes. The row `certificates` is `ready` and names Windows; in the second file it is
`misconfigured` and names the variable and the path. If this network signs the web with a certificate of
its own (a company's), say so, and whether a web search in CLIO works there without any variable.

## W12. The desktop app: install, no network, update, uninstall

**12.1 Get the setup.** The workflow "Linux and Windows packaged startup" keeps one for seven days, with the
runtime archive it installs. If the last run on the branch is of the commit you test, take it, and put
the two files where the steps below look for them:

```powershell
gh run download <number> --repo iowarp/clio-agent --name development-desktop-windows-latest --dir $W\ci
New-Item -ItemType Directory -Force "$AGENT\external\gact-tui\desktop\src-tauri\target\release\bundle\nsis" | Out-Null
Get-ChildItem $W\ci -Recurse -Filter *.exe | Move-Item -Destination "$AGENT\external\gact-tui\desktop\src-tauri\target\release\bundle\nsis"
Get-ChildItem $W\ci -Recurse -Filter *.tar.zst | Move-Item -Destination $W\dl
```

Then set `$TAURI` as in the first line below and go to 12.2. Otherwise build one:

```powershell
$TAURI = "$AGENT\external\gact-tui\desktop\src-tauri"
Set-Location $AGENT
$env:CLIO_CODEX_RELEASE_TOKEN = (gh auth token)      # do not print it
pwsh -File install\build-gact-runtime.ps1 -Out $TAURI\gact-runtime -Source $AGENT
Remove-Item Env:CLIO_CODEX_RELEASE_TOKEN
pwsh -File install\pack-gact-runtime.ps1 -AssetName gact-runtime-local-windows-x64.tar.zst
Move-Item $TAURI\gact-runtime.tar.zst $W\dl\gact-runtime-local-windows-x64.tar.zst
Copy-Item -Recurse -Force branding\clio\icons\* $TAURI\icons
Copy-Item -Recurse -Force branding\clio\installer $TAURI
$root = "$AGENT\branding"
[IO.File]::WriteAllText("$AGENT\external\gact-tui\brand.config.local.json", (@{profile='clio'; brandingRoot=$root} | ConvertTo-Json))
[IO.File]::WriteAllText("$W\dev.json", '{"version":"0.9.7-dev.local","bundle":{"createUpdaterArtifacts":false}}')
Set-Location $AGENT\external\gact-tui
pnpm install --frozen-lockfile
bash desktop/scripts/fetch-sidecar.sh x86_64-pc-windows-msvc
pnpm --filter @clio/desktop run gen-brand-backend
pnpm --filter @clio/desktop tauri build --bundles nsis --config $TAURI\tauri.bundled.conf.json --config $TAURI\tauri.bundled.windows-pack.conf.json --config $W\dev.json
```

The first script must end with "portable runtime ready". Note the size of the setup and of the archive in
`$W\dl`, and what they were in v0.9.7.8: 55 MB, and 447 MB with 140 MB more for LibreOffice.

**12.2 A fresh install and its first chat.**

```powershell
Set-Location $AGENT
$setup = (Get-ChildItem $TAURI\target\release\bundle\nsis\*.exe).FullName
$env:CLIO_INSTALL_DOWNLOADS = "$W\dl"
$p = Start-Process $setup '/S', "/D=$W\inst" -PassThru; $p.WaitForExit(600000)
$smoke = 'run','--no-project','--python','3.14','--with','psutil','scripts/smoke_desktop_package.py',"$W\inst\clio-desktop.exe",'--boot-log',"$env:LOCALAPPDATA\ai.iowarp.clio.desktop\logs\backend-boot.log",'--agent-home',"$W\inst\data\clio-agent",'--timeout','600'
uv @smoke --evidence-dir $W\out\W12-first
```

**Pass:** it ends with exit code 0. `_document_helper\document-helper.mjs` is under
`$W\inst\data\bundled-runtime\gact-runtime`; nothing named `document-office` is under `$W\inst\data`; no
`soffice` ran; no log names `documentfoundation.org`.

**12.3 No network (DB).** An HDF5 file must open in the installed app the first time, with nothing
downloaded. Give the app a proxy that does not exist, in this window alone:

```powershell
$env:HTTP_PROXY = $env:HTTPS_PROXY = $env:ALL_PROXY = 'http://127.0.0.1:9'; $env:NO_PROXY = '127.0.0.1,localhost'
$env:CLIO_AGENT_HOME = "$W\offline"; $env:CLIO_RUNTIME_STATE_DIR = "$W\offline-run"
$env:CLIO_CORE_PORT = '19610'; $env:CLIO_GACT_URL = 'http://127.0.0.1:9'   # attach to no other CLIO
Copy-Item $APP\web\e2e\fixtures\hdf5\*.h5 $W\work
& $W\inst\clio-desktop.exe
```

Add `$W\work` as a workspace and open `run.h5` from Files. **Pass:** the tree and a plot appear; the folder
`$W\offline` has no download that finished; the log has no request that got out. Then copy
`$APP\web\e2e\fixtures\cad\bracket.py` there, add the CAD plugin to a conversation and write "build the bracket". That
needs CadQuery, which the bundle does not carry: the answer of the tool says in words what is missing and that it needs
the network once, and nothing hangs. Quit the app from its menu and
remove the variables (`Remove-Item Env:HTTP_PROXY, Env:HTTPS_PROXY, Env:ALL_PROXY, Env:NO_PROXY`). If the person is
there, repeat the first step with the network really off.

**12.4 The update from 0.9.7.8.** Get the released setup with
`gh release download v0.9.7.8 --repo iowarp/clio-agent --pattern 'CLIO.Desktop_0.9.7.8_x64-setup-bundled.exe' --dir $W\rel`.
Remove `CLIO_INSTALL_DOWNLOADS` and `CLIO_AGENT_HOME`, so that both setups use their own places. Install it with
`/S /D=$W\inst2`, start it with the `CLIO_LM_*` settings of 0.4, make a conversation, open a Word file, and wait
until `$W\inst2\data\clio-agent\cache\document-office` is there. Quit. Set `CLIO_INSTALL_DOWNLOADS` again and install your
setup over it with the same `/D`. Then once more with the app open.

**Pass:** the conversation and its files are there, and the Word file opens. After the first chat or five idle
minutes, `document-office`, `document-office-profiles`, `lo` and `office-fontconfig` are gone from that cache; a file in
use may stay until the next start. No `soffice` process outlives the update. A plugin of your own from before is under
My plugins and works.

**12.5 A source install.**

```powershell
$env:CLIO_PREFIX = "$W\src-inst"; $env:CLIO_BIN_DIR = "$W\src-bin"; $env:CLIO_AGENT_HOME = "$W\src-home"
pwsh -File $AGENT\install\install.ps1 -Source -Ref plugin-platform -SkipLongPaths
```

**Pass:** it ends without an error and warns that the documents helper is not built, with the two commands.
Run it again: nothing is downloaded twice. Then, in the same window:

```powershell
foreach ($n in 'document-office','lo','office-fontconfig','keep') { New-Item -ItemType Directory -Force $W\src-home\cache\$n | Out-Null }
$env:CLIO_PORT = '18795'; & $W\src-bin\clio.ps1 uninstall -Yes; Remove-Item Env:CLIO_PORT
Get-ChildItem $W\src-home\cache
Remove-Item Env:CLIO_PREFIX, Env:CLIO_BIN_DIR; $env:CLIO_AGENT_HOME = "$W\home"
```

**Never run the uninstaller without these variables.** Without `CLIO_PREFIX`, `CLIO_AGENT_HOME` and `CLIO_BIN_DIR` it
removes the person's own CLIO; `CLIO_PORT` keeps it from looking at the server on port 17800. **Pass:** the three old names
are gone, `keep` stays, and no process of yours is left.

**12.6 The scripts themselves.**

```powershell
uv run --no-project --python 3.14 --with pytest pytest -q -c install/tests/pytest.ini install/tests
powershell.exe -NoProfile -Command "foreach (`$f in 'install','uninstall','prepare-tools','build-gact-runtime') { [void][ScriptBlock]::Create((Get-Content -Raw install\`$f.ps1)); `$f }"
```

**Pass:** the tests pass and Windows PowerShell 5.1 prints the four names with no error.

Remove both desktop installs with their own `uninstall.exe /S`, only in `$W`.

## W13. The list of files the installer reads ahead

```powershell
Set-Location $AGENT                       # the settings of 0.4, the scripted model running
& $PY scripts/record_server_imports.py --home $W\imports --port 18790
git diff --stat src/clio_agent/runtime/server_imports.txt
```

It prints `<n> entries`. The old list has 5,311: CLIO's own modules in it are of 1 January, recorded on Linux,
and the libraries (`.pyd`, `.dll`, every package that is not CLIO's) are older. Science log and HDF5 left the
server, so some must go; a list that lost a third would be wrong. Nothing in CI checks this file. Commit the file on `verify-windows`: this one change is asked for.

## Hand back

1. A table: case, pass / fail / not checked, the number that shows it (tests passed, exit code), the log's name.
2. Windows' version and build, `implementation`, Codex's version (both in `0-status.json`), WebView2's version, the
   three commits.
3. The JSON of W1 and the `# {"engine"` line of W7, whole. The times of W3. The sizes of 12.1.
4. For each failure: what you did, what you saw, the first error in the log, and what you think the cause is.
5. Your branch `verify-windows` with each commit and why, and what is still not checked.
6. `$W\out` as one zip. Look through it for tokens first.

Then: no process of yours is left (`Get-CimInstance Win32_Process | Where-Object CommandLine -match 'D:\\cb'`),
`git -C $AGENT worktree remove $W\old`, delete `$W`.
