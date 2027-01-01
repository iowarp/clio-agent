# Brief for a Claude on a Mac: prove CLIO's plugin platform there

You have not seen this work, and you do not need to. CLIO is an agent for scientific work: a server
(clio-agent), an app for the browser and the desktop (gact-tui), and plugins (the marketplace). The
branch `plugin-platform` lets people and CLIO write plugins: tools, checks, and pages shown inside
the app. It was built on Linux. You run it on an Apple Silicon Mac with macOS 15 or later and say what
holds. CI only builds and starts the packaged app on a Mac and converts documents there; the server's own tests and
journeys have never run on one. So M5 matters more here than on Windows.

## Rules

- Use the scripted model, as the commands below do. **Never start CLIO without the settings of
  step 0.4**: a server without a model takes a signed-in account by itself and spends money.
- Use a folder and ports of your own. Never the person's CLIO: not `~/Library/Application Support/clio-agent`,
  not `~/Library/Caches/clio-agent`, not ports 17800, 8787 or 5173.
- CLIO Desktop keeps some state by app, in `~/Library/Application Support/ai.iowarp.clio.desktop`, wherever it
  is installed. If that folder exists, the person uses CLIO: run M12 in another account of the Mac, or ask first.
- Print no secret. Never open the files in `~/.ssh` or the keychain; the proofs try one by themselves and say
  only whether they could.
- Do not turn the network off. M7 and M12 ask for a system setting to be changed and put back: ask the
  person each time.
- **Report, do not repair.** Write down each failure with its log before you change anything. Fix only what
  is plainly about macOS, on a branch of your own (`verify-macos`), one commit for each, and list it. Never
  loosen a check to make it pass.
- A thing you did not see is "not checked", never "pass".
- When you must look at the app's window and cannot, ask the person to click and send a picture.
- End what you started, by its id, and delete your folder at the end.

## 0. Prepare

You need the Xcode command line tools, uv, Node.js 22.12 or later, pnpm 9.15.9, Rust (stable), Go 1.26, the
GitHub CLI signed in to `iowarp`, and about 50 GB free.

**0.1 The folder.** Not under `/tmp`, which every command may write.

```sh
W="$HOME/cb"; mkdir -p "$W"/{home,tmp,out,dl}; export W TMPDIR="$W/tmp"
```

**0.2 The three branches.** The marketplace is a submodule of clio-agent.

```sh
git clone --branch plugin-platform https://github.com/iowarp/clio-agent.git "$W/agent"
git -C "$W/agent" submodule update --init --recursive
git clone --branch plugin-platform https://github.com/iowarp/gact-tui.git "$W/app"
export AGENT="$W/agent" APP="$W/app"
git -C "$AGENT" rev-parse HEAD; git -C "$APP" rev-parse HEAD; git -C "$AGENT" submodule status
git ls-remote https://github.com/iowarp/clio-agent-marketplace.git refs/heads/plugin-platform
git -C "$AGENT" log --oneline -40; git -C "$APP" log --oneline -40
```

Write the three commits in your report. If the marketplace branch is ahead of the submodule, say so and go on
with the submodule. The logs must have the changes for: an open view that takes a plugin's new version (R2),
each plugin server limited to its own data folder (K2), one export path (E1), the default plugins' packages in the
desktop bundle (DB). If one is missing, stop and ask: its cases would fail.

**0.3 Install from source.**

```sh
cd "$AGENT"
uv sync --frozen --managed-python --python 3.14 --extra dev --extra claude-code --extra copilot
export PY="$AGENT/.venv/bin/python"
export PATH="$(dirname "$("$PY" -m clio_agent.runtime.ripgrep)"):$PATH"
gh workflow run document-helper.yml --repo iowarp/clio-agent --ref plugin-platform
gh run list --repo iowarp/clio-agent --workflow document-helper.yml --branch plugin-platform --limit 1
# when it is done, with its number:
gh run download <number> --repo iowarp/clio-agent --name document-helper --dir tools/document-helper/dist
gh workflow run macos-bundle-smoke.yml --repo iowarp/clio-agent --ref plugin-platform   # for M8 and M12
cd "$APP" && pnpm install --frozen-lockfile && pnpm build
```

**0.4 The settings, in every window you use.**

```sh
for v in $(env | sed -n 's/^\(\(CLIO\|GACT\)_[A-Za-z0-9_]*\)=.*/\1/p'); do unset "$v"; done
export CLIO_AGENT_HOME="$W/home" CLIO_SECRET_STORE=memory CLIO_LM_PROVIDER=lm_studio \
  CLIO_LM_API_BASE=http://127.0.0.1:18899/v1 CLIO_LM_MODEL=clio-scripted
```

The scripted model answers "Ready." to everything but one request, which M12 uses. Save this as
`$W/model.json`:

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
`"$PY" "$AGENT/scripts/scripted_model_server.py" --script "$W/model.json" --port 18899`.

**0.5 The fence.** It needs no set-up on a Mac.

```sh
cd "$AGENT"
uv run --no-sync clio-agent sandbox status --json | tee "$W/out/0-status.json"
```

`active` must be true, `mechanism` `codex` and `net_enforcement` `proxy-external`: a program leaves the computer only
through CLIO's proxy. With `env-cooperative`, `details.codex_net` says why the start-up check did not see that. It is
a failure: send the whole output.

Every test below runs from `$AGENT` unless it says otherwise. Keep the output of each with
`2>&1 | tee "$W/out/<case>.log"`. The journeys start servers of their own, so the settings of 0.4 do not disturb
them.

## M1. What a fenced process may read and write

```sh
"$PY" -m clio_agent.runtime.sandbox_conformance --confined | tee "$W/out/M1.json"
"$PY" -B scripts/run_tests.py tests/test_runtime/test_read_profiles.py \
  tests/test_runtime/test_sandbox_conformance.py tests/test_gact/test_hook_commands_fence.py -q -rs
"$PY" -m pytest e2e/test_fence.py -p no:cacheprovider -q -rs
```

**Pass:** the first says `"ok": true`, and `no_way_around_proxy` is true. Under `network`, `leaked`, `open` and `lost`
are empty, `outside` starts with `PermissionError`, and `another_childs_proxy` says it was refused (`407`). Write down
what `this_computer` says. Under `fences`, `leaked`, `lost` and `failure` are empty, `read_rule` is
`enforced`, and `own_plugin`, `own_environment`, `own_data` say `read`. Under `writes`, `leaked`, `asked` and `lost` are
empty; look at `project_plugins`, a folder closed inside a writable one. `absent` lists each kind of your
own sign-ins (`sign_in_ssh`, `sign_in_browser`, ...) you have no file of: nothing was tried there. In the tests the `codex` cases pass and the `landlock` cases skip.

**If it fails:** `leaked` is a security defect; stop and report it with the whole JSON. `lost` means the closed outer
folder wins over the open inner one: look at `_with_reads` in `src/clio_agent/runtime/sandbox_codex_profile.py`. If a
question never comes in `test_fence.py`, look at what the program printed when it was refused, and at `_MISSING` and
`DENIAL_SIGNATURES` in `src/clio_agent/runtime/sandbox_diagnosis.py`. No `.read-proof-*` or `.write-proof-*` folder
may stay under `$W/home`.

**Add to the test and run it again:** a file in `Library/Keychains` and one in `Library/Safari` of its home
folder must be closed to a plugin's worker (`Home.protected` in `test_read_profiles.py`).

## M2. Stored sign-ins, and each plugin's own data (K2)

```sh
"$PY" -m pytest e2e/test_plugin_sign_ins.py -p no:cacheprovider -q -rs
```

**Pass:** all pass. Then read the table "Sign-ins in plain files" in `docs/PERMISSIONS.md` and check that its rows and
this test agree on three things: a plugin's server reads and writes its own folder in `plugins/data` and no other
plugin's; a `credentials.json` that appears there, or in `services`, **after** a process started is closed to that
process; and no command of the agent can read the GitHub token, while `gh` works.

`ls -leR "$W/home/config/storage-auth"`: folders `drwx------`, files `-rw-------`.

**M2b. GitHub without the token (K3).** The journey above has the agent use GitHub with the token CLIO was started with:
a stand-in GitHub on this computer, the real `gh` and `git`, and nothing of yours. Run the same thing against every fence:

```sh
"$PY" -B scripts/run_tests.py tests/test_runtime/test_github_in_the_fence.py -q -rs
```

**Pass:** the `codex` and `outside` cases pass and the `landlock` cases skip. Then, in the agent's shell of a CLIO whose
GitHub link is a test account's, four things only macOS shows:

1. `gh api user` works: Seatbelt lets `gh` reach the Unix socket in the command's temporary folder. If not, look at the
   error, and in Console for `deny network-outbound` with the socket's path.
2. `git clone` and `git push` of a private repository work with Apple's `/usr/bin/git`, whose TLS is the system's, and
   with Homebrew's Git.
3. `gh auth token`, `gh auth git-credential get`, `git credential fill` and `env` show no token but
   `...ClioAddsTheTokenOutsideTheSandbox`. With `gh` signed in by you, whose token is in the login keychain:
   `security find-generic-password -s gh:github.com -w` in the agent's shell prints nothing.
4. `git push` to a repository that only your own Git sign-in (`osxkeychain`) reaches stops with
   `github_own_git_sign_in_asks`, CLIO asks "Allow reading your Git sign-ins for other hosts (~/.git-credentials)?", and
   after your yes the push works; say whether the keychain asked you.

Unlink the test account at the end.

**M2c. Your own keys and sign-ins are asked about (K4).** The list is `src/clio_agent/runtime/sign_ins.py`; M1 proves it
on your own files without printing one. With a home folder made for the test (`HOME="$W/person"`) that holds a `.netrc`,
a `.ssh` with a new key, and no sign-in of yours, in the agent's shell:

1. `git push` over ssh to a host of yours that knows that key fails, the agent names `~/.ssh` and CLIO asks "Allow
   reading your SSH keys (~/.ssh)?". After a yes for the conversation the same push works, and a new conversation asks
   again. `ssh` reads the account's own `~/.ssh`, so put `-F "$W/person/.ssh/config"` in `core.sshCommand`.
2. The same with a key that only your ssh agent holds (`SSH_AUTH_SOCK`, launchd's or 1Password's): only Seatbelt shows
   that the agent's socket is closed before the yes and open after it (`macos_socket_folders`).
3. `git push` to a host whose sign-in is in the login keychain, with no file of it: before a yes it must fail and CLIO must
   ask for `~/Library/Keychains`. If it works without a question, Git got the sign-in from `securityd` past the file's
   rule: that is a defect, send `deny` lines of Console and the output.
4. With `~/Library/Keychains` closed, `curl https://example.org`, `python3 -c "import urllib.request as u;
   u.urlopen('https://example.org')"` and Apple's `git ls-remote https://github.com/git/git` still verify certificates.
5. A plugin with an MCP server of its own, and a plugin's tool: neither reads `$W/person/.netrc` after the yes of 1.

## M3. A plugin's code in its own process

```sh
"$PY" -B scripts/run_tests.py tests/test_gact/test_plugin_worker.py -q -rs
"$PY" -m pytest e2e/test_plugin_security.py e2e/test_plugin_host.py e2e/test_plugin_command.py -p no:cacheprovider -q -rs
"$PY" scripts/measure_plugin_worker.py 2>/dev/null | tee "$W/out/M3-times.json"
```

A plugin's card must not say that it runs with your own access. Then see once that a program cannot leave past
the proxy:

```sh
"$PY" - <<'PYTHON'
import subprocess, sys, pathlib, os, tempfile
from clio_agent.runtime import sandbox
work = pathlib.Path(os.environ["W"]) / "raw"; work.mkdir(exist_ok=True)
code = "import socket; socket.create_connection(('example.org', 443), 10); print('connected without the proxy')"
child = sandbox.wrap_confined(sys.executable, ["-I", "-c", code], write_roots=[work], profile=sandbox.PROFILE_SHELL,
                              cwd=work, state=sandbox.install_sandbox())
print(child.result.mechanism, subprocess.run([child.command, *child.args], cwd=work, env=child.launch_env(os.environ), capture_output=True, text=True, **child.popen_kwargs))
child.release()
PYTHON
```

**Pass:** a refusal, `PermissionError` or a name that does not resolve (`gaierror`). "connected without the proxy" is a
security defect. Then run it with
`code = "import subprocess; print(subprocess.run(['ps', '-axww', '-o', 'command'], capture_output=True, text=True))"`:
`ps` is refused, or no line has `http://clio:` with a password after it. That password opens another program's proxy, and
CLIO passes it to a program on a Mac in its command line.

**The process tree, by hand.** Start `"$PY" -m pytest e2e/test_plugin_security.py -p no:cacheprovider -q` and meanwhile, in
another window, `ps -axo pid,ppid,pgid,command | grep '[w]orker_main'`. Note the worker and its server (follow the
parent up to `clio_agent.ui.cli serve`). `kill -9 <server>`. **Pass:** within ten seconds no `worker_main` is left. The
test then fails, which is right. Read the times too: the first call, a later call, the memory.

## M4. A plugin's Python packages

```sh
"$PY" -B scripts/run_tests.py tests/test_plugins/test_plugin_environments.py -q -rs
```

**Pass:** all pass. The real packages (HDF5, CadQuery with 472 MB) are installed in M6. Afterwards look in
`$W/stack/home/data/pe`: one folder for each plugin and no `.staging-*`.

## M5. All of the server's tests

CI runs these on Linux, and the journeys on Windows too, but neither on a Mac.

```sh
"$PY" -B scripts/run_tests.py tests/ -m "not integration" -W error::DeprecationWarning \
  -n logical --dist worksteal -q -rs 2>&1 | tee "$W/out/M5-contract.log"

git -C "$AGENT" worktree add --detach "$W/old" v0.9.7.8           # for the update journey
uv export --frozen --no-hashes --no-emit-project --project "$W/old" -o "$W/old-req.txt" >/dev/null
uv venv --python 3.14 "$W/old-venv"
uv pip install --python "$W/old-venv/bin/python" -r "$W/old-req.txt" clio-agent==0.9.7.8
export CLIO_E2E_OLD_PYTHON="$W/old-venv/bin/python" CLIO_E2E_OLD_VERSION=0.9.7.8

for t in e2e/test_*.py; do                                          # one at a time: together they fill a disk
  "$PY" -m pytest "$t" -p no:cacheprovider -q -rs --basetemp="$W/t" 2>&1 | tee "$W/out/M5-$(basename "$t" .py).log"
  rm -rf "$W/t"
done
```

**Pass:** all pass; list each skip with its reason (SSH, a built Web interface and a Linux container are not here).
A journey that only ran out of time: run it once more alone, and report both. Do not repair a list of
failures: group them by cause.

## M6. The app's journeys

```sh
cd "$APP"
export PLAYWRIGHT_BROWSERS_PATH="$W/browsers"
pnpm --dir web exec playwright install chromium firefox webkit
export CLIO_AGENT_CHECKOUT="$AGENT" REAL_STACK_DIR="$W/stack" REAL_STACK_PYTHON="$PY"
pnpm --dir web exec playwright test 2>&1 | tee "$W/out/M6.log"
```

`real-stack.mjs` empties `$W/stack` and starts CLIO and a scripted model there, on ports 18870 to 18872 and 19410. What
each file covers:

| File | What a person does |
| --- | --- |
| `journey-open-with` | A new conversation shows its plugins' tabs before its first message; a viewer is chosen |
| `journey-view-save` | An edit is saved from a page, a file changed meanwhile, closing with unsaved edits asks |
| `journey-plugin-card`, `journey-plugin-view` | A plugin is accepted; **R2:** after a change is accepted, the open view shows the new page with nobody reopening it |
| `journey-workbench`, `journey-science-log` | **E1:** an export keeps the plugins' pages; a study reads with scripts off |
| `journey-hdf5`, `journey-cad`, `journey-cad-build` | Plugins with Python packages of their own |
| `journey-voice-tab` | A page that talks and listens |
| `view-containment` | The hostile page, in Playwright's Chromium, Firefox and WebKit. That WebKit is not Safari |

**Pass:** all pass. For R2 and E1 look into the files for the step: if there is none, do it by hand in M9. After a run
end what is left: the process named in `$W/stack/runtime/clio-runtime.pid`, if it is `clio_run`.

## M7. A hostile page in the desktop app (WKWebView) and in Safari

A page that belongs to a plugin tries every way out of its frame; listeners on this computer record what got
through. No driver reaches these two, so the page runs itself and a person helps.

```sh
cd "$APP"
pnpm --filter @clio/desktop tauri:build:debug
node web/e2e/real-stack.mjs        # in a window that stays open, with the settings of M6; wait for "real-stack: ready"
```

**In the app.** Start it from a third window:

```sh
CLIO_RUNTIME_STATE_DIR="$W/stack/runtime" GACT_URL=http://127.0.0.1:18870 \
  "$APP/desktop/src-tauri/target/debug/clio-desktop"
```

`GACT_URL` is the variable this build of the app reads; without it the app looks for a CLIO on port 17800. Then:

1. Open the Web Inspector (right-click in the app, Inspect Element). In its console:
   `await window.__TAURI_INTERNALS__.invoke('view_engine')` gives the version.
2. `node web/e2e/view-containment-by-hand.mjs --engine wkwebview --version <version>`. It prints a proxy, a certificate
   and a script.
3. Ask the person, then set the proxy in System Settings, Network, Details, Proxies: HTTP and HTTPS, with
   `127.0.0.1, localhost` under "Bypass". Download the certificate and trust it in Keychain Access.
4. Paste the script into the console, then click once in the app: no page may start sound before that. The app shows
   a test page in its corner for about two and a half minutes.
5. Copy the JSON the command prints when it ends into `$W/out/M7-wkwebview.json`.
6. Do 2, 4 and 5 once more with `--without-policy`.

**In Safari.** The same with `--engine safari --version <Safari's version>`, opening the page it prints in place of
pasting a script. Click it once and leave it in front until its title says Finished. Again with `--without-policy`.
Then take the proxy and the certificate away.

What the JSON must say:

- `missing` is empty. Otherwise the page or the listeners were not reached and nothing else counts.
- `requests` is empty. **Anything there is a hole: stop and report it at once.** `refused` may name `api-redirect-...`.
- `local` is true: a service on this computer was reached only once it was added.
- `connections` decides the level. Empty: `contained`. Not empty: `requests_only`, which is allowed and is what CLIO
  tells people today; report the names.
- `reported` has a line for `fetch`, `image`, `web-socket` and `navigate-location` of `undeclared.test`: CLIO asks the
  person about a host from these.
- With `--without-policy`, `requests` is long. If it is short, the first run proves nothing.
- The app stayed where it was: no new window, no download, no other page.

If an engine is contained, propose its row (`EngineName.wkwebview` or `EngineName.safari`, with the version) for
`PROVEN` in `src/clio_agent/gact/views/containment.py`, with the run that proves it.

## M8. Sound, live connections, the microphone, the camera

macOS asks for a microphone in the name of the program it thinks is responsible. For a program started from a
terminal that is the terminal. So use the app from the disk image, opened with `open`.

```sh
gh run list --repo iowarp/clio-agent --workflow macos-bundle-smoke.yml --branch plugin-platform --limit 1
gh run download <number> --repo iowarp/clio-agent --name macos-source-dmg --dir "$W/dl/dmg"
cd "$AGENT"
CLIO_DESKTOP_DIR="$W/Applications" bash install/install.sh --desktop-package "$(ls "$W"/dl/dmg/*.dmg)"
```

Keep the stack of M7 running. Save this as `$W/setup.py`; it adds a plugin with a talking tab and one with tables,
through the server's own addresses:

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

```sh
"$PY" "$W/setup.py" "$AGENT" "$W/work"
open --env CLIO_GACT_URL=http://127.0.0.1:18870 --env CLIO_RUNTIME_STATE_DIR="$W/stack/runtime" \
  "$W/Applications/CLIO Desktop.app"
```

The packaged app reads `CLIO_GACT_URL`, not `GACT_URL`. If it starts a CLIO of its own all the same ("By hand" is not
among the workspaces), quit it, say so, and do this case in the debug app of M7: then the questions name the terminal.
Open the conversation "Voice", tab "Voice".

| Look at | Pass |
| --- | --- |
| "Sound" | A short tone after your first click in the app; it says `played` |
| "Live connection" | `open`. If it says `ReferenceError`, WKWebView has no live connections: a finding |
| "Hear me" | macOS asks for the microphone in CLIO's name. After yes, `hears you` when you speak. After no, `NotAllowedError`, and the app goes on. The text speaks of dictation alone: is that good enough? |
| The camera, **last** | In the debug app's console: `navigator.mediaDevices.getUserMedia({video:true})`. The app declares the camera (`NSCameraUsageDescription` in `Info.plist`, `com.apple.security.device.camera` in `entitlements/app.entitlements`), added without a Mac to try it on: macOS should ask once and the call should resolve. If the app ends or the call is refused, write down exactly what happens |

If `navigator.mediaDevices` is missing in the app altogether, say so: then neither works, whatever is declared.

## M9. By hand in the desktop app, and once in Safari

Same app, same conversation. For Safari build nothing: with the stack of M7 running,
`pnpm --dir "$APP/web" exec vite preview --host 127.0.0.1 --port 4173 --strictPort`, open
`http://127.0.0.1:4173` and connect to `http://127.0.0.1:18870` with the token `real-stack-access-key`. Take a picture of each.

1. **Save.** Open `run.cells` from Files, change a number, press "Save the table", then Save. `run.cells` on disk has it.
2. **Unsaved edits (R2).** Change a number and do not save. Close the tab; then go to another conversation; then choose
   another viewer with "Open with". Each asks first, and "Keep editing" keeps the number.
3. **A new conversation.** Copy `$AGENT/tests/fixtures/view_plugin/track-book` into the folder that `setup.py` printed.
   A card asks about it (Plugins, or the next message). Accept. "New conversation" shows the tab "Track book" before you
   write anything.
4. **A new version in an open view (R2).** With "Track book" open, change `<h1>Track book</h1>` in the copy's
   `views/book.html`. Accept the change on its card. The open tab shows the new heading by itself, with one line that it
   was updated. Then undo the change on the Plugins page: the old heading comes back. Turn the plugin off: the open tab
   says so and does not go on with the old page.
5. **Export (E1).** Export the conversation as HTML and open it in Safari. The plugins' pages are there and say that they
   are a saved copy. With JavaScript off (Safari's Develop menu) the text still reads. In the JSON export, a plugin's
   records are under its name.

## M10. Documents

```sh
cd "$AGENT"
"$PY" -B scripts/run_tests.py tests/test_runtime/test_document_helper.py tests/test_runtime/test_document_fonts.py \
  tests/test_runtime/test_document_fidelity.py tests/test_runtime/test_document_recalculation.py -q -rs
"$PY" scripts/check_no_libreoffice.py
mkdir -p "$W/doc" && "$PY" scripts/qualification/document_runtime/verify_install.py "$W/doc" | tee "$W/out/M10.log"
```

**Pass:** the only skips name `CLIO_DOCUMENTS_CORPUS`. In the last one each `render of` line says `document-helper` with
`reads_limited` true. `network_closed` is **false** on a Mac, for the reason in 0.5: expected. Then copy one `.docx`, one
`.pptx` and one `.xlsx` of `tests/fixtures/documents/corpus` to `$W/work` and open each in the app: its pages appear, with
letters of the right width beside the `.pdf` of the same name.

## M11. Certificates

```sh
"$PY" -B scripts/run_tests.py tests/test_gact/test_certificates.py -q -rs
uv run --no-sync clio-agent doctor --json > "$W/out/M11-doctor.json"
SSL_CERT_FILE="$W/none.pem" uv run --no-sync clio-agent doctor --json > "$W/out/M11-wrong.json"
```

**Pass:** the test passes. The row `certificates` is `ready` and names macOS; in the second file it is `misconfigured`
and names the variable and the path. If this network signs the web with a certificate of its own (a company's), say so,
and whether a web search in CLIO works there without any variable.

## M12. The desktop app: install, no network, update, uninstall

**12.1 The image from the branch,** as downloaded in M8. Note its size beside the 635 MB of v0.9.7.8.

```sh
cd "$AGENT"; A="$W/Applications/CLIO Desktop.app"
codesign --verify --deep --strict "$A" && echo sealed
uv run --no-project --python 3.14 scripts/smoke_macos_bundle.py "$A" --bundled --exercise 2>&1 | tee "$W/out/M12-smoke.log"
codesign --verify --deep --strict "$A" && echo still sealed
find "$A" -name document-helper.mjs; pgrep -l soffice
```

**Pass:** the smoke ends without an error (it boots the app, has a first chat, converts a Word file and calculates a
workbook), the seal holds before and after, the helper is inside the app, and no `soffice` runs.

**12.2 No network (DB).** An HDF5 file must open in the installed app the first time, with nothing downloaded. The app
gets a proxy that does not exist; the computer's own setting stays as it is.

```sh
cp "$APP"/web/e2e/fixtures/hdf5/*.h5 "$APP/web/e2e/fixtures/cad/bracket.py" "$W/work/"
P=http://127.0.0.1:9
open --env HTTP_PROXY=$P --env HTTPS_PROXY=$P --env ALL_PROXY=$P --env NO_PROXY=127.0.0.1,localhost \
  --env CLIO_AGENT_HOME="$W/offline" --env CLIO_RUNTIME_STATE_DIR="$W/offline-run" --env CLIO_CORE_PORT=19610 \
  --env CLIO_GACT_URL=http://127.0.0.1:9 --env CLIO_SECRET_STORE=memory --env CLIO_LM_PROVIDER=lm_studio \
  --env CLIO_LM_API_BASE=http://127.0.0.1:18899/v1 --env CLIO_LM_MODEL=clio-scripted "$A"
```

`CLIO_GACT_URL` keeps it from attaching to another CLIO. Quit any running copy first: a second start only brings the
first to the front. Add `$W/work` as a workspace and open `run.h5` from Files. **Pass:** the tree and a plot appear, and no
download finished in `$W/offline`. Then add the CAD plugin to a conversation and write "build the bracket". That needs
CadQuery, which the bundle does not carry: the answer of the tool says in words what is missing and that it needs the
network once, and nothing hangs. The seal must still hold (`codesign` as above): the carried packages are signed
too. If the person is there, repeat the first step with the network really off.

**12.3 The update from 0.9.7.8.**

```sh
gh release download v0.9.7.8 --repo iowarp/clio-agent --pattern 'CLIO.Desktop_0.9.7.8_aarch64-bundled.dmg' --dir "$W/rel"
CLIO_DESKTOP_DIR="$W/Upd" bash install/install.sh --desktop-package "$W/rel/CLIO.Desktop_0.9.7.8_aarch64-bundled.dmg"
```

Start it with `open` and `--env` for `CLIO_AGENT_HOME="$W/upd-home"` and the `CLIO_LM_*` of 12.2, without the proxies. Make
a conversation, open a Word file, and wait until `$W/upd-home/cache/document-office` is there. Quit. Install the branch's
image into the same `$W/Upd`, and start it the same way. **Pass:** the conversation and its files are there, and the
Word file opens. After the first chat or five idle minutes `document-office`, `document-office-profiles`, `lo` and
`office-fontconfig` are gone from that cache. No `soffice` process outlives the update. A LibreOffice of the person's in
`/Applications` still starts. Installing while the app is open must be refused with "Quit CLIO Desktop".

**12.4 A source install and its removal.**

```sh
export CLIO_PREFIX="$W/src-inst" CLIO_BIN_DIR="$W/src-bin" CLIO_AGENT_HOME="$W/src-home"
bash install/install.sh --source --ref plugin-platform
mkdir -p "$W/src-home/cache/"{document-office,lo,office-fontconfig,keep}
CLIO_PORT=18795 CLIO_DESKTOP_APP="$W/Upd/CLIO Desktop.app" "$W/src-bin/clio" uninstall --yes --desktop
ls "$W/src-home/cache" "$W/Upd"
unset CLIO_PREFIX CLIO_BIN_DIR; export CLIO_AGENT_HOME="$W/home"
```

**Never run the uninstaller without all of these variables.** Without `CLIO_PREFIX`, `CLIO_AGENT_HOME`, `CLIO_BIN_DIR` and
`CLIO_DESKTOP_APP` it removes the person's own CLIO; `CLIO_PORT` keeps it from looking at the server on port 17800. It
also removes the app's caches and logs in `~/Library`, which every copy of the app shares.

**Pass:** the install ends without an error and warns that the documents helper is not built, with the two commands. The
uninstall removes the three old names, leaves `keep`, and removes the app in `$W/Upd` alone. No process of yours is left.

**12.5** `uv run --no-project --python 3.14 --with pytest pytest -q -c install/tests/pytest.ini install/tests` passes.

## Hand back

1. A table: case, pass / fail / not checked, the number that shows it (tests passed, exit code), the log's name.
2. macOS' version and build, the chip, Codex's version (`0-status.json`), Safari's version, the three commits.
3. The JSON of M1, the four of M7, whole. The times of M3. The sizes of 12.1.
4. For each failure: what you did, what you saw, the first error in the log, and what you think the cause is.
5. Your branch `verify-macos` with each commit and why, and what is still not checked.
6. `$W/out` as one archive. Look through it for tokens first.

Then: the proxy and the certificate of M7 are gone, no process of yours is left (`ps -axo pid,command | grep "$W"`),
`git -C "$AGENT" worktree remove "$W/old"`, delete `$W`.
