# Verify CLIO on a phone, and in a second computer's browser

Paste this whole file to a Claude Code session on a computer (a Mac, Linux, or Windows with Git Bash). A person holds the
phone. It stands alone and takes about an hour for each phone.

CLIO is an agent for scientific work. A phone does not run CLIO: it opens **CLIO Web**, the pages that a CLIO on your computer serves, over
your own Wi-Fi. The branch `plugin-platform` lets people, and CLIO itself, write plugins that show pages inside CLIO.
Everything was looked at in a browser on Linux made as narrow as a phone. That shows the layout, and nothing about a real
phone: its keyboard, its fingers, its own browser, its lock screen. On an iPhone every browser is Safari underneath.
[What was proven already](verified-here.md) is listed apart.

| Repository | Branch | Commit |
| --- | --- | --- |
| `iowarp/clio-agent` | `plugin-platform` | `<filled at hand-over>` |
| `iowarp/gact-tui` | `plugin-platform` | `<filled at hand-over>` |
| `iowarp/clio-agent-marketplace` (a submodule of the first) | `plugin-platform` | `<filled at hand-over>` |

If a commit is not filled in, stop and ask for it.

## Rules

- **Report what was seen, not what you expected.** Something nobody saw is "not done", never "passed".
- **Stop at the first thing you cannot do in a check**, write down why, and go on with the next. Stop everything and tell the owner at once if S1 shows a hole.
- Report, do not repair. Commit and push nothing.
- While these checks run, the whole Wi-Fi can reach this CLIO. Use your own network, never one of a café, a hotel or a conference, and stop it as soon as you are done.
- Work in one folder of your own, `$W`. Do not touch the owner's CLIO, nor the ports 17800, 8787 and 5173.
- Never print a key or a token. Never list the environment. The link of step 0.5 signs in: do not put it in the report.
- **Never start CLIO without the settings of step 0.2.** A server without a model picks a signed-in account by itself and spends money. Nothing here needs a real model.
- The person undoes every setting made on the phone, and you ask whether it is done.
- End every process you started, by its id, and remove `$W` at the end.

## 0. Prepare

You need Git, uv, Node.js 22.12 or later, pnpm 9.15.9 and about 20 GB free. If you did `verify-on-macos.md` or `verify-on-windows.md` on this computer, use that folder and begin at 0.3.

**0.1 Get the code and build it.**

```sh
W="$HOME/cb"; AGENT="$W/agent"; APP="$W/app"; mkdir -p "$W"/{home,tmp,out,work}
git clone --branch plugin-platform https://github.com/iowarp/clio-agent.git "$AGENT"
git -C "$AGENT" checkout <clio-agent commit>
git -C "$AGENT" submodule update --init --recursive
git clone --branch plugin-platform https://github.com/iowarp/gact-tui.git "$APP"
git -C "$APP" checkout <gact-tui commit>
cd "$AGENT" && uv sync --frozen --managed-python --python 3.14 --extra dev --extra claude-code --extra copilot
cd "$APP" && pnpm install --frozen-lockfile && pnpm build
```

**0.2 The settings.** Save this as `$W/phone.sh` and run `. "$HOME/cb/phone.sh"` in every window. On Windows, `PY` is `$W/agent/.venv/Scripts/python.exe`.

```sh
export W="$HOME/cb"; export AGENT="$W/agent" APP="$W/app" PY="$W/agent/.venv/bin/python"
for v in $(env | grep -oE '^(CLIO|GACT)_[A-Za-z0-9_]*'); do unset "$v"; done
[ -f "$W/key" ] || (umask 077; openssl rand -hex 16 > "$W/key")
export CLIO_GACT_BEARER_TOKEN="$(cat "$W/key")"            # the server's access key: never in a report
export CLIO_AGENT_HOME="$W/phone-home" CLIO_RUNTIME_STATE_DIR="$W/phone-run" CLIO_CORE_PORT=19610 \
  CLIO_SECRET_STORE=memory CLIO_LM_PROVIDER=lm_studio CLIO_LM_API_BASE=http://127.0.0.1:18899/v1 \
  CLIO_LM_MODEL=clio-scripted CLIO_WEB_DIR="$APP/web/dist" \
  CLIO_DEFAULT_MARKETPLACE="$AGENT/external/clio-agent-marketplace"
cd "$AGENT"
```

**0.3 The scripted model**, which stands in for a real one and costs nothing. Save as `$W/phone-model.json`:

```json
{"rules": [
  {"when": {"user": "a long answer"},
   "reply": {"text": "First line.\n\nA table:\n\n| depth | site | reading |\n| --- | --- | --- |\n| 1 | Dune | 0.123456789 |\n| 2 | Terrace | 0.987654321 |\n\nLast line.", "typing_s": 20}},
  {"when": {"user": "take your time"}, "reply": {"text": "Done.", "delay_s": 90}}
], "default": {"text": "Ready."}}
```

Start it in a window that stays open: `"$PY" scripts/scripted_model_server.py --script "$W/phone-model.json" --port 18899`

**0.4 CLIO, open to your Wi-Fi.** In a second window that stays open:

```sh
. "$HOME/cb/phone.sh"; "$PY" -m clio_agent.ui.cli serve --host 0.0.0.0 --port 18870
```

Without the key of 0.2 it refuses to start like this. The computer's firewall must let port 18870 in, and S1 names a few more.

In a third window make two test plugins, a workspace and a conversation, with files to open. Save as `$W/phone-setup.py`, run `"$PY" "$W/phone-setup.py" "$AGENT" "$W/work"`, and then
`cp "$APP"/web/e2e/fixtures/hdf5/*.h5 "$APP"/web/e2e/fixtures/cad/bracket.step "$W/work/"`.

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

**0.5 Open it on the phone.** Find this computer's address in the Wi-Fi and call it `IP` (`ipconfig getifaddr en0` on a Mac, `ipconfig` on Windows, `hostname -I` on Linux). Then
`uv run --no-sync clio-agent web-link --port 18870 --ui "http://$IP:18870"` prints a link that works **once, for five minutes**. Send it to the phone privately (a message to yourself) and open it there.

## Security

### S1. A hostile page stays in its frame

*Needed because Safari on an iPhone and Chrome on Android were never tried; CI's WebKit and Chromium on Linux are other programs.*

- **Protects:** a page that belongs to a plugin cannot send your data out, read CLIO, or leave its place in the app.
- **Do:** for each phone:
  1. With CLIO running: `. "$HOME/cb/phone.sh"; cd "$APP"; node web/e2e/view-containment-by-hand.mjs --engine safari --version <iOS version> --host "$IP"`. For Android: `--engine chromium --version <Chrome's version>`.
     It prints a proxy, the address of a certificate, and a page.
  2. On the phone, in the settings of this Wi-Fi, set the printed address and port as the manual proxy. Where the phone has a field for exceptions, put the computer's address in it.
  3. Open the certificate's address and install it. On an iPhone also turn it on under Settings, General, About, Certificate Trust Settings.
  4. Open the printed page, touch it once, and leave it in front, with the phone unlocked and its sound on, until its title says Finished: about two and a half minutes. Save the JSON the command prints.
  5. Do 1 and 4 again with `--without-policy` added.
  6. **Take the proxy and the certificate off the phone.**
- **Must see:** `missing` and `requests` are empty and `local` is true. With `--without-policy`, `requests` is long.
- **Wrong:** anything in `requests` is a hole: stop and report it at once. If `requests` is short without the policy, the first run proves nothing. Names in `connections` are allowed; report them.
- **Bring back:** the two JSON files for each phone.

### S2. Only who has the link gets in

*Needed because the access key was tried from the same computer only, never from another one.*

- **Protects:** somebody else on your Wi-Fi cannot read your conversations or run anything.
- **Do:** on the phone, in a private window, open `http://<IP>:18870` without the link. Then type a made-up key. Then open the link of 0.5 a second time, in that private window.
- **Must see:** "This page needs its link" and nothing of yours. The made-up key is refused. The used link is refused. In the window that is signed in, the address bar no longer shows the code of the link.
- **Wrong:** any conversation, file name or workspace name before signing in. **Bring back:** pictures, without the link.

### S3. The card you accept a plugin on, at the width of a phone

*Needed because the card was seen in a narrow browser on Linux only, and a viewer's card never at this width.*

- **Protects:** you know what a plugin can see, change and reach before any of its code runs.
- **Do:** on the computer, copy `$AGENT/tests/fixtures/view_plugin/track-book` into the folder that `phone-setup.py` printed. On the phone, open the conversation "Voice" and send any message.
- **Must see:** the whole card can be read by scrolling, in plain words. "See its code" opens and closes. Accept and Decline can both be reached with a thumb. After Accept the tab "Track book" is there.
- **Wrong:** words cut off at the edge; buttons under the keyboard or the message box. **Bring back:** pictures of the whole card.

## Plugin platform

### P1. Files and plugin pages under a finger

*Needed because fingers, turning the phone and its keyboard do not exist in a browser on Linux. Touch in the 3D viewer was never tried.*

| What the person does in the workspace "By hand" | Must see |
| --- | --- |
| Opens `run.h5`, picks a dataset, turns the phone | The tree, the plot and the table fit; nothing is under the message box. The first time, words say what is being installed |
| Opens `bracket.step`, turns the part with one finger and zooms with two | The part follows; the page around it does not scroll or zoom |
| Opens `run.cells`, changes a number, saves | The keyboard does not hide what is typed. Save asks, and the file on the computer has the change |
| Changes a number again and leaves for another conversation | It asks before the edit is lost |
| "New conversation", before the first message | The tab "Track book" is there |
| Opens a plugin's tab from the list of tabs, then goes back to the chat | The way back is plain; the tab covers the chat and does not squeeze it |

**Bring back:** a picture of each.

### P2. A page changes while the phone shows it

*Needed because this was tried with windows on one computer only.*

With "Track book" open on the phone, change `<h1>Track book</h1>` in the copy's `views/book.html` on the computer, send a message and accept the change **on the computer**. **Must see:** the phone shows the new heading
by itself, with "Track book was updated". **Wrong:** the old page stays. **Bring back:** a picture.

### P3. An exported conversation

*Needed because exported pages were never opened on a phone.*

Export the conversation "Voice" as HTML and open the file on the phone. **Must see:** the text and tables read without zooming, and plugin pages say that they are a saved copy. **Bring back:** a picture.

## The app

### A1. What you write is not lost

*Needed because a phone ends pages it does not show, which a computer does not do.*

1. Write half a message. Lock the phone for two minutes, come back: it is there. Close the browser's page, open `http://<IP>:18870` again: still there.
2. Open "Your prompts" beside the message box. Choose "Save what you are writing for later". The box empties. Open the list in another conversation: the saved prompt comes first. Choose it: it is in the message box.
3. Touch "Edit message" on a message you sent, change it, and send. The question "Send the edited message?" can be read whole. "Remove and send" works.

Saved prompts stay on the phone that saved them. They do not show on the computer: that is so by design.
**Wrong:** lost text; a list the keyboard covers. **Bring back:** pictures of 2 and 3.

### A2. A reply goes on while the phone sleeps

*Needed because nobody saw a connection of a real phone break and come back.*

Write "take your time", lock the phone at once, unlock it after two minutes. Then write "a long answer" and walk out of the Wi-Fi's reach, or turn Wi-Fi off and on, while it writes.
**Must see:** both replies are complete, once, without loading the page again. The table of the second can be moved sideways inside the message. **Wrong:** a reply twice, half a reply, or a conversation that says it still works after it ended.
**Bring back:** pictures.

### A3. Sound, live connections, and the microphone

*Needed because each phone has rules of its own for sound and for the microphone.*

Open the tab "Voice" and touch it once, with the phone's sound on.

| Look at | Must see |
| --- | --- |
| Sound | A short tone, and `played` |
| Live connection | `open` |
| "Hear me" | It says in words that the microphone needs a secure address (https). That is right here, since this address is `http`. Nothing hangs |

**Bring back:** a picture of each, and the phone's system.

### A4. Both hands full: a question while a tab covers the chat

*Needed because a question over a tab was tried on a computer's screen only.*

On the computer, change `book.html` of P2 once more. On the phone, open the tab "Voice" and, from the computer, send a message in the same conversation. The phone must tell you that something waits for your answer, without closing the tab, and the question can be
answered. **Wrong:** a conversation that waits while the phone shows nothing. **Bring back:** a picture.

## A second computer

*Needed because every test ran browser and CLIO on one computer. If there is no second computer, write "not done".*

### C1. The same in another browser

On the second computer open a new link of 0.5, in Firefox if it is there. Do P1 and P2 once with mouse and keyboard. Press "Hear me": the same sentence about https.
**Bring back:** pictures of what differs from the phone.

### C2. A 20 GB file

*Needed because reading a small part of a very large file over a network was only reasoned about.*

On the computer with CLIO, with 21 GB free (most systems write only 13 MB of it):

```sh
. "$HOME/cb/phone.sh"
uv run --no-project --python 3.14 --with h5py python - "$W/work/big.h5" <<'PYTHON'
import sys, h5py
with h5py.File(sys.argv[1], "w") as f:
    stack = f.create_dataset("stack", shape=(5000, 1024, 1024), dtype="f4", fill_time="never")
    for n in (0, 2500, 4999):
        stack[n] = n
PYTHON
```

Open `big.h5` on the second computer and go to slices 0, 2500 and 4999. **Must see:** each shows its own number within a few seconds, and the browser's network panel shows a few MB for a slice. **Wrong:** the whole file is sent, or the page freezes.
**Bring back:** the seconds and the MB for each slice, and the memory of the CLIO server and of the process `worker_main` before and after.

## Bring back

One table for each area (Security, Plugin platform, The app, A second computer), one column for each phone or browser:

| Check | iPhone, iOS … , Safari | Android … , Chrome … | What was seen |
| --- | --- | --- | --- |
| S1 | passed, failed, or not done | | the number or sentence that shows it; for "not done", why |

Then: the three commits; for each failure what was done, what was seen, and the lines of CLIO's window at that time; the JSON files and the pictures, after you looked through them for keys.

Then clean up: CLIO and the scripted model are stopped, no phone has a proxy or a certificate of yours, `big.h5` and `$W` are gone.

## Pending

These were still being fixed when this was written. The integrator adds a check, or strikes the line:

- The list of external agents at the width of a phone, and two of them with the same name.
- A question about one workspace held up conversations in other workspaces at "Setting up session".
- A CSV file that starts with `#` lines shows only its first column; years show a thousands separator.
