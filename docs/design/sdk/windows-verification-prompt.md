# Windows and WSL verification of the ACP and A2A move (clio-agent `develop` at c574c3ba0 or later)

You are verifying, on Windows 11 with WSL2, changes that were written and tested on Linux
only. Do not assume any of it works on Windows: several paths were changed by reading the
code, never by running it. Report what you ran, what passed and what failed, with the
output. Fix what is broken in its owner module and say what you changed.

## What changed

CLIO no longer speaks ACP or A2A with JSON-RPC it wrote itself. Both now go through the
protocols' own SDKs, which are runtime dependencies: `agent-client-protocol` (module `acp`)
and `a2a-sdk` (module `a2a`).

- The server's client of ACP programs: `src/clio_agent/gact/external_agents/acp.py`,
  `acp_connection.py`, `acp_client.py`, `acp_launch.py`, `acp_paths.py`, `acp_turn.py`,
  `acp_updates.py`. `jsonrpc.py` is gone; `peer_process.py` keeps the fence, the process
  tree, the tail of stderr and the exit reasons, and holds no protocol.
- The coder: `src/clio_coder/acp.py` (SDK `Agent` toward CLIO, SDK `Client` toward the
  engine `fx`), `engine_wire.py` (an 80-line transport for the forms fx 0.0.21 uses that
  ACP lacks), `provider_auth.py` (the sign-in relay now runs inside the coder).
- An agent served to an editor: `src/clio/serve/acp.py`, `acp_server.py`,
  `acp_connection.py`, `acp_models.py`.
- A2A: `src/clio_agent/gact/external_agents/a2a.py`, `a2a_card.py`, `a2a_wire.py`
  (calling), `src/clio/serve/a2a.py`, `a2a_server.py` (serving, on uvicorn in a thread).

## Changed by reading, never run on Windows or WSL: check each

1. **Guest connection** (`src/clio_agent/gact/external_agents/coder_windows.py`
   `connect_guest`, `src/clio_coder/guest_transport.py` `client`): the endpoint is now the
   first plain line on stdin, answered with `OK`, then the ACP stream. It was a JSON-RPC
   frame. It ran on Linux against a local TLS peer only.
2. **Probe** (`coder_windows.py` `_probe`): the handshake goes through the SDK and adds a
   check of the coder's version.
3. **Guest provisioning** (`src/clio_coder/guest_host.py`): the guest now also installs
   `agent-client-protocol`. **Existing WSL guests must be provisioned again.** An older
   coder in a guest must be refused with `acp_agent_outdated` and a message that says to
   provision again: confirm that message appears and is understandable, and that after
   provisioning (`clio-coder-fx --wsl-import <folder>`) the coder works.
4. **WSL2 launch plan** (`src/clio_coder/launcher.py`): it carries the coder version CLIO
   expects.
5. **Process wrapper** (`external_agents/peer_process.py`): Windows waits, kill and MXC
   roots are meant to be unchanged; output is now drained while closing. Check that a
   peer that exits, one that is cancelled and one that crashes all end without a hang and
   without a leftover process (look at the process tree).
6. **The coder on native Windows** (`src/clio_coder/acp.py`): it uses the SDK's stdin and
   stdout, and calls `os._exit` at the end because the SDK's stdin thread could block
   shutdown. The UTF-16 `wsl.exe` output reader was removed on the belief that no caller
   passes `wsl.exe` as the engine: confirm that belief.
7. **Cancelling a turn of an ACP program**: CLIO sends `session/cancel`, waits up to 5 s
   for the prompt's answer (a program that answers is kept for the next prompt), then
   closes the program's stdin, waits 2 s, then terminates it. Before, Windows waited up to
   7 s after closing stdin. Measure Stop-to-settled for the coder while it waits for the
   model, while it waits for a permission, and while a shell command runs; on Linux these
   were 0.7 to 1.2 s. Then send another prompt and confirm the same coder process answers.
8. **An agent served over ACP** (`src/clio/serve/acp_connection.py`, `_Stdio`): a thread
   and a socket pair carry bytes between the process's stdin/stdout and the SDK. Run
   `python examples/sdk/serve_agent.py --acp` under a real ACP client (Zed, or the SDK's
   own client) on Windows: a `print()` in the script must go to stderr and never into the
   protocol; closing the client must end the program; a cancel must stop the run.
9. **An agent served over A2A** (`src/clio/serve/a2a_server.py`): uvicorn in a thread.
   `python examples/sdk/serve_agent.py --port 9100`, then call it with `a2a-sdk`'s client
   (the journey `e2e/test_script_serve.py` does this); Ctrl-C must stop it.
10. **Browser and document downloads** (`src/clio_agent/gact/browser/install.py`,
    `leftovers.py`, `src/clio_agent/runtime/install_staging.py`): the installer's temporary files now go under CLIO's browser cache
    (`TEMP`/`TMP` are set for the installer), are removed however it ends, and a server
    that starts removes what a killed one left. On Windows check: the folder really is
    used, nothing is left in `%TEMP%`, removal works while files are still open, and
    killing the server in Task Manager mid-download then starting it again cleans up and
    finishes. The same for the pinned Chromium archive and the bundled Node.js.
    When preparation starts: each plugin states the programs its tools run on, with
    `runtimes = [Runtime.chromium]` on its class (`runtimes` in its `plugin.json`), and
    `src/clio_agent/runtime/managed_runtimes.py` says how each is prepared. In the
    default marketplace: browser: Chromium; document-runtime: Office and the document
    packages; latex: Tectonic; workspace: ripgrep; shell: the GitHub CLI. It starts in the background when an agent that carries such a plugin is
    loaded (`src/clio_agent/gact/agent_runtimes.py`): at server start for the default
    agent, and when a conversation is created, opened or changed. A tool that needs a
    runtime still being prepared blocks, with the download's progress on its row, then
    runs. Each download runs in its own process at lowered priority
    (`src/clio_agent/runtime/preparation_workers.py`), which goes on when the server that
    started it stops, except when CLIO Desktop quits. On Windows check: a fresh install's
    first launch (the downloads start with the server, before any chat), a script that ends
    during the download (the process stays, outside the server's Job Object, and the next
    run joins it or finds the browser), Desktop quit during the download (nothing is left
    running, and an update or uninstall is not blocked), the Browser tab opened during the download (it should say it is
    downloading and open by itself), a browser tool called during the download (it
    waits, then works), the lowered priority, and a script whose agent has no such
    plugin (nothing is downloaded).
11. **The install check** (`scripts/ci/check_budgets.py`, `scripts/smoke_desktop_package.py`,
    `.github/workflows/install-matrix.yml`): a first launch slower than 60 s is now a
    warning with the number; the job fails only when a launch never becomes ready or its
    first chat fails, and the second launch is required. This has not run on Windows:
    watch the next "Desktop install steps (windows-latest)" run and read its receipt.

## What to run

CI's two `e2e (windows-latest, … half)` jobs together run every journey except the coder's,
so start from their results on the commit you test. The coder is not in CI on Windows; that is yours:

    uv sync --extra dev --extra claude-code --extra optimizers
    uv run python -B scripts/run_tests.py tests/test_gact/test_acp_sdk_agent.py tests/test_serve tests/test_client/test_a2a_peer.py tests/test_gact/test_browser_prepare.py -q
    clio-coder-fx --wsl-import D:\clio-wsl-distro
    set CLIO_E2E_CODER_PACKAGE=1
    uv run python -m pytest e2e/test_coder_package.py e2e/test_coder_acp.py e2e/test_acp_peer.py e2e/test_script_serve_acp.py -q
    uv run python scripts/smoke_coder_package.py

Then by hand, in Desktop, with the coder on the native route and on the WSL2 route:
open the Code tab, give the coder a small change in a Git repository, approve a
permission, steer it mid-turn, stop it mid-turn and prompt again, rewind, sign in through
the coder's relay, and land the branch. Add an A2A peer in Settings, Peers (address,
Check, the agent's card, Add) against `serve_agent.py --port 9100`, put it on a
conversation and ask something only it can answer.

## Known and accepted

- fx sends only what is new of a tool call where ACP says replace; the coder marks those
  updates (`_meta.clio.adds`) and CLIO adds them up.
- An ACP client's MCP servers are not used by a served agent; the first answer says so.
- gRPC is not spoken for A2A; an agent that offers only gRPC is reported as unusable.
- On Linux as root, Chromium's own sandbox cannot start; that is not a Windows concern.

Report: for each of the eleven items, ran or not, the result, and the output that shows
it; every fix with its commit; and anything else you found.
