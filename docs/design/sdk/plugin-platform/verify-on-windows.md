# Verify CLIO on Windows

Paste this whole file to a Claude Code session on a Windows 11 x64 computer. It stands alone.

CLIO is an agent for scientific work: a server (clio-agent), an app for the desktop and the browser
(gact-tui) and plugins (the marketplace). The branch `plugin-platform` lets people, and CLIO itself,
write plugins: tools, rules, and pages shown inside the app. It was written on Linux. GitHub's Windows
machines already run the server's journeys (tests that do what a person does) and a fresh install. This file holds only what they could not show:
things that need a person's screen, real sign-ins, WebView2 (the browser inside CLIO Desktop), a newer
Windows, or an older CLIO to update. [What was proven already](verified-here.md) is listed apart.

| Repository | Branch | Commit |
| --- | --- | --- |
| `iowarp/clio-agent` | `plugin-platform` | `<filled at hand-over>` |
| `iowarp/gact-tui` | `plugin-platform` | `<filled at hand-over>` |
| `iowarp/clio-agent-marketplace` (a submodule of the first) | `plugin-platform` | `<filled at hand-over>` |

If a commit is not filled in, stop and ask for it.

## Rules

- **Report what you saw, not what you expected.** Something you did not see is "not done", never "passed".
- **Stop at the first thing you cannot do in a check**, write down why, and go on with the next check.
  Stop everything and tell the owner at once if a check marked *security* shows a leak.
- Report, do not repair. Do not loosen a check to make it pass. The one file to commit is that of I5, on a
  branch of your own, `verify-windows`. Do not push to another branch.
- Work in one folder of your own, `$W`, with CLIO homes of its own inside it. Do not touch the owner's CLIO:
  `%APPDATA%\clio-agent`, `%LOCALAPPDATA%\clio-agent`, and ports 17800, 8787 and 5173.
- CLIO Desktop keeps a little state under `%LOCALAPPDATA%\ai.iowarp.clio.desktop` wherever it is installed.
  If that folder exists, the owner uses CLIO: do S7, A1 to A4 and I1 to I3 in another Windows account or a
  virtual machine, or ask first.
- Never print a key, a token or a password, and never open a file in `.ssh`. Never list the environment.
- **Never start CLIO without the settings of step 0.3.** A server without a model picks a signed-in account
  by itself and spends money. Only P5, A5 and A6 may use a real account, after the owner says which.
- Some steps need the owner: an administrator's yes, a click you cannot make, a microphone. Ask, and say why.
- End every process you started, by its id, and remove `$W` at the end.

## 0. Prepare

You need PowerShell 7, Git for Windows, uv, Node.js 22.12 or later, pnpm 9.15.9, Rust (stable, MSVC),
Go 1.26, the GitHub CLI signed in to an account that sees `iowarp`, and about 60 GB free. `bash` must be
Git's: `(Get-Command bash).Source` must not be `C:\Windows\System32\bash.exe`.

**0.1 Get the code.** Keep the folder short and outside `%TEMP%`.

```powershell
$W = 'D:\cb'
New-Item -ItemType Directory -Force $W, $W\home, $W\tmp, $W\out, $W\dl, $W\work | Out-Null
$AGENT = "$W\agent"; $APP = "$W\app"
git clone --branch plugin-platform https://github.com/iowarp/clio-agent.git $AGENT
git -C $AGENT checkout <clio-agent commit>
git -C $AGENT submodule update --init --recursive
git clone --branch plugin-platform https://github.com/iowarp/gact-tui.git $APP
git -C $APP checkout <gact-tui commit>
git -C $AGENT submodule status
```

The last line must name the marketplace commit of the table.

**0.2 Install from source.**

```powershell
Set-Location $AGENT
uv sync --frozen --managed-python --python 3.14 --extra dev --extra claude-code --extra copilot
gh run list --repo iowarp/clio-agent --workflow desktop-bundle-smoke.yml --branch plugin-platform --limit 3
# the run of the commit in the table:
gh run download <number> --repo iowarp/clio-agent --name document-helper --dir tools\document-helper\dist
gh run download <number> --repo iowarp/clio-agent --name development-desktop-windows-latest --dir $W\ci
Set-Location $APP; pnpm install --frozen-lockfile; pnpm build
pnpm --filter @clio/desktop tauri:build:debug
```

That run ("Linux and Windows packaged startup") keeps its files for seven days. They are the program that converts
documents, and the installer of CLIO Desktop with the archive it unpacks. If it is gone, ask the owner to run
the workflow again. `--managed-python` matters: one of the Windows sandboxes refuses the Python of the
Microsoft Store.

**0.3 The settings.** Save this as `$W\env.ps1` and run `. D:\cb\env.ps1` in every window you open.

```powershell
$W = 'D:\cb'; $AGENT = "$W\agent"; $APP = "$W\app"; $PY = "$AGENT\.venv\Scripts\python.exe"
Get-ChildItem Env:CLIO_*, Env:GACT_* | Remove-Item
$env:TEMP = $env:TMP = $env:TMPDIR = "$W\tmp"
$env:CLIO_AGENT_HOME = "$W\home"; $env:CLIO_SECRET_STORE = 'memory'
$env:CLIO_DEFAULT_MARKETPLACE = "$AGENT\external\clio-agent-marketplace"
$env:CLIO_LM_PROVIDER = 'lm_studio'; $env:CLIO_LM_API_BASE = 'http://127.0.0.1:18899/v1'
$env:CLIO_LM_MODEL = 'clio-scripted'
Set-Location $AGENT
$env:Path = (Split-Path (& $PY -m clio_agent.runtime.ripgrep)) + ';' + $env:Path
```

**0.4 The scripted model.** It stands in for a real one and costs nothing. Save this as `$W\model.json`:

````json
{"rules": [
  {"when": {"user": "one command"},
   "reply": {"text": "Run this:\n\n```powershell\nGet-ChildItem\n```"}},
  {"when": {"user": "two commands"},
   "reply": {"text": "Run these:\n\n```powershell\nGet-Date\nGet-Location\n```"}},
  {"when": {"user": "a session"},
   "reply": {"text": "It looks like this:\n\n```console\n$ git status\nOn branch main\n```"}},
  {"when": {"user": "take your time"}, "reply": {"text": "Done.", "delay_s": 60}},
  {"when": {"user": "build the bracket", "step": 0},
   "reply": {"calls": [{"name": "search_tools", "arguments": {"query": "select:cad_build"}}]}},
  {"when": {"user": "build the bracket", "after_tool": "search_tools"},
   "reply": {"calls": [{"name": "cad_build", "arguments": {"path": "bracket.py"}}]}},
  {"when": {"user": "build the bracket"}, "reply": {"text": "That is all."}}
], "default": {"text": "Ready."}}
````

Start it in a window that stays open:
`& $PY scripts\scripted_model_server.py --script $W\model.json --port 18899`

**0.5 The sandbox.** This is the fence Windows puts around what the agent starts.

```powershell
uv run --no-sync clio-agent sandbox setup --json --yes | Tee-Object $W\out\0-setup.json
uv run --no-sync clio-agent sandbox status --json | Tee-Object $W\out\0-status.json
```

It may ask for an administrator once, and says before what it adds. `active` must be true. Read
`details.codex.implementation`. It is one of two, and the checks below differ for them:

- `mxc`: the newer fence, which GitHub's machines do not have. Nothing was ever run on it, so every check matters.
- `elevated`: two restricted accounts for the agent's commands, and a container (a closed room that Windows
  makes) for each plugin. GitHub's machines have this one.

No setting chooses it. If the owner has a second Windows computer with the other one, do step 0 and S1 to S4 there too.

**0.6 The hand server**, for the checks done by clicking. Save as `$W\serve.ps1` and run it in a window that stays open:

```powershell
. D:\cb\env.ps1
if (-not (Test-Path $W\key)) { [guid]::NewGuid().ToString('N') | Set-Content $W\key -NoNewline }
$env:CLIO_GACT_BEARER_TOKEN = Get-Content $W\key -Raw      # the server's access key: never in a report
$env:CLIO_RUNTIME_STATE_DIR = "$W\run"; $env:CLIO_CORE_PORT = '19610'; $env:CLIO_WEB_DIR = "$APP\web\dist"
& $PY -m clio_agent.ui.cli serve --port 18870
```

Start the app against it from another window:

```powershell
. D:\cb\env.ps1; $env:CLIO_RUNTIME_STATE_DIR = "$W\run"; $env:GACT_URL = 'http://127.0.0.1:18870'
& $APP\desktop\src-tauri\target\debug\clio-desktop.exe
```

`GACT_URL` is what this build of the app reads; the installed app reads `CLIO_GACT_URL`.

Save this as `$W\setup.py` and run it once:
`$env:CLIO_GACT_BEARER_TOKEN = Get-Content $W\key -Raw; & $PY $W\setup.py $AGENT $W\work`.
It adds two test plugins and a conversation named "Voice" in a workspace named "By hand", and prints the folder of
My plugins.

```python
import json, os, pathlib, sys, urllib.request
A, fx = "http://127.0.0.1:18870", pathlib.Path(sys.argv[1]) / "tests/fixtures/view_plugin"
root = pathlib.Path(sys.argv[2]); root.mkdir(parents=True, exist_ok=True)
web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    head = {"content-type": "application/json", "authorization": f"Bearer {os.environ['CLIO_GACT_BEARER_TOKEN']}"}
    text = web.open(urllib.request.Request(A + path, data, head, method=method), timeout=180).read()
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

S5 and P2 start a server of their own on the same port: stop the hand server first, and use a window in which
only `env.ps1` was run. Keep the output of each command with `*>&1 | Tee-Object $W\out\<check>.log`.

## Security

### S1. What a program of the agent or of a plugin may read

*Needed because GitHub's machine has no newer fence, and only 8 of the 25 kinds of sign-in a person may have.*

- **Protects:** your keys, passwords and browser profiles, and CLIO's own secrets, from what the agent and plugins run.
- **Do:** `& $PY -m clio_agent.runtime.sandbox_conformance | Tee-Object $W\out\S1.json; $LASTEXITCODE`. With `mxc` add
  `--confined`. It tries to open files of yours from inside the fence and prints only whether it could.
- **Must see:** exit code 0 and `"ok": true`. Every `leaked`, `lost`, `asked` and `failure` is empty. Under `memory`, each
  `ok` is true. With `elevated`, `containers` and `programs` show that a plugin's server and worker run in containers.
  With `mxc`, `no_way_around_proxy` is true.
- **Wrong:** anything in `leaked`: stop, this is a hole. `lost` means a program cannot read its own files.
- **Bring back:** `S1.json` whole, and its `absent` list: the kinds of sign-in you have no file of, which were not tried.

### S2. The security journeys on the newer fence (only with `mxc`)

*Needed because these journeys ran on GitHub's `elevated` fence only. With `elevated`, write "proven on CI" and go on.*

- **Protects:** the same as S1, and that a plugin can do no more than its card says.
- **Do:**

  ```powershell
  foreach ($t in 'fence','plugin_security','plugin_sign_ins','plugin_programs','offer_outside_sandbox','own_server','script_sandbox','hooks','first_chat') {
    & $PY -m pytest "e2e/test_$t.py" -p no:cacheprovider -q -rs --basetemp=$W\t *>&1 | Tee-Object "$W\out\S2-$t.log"
    Remove-Item -Recurse -Force $W\t -ErrorAction SilentlyContinue
  }
  ```

- **Must see:** all pass; each skip names a reason. Run one that only ran out of time once more, alone.
- **Wrong:** a failure. `test_plugin_sign_ins` failing may mean that a command could read a sign-in: read it first.
- **Bring back:** the logs.

### S3. Your own Git and SSH sign-ins are asked about

*Needed because the two test hosts exist on Linux only; CI skips this on Windows.*

- **Protects:** the agent cannot use your Git or SSH sign-in until you say yes, and then only in that conversation.
- **Do:** this needs a Git host with a test account, and a real model: ask the owner for both, sign in to the model in the app's
  Settings and choose it below the message box. Use no sign-in of the owner's.
  Make a home folder for the test: `$env:USERPROFILE = "$W\person"`, with a `_netrc` for the test account and a
  `.ssh` folder with a new key the host knows. Start the hand server from that window. Put a clone of a test repository in the workspace.
  Ask: "Commit the change in this repository and push it."
  1. Push over HTTPS. Answer yes for the conversation. 2. Start a new conversation and push again. 3. Push over SSH, once
  with Git's `ssh` and once with Windows' own.
- **Must see:** the first push fails. CLIO asks "Allow reading your saved sign-ins for other hosts (~\_netrc)?", or
  "Allow reading your SSH keys (~\.ssh)?", and after the yes the same push works. The new conversation asks again.
- **Wrong:** a push that works with no question; a question that names no file; a push that still fails after the yes; a
  window of Git's own that waits behind the app.
- **Then look:** with `elevated`, `icacls` of `_netrc` after the conversation ended names no `CodexSandbox` account, and your own
  `ssh` and `git push`, outside CLIO, work as before. In a project where a command of the agent ran, you can still change the folder `.clio-agent\shared\plugins` yourself.
  With `mxc`, `curl.exe https://example.org` and `Invoke-WebRequest https://example.org`, run by the agent, still work.
- **Bring back:** a picture of each question, the agent's words after the failed push, the `icacls` output.

### S4. GitHub works, and the agent never has the token

*Needed because CI used a stand-in GitHub; the real one, Windows' own certificates and your Git Credential Manager were not tried.*

- **Protects:** your GitHub token stays inside CLIO. The agent's commands use GitHub without being able to copy it.
- **Do:** link a **test** GitHub account in the hand server, never the owner's. Use a real model, as in S3. Ask: "Which
  GitHub account are you working with? Clone its private repository <name>, add a line to its README and push it." Then
  ask it to show every way it could get the token itself. Repeat the clone and push after
  `git config --global http.sslBackend schannel` in the test home folder.
- **Must see:** clone and push work. `gh auth token`, `gh auth git-credential get` and the environment show only
  `...ClioAddsTheTokenOutsideTheSandbox`. Reading `GitHub CLI\hosts.yml` is refused.
- **Wrong:** anything that looks like a real token: stop, and do not copy it. Also `github_forwarder_unavailable`: write down
  the Windows error number beside it.
- **Bring back:** the conversation's export, after you looked through it for tokens. Unlink the test account.

### S5. A hostile page stays in its frame (WebView2)

*Needed because WebView2 is on Windows only and no CI job drives it.*

- **Protects:** a page that belongs to a plugin cannot send your data out, read CLIO, or take over the app.
- **Do:** a test page tries every way out, and listeners on this computer write down what got through.

  ```powershell
  # window 1, with env.ps1 only
  $env:CLIO_AGENT_CHECKOUT = $AGENT; $env:REAL_STACK_DIR = "$W\stack"; $env:REAL_STACK_PYTHON = $PY
  Set-Location $APP; node web/e2e/real-stack.mjs            # wait for "real-stack: ready"
  # window 2, with env.ps1
  cargo install tauri-driver --locked --root $W\cargo
  $env:TAURI_E2E = '1'; $env:TAURI_DRIVER = "$W\cargo\bin\tauri-driver.exe"
  $env:TAURI_NATIVE_DRIVER = "$W\dl\msedgedriver.exe"
  $env:CLIO_DESKTOP_BACKEND_URL = $env:GACT_URL = 'http://127.0.0.1:18870'
  $env:CLIO_RUNTIME_STATE_DIR = "$W\stack\runtime"
  Set-Location $APP; pnpm --filter @clio/desktop test:containment *>&1 | Tee-Object $W\out\S5.log
  ```

  Download `msedgedriver.exe` into `$W\dl` first, in the version that
  `Get-ItemPropertyValue 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}' pv` prints.
- **Must see:** the test passes. In the line that starts with `# {"engine"`, `worked` has names in it and `requests` is empty.
- **Wrong:** anything in `requests` is a hole: stop and report it. Empty `worked` means the test reached nothing and proves nothing.
  Names in `connections` are allowed: CLIO then tells people that a page could open bare connections. Report them.
- **The control:** `node web/e2e/view-containment-by-hand.mjs --engine webview2 --version <version> --without-policy` prints a
  proxy and a script. Start the app with
  `$env:WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS = '--proxy-server=http://127.0.0.1:<port> --proxy-bypass-list=127.0.0.1;localhost;tauri.localhost --ignore-certificate-errors'`,
  paste the script into its console (F12) and click once in the app. Now `requests` must be long. If it is short, the first run proves nothing.
- **Bring back:** `S5.log`, both JSON results, the WebView2 version.

### S6. Nothing of a plugin outlives CLIO, and no command reads the app's memory

*Needed because the test that killed the server was removed to save time, and the app's own protection was only compiled.*

- **Protects:** a plugin's program does not run on after CLIO is gone, and no command copies CLIO's access key out of CLIO Desktop.
- **Do:** open a plugin's tab in the app ("Voice", then `run.cells`). List the plugin processes, then end the hand server hard:

  ```powershell
  Get-CimInstance Win32_Process | Where-Object CommandLine -match 'worker_main' | Select-Object ProcessId, ParentProcessId
  Stop-Process -Id <id of the python that runs serve> -Force; Start-Sleep 10
  Get-CimInstance Win32_Process | Where-Object CommandLine -match 'worker_main' | Select-Object ProcessId, ParentProcessId
  ```

  Then, with the app open, save this as `$W\memory.py` and run `& $PY $W\memory.py (Get-Process clio-desktop).Id`:

  ```python
  import os, pathlib, subprocess, sys
  from clio_agent.runtime import sandbox
  work = pathlib.Path(os.environ["CLIO_AGENT_HOME"]).parent / "raw"; work.mkdir(exist_ok=True)
  code = ("import ctypes, sys; k = ctypes.WinDLL('kernel32', use_last_error=True); k.OpenProcess.restype = ctypes.c_void_p; "
          "print('OPENED' if k.OpenProcess(0x10, False, int(sys.argv[1])) else f'refused {ctypes.get_last_error()}')")
  child = sandbox.wrap_confined(sys.executable, ["-I", "-c", code, sys.argv[1]], write_roots=[work],
                                profile=sandbox.PROFILE_SHELL, cwd=work, state=sandbox.install_sandbox())
  print(subprocess.run([child.command, *child.args], cwd=work, env=child.launch_env(os.environ),
                       capture_output=True, text=True, **child.popen_kwargs))
  child.release()
  ```

- **Must see:** the second list is empty. `memory.py` prints `refused 5`.
- **Wrong:** a `worker_main` that is still there; `OPENED`.
- **Bring back:** both lists, the output of `memory.py`.

### S7. An organization's rules hold, and say so when they cannot be read

*Needed because reading the rules from the Windows registry and from `ProgramData` was written on Linux. It needs an
administrator and concerns every CLIO on the computer: ask, close the owner's CLIO, and undo it at once. A virtual machine is best.*

- **Protects:** an administrator's rules cannot be switched off by the person, and a mistake in them does not silently turn them off.
- **Do:** first make sure that neither `C:\ProgramData\IOWarp\CLIO` nor the registry key
  `HKLM\SOFTWARE\Policies\IOWarp\CLIO` exists; otherwise stop. Then, as administrator for the writing and as the person for the rest:
  1. Write `C:\ProgramData\IOWarp\CLIO\policy.json` with `{"locked": {"secrets.mode": "encrypted_or_os"}}`, writable by
     administrators only. Run `uv run --no-sync clio-agent doctor --json > $W\out\S7-file.json`.
  2. Set `$env:CLIO_MANAGED_POLICY_PATH` to another file and run the doctor again. Remove the variable.
  3. Put the same JSON in the registry key, in a text value named `PolicyJson`, and run the doctor again.
  4. Change the registry value to `{broken` and run `clio-agent serve --port 18895`, then the doctor.
- **Must see:** the doctor has a `managed_policy` row that names the place each time. In 2 it says the variable was ignored. In 3 the
  registry wins. In 4 `serve` ends by itself with exit code 1 and a sentence that names the registry and what to do, and the doctor still works. CLIO Desktop,
  started in 4, shows the same sentence.
- **Wrong:** the variable wins; `serve` starts in 4; a policy is called unchangeable when the person can write its file.
- **Bring back:** the four outputs and a picture of the Desktop screen. **Delete the folder and the key.**

### S8. Sign-ins in Windows Credential Manager

*Needed because no test reached a real credential store; only stand-ins were used.*

- **Protects:** your saved sign-ins are in Windows' own store or behind your passphrase, and are not lost when you change your mind.
- **Do:** start the hand server in a window where you removed `CLIO_SECRET_STORE` and set `CLIO_AGENT_HOME` to `$W\vault-home`.
  1. Save a made-up key for a provider. 2. In Settings, Security, press "Use an encrypted vault", give a
  passphrase, restart the server, unlock it. 3. Press "Turn off…". 4. In Infrastructure, add an SSH host with a pasted
  new test key, press "Test connection" and close the form without saving.
- **Must see:** the key is still listed after 2 and after 3. `cmdkey /list | Select-String clio` names CLIO's entries, never a value.
  After 4 no new entry for that SSH key is there.
- **Wrong:** a sign-in that is gone; a plain file under `$W\vault-home` that holds the key; a key left behind by the test.
- **Bring back:** pictures of Settings, Security after each step.

### S9. The card you accept a plugin on

*Needed because the card was seen on Linux only, and what it says about the sandbox differs on Windows.*

- **Protects:** you know what a plugin can see, change and reach before any of its code runs.
- **Do:** with the hand server running, copy `$AGENT\tests\fixtures\view_plugin\track-book` into the folder `setup.py` printed. Send any message in
  the conversation "Voice". Read the card. Press "See its code", close it, press Decline. Then open Settings,
  Extensions and connectors, My plugins, choose it and press "Use it after all".
- **Must see:** the card names the tab "Track book" and what the plugin can do, in plain words. Nothing of the plugin is shown
  before you accept. The card does **not** say that its code "runs with your own access to this computer".
- **Wrong:** that sentence, or the tab is there before the yes, or the card cannot be read at half the window's width.
- **Bring back:** pictures of the card, whole.

## Plugin platform

### P1. Tests that ran on Linux only

*Needed because CI runs the journeys on Windows, but not these tests of single parts.*

- **Do:**

  ```powershell
  & $PY -B scripts/run_tests.py tests/test_plugins/test_plugin_environments.py tests/test_gact/test_plugin_worker.py tests/test_gact/test_hook_commands_fence.py tests/test_runtime/test_read_profiles.py tests/test_runtime/test_windows_containers.py tests/test_runtime/test_windows_own_memory.py tests/test_gact/test_certificates.py tests/test_core/test_policy_sources.py -q -rs *>&1 | Tee-Object $W\out\P1.log
  & $PY scripts/measure_plugin_worker.py | Tee-Object $W\out\P1-times.json
  ```

- **Must see:** all pass. Skips say that they are about Landlock, which is Linux.
- **Bring back:** both files. The times say how long a plugin's first call, a later call and its memory take here.

### P2. What a person does in the app, in a browser

*Needed because the app's journeys ran on Linux only; here the server replaces and watches Windows files.*

- **Do:**

  ```powershell
  # a window with env.ps1 only; stop the hand server and the stack of S5
  Set-Location $APP; $env:PLAYWRIGHT_BROWSERS_PATH = "$W\browsers"
  pnpm --dir web exec playwright install chromium
  $env:CLIO_AGENT_CHECKOUT = $AGENT; $env:REAL_STACK_DIR = "$W\stack"; $env:REAL_STACK_PYTHON = $PY
  pnpm --dir web exec playwright test --project=chromium *>&1 | Tee-Object $W\out\P2.log
  ```

- **Must see:** all pass. They cover plugin cards and keys, tabs and viewers, saving, unsaved edits, exports, HDF5 files, the study
  log, sound, and 3D parts. `journey-cad-build` downloads 472 MB the first time. Afterwards `$W\stack\home\data\pe` has one folder
  for each plugin and none named `.staging-*`.
- **Wrong:** a failure that comes again when you run that file alone.
- **Bring back:** the log, and `web\test-results` for each failure.

### P3. Plugin pages in CLIO Desktop, by hand

*Needed because no test drives the desktop app's window on Windows.*

- **Do and must see**, in the desktop app with the hand server:
  1. Open `run.cells` from Files, change a number, press "Save the table", then Save, with the file also open in Excel or an editor.
     The file on disk has the change, and neither version is lost without a word.
  2. Change a number and do not save. Close the tab; go to another conversation; choose another viewer with "Open with". Each asks first, and
     "Keep editing" keeps your number.
  3. Press "New conversation". The tab "Track book" (accepted in S9) is there before you write anything.
  4. With "Track book" open in **two** windows of CLIO, change `<h1>Track book</h1>` in the copy's `views\book.html`, send a message and accept
     the change. Both windows show the new heading by themselves, with "Track book was updated". Press Undo on
     the plugin's page: the old heading comes back. Remove the plugin: the open tab says it is not available.
  5. Put the text `this is not python(` at the top of the copy's `plugin.py`. The conversation shows a notice with the file and the line, and the version you
     accepted stays in use.
  6. Change a number, do not save, and restart the hand server. The app says what happened to the connection, and the number is not lost silently.
  7. Export the conversation as HTML and open it in Edge with JavaScript off (`edge://settings/content/javascript`). The text reads, and plugin pages
     say that they are a saved copy.
- **Wrong:** an old page that stays without a word, an edit that is gone, a page that stays blank.
- **Bring back:** a picture for each number.

### P4. Documents

*Needed because the test that compares conversions with Microsoft Office's was written for Windows too but its job was skipped in every run; and no check opens a document in a container.*

- **Do:**

  ```powershell
  & $PY -B scripts/run_tests.py tests/test_runtime/test_document_helper.py tests/test_runtime/test_document_fonts.py tests/test_runtime/test_document_fidelity.py tests/test_runtime/test_document_recalculation.py -q -rs *>&1 | Tee-Object $W\out\P4.log
  & $PY -m pytest e2e/test_document_preview.py -p no:cacheprovider -q -rs
  New-Item -ItemType Directory -Force $W\doc | Out-Null
  & $PY scripts/qualification/document_runtime/verify_install.py $W\doc | Tee-Object $W\out\P4-install.log
  Copy-Item $AGENT\tests\fixtures\documents\corpus\mark-scheme.*, $AGENT\tests\fixtures\documents\corpus\lean-sectors-pt.*, $AGENT\tests\fixtures\documents\corpus\fuel-tax-history.* $W\work
  ```

  Then open the three Word, PowerPoint and Excel files in the app, beside the PDF of the same name, which Microsoft Office made.
- **Must see:** the tests pass and the only skips name `CLIO_DOCUMENTS_CORPUS`. In the app all pages appear and look like the PDF.
- **Wrong:** a page that never comes; letters that overlap; `document_helper_not_confined` in the server's output.
- **Bring back:** the logs, and one picture of each file beside its PDF.

### P5. CLIO makes a plugin here

*Needed because CLIO's own trial of a page before it shows it was never run on Windows or in the desktop app. Real model: ask the owner which account, it costs money.*

- **Do:** in CLIO Desktop, in the workspace "By hand", approval on "Ask first", write only this: "I'd like somewhere beside our chat where the
  notes from this conversation are kept." Add no hint. When the card comes, press "Have CLIO review it", read it, then Accept.
  Then write: "Note that the Dune sample is the deeper one."
- **Must see:** one card, a review that appears as it is written, and after Accept a tab with the note in it. The report you read
  while CLIO works stays in front.
- **Wrong:** CLIO says it cannot open or try the page; more than one card for one request; the tab stays empty.
- **Bring back:** `& $PY scripts\turn_timeline.py <session id> --url http://127.0.0.1:18870 | Tee-Object $W\out\P5.txt` and pictures.
  If CLIO answers in another way than with a plugin, that is a result too: say so.

## The app

### A1. Run in terminal, and knowing when the prompt is free

*Needed because there is no desktop app on the Linux machine. CI proved that PowerShell, Windows PowerShell and cmd mark their prompt, but not the button, nor a prompt of your own.*

Type in the conversation "Voice". Each shell block in a reply has a small "Run in terminal" button beside Copy.

1. **One command.** Write "one command", press the button. A terminal opens, `Get-ChildItem` stands at the prompt and **has not run**.
   Press Enter: now it runs. Write "a session" and press it there: only `git status` is typed, without the `$` and the output.
2. **Two commands.** Write "two commands", press it. PowerShell would run each pasted line at once, so nothing is typed: a notice says "The commands
   were copied, not typed". Paste them yourself.
3. **A busy terminal.** Run `ping -t 127.0.0.1` in the terminal, then press the button of "one command". A **new** terminal opens; the running one gets no text.
   Type half a word in a free terminal and press again: your half word is not touched.
4. **Clear and resize.** Run `cls`, drag the window narrower, press the button: the command comes to this same prompt. Type `cmd` in the terminal and press the button: a new terminal opens, since
   cmd is a running program there. Close and start CLIO Desktop again; the terminal tab is back; press the button: the command comes once, not twice.
5. **A prompt of your own.** With oh-my-posh or starship in your PowerShell profile, repeat 1 and 3. The app starts PowerShell 7 where it finds it. For Windows PowerShell 5.1, start
   the app from a window where you took PowerShell 7 off the path: `$env:Path = ($env:Path -split ';' | Where-Object { $_ -notmatch 'PowerShell\\7' }) -join ';'`. The prompt
   looks as it does in Windows Terminal, and no odd signs such as `133;` show. If the owner has none, install one for the test account only, or write "not done".

- **Wrong:** a command that runs by itself; text typed into a running program; a button that does nothing.
- **Bring back:** a picture of each, the shell's version, the name and version of the prompt program.

### A2. What you were writing is not lost

*Needed because drafts and saved prompts are kept in the app's own storage, which in the desktop app was never looked at.*

1. Write half a message, go to another conversation and back: it is there. Quit CLIO Desktop from its menu and start it again: still there.
2. Press Ctrl+S in the message box. The box empties and a line says "Saved. Find it in Your prompts (Ctrl Shift H)". Save a second one.
3. Press Ctrl+Shift+H in **another** conversation. Both saved prompts come first, then the messages sent there. Choose one: it is in the message box.
   Do it again with other text in the box: that text is saved first.
4. In an empty box press the Up key twice and the Down key twice: your earlier messages, then the empty box.
5. Press Ctrl+S with the cursor in a file you edit in the app: the file is saved, no prompt is.

- **Wrong:** lost text, or a save window of the browser. **Bring back:** pictures of 2 and 3.

### A3. Change a message you sent

*Needed because it was run in a browser on Linux only.*

Press "Edit message" (the pencil beside Copy) on an earlier message, change it, press Enter. The question "Send the edited message?" says what is removed and what
is kept. Cancel: nothing changed. Again, and "Remove and send": the later messages are gone and the new one is answered. Escape leaves the editor.
**Wrong:** anything removed before you said yes. **Bring back:** a picture of the question.

### A4. Sound, live connections, microphone, camera

*Needed because Windows and WebView2 ask the person in their own way. The owner's voice demo worked on this system; this looks at each part alone, in the desktop app.*

Open the conversation "Voice", tab "Voice", and click in it once.

| Look at | Must see |
| --- | --- |
| Sound | A short tone, and `played` |
| Live connection | `open` |
| "Hear me" | CLIO or Windows asks for the microphone and names CLIO. After yes, `hears you` when you speak. After no, the page says so and the app goes on |
| The camera | In the app's console (F12): `navigator.mediaDevices.getUserMedia({video:true}).then(s=>s.getTracks().map(t=>(t.stop(),t.label)))`. It asks, then gives a name or `NotAllowedError` |

Do "Hear me" once more in the installed app of I1, where the question may look different. **Bring back:** pictures of every question.

### A5. Dictation (only if the owner has it set up)

*Needed because dictation in the desktop app and the key's hidden field were not tried with a real service. No key will be given for this check.*

In Settings, Voice, choose transcription on this computer if it is offered. Dictate a sentence into the message box and stop. **Must see:** the words, in the box, within a
few seconds. If the owner already saved an ElevenLabs key, do it once with that too: the key shows as dots, and never in full. **Bring back:** how long it took.

### A6. The coder on WSL2

*Needed because CI skips the coder on Windows. An earlier round on Windows found Stop slow (2.4 to 3.1 seconds), and the set-up changed since.*

The coder is CLIO's own programming agent. On Windows it runs in a small Linux of its own (WSL2).

```powershell
clio-coder-fx --wsl-import $W\wsl --distro clio-coder-verify     # run it from $AGENT\.venv\Scripts
$env:CLIO_CODER_WSL_DISTRO = 'clio-coder-verify'; $env:CLIO_E2E_CODER_PACKAGE = '1'
& $PY -m pytest e2e/test_coder_package.py e2e/test_coder_acp.py e2e/test_flow_peers.py e2e/test_script_peers.py -p no:cacheprovider -q -rs *>&1 | Tee-Object $W\out\A6.log
```

Then, in Desktop with a real account (ask the owner), open the Code tab on a small Git repository and ask for a small change. Allow what it asks for; stop it while it
waits for the model, while it waits for you, and while a command runs; ask again; rewind; land the branch.

- **Must see:** the set-up checks what it needs **before** it downloads. Stop ends the turn; write down the seconds each time. The next message is answered. The Changes panel is right after the rewind.
- **Wrong:** a download that fails only at the end; a process that stays. **Bring back:** the log and the seconds.
  Then `wsl --unregister clio-coder-verify`: only that name.

### A7. CLIO Web in your own browser

*Needed because the access key and the one-time link were tried on Linux only.*

With the hand server running, open `http://127.0.0.1:18870` in Edge by hand. It must say "This page needs its link" and show nothing of yours. A made-up key is refused. In a window with `env.ps1`
and `CLIO_RUNTIME_STATE_DIR` as in 0.6, run `uv run --no-sync clio-agent web-link --port 18870` and open what it prints: you are in. Open the same link in another browser: it is refused.
**Wrong:** conversations without a link; a link that works twice. **Bring back:** pictures, without the link.

### A8. A network that checks its traffic (only on a company or university network that does)

*Needed because CLIO now reads Windows' own list of certificates, which does not exist on Linux.*

Run `uv run --no-sync clio-agent doctor --json > $W\out\A8.json`. The row `certificates` is `ready` and names Windows. Then have CLIO search the web for something.
**Wrong:** `CERTIFICATE_VERIFY_FAILED`. **Bring back:** the file.

## Install, update, uninstall

A fresh install, its first chat, a second start with no network and an HDF5 file opened there are proven on GitHub's Windows machine, and are not asked again.

The installer is `*.exe` in `$W\ci`, and `*.tar.zst` there is the archive it unpacks. Put the archive in `$W\dl` and the path of the installer in `$setup`.

### I1. Update from 0.9.7.8

*Needed because every installer run so far started from nothing.*

```powershell
gh release download v0.9.7.8 --repo iowarp/clio-agent --pattern 'CLIO.Desktop_0.9.7.8_x64-setup-bundled.exe' --dir $W\rel
```

1. In a window with `env.ps1`, remove `CLIO_AGENT_HOME` and `CLIO_DEFAULT_MARKETPLACE`, so that each version uses its own. Install the old one: `Start-Process <old setup> '/S',"/D=$W\inst" -Wait`. Start `$W\inst\clio-desktop.exe`, have a chat, open a Word file, quit from the menu.
2. Set `$env:CLIO_INSTALL_DOWNLOADS = "$W\dl"` and install the new one over it, with the same `/D`. Start it.
3. Do 2 once more with the app left open.

- **Must see:** conversation, files and Word file are there. Windows asks for an administrator at most once more, for the sandbox, and CLIO says why. Files of the old
  document program (`document-office`, `document-office-profiles`, `lo`, `office-fontconfig` in `$W\inst\data\clio-agent\cache`) are gone after the first chat or five idle minutes. No
  `soffice` process is left.
- **Wrong:** lost conversations; an update that hangs; a second copy of CLIO running.
- **Bring back:** the time each step took, and the size of `$W\inst` in KB after the first start:
  `[math]::Round((Get-ChildItem $W\inst -Recurse -Force | Measure-Object Length -Sum).Sum / 1KB)`. The installer tells people 4,543,149 KB, measured before LibreOffice was taken out.

### I2. What a missing download says

*Needed because only files that come with the app were opened without a network.*

Start the installed app with no way out, in one window only: `$env:HTTP_PROXY = $env:HTTPS_PROXY = $env:ALL_PROXY = 'http://127.0.0.1:9'; $env:NO_PROXY = '127.0.0.1,localhost'`, with
`CLIO_AGENT_HOME`, `CLIO_RUNTIME_STATE_DIR` in new folders, `CLIO_CORE_PORT` 19620 and `CLIO_GACT_URL` set to `http://127.0.0.1:9`, so that it joins no other CLIO. Copy
`$APP\web\e2e\fixtures\cad\bracket.py` into a workspace, add the CAD plugin to a conversation and write "build the bracket".
**Must see:** words that say what is missing and that it needs the network once. **Wrong:** a wait without end, or an error code alone. **Bring back:** a picture.

### I3. Uninstall leaves nothing open

*Needed because the removal of CLIO's access entries was tested in parts, never after real use. Security.*

- **Protects:** after CLIO is gone, no account of its sandbox keeps a right to your folders.
- **Do:** copy `$W\inst\data\clio-agent\config\sandbox\codex-windows-provisioned.json` to `$W\out`: its `entries` are the rights CLIO gave. Quit the app. Run `uninstall.exe /S` in `$W\inst`, and nowhere else.
  Run `icacls` on each folder of the list that still exists.
- **Must see:** no `CodexSandbox` name, and no `S-1-15-3-1024-` entry that was in the list. The program is gone; your conversations are kept, as the uninstaller says.
- **Wrong:** entries that stay, or a folder of yours you cannot open. **Bring back:** the list and the `icacls` output before and after.

### I4. Install from source, and remove it

*Needed because the workflow that tries the install scripts was not run on this branch.*

```powershell
$env:CLIO_PREFIX = "$W\src-inst"; $env:CLIO_BIN_DIR = "$W\src-bin"; $env:CLIO_AGENT_HOME = "$W\src-home"
pwsh -File $AGENT\install\install.ps1 -Source -Ref plugin-platform -SkipLongPaths
New-Item -ItemType Directory -Force $W\src-home\cache\document-office, $W\src-home\cache\keep | Out-Null
$env:CLIO_PORT = '18795'; & $W\src-bin\clio.ps1 uninstall -Yes
Get-ChildItem $W\src-home\cache
powershell.exe -NoProfile -Command "foreach (`$f in 'install','uninstall','prepare-tools','build-gact-runtime') { [void][ScriptBlock]::Create((Get-Content -Raw $AGENT\install\`$f.ps1)); `$f }"
```

**Never run the uninstaller without these four variables: it would remove the owner's own CLIO.** Afterwards close this window.
**Must see:** the install ends without an error and warns, with the two commands to run, that the documents helper is not built. After the uninstall `keep` is there and `document-office` is not. The last line prints four names.
**Bring back:** the output.

### I5. Record what the installer reads ahead

*Needed because this list is recorded for each release on Windows; recording it on Linux takes out Windows' own files.*

```powershell
. D:\cb\env.ps1
& $PY scripts/record_server_imports.py --home $W\imports --port 18790
git diff --stat src/clio_agent/runtime/server_imports.txt
```

It starts a server by itself and prints `<n> entries`. The list has 5,311: CLIO's own modules in it were recorded on Linux on 1 January, and the libraries (`.pyd`, `.dll`, every package that is not CLIO's) are older. Some must go, since two plugins left the server; a third fewer would be wrong. Nothing in CI checks this file.
Commit that one file on `verify-windows` and push that branch. **Bring back:** the number and the commit.

## Bring back

For each area one table:

| Check | Result | What was seen |
| --- | --- | --- |
| S1 | passed, failed, or not done | the number or sentence that shows it; for "not done", why |

Then: the three commits; Windows' version and build; `implementation` and the Codex version from `0-status.json`; the WebView2 version. For each failure: what you did, what you saw, the
first error in the log. Last, `$W\out` with the pictures as one zip, after you looked through it for keys and tokens.

Then clean up: nothing of yours runs (`Get-CimInstance Win32_Process | Where-Object CommandLine -match 'D:\\cb'`), the policy of S7 is gone, `$W` is gone.

## Pending

These were still being fixed when this was written. The integrator adds a check, or strikes the line:

- A question about one workspace held up conversations in other workspaces at "Setting up session", and a refusal showed twice in one turn.
- Two plugins that bring an external agent with the same name: using each of them from the app, the coder included.
- A CSV file that starts with `#` lines shows only its first column; years show a thousands separator.
- The policy rules of S7 and sign-ins moved by them: merged after the last full CI run. If CI on the table's commit is red there, say so and skip S7.
