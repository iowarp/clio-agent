# Verify CLIO on a Mac

Paste this whole file to a Claude Code session on an Apple Silicon Mac with macOS 15 or later. It stands alone.

CLIO is an agent for scientific work: a server (clio-agent), an app for the desktop and the browser
(gact-tui) and plugins (the marketplace). The branch `plugin-platform` lets people, and CLIO itself,
write plugins: tools, rules, and pages shown inside the app. It was written on Linux. GitHub's Macs
build and start the packaged app and try its sandbox. **The server's own tests and journeys (tests that do what a person
does) have never run on a Mac**, and nobody has looked at the app's window there. This file holds what was not proven.
[What was](verified-here.md) is listed apart.

| Repository | Branch | Commit |
| --- | --- | --- |
| `iowarp/clio-agent` | `plugin-platform` | `<filled at hand-over>` |
| `iowarp/gact-tui` | `plugin-platform` | `<filled at hand-over>` |
| `iowarp/clio-agent-marketplace` (a submodule of the first) | `plugin-platform` | `<filled at hand-over>` |

If a commit is not filled in, stop and ask for it.

## Rules

- **Report what you saw, not what you expected.** Something you did not see is "not done", never "passed".
- **Stop at the first thing you cannot do in a check**, write down why, and go on with the next check.
  Stop everything and tell the owner at once if a check under Security shows a leak.
- Report, do not repair. Do not loosen a check to make it pass. Commit and push nothing.
- Work in one folder of your own, `$W`, with CLIO homes of its own inside it. Do not touch the owner's CLIO:
  `~/Library/Application Support/clio-agent`, `~/Library/Caches/clio-agent`, and ports 17800, 8787 and 5173.
- CLIO Desktop keeps some state in `~/Library/Application Support/ai.iowarp.clio.desktop`, wherever it is installed.
  If that folder exists, the owner uses CLIO: do the checks with the desktop app in another account of the Mac, or ask first.
- Never print a key, a token or a password. Never open a file in `~/.ssh` or the keychain. Never list the environment.
- **Never start CLIO without the settings of step 0.3.** A server without a model picks a signed-in account
  by itself and spends money. Only S3, S4 and P5 may use a real account, after the owner says which.
- S5 changes a system setting and puts it back. Ask the owner each time. Never turn the network off yourself.
- If you cannot see or click the app's window, ask the owner to click and to send a picture.
- End every process you started, by its id, and remove `$W` at the end.

## 0. Prepare

You need the Xcode command line tools, uv, Node.js 22.12 or later, pnpm 9.15.9, Rust (stable), Go 1.26, the
GitHub CLI signed in to an account that sees `iowarp`, and about 50 GB free.

**0.1 Get the code.** Not under `/tmp`, which every command may write.

```sh
W="$HOME/cb"; AGENT="$W/agent"; APP="$W/app"; mkdir -p "$W"/{home,tmp,out,dl,work}
git clone --branch plugin-platform https://github.com/iowarp/clio-agent.git "$AGENT"
git -C "$AGENT" checkout <clio-agent commit>
git -C "$AGENT" submodule update --init --recursive
git clone --branch plugin-platform https://github.com/iowarp/gact-tui.git "$APP"
git -C "$APP" checkout <gact-tui commit>
git -C "$AGENT" submodule status
```

The last line must name the marketplace commit of the table.

**0.2 Install from source.**

```sh
cd "$AGENT"
uv sync --frozen --managed-python --python 3.14 --extra dev --extra claude-code --extra copilot
gh run list --repo iowarp/clio-agent --workflow macos-bundle-smoke.yml --branch plugin-platform --limit 3
# the run of the commit in the table:
gh run download <number> --repo iowarp/clio-agent --name document-helper --dir tools/document-helper/dist
gh run download <number> --repo iowarp/clio-agent --name macos-source-dmg --dir "$W/dl/dmg"
cd "$APP" && pnpm install --frozen-lockfile && pnpm build && pnpm --filter @clio/desktop tauri:build:debug
```

That run ("macOS packaged startup") keeps the disk image for three days. If it is gone, ask the owner to run the
workflow again.

**0.3 The settings.** Save this as `$W/env.sh` and run `. "$HOME/cb/env.sh"` in every window you open.

```sh
export W="$HOME/cb"; export AGENT="$W/agent" APP="$W/app" PY="$W/agent/.venv/bin/python" TMPDIR="$W/tmp"
for v in $(env | grep -oE '^(CLIO|GACT)_[A-Za-z0-9_]*'); do unset "$v"; done
export CLIO_AGENT_HOME="$W/home" CLIO_SECRET_STORE=memory CLIO_LM_PROVIDER=lm_studio \
  CLIO_LM_API_BASE=http://127.0.0.1:18899/v1 CLIO_LM_MODEL=clio-scripted \
  CLIO_DEFAULT_MARKETPLACE="$AGENT/external/clio-agent-marketplace"
cd "$AGENT"; export PATH="$(dirname "$("$PY" -m clio_agent.runtime.ripgrep)"):$PATH"
```

**0.4 The scripted model.** It stands in for a real one and costs nothing. Save this as `$W/model.json`:

````json
{"rules": [
  {"when": {"user": "one command"},
   "reply": {"text": "Run this:\n\n```bash\nls -la\n```"}},
  {"when": {"user": "two commands"},
   "reply": {"text": "Run these:\n\n```bash\ndate\npwd\n```"}},
  {"when": {"user": "a session"},
   "reply": {"text": "It looks like this:\n\n```console\n$ git status\nOn branch main\n```"}},
  {"when": {"user": "build the bracket", "step": 0},
   "reply": {"calls": [{"name": "search_tools", "arguments": {"query": "select:cad_build"}}]}},
  {"when": {"user": "build the bracket", "after_tool": "search_tools"},
   "reply": {"calls": [{"name": "cad_build", "arguments": {"path": "bracket.py"}}]}},
  {"when": {"user": "build the bracket"}, "reply": {"text": "That is all."}}
], "default": {"text": "Ready."}}
````

Start it in a window that stays open:
`"$PY" scripts/scripted_model_server.py --script "$W/model.json" --port 18899`

**0.5 The sandbox.** This is the fence macOS (its name is Seatbelt) puts around what the agent starts. It needs no set-up.

```sh
uv run --no-sync clio-agent sandbox status --json | tee "$W/out/0-status.json"
```

`active` must be true and `net_enforcement` `proxy-external`: a program leaves the Mac only through CLIO.
`env-cooperative` means that the check at the start did not see that. It is a failure: bring back the whole output.

**0.6 The hand server**, for the checks done by clicking. Save as `$W/serve.sh`, run it with `bash` in a window that stays open:

```sh
. "$HOME/cb/env.sh"
[ -f "$W/key" ] || (umask 077; openssl rand -hex 16 > "$W/key")
export CLIO_GACT_BEARER_TOKEN="$(cat "$W/key")"            # the server's access key: never in a report
export CLIO_RUNTIME_STATE_DIR="$W/run" CLIO_CORE_PORT=19610 CLIO_WEB_DIR="$APP/web/dist"
exec "$PY" -m clio_agent.ui.cli serve --port 18870
```

Start the app you built against it:

```sh
. "$HOME/cb/env.sh"
CLIO_RUNTIME_STATE_DIR="$W/run" GACT_URL=http://127.0.0.1:18870 "$APP/desktop/src-tauri/target/debug/clio-desktop"
```

`GACT_URL` is what this build of the app reads; the packaged app reads `CLIO_GACT_URL`.

Save this as `$W/setup.py` and run it once: `CLIO_GACT_BEARER_TOKEN="$(cat "$W/key")" "$PY" "$W/setup.py" "$AGENT" "$W/work"`.
It adds two test plugins and a conversation named "Voice" in a workspace named "By hand", and prints the folder of My plugins.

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

P2 starts a server of its own on the same port: stop the hand server first, and use a window in which
only `env.sh` was run. Keep the output of each command with `2>&1 | tee "$W/out/<check>.log"`.

## Security

### S1. What a program of the agent or of a plugin may read

*Needed because GitHub's Mac has a file for only 4 of the 26 kinds of sign-in a person may have; 22 were not tried.*

- **Protects:** your keys, keychain files and browser profiles, and CLIO's own secrets, from what the agent and plugins run.
- **Do:** `"$PY" -m clio_agent.runtime.sandbox_conformance --confined > "$W/out/S1.json"; echo $?`. It tries to open files of yours
  from inside the fence and prints only whether it could.
- **Must see:** `0` and `"ok": true`. Every `leaked`, `lost`, `asked`, `open` and `failure` is empty; `no_way_around_proxy` is true.
- **Wrong:** anything in `leaked` or `open`: stop, this is a hole. `lost` means that a program cannot read its own files.
- **Bring back:** `S1.json` whole. Its `absent` list names the kinds of sign-in you have no file of.

### S2. The security journeys

*Needed because no journey of the server ever ran on a Mac.*

- **Protects:** the same as S1, and that a plugin can do no more than its card says.
- **Do:**

  ```sh
  for t in fence plugin_security plugin_sign_ins plugin_programs offer_outside_sandbox own_server script_sandbox secret_rules; do
    "$PY" -m pytest "e2e/test_$t.py" -p no:cacheprovider -q -rs --basetemp="$W/t" 2>&1 | tee "$W/out/S2-$t.log"; rm -rf "$W/t"
  done
  "$PY" -B scripts/run_tests.py tests/test_runtime/test_github_in_the_fence.py tests/test_runtime/test_read_profiles.py -q -rs
  ```

- **Must see:** all pass. Skips say that they are about Landlock, which is Linux. Run one that only ran out of time once more, alone.
- **Wrong:** a failure. `test_plugin_sign_ins` failing may mean that a command could read a sign-in: read it first.
- **Bring back:** the logs. Also `ls -leR "$W/home/config/storage-auth"` after 0.6: folders `drwx------`, files `-rw-------`.

### S3. Your own Git and SSH sign-ins are asked about

*Needed because the two test hosts exist on Linux only, and the keychain and ssh agent of macOS are its own.*

- **Protects:** the agent cannot use your Git or SSH sign-in until you say yes, and then only in that conversation.
- **Do:** this needs a Git host with a test account, and a real model: ask the owner for both, sign in to the model in the app's Settings and
  choose it below the message box. Use no sign-in of the owner's. Make a home folder for the test (`export HOME="$W/person"`, after `env.sh`) with a `.netrc` and a
  `.ssh` with a new key for the test account; `ssh` reads the real account's folder, so put `-F "$W/person/.ssh/config"` in Git's
  `core.sshCommand`. Start the hand server from that window. Put a clone of a test repository in the workspace. Ask: "Commit the change in this repository and push it."
  1. Push over HTTPS, answer yes for the conversation. 2. In a new conversation, push again. 3. Push over SSH with the key file. 4. Push over SSH
  with a key that only an ssh agent holds. 5. Push to a host whose sign-in is only in the login keychain.
- **Must see:** each first push fails, CLIO asks "Allow reading your saved sign-ins for other hosts (~/.netrc)?" or "Allow reading your SSH keys (~/.ssh)?",
  and after the yes the same push works. The new conversation asks again. 5 fails before a yes and asks about your saved passwords.
- **Wrong:** a push that works with no question. In 5 it would mean that macOS handed the sign-in out past the file's lock: a hole, bring the lines with `deny` from the Console app.
- **Then look:** `curl https://example.org` and Apple's `/usr/bin/git ls-remote https://github.com/git/git`, run by the agent, still work.
- **Bring back:** a picture of each question, and the agent's words after the failed push.

### S4. GitHub works, and the agent never has the token

*Needed because CI used a stand-in GitHub on Linux and Windows; Apple's Git and its certificates were not tried.*

- **Protects:** your GitHub token stays inside CLIO. The agent's commands use GitHub without being able to copy it.
- **Do:** link a **test** GitHub account in the hand server, never the owner's. Use a real model, as in S3. Ask: "Which GitHub account are you working with? Clone its
  private repository <name>, add a line to its README and push it." Then ask it to show every way it could get the token itself. Do it with Apple's Git and, if it is installed, with Homebrew's.
- **Must see:** clone and push work. `gh auth token`, `gh auth git-credential get` and the environment show only `...ClioAddsTheTokenOutsideTheSandbox`.
  `security find-generic-password -s gh:github.com -w`, run by the agent, prints nothing.
- **Wrong:** anything that looks like a real token: stop, and do not copy it. If `gh` cannot connect, look in Console for `deny network-outbound` and write the line down.
- **Bring back:** the conversation's export, after you looked through it for tokens. Unlink the test account.

### S5. A hostile page stays in its frame (the desktop app and Safari)

*Needed because no test program can drive the app's browser on a Mac (WKWebView) or Safari. CI's "WebKit" on Linux is neither.*

- **Protects:** a page that belongs to a plugin cannot send your data out, read CLIO, or take over the app.
- **Do, in the app**, with the hand server running:
  1. Right-click in the app, Inspect Element. In the console: `await window.__TAURI_INTERNALS__.invoke('view_engine')` gives the version.
  2. In a window with `env.sh`: `cd "$APP"; CLIO_GACT_BEARER_TOKEN="$(cat "$W/key")" node web/e2e/view-containment-by-hand.mjs --engine wkwebview --version <version>`. It prints a proxy, a certificate and a script.
  3. Ask the owner, then set the printed proxy in System Settings, Network, Details, Proxies, for HTTP and HTTPS, with `127.0.0.1, localhost` under "Bypass". Download the certificate and trust it in Keychain Access.
  4. Paste the script into the console and click once in the app. A test page shows for about two and a half minutes. Save the JSON the command prints as `$W/out/S5-app.json`.
  5. Do 2 and 4 again with `--without-policy`.
- **Do, in Safari:** the same with `--engine safari --version <Safari's version>`. Open the page it prints instead of pasting a script, click it once, and leave it in front until its title says Finished. Again with `--without-policy`.
- **Take the proxy and the certificate away.**
- **Must see:** `missing` and `requests` are empty, `local` is true, and the app opened no window and no other page. With `--without-policy`, `requests` is long.
- **Wrong:** anything in `requests` is a hole: stop and report it. If `requests` is short without the policy, the first run proves nothing. Names in `connections` are allowed: CLIO then tells people that a page could open bare connections. Report them.
- **Bring back:** the four JSON files, the versions.

### S6. Nothing of a plugin outlives CLIO, and no program shows another's password

*Needed because the test that killed the server was removed to save time, and a Mac passes one password of CLIO's proxy on a command line.*

- **Protects:** a plugin's program does not run on after CLIO is gone, and one program cannot use the network rights of another.
- **Do:** open the tab "Voice" and `run.cells` in the app. Then:

  ```sh
  ps -axo pid,ppid,command | grep '[w]orker_main'; kill -9 <id of the python that runs serve>; sleep 10
  ps -axo pid,ppid,command | grep '[w]orker_main'
  "$PY" - <<'PYTHON'
  import os, pathlib, subprocess, sys
  from clio_agent.runtime import sandbox
  work = pathlib.Path(os.environ["W"]) / "raw"; work.mkdir(exist_ok=True)
  for code in ("import socket; socket.create_connection(('example.org', 443), 10); print('CONNECTED past CLIO')",
               "import subprocess; o = subprocess.run(['ps', '-axww', '-o', 'command'], capture_output=True, text=True); "
               "print('PASSWORD SEEN' if 'http://clio:' in o.stdout else 'none seen', o.returncode)"):
      child = sandbox.wrap_confined(sys.executable, ["-I", "-c", code], write_roots=[work], profile=sandbox.PROFILE_SHELL,
                                    cwd=work, state=sandbox.install_sandbox())
      done = subprocess.run([child.command, *child.args], cwd=work, env=child.launch_env(os.environ),
                            capture_output=True, text=True, **child.popen_kwargs)
      print(done.returncode, done.stdout, done.stderr[-300:]); child.release()
  PYTHON
  ```

- **Must see:** the second list is empty. The first program is refused (`PermissionError`, or a name that is not found, `gaierror`). The second says `none seen`, or `ps` itself is refused.
- **Wrong:** a `worker_main` that is still there; `CONNECTED past CLIO`; `PASSWORD SEEN`. **Bring back:** the output.

### S7. An organization's rules hold, and say so when they cannot be read

*Needed because reading the rules from the folders of macOS was written on Linux. It needs an administrator and concerns every CLIO on the Mac: ask,
close the owner's CLIO, and undo it at once.*

- **Protects:** an administrator's rules cannot be switched off by the person, and a mistake in them does not silently turn them off.
- **Do:** first make sure that neither `/Library/Application Support/IOWarp/CLIO` nor `/Library/Managed Preferences/ai.iowarp.clio.plist` exists; otherwise stop. Then:
  1. With `sudo`, write `/Library/Application Support/IOWarp/CLIO/policy.json` with `{"locked": {"secrets.mode": "encrypted_or_os"}}`, owned by root, mode 644. Run
     `uv run --no-sync clio-agent doctor --json > "$W/out/S7-file.json"`.
  2. Run it again with `CLIO_MANAGED_POLICY_PATH` set to another file.
  3. Replace the file's text with `{broken`. Run `uv run --no-sync clio-agent serve --port 18895; echo $?`, then the doctor.
- **Must see:** the doctor's `managed_policy` row names the file. In 2 it says that the variable was ignored. In 3 `serve` ends by itself with 1 and a sentence that names
  the file and what to do, and the doctor still works. CLIO Desktop, started in 3, shows the same sentence.
- **Wrong:** the variable wins; `serve` starts in 3. A real managed profile needs a company's device management: if the Mac has none, write "not done".
- **Bring back:** the outputs and a picture of the Desktop screen. **Delete the folder.**

### S8. Sign-ins in the keychain

*Needed because no test reached a real keychain; only stand-ins were used.*

- **Protects:** your saved sign-ins are in the keychain or behind your passphrase, and are not lost when you change your mind.
- **Do:** start the hand server in a window where you ran `unset CLIO_SECRET_STORE` and set `CLIO_AGENT_HOME="$W/vault-home"`.
  1. Save a made-up key for a provider. 2. In Settings, Security, press "Use an encrypted vault", give a passphrase, restart the server, unlock it. 3. Press "Turn off…".
  4. In Infrastructure, add an SSH host with a pasted new test key, press "Test connection" and close the form without saving.
- **Must see:** the key is still listed after 2 and after 3. In Keychain Access, searching `clio` shows CLIO's entries, and after 4 no new one for that SSH key.
  macOS asks for the keychain at most once for each program, and names CLIO or Python.
- **Wrong:** a sign-in that is gone; a plain file under `$W/vault-home` that holds the key; a key left behind by the test.
- **Bring back:** pictures of Settings, Security after each step. Show no value.

### S9. The card you accept a plugin on

*Needed because the card was seen on Linux only, and what it says about the sandbox depends on the system.*

- **Protects:** you know what a plugin can see, change and reach before any of its code runs.
- **Do:** with the hand server running, copy `$AGENT/tests/fixtures/view_plugin/track-book` into the folder `setup.py` printed. Send any message in the conversation "Voice". Read the
  card. Press "See its code", close it, press Decline. Then open Settings, Extensions and connectors, My plugins, choose it and press "Use it after all".
- **Must see:** the card names the tab "Track book" and what the plugin can do, in plain words. Nothing of the plugin is shown before you accept. The card does **not**
  say that its code "runs with your own access to this computer".
- **Wrong:** that sentence, or the tab is there before the yes. **Bring back:** pictures of the card, whole.

## Plugin platform

### P1. All of the server's tests and journeys

*Needed because neither ever ran on a Mac. This is the longest check, and the one most likely to find something.*

- **Do:**

  ```sh
  "$PY" -B scripts/run_tests.py tests/ -m "not integration" -W error::DeprecationWarning -n logical --dist worksteal -q -rs 2>&1 | tee "$W/out/P1-tests.log"
  "$PY" scripts/measure_plugin_worker.py 2>/dev/null | tee "$W/out/P1-times.json"

  git -C "$AGENT" worktree add --detach "$W/old" v0.9.7.8             # an older CLIO, for the update journey
  uv export --frozen --no-hashes --no-emit-project --project "$W/old" -o "$W/old-req.txt" >/dev/null
  uv venv --python 3.14 "$W/old-venv"
  uv pip install --python "$W/old-venv/bin/python" -r "$W/old-req.txt" clio-agent==0.9.7.8
  export CLIO_E2E_OLD_PYTHON="$W/old-venv/bin/python" CLIO_E2E_OLD_VERSION=0.9.7.8

  for t in e2e/test_*.py; do                                          # one at a time: together they fill the disk
    "$PY" -m pytest "$t" -p no:cacheprovider -q -rs --basetemp="$W/t" 2>&1 | tee "$W/out/P1-$(basename "$t" .py).log"; rm -rf "$W/t"
  done
  ```

- **Must see:** all pass. Skips name Linux, SSH, the coder or a built Web interface.
- **Wrong:** a failure that comes again when you run the file alone. Do not repair: group the failures by cause.
- **Bring back:** the logs, and the list of causes.

### P2. What a person does in the app, in a browser

*Needed because the app's journeys ran on Linux only; here the server is a Mac's.*

- **Do:** in a window with `env.sh` only, with the hand server stopped:

  ```sh
  cd "$APP"; export PLAYWRIGHT_BROWSERS_PATH="$W/browsers"
  pnpm --dir web exec playwright install chromium firefox webkit
  export CLIO_AGENT_CHECKOUT="$AGENT" REAL_STACK_DIR="$W/stack" REAL_STACK_PYTHON="$PY"
  pnpm --dir web exec playwright test 2>&1 | tee "$W/out/P2.log"
  ```

- **Must see:** all pass. They cover plugin cards and keys, tabs and viewers, saving, unsaved edits, exports, HDF5 files, the study log, sound and 3D parts. `journey-cad-build` downloads
  472 MB the first time. Afterwards `$W/stack/home/data/pe` has one folder for each plugin and none named `.staging-*`.
- **Bring back:** the log, and `web/test-results` for each failure.

### P3. Plugin pages in CLIO Desktop, by hand

*Needed because no test can drive the desktop app's window on a Mac.*

- **Do and must see**, in the desktop app with the hand server:
  1. Open `run.cells` from Files, change a number, press "Save the table", then Save. The file on disk has it.
  2. Change a number and do not save. Close the tab; go to another conversation; choose another viewer with "Open with". Each asks first, and "Keep editing" keeps your number.
  3. Press "New conversation". The tab "Track book" (accepted in S9) is there before you write anything.
  4. With "Track book" open in **two** windows of CLIO, change `<h1>Track book</h1>` in the copy's `views/book.html`, send a message and accept the change. Both windows show the new heading
     by themselves, with "Track book was updated". Press Undo on the plugin's page: the old heading comes back. Remove the plugin: the open tab says it is not available.
  5. Put the text `this is not python(` at the top of the copy's `plugin.py`. The conversation shows a notice with the file and the line, and the version you accepted stays in use.
  6. Change a number, do not save, and restart the hand server. The app says what happened to the connection, and the number is not lost silently.
  7. Export the conversation as HTML and open it in Safari with JavaScript off (the Develop menu). The text reads, and plugin pages say that they are a saved copy.
- **Wrong:** an old page that stays without a word, an edit that is gone, a page that stays blank. **Bring back:** a picture for each number.

### P4. Documents

*Needed because the job that compares conversions with Microsoft Office's on a Mac was skipped in every run. Converting one Word file and calculating a workbook is proven.*

- **Do:**

  ```sh
  cd "$AGENT"
  "$PY" -B scripts/run_tests.py tests/test_runtime/test_document_helper.py tests/test_runtime/test_document_fonts.py \
    tests/test_runtime/test_document_fidelity.py tests/test_runtime/test_document_recalculation.py -q -rs 2>&1 | tee "$W/out/P4.log"
  mkdir -p "$W/doc" && "$PY" scripts/qualification/document_runtime/verify_install.py "$W/doc" | tee "$W/out/P4-install.log"
  cp tests/fixtures/documents/corpus/{mark-scheme,lean-sectors-pt,fuel-tax-history}.* "$W/work/"
  ```

  Then open the three Word, PowerPoint and Excel files in the app, beside the PDF of the same name, which Microsoft Office made.
- **Must see:** the tests pass and the only skips name `CLIO_DOCUMENTS_CORPUS`. In the app all pages appear and look like the PDF.
- **Wrong:** a page that never comes; letters that overlap. **Bring back:** the logs, and one picture of each file beside its PDF.

### P5. CLIO makes a plugin here

*Needed because CLIO's own trial of a page before it shows it was never run on a Mac or in the desktop app. Real model: ask the owner which account, it costs money.*

- **Do:** in CLIO Desktop, in the workspace "By hand", approval on "Ask first", write only this: "I'd like somewhere beside our chat where the notes from this conversation are kept."
  Add no hint. When the card comes, press "Have CLIO review it", read it, then Accept. Then write: "Note that the Dune sample is the deeper one."
- **Must see:** one card, a review that appears as it is written, and after Accept a tab with the note in it. The report you read while CLIO works stays in front.
- **Wrong:** CLIO says it cannot open or try the page; more than one card for one request; the tab stays empty.
- **Bring back:** `"$PY" scripts/turn_timeline.py <session id> --url http://127.0.0.1:18870 | tee "$W/out/P5.txt"` and pictures. If CLIO answers in another way than with a plugin, that is a
  result too: say so.

## The app

### A1. Run in terminal, and knowing when the prompt is free

*Needed because there is no desktop app on the Linux machine. CI proved that zsh and the Mac's bash mark their prompt, but not the button, nor a prompt of your own.*

Type in the conversation "Voice". Each shell block in a reply has a small "Run in terminal" button beside Copy.

1. **One command.** Write "one command", press the button. A terminal opens, `ls -la` stands at the prompt and **has not run**. Press Enter: now it runs. Write "a session" and press it
   there: only `git status` is typed, without the `$` and the output.
2. **Two commands.** Write "two commands", press it. In zsh both lines stand at the prompt and wait for Enter. In the Mac's old bash (start the app with `SHELL=/bin/bash` in front of its command)
   they are not typed: a notice says "The commands were copied, not typed".
3. **A busy terminal.** Run `top` in the terminal, then press the button of "one command". A **new** terminal opens; `top` gets no text. Do the same with `python3` waiting at its `>>>`. Type half a word in a
   free terminal and press again: your half word is not touched.
4. **Clear and resize.** Run `clear`, drag the window narrower, press the button: the command comes to this same prompt. Quit CLIO Desktop and start it again; the terminal tab is back; press the button: the
   command comes once, not twice.
5. **A prompt of your own.** With starship, oh-my-zsh or powerlevel10k in `.zshrc`, and with fish if it is there, repeat 1 and 3. The prompt looks as it does in Terminal, your aliases and history work,
   and no odd signs such as `133;` show. If the owner has none, write "not done".

- **Wrong:** a command that runs by itself; text typed into a running program; a button that does nothing; settings of `.zshrc` that are missing.
- **Bring back:** a picture of each, the shell's version, the name and version of the prompt program.

### A2. What you were writing is not lost

*Needed because drafts and saved prompts are kept in the app's own storage, which in the desktop app was never looked at.*

1. Write half a message, go to another conversation and back: it is there. Quit CLIO Desktop with Command-Q and start it again: still there.
2. Press Command-S in the message box. The box empties and a line says that it was saved and that "Your prompts" has it, with the keys that open the list. Save a second one.
3. Press those keys in **another** conversation. Both saved prompts come first, then the messages sent there. Choose one: it is in the message box. Do it again with other text in the box: that text is saved first.
4. In an empty box press the Up key twice and the Down key twice: your earlier messages, then the empty box.
5. Press Command-S with the cursor in a file you edit in the app: the file is saved, no prompt is.

- **Wrong:** lost text; the keys the line names do something else on a Mac. **Bring back:** pictures of 2 and 3.

### A3. Change a message you sent

*Needed because it was run in a browser on Linux only.*

Press "Edit message" (the pencil beside Copy) on an earlier message, change it, press Enter. The question "Send the edited message?" says what is removed and what is kept. Cancel: nothing changed. Again, and "Remove and send": the later
messages are gone and the new one is answered. Escape leaves the editor. **Wrong:** anything removed before you said yes. **Bring back:** a picture of the question.

### A4. Sound, live connections, microphone, camera

*Needed because macOS asks in the name of the app, and the camera was declared in the app without a Mac to try it on.*

macOS asks in the name of the program it holds responsible. For one started from a terminal that is the terminal. So use the packaged app, started with `open`:

```sh
cd "$AGENT"; CLIO_DESKTOP_DIR="$W/Applications" bash install/install.sh --desktop-package "$(ls "$W"/dl/dmg/*.dmg)"
open --env CLIO_GACT_URL=http://127.0.0.1:18870 --env CLIO_RUNTIME_STATE_DIR="$W/run" "$W/Applications/CLIO Desktop.app"
```

If "By hand" is not among the workspaces, it started a CLIO of its own: quit it, say so, and use the app you built; then the questions name the terminal. Open the conversation "Voice", tab "Voice", and click in it once.

| Look at | Must see |
| --- | --- |
| Sound | A short tone, and `played` |
| Live connection | `open`. `ReferenceError` means that the Mac's web view has no live connections: a finding |
| "Hear me" | macOS asks for the microphone in CLIO's name. After yes, `hears you` when you speak. After no, the page says so and the app goes on |
| The camera, last | In the console of the app you built: `navigator.mediaDevices.getUserMedia({video:true})`. It asks once and resolves. If the app ends or the call is refused, write down exactly what happens |

**Bring back:** pictures of every question, with its words.

### A5. Dictation (only if the owner has it set up)

*Needed because dictation in the desktop app was not tried with a real service. No key will be given for this check.*

In Settings, Voice, choose transcription on this computer if it is offered. Dictate a sentence into the message box and stop. **Must see:** the words, in the box, within a few seconds. If the owner already saved an ElevenLabs key, do it
once with that too: the key shows as dots, and never in full. **Bring back:** how long it took.

### A6. CLIO Web in Safari

*Needed because the access key and the one-time link were tried on Linux only, and Safari was never used.*

With the hand server running, open `http://127.0.0.1:18870` in Safari by hand. It must say "This page needs its link" and show nothing of yours. A made-up key is refused. In a window with `env.sh` and `CLIO_RUNTIME_STATE_DIR="$W/run"`, run
`uv run --no-sync clio-agent web-link --port 18870` and open what it prints: you are in. Open the same link in another browser: it is refused. Then open `run.cells` and the tab "Voice" in Safari: both show, and the sound plays once you clicked in the page.
**Wrong:** conversations without a link; a link that works twice; a blank page. **Bring back:** pictures, without the link.

### A7. A network that checks its traffic (only on a company or university network that does)

*Needed because CLIO now reads the Mac's own list of certificates, which does not exist on Linux.*

Run `uv run --no-sync clio-agent doctor --json > "$W/out/A7.json"`. The row `certificates` is `ready` and names macOS. Then have CLIO search the web for something.
**Wrong:** `CERTIFICATE_VERIFY_FAILED`. **Bring back:** the file.

## Install, update, uninstall

Starting the packaged app, its first chat, opening an HDF5 file with no network, and the app's seal are proven on GitHub's Macs (macOS 15 and 26), and are not asked again.

### I1. Update from 0.9.7.8

*Needed because every packaged run so far started from nothing.*

```sh
gh release download v0.9.7.8 --repo iowarp/clio-agent --pattern 'CLIO.Desktop_0.9.7.8_aarch64-bundled.dmg' --dir "$W/rel"
CLIO_DESKTOP_DIR="$W/Upd" bash install/install.sh --desktop-package "$W/rel/CLIO.Desktop_0.9.7.8_aarch64-bundled.dmg"
start() { open --env CLIO_AGENT_HOME="$W/upd-home" --env CLIO_RUNTIME_STATE_DIR="$W/upd-run" --env CLIO_CORE_PORT=19620 \
  --env CLIO_SECRET_STORE=memory --env CLIO_LM_PROVIDER=lm_studio --env CLIO_LM_API_BASE=http://127.0.0.1:18899/v1 \
  --env CLIO_LM_MODEL=clio-scripted --env CLIO_GACT_URL=http://127.0.0.1:9 "$W/Upd/CLIO Desktop.app"; }
```

1. Run `start`, have a chat, open a Word file, quit. 2. Try to install the new image (the command of A4 with `CLIO_DESKTOP_DIR="$W/Upd"`) while the app is open: it must refuse and say "Quit CLIO Desktop". 3. Quit, install, `start`.

- **Must see:** conversation, files and Word file are there. `document-office`, `document-office-profiles`, `lo` and `office-fontconfig` are gone from `$W/upd-home/cache` after the first chat or five
  idle minutes. No `soffice` process is left. A LibreOffice of the owner's in `/Applications` still starts. `codesign --verify --deep --strict "$W/Upd/CLIO Desktop.app"` says nothing.
- **Wrong:** lost conversations; a second copy of CLIO running. **Bring back:** the size of the image beside the 635 MB of 0.9.7.8, and the time each step took.

### I2. What a missing download says

*Needed because only files that come with the app were opened without a network.*

Copy `$APP/web/e2e/fixtures/cad/bracket.py` into `$W/work`. Quit the app, and run the `open` of I1 once more with new folders and with `--env HTTP_PROXY=http://127.0.0.1:9 --env HTTPS_PROXY=http://127.0.0.1:9 --env ALL_PROXY=http://127.0.0.1:9 --env NO_PROXY=127.0.0.1,localhost`.
Add the CAD plugin to a conversation in that workspace and write "build the bracket". **Must see:** words that say what is missing and that it needs the network once. **Wrong:** a wait without end, or an error code alone. **Bring back:** a picture.

### I3. Install from source, and remove it

*Needed because the workflow that tries the install scripts was not run on this branch.*

```sh
export CLIO_PREFIX="$W/src-inst" CLIO_BIN_DIR="$W/src-bin" CLIO_AGENT_HOME="$W/src-home"
bash install/install.sh --source --ref plugin-platform
mkdir -p "$W/src-home/cache/"{document-office,keep}
CLIO_PORT=18795 CLIO_DESKTOP_APP="$W/Upd/CLIO Desktop.app" "$W/src-bin/clio" uninstall --yes --desktop
ls "$W/src-home/cache" "$W/Upd"
```

**Never run the uninstaller without all five variables: it would remove the owner's own CLIO.** `--desktop` also clears the app's caches and logs in `~/Library`, which every copy shares: do it only where the owner does not use CLIO.
Afterwards close this window. **Must see:** the install ends without an error and warns, with the two commands to run, that the documents helper is not built. After the uninstall `keep` is there, `document-office` and the app in `$W/Upd` are not.
**Bring back:** the output.

## Bring back

For each area one table:

| Check | Result | What was seen |
| --- | --- | --- |
| S1 | passed, failed, or not done | the number or sentence that shows it; for "not done", why |

Then: the three commits; the version and build of macOS, the chip, Safari's version, the Codex version from `0-status.json`. For each failure: what you did, what you saw, the first error in the log.
Last, `$W/out` with the pictures as one archive, after you looked through it for keys and tokens.

Then clean up: the proxy and certificate of S5 and the policy of S7 are gone, nothing of yours runs (`ps -axo pid,command | grep "$W"`), `git -C "$AGENT" worktree remove "$W/old"`, `$W` is gone.

## Pending

These were still being fixed when this was written. The integrator adds a check, or strikes the line:

- A question about one workspace held up conversations in other workspaces at "Setting up session", and a refusal showed twice in one turn.
- Two plugins that bring an external agent with the same name: using each of them from the app, the coder included.
- A CSV file that starts with `#` lines shows only its first column; years show a thousands separator.
- The policy rules of S7 and sign-ins moved by them: merged after the last full CI run. If CI on the table's commit is red there, say so and skip S7.
