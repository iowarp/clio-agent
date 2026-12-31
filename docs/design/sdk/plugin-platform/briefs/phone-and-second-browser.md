# Brief: plugin pages on a phone, and on a second computer

A person with an iPhone (Safari) and, if there is one, an Android phone (Chrome) does this together with a Claude on
a computer in the same Wi-Fi. The Claude runs the commands; the person holds the phone. It takes about an hour.
Two pages of a plugin are shown to the phone: one that tries to escape, and ones a person would use.

## Rules for the Claude

- The scripted model only, as below. **Never start CLIO without these settings**: a server without a model takes a
  signed-in account by itself and spends money.
- This server can be reached from the whole Wi-Fi while it runs. Use a private network, never one of a café or a
  conference, and stop it as soon as you are done.
- Never the person's own CLIO, and not ports 17800, 8787 or 5173. Do not write the token into the report.
- Report, do not repair.

## 0. Prepare

Take the steps 0.1 to 0.4 of [macos.md](macos.md) or [windows.md](windows.md) if they were not done on this computer (on
Linux those of `macos.md` work too). The commands here are for a Mac or Linux shell; on Windows run them in Git Bash
with `PY="$AGENT/.venv/Scripts/python.exe"`. Find this computer's address in the Wi-Fi and call it `IP`
(`ipconfig getifaddr en0` on a Mac, `ipconfig` on Windows, `hostname -I` on Linux).

## P1. A hostile page stays in its frame

For each phone:

1. In one window: `cd "$APP" && CLIO_AGENT_CHECKOUT="$AGENT" REAL_STACK_DIR="$W/stack" REAL_STACK_PYTHON="$PY" node web/e2e/real-stack.mjs`,
   and wait for "real-stack: ready".
2. In another, with `safari` and the version of iOS, or `chromium` and Chrome's version:
   `node web/e2e/view-containment-by-hand.mjs --engine safari --version 26.1 --host "$IP"`. The computer's firewall must let
   the printed ports in.
3. On the phone, in the settings of the Wi-Fi network, set the printed address and port as the manual proxy.
4. Open the printed certificate address and install the certificate. On an iPhone turn it on as well under Settings,
   General, About, Certificate Trust Settings.
5. Open the printed page, touch it once, and leave it in front, with the phone unlocked, until its title says Finished:
   about two and a half minutes.
6. Keep the JSON the command prints. Do 2 and 5 once more with `--without-policy`.
7. **Take the proxy and the certificate off the phone.**

**Pass:** `missing` and `requests` are empty and `local` is true. **Anything in `requests` is a hole: stop and report it at
once.** `connections` empty means `contained`; otherwise report the names, it is allowed. With `--without-policy`,
`requests` is long; if it is short, the first run proves nothing. `sound` under `unavailable` on a phone in silent
mode is not a failure: turn the sound on and run it again.

Stop the stack.

## P2. Pages a person uses

```sh
cd "$AGENT"; export CLIO_GACT_BEARER_TOKEN="$(openssl rand -hex 16)"
CLIO_WEB_DIR="$APP/web/dist" CLIO_RUNTIME_STATE_DIR="$W/phone-run" CLIO_CORE_PORT=19610 \
  "$PY" -m clio_agent.ui.cli serve --host 0.0.0.0 --port 18870
```

(`$APP/web/dist` is what `pnpm build` of step 0.3 made. Without a token the server refuses to start beyond this
computer.) Then `"$PY" "$W/setup.py" "$AGENT" "$W/work"`, with `setup.py` from W8 or M8, and
`cp "$APP"/web/e2e/fixtures/hdf5/*.h5 "$APP"/web/e2e/fixtures/cad/bracket.step "$W/work/"`.

On the phone open `http://<IP>:18870`; the app asks for the access token. Send it to the phone in a way that keeps it
private, and not into this conversation. Open the workspace "By hand" and its conversation "Voice".

| What the person does | Pass |
| --- | --- |
| Opens `run.h5`, picks a dataset, turns the phone | The tree, the plot and the table fit; nothing is cut off or under the message box |
| Opens `bracket.step`, turns and zooms the part with two fingers | It follows the fingers; the page around it does not scroll or zoom |
| Opens `run.cells`, changes a number, saves | The keyboard does not hide what is typed; Save asks, and the file on the computer has it |
| Changes a number again and leaves for another conversation (R2) | It asks before the edit is lost |
| Opens the tab "Voice" and touches it | "Sound" says `played`, "Live connection" says `open` |
| Presses "Hear me" | It says plainly that a browser opens the microphone only at an https address. That is expected here, since this address is `http` |
| "New conversation", before the first message | Its plugins' tabs are there |
| On the computer: `track-book` of step W9.3 or M9.3 is added, opened on the phone, changed and accepted (R2) | The phone shows the new page by itself |
| Exports the conversation and opens the file on the phone (E1) | The text reads and the plugins' pages say that they are a saved copy |
| Locks the phone for a minute and comes back | The page is there and still follows |

Take a picture of each. Then do the same table once in a browser on a second computer (Firefox if there is one).

## P3. A 20 GB file on another computer

One computer is the agent, the other shows it. On the agent's computer, which needs 21 GB free (a file system with sparse
files writes only 13 MB):

```sh
uv run --no-project --python 3.14 --with h5py python - "$W/work/big.h5" <<'PYTHON'
import sys, h5py
with h5py.File(sys.argv[1], "w") as f:
    stack = f.create_dataset("stack", shape=(5000, 1024, 1024), dtype="f4", fill_time="never")
    for n in (0, 2500, 4999):
        stack[n] = n
PYTHON
```

With the server of P2 running, open `big.h5` on the other computer and go to the slices 0, 2500 and 4999. **Pass:** each
shows its own number (the others are 0) in a few seconds, and the browser's network panel shows a few MB for a slice,
never the file. Note the seconds, and the memory of the server and of the process `worker_main` before and after.

## Hand back

1. For each phone and browser: its model, system and version, the two JSON of P1, the table of P2 with pass or fail and
   the pictures, the numbers of P3.
2. For each failure: what was done, what was seen, and the lines of the server's log at that time.
3. The three commits (0.2), and what was not checked.

Then: the server is stopped, the phones have no proxy and no certificate of yours, `big.h5` and your folder are gone.
