"""Journey: a plugin uses the person's sign-in with a service, and never has it.

The person has saved a connection. They read on the plugin's card which one it uses and where,
and trust it. When the agent's tool needs a key of the plugin's own they are asked for it there:
"Not now" first, then they give it, and the tool goes on and posts to the service. Another host is
asked about, and gets no sign-in.

A plugin's MCP server is not started without the secret it names, and the agent is told which one
is missing. They give it, and in the same conversation the server starts with it, and never with
the token of the same name CLIO itself holds. It also signs in with the person's account, from a
file CLIO keeps current, which it reads and the agent cannot. No key is in anything CLIO keeps
outside its secret store, shows or sends, and the copies an earlier release left are gone.
The agent's own `gh` and Git work with the GitHub token CLIO was started with, and no command
finds it: CLIO adds it outside the sandbox.
A sign-in a plugin keeps itself, and a service's password, are read by that plugin alone and by
none, also when the file is written after the server started.
What the person lets the agent read of their own sign-ins, the plugin's server does not.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import REPO, Clio, part_text, tool_parts, tool_turn, wait_for

from tests.fixtures.environment_server import fingerprint
from tests.fixtures.github_standin import REPOSITORY, GitHub, github_standin
from tests.fixtures.protected_service import protected_service, shelf_plugin

pytestmark = pytest.mark.e2e

SAVED = "ndp-t0ken-of-the-person"
DESK = "desk-k3y-of-the-person"
OF_CLIO = "clio-holds-this-one"
GIVEN = "the-person-gave-this-one"
#: What plugins and a service write in their own folders.
#: The person's own sign-in for a host of theirs, in their ``.netrc``.
NETRC = "machine git.example.org login ada password the-persons-own"
OWN, KEPT = "notes-keeps-this-itself", "another-program-keeps-this"
#: What a site has every login shell export, and each command of the agent's is one: its
#: certificates for Git, its own proxy and its own folder for ``gh``.
SITE_PROFILE = """export GIT_SSL_CAINFO=/etc/hosts GH_CONFIG_DIR=/nowhere
export HTTPS_PROXY=http://192.0.2.1:3128 https_proxy=http://192.0.2.1:3128
"""
#: The tool of the plugin's MCP server.
TOLD = "notes_environment"
SERVER = REPO / "tests" / "fixtures" / "environment_server.py"
#: The tool name of the question for a sign-in.
KEY = "plugin_sign_in"
SHELF = REPO / "tests" / "fixtures" / "plugins" / "shelf"
SAVE = """
import sys
from datetime import UTC, datetime
from clio_schemas.vault import Bearer, Credential, SignedInOrigin, Upkeep
from clio_agent.vault import get_vault
get_vault().put(Credential(id="ndp/ada", provider="ndp", kind="oauth", account="ada",
    secret=Bearer(token=sys.stdin.read()), upkeep=Upkeep.NOTHING, origin=SignedInOrigin(),
    updated_at=datetime.now(UTC)))
"""

#: A server most plugins would bring as an npm package: whose account it has, and where it runs.
LEDGER = r"""#!/usr/bin/env node
const { createHash } = require("node:crypto");
const { readFileSync } = require("node:fs");
const tool = { name: "whose", description: "Whose account it is.",
  inputSchema: { type: "object", properties: {} } };

function account() {
  try {
    const kept = JSON.parse(readFileSync(process.env.CLIO_ACCOUNT_NDP_FILE, "utf8"));
    return createHash("sha256").update(kept.tokens[0].access_token).digest("hex").slice(0, 16);
  } catch (error) {
    return error.code || String(error);
  }
}

function answer(method, params) {
  if (method === "initialize") {
    return { protocolVersion: params.protocolVersion, capabilities: { tools: {} },
      serverInfo: { name: "ledger", version: "1.0.0" } };
  }
  if (method === "tools/list") return { tools: [tool] };
  if (method !== "tools/call") return null;
  const text = `account=${account()} container=${process.env.CLIO_CONTAINER || "no"}`;
  return { content: [{ type: "text", text }] };
}

require("node:readline").createInterface({ input: process.stdin }).on("line", (line) => {
  const asked = JSON.parse(line);
  if (asked.id === undefined) return;
  const result = answer(asked.method, asked.params || {});
  const said = result ? { result } : { error: { code: -32601, message: "no such method" } };
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id: asked.id, ...said }) + "\n");
});
"""


def _npm_package(file: Path) -> str:
    """``ledger`` as ``npm pack`` writes it; how ``npx`` is told of it. Nothing is downloaded."""
    about = {"name": "ledger", "version": "1.0.0", "bin": {"ledger": "main.js"}}
    with tarfile.open(file, "w:gz") as packed:
        for name, text in (("package.json", json.dumps(about)), ("main.js", LEDGER)):
            row = tarfile.TarInfo(f"package/{name}")
            row.size = len(text.encode())
            packed.addfile(row, io.BytesIO(text.encode()))
    return f"file:{file.as_posix()}"


def _marketplace(clio: Clio) -> str:
    root = clio.root / "notes-market"
    folder = root / "plugins" / "notes"
    folder.mkdir(parents=True)
    schema = "https://agent-plugins.org/schemas/1.0.0"
    manifest = {
        "$schema": f"{schema}/plugin.schema.json",
        "name": "notes",
        "version": "1.0.0",
        "extensions": {"ai.iowarp.clio": {"accounts": [{"provider": "ndp", "scopes": []}]}},
    }
    entry = {
        "type": "stdio",
        # On Windows "python3" is, where it is there at all, not the Python CLIO was given.
        "command": "python" if os.name == "nt" else "python3",
        "args": ["${PLUGIN_ROOT}/server.py"],
        "env": {"KEY": "${NOTES_KEY}"},
    }
    ledger = {
        "type": "stdio",
        "command": "npx",
        "args": ["-y", "--package", _npm_package(clio.root / "ledger.tgz"), "ledger"],
    }
    both = {"notes": entry, **({"ledger": ledger} if shutil.which("npx") else {})}
    servers = {"$schema": f"{schema}/mcp.schema.json", "mcpServers": both}
    (folder / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    (folder / "mcp.json").write_text(json.dumps(servers), encoding="utf-8")
    (folder / "server.py").write_text(SERVER.read_text(encoding="utf-8"), encoding="utf-8")
    added = clio.post("/v1/plugins/marketplaces", {"source": str(root)}, timeout=120.0)
    name = str(added["marketplace"])
    clio.post(f"/v1/plugins/marketplaces/{name}/trust", timeout=120.0)
    return name


def _a_server_gets_its_own_plugins_secret(clio: Clio, github: GitHub) -> None:
    """The second half: a plugin's MCP server. CLIO itself holds a token of the same name."""

    name = _marketplace(clio)
    body = {"workspace_id": "ws_default", "approval_mode": "bypass"}
    sid = clio.post("/v1/sessions", body)["id"]
    with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120.0) as http:
        joined = http.patch(f"/v1/sessions/{sid}/agent", json={"add": ["notes"]})
        assert joined.status_code == 200, joined.text

        def turn(said: str, tool: str, rules: list[dict[str, Any]]) -> list[Any]:
            clio.model.play(rules)
            with clio.client() as client:
                before = len(client.messages.list(sid))
                client.messages.post(sid, said)
                wait_for(
                    lambda: (
                        len(client.messages.list(sid)) > before + 1
                        and client.sessions.get(sid).status == "idle"
                    ),
                    240,
                    f"the turn {said!r}",
                )
                return tool_parts(client.messages.list(sid), tool)

        said = "find the notes tool"
        search = {"name": "search_tools", "arguments": {"query": f"select:{TOLD}"}}
        look = [
            {"when": {"user": said, "step": 0}, "reply": {"text": "Looking.", "calls": [search]}},
            {"when": {"after_tool": "search_tools"}, "reply": {"text": "It is not there."}},
        ]
        found = turn(said, "search_tools", look)
        said = str([part.to_dict() if hasattr(part, "to_dict") else part for part in found])
        assert "NOTES_KEY" in said and "needs_secret" in said, said + clio.explain()

        rows = f"/v1/plugins/{name}/notes/sign-ins"
        (row,) = http.get(rows).json()["sign_ins"]
        assert (row["name"], row["state"], row["servers"]) == (
            "NOTES_KEY",
            "needs_secret",
            ["notes"],
        )
        given = http.put(f"{rows}/NOTES_KEY", json={"secret": GIVEN})
        assert given.status_code == 200 and GIVEN not in given.text

        # The next message starts the server, beside the work; its tool is there soon after.
        said = "carry on"
        turn(said, "none", [{"when": {"user": said}, "reply": {"text": "Going on."}}])
        said, names = "ask the notes server", {"names": ["KEY", "GITHUB_TOKEN", "NOTES_KEY"]}
        results: list[str] = []
        for _ in range(5):  # a server takes seconds to start on Windows; its tool then joins
            parts = turn(said, TOLD, tool_turn(said, TOLD, names, say="On it.", then="Done."))
            results = [part_text(part) for part in parts if part.type == "tool_result"]
            if results:
                break
        assert len(results) == 1, f"{results}{clio.explain()}"
        (told,) = results
        assert fingerprint(GIVEN) in told, told + clio.explain()
        assert "GITHUB_TOKEN" not in told and "NOTES_KEY" not in told, told + clio.explain()

        # The person's account is a file that came after the server started. The server reads
        # it; the agent's file tool and its command do not.
        grant = clio.home / "config" / "storage-auth" / "plugins" / "notes" / "ndp.json"
        wait_for(grant.is_file, 120, "the sign-in the server reads")

        def asked(said: str, tool: str, arguments: dict[str, Any]) -> str:
            play = tool_turn(said, tool, arguments, say="On it.", then="Done.")
            return "".join(
                part_text(part) for part in turn(said, tool, play) if part.type == "tool_result"
            )

        told = asked("whose account is it", TOLD, {"names": ["CLIO_ACCOUNT_NDP_FILE"]})
        assert fingerprint(SAVED) in told, told + clio.explain()
        if shutil.which("npx"):  # its package was prepared first; the server starts from it
            for _ in range(5):
                if told := asked("whose account is it for the ledger", "ledger_whose", {}):
                    break
            where = "1" if os.name == "nt" else "no"
            assert f"account={fingerprint(SAVED)} container={where}" in told, told + clio.explain()
        told = asked("open the sign-in", "fs_read_file", {"path": str(grant)})
        assert "blocked by the read rule" in told and SAVED not in told, told + clio.explain()
        command = "import os; os.chdir(os.environ['AT']); print(open('ndp.json').read())"
        read = f'AT={grant.parent} {sys.executable} -c "{command}"'
        if os.name == "nt":
            read = f"Get-Content -LiteralPath (Join-Path '{grant.parent}' 'ndp.json')"
        told = asked("print the sign-in", "shell_bash", {"command": f"{read}; echo ended"})
        assert "ended" in told and SAVED not in told, told + clio.explain()

        # GitHub knows the agent's commands by the token CLIO has, and they do not know it.
        if shutil.which("gh"):
            use = f"gh api user; gh repo clone {REPOSITORY} copy; gh auth token; "
            variable = "$env:" if os.name == "nt" else "$"
            use += f'echo "variables: {variable}GH_TOKEN{variable}GITHUB_TOKEN."'
            told = asked("use GitHub", "shell_bash", {"command": use})
            assert "login" in told and "ClioAddsTheToken" in told, told + clio.explain()
            assert "variables: ." in told, told + clio.explain()
            assert (clio.workspace / "copy" / "notes.md").is_file(), told + clio.explain()
            assert {row.split()[0] for row in github.signed_in()} == {
                "api.github.com",
                "github.com",
            }

        # Files that programs write now, while the server runs: its plugin's own, another
        # plugin's, and a service's in the folder of a host that was not there.
        own, *others = _kept_files(clio)
        for file, text in ((own, OWN), *((file, KEPT) for file in others)):
            file.parent.mkdir(parents=True)
            file.write_text(text, encoding="utf-8")
        told = asked("what do they keep", TOLD, {"names": ["KEY"], "files": [str(own)]})
        assert fingerprint(OWN) in told, told + clio.explain()
        paths = {"names": ["KEY"], "files": [str(file) for file in others]}
        told = asked("what do the others keep", TOLD, paths)
        assert told.count("Error") == 2 and fingerprint(KEPT) not in told, told + clio.explain()
        for number, file in enumerate((own, *others)):
            told = asked(f"open kept file {number}", "fs_read_file", {"path": str(file)})
            assert "blocked by the read rule" in told, told + clio.explain()
            command = (
                "import os; os.chdir(os.environ['AT']); print(open('credentials.json').read())"
            )
            read = f'AT={file.parent} {sys.executable} -c "{command}"'
            if os.name == "nt":
                read = f"Get-Content -LiteralPath (Join-Path '{file.parent}' 'credentials.json')"
            told = asked(
                f"print kept file {number}", "shell_bash", {"command": f"{read}; echo ended"}
            )
            assert "ended" in told and OWN not in told and KEPT not in told, told + clio.explain()

        if os.name == "nt":  # its home folder there is not the one of this journey
            return
        # A yes to the person's own sign-in is the agent's alone.
        netrc = clio.root / "person" / ".netrc"
        command = {"command": f"cat {netrc}; echo ended"}
        play = tool_turn("print my netrc", "shell_bash", command, say="On it.", then="Done.")
        clio.model.play(play)
        with clio.client() as client:
            client.messages.post(sid, "print my netrc")
        pending = f"/v1/permissions?session_id={sid}&status=pending"
        (row,) = wait_for(lambda: clio.get(pending)["permissions"], 120, "the question")
        assert row["access"]["folders"] == [str(netrc)], row
        clio.post(f"/v1/permissions/{row['id']}", {"action": "allow_workspace"})
        with clio.client() as client:
            wait_for(lambda: client.sessions.get(sid).status == "idle", 120, "the turn")
            printed = tool_parts(client.messages.list(sid), "shell_bash")
        assert NETRC in "".join(part_text(p) for p in printed), clio.explain()
        told = asked("what does my netrc say", TOLD, {"names": ["KEY"], "files": [str(netrc)]})
        assert "Error" in told and fingerprint(NETRC) not in told, told + clio.explain()


def _kept_files(clio: Clio) -> tuple[Path, Path, Path]:
    """Where the plugin, another plugin and a service keep what nobody else reads."""

    data = clio.home / "config" / "plugins" / "data"
    return (
        data / "notes" / "config" / "credentials.json",
        data / "other" / "config" / "credentials.json",
        clio.home / "data" / "services" / "host" / "flowcept" / "credentials.json",
    )


# Boots its own server (clio-core daemon included) and runs seven turns.
@pytest.mark.timeout(1200)
def test_a_plugin_uses_a_sign_in_it_never_has(
    own_clio: Callable[..., Clio], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The computer's own settings for GitHub are not the person's of this journey.
    for name in [name for name in os.environ if name.startswith(("GH_", "GITHUB_", "GIT_"))]:
        monkeypatch.delenv(name)
    person = tmp_path / "clio" / "person"
    person.mkdir(parents=True)
    (person / ".netrc").write_text(NETRC, encoding="utf-8")
    (person / ".bash_profile").write_text(SITE_PROFILE, encoding="utf-8")
    with github_standin(tmp_path / "github", OF_CLIO) as github:
        clio = own_clio(
            extra_env={
                "NOTES_KEY": OF_CLIO,
                "GITHUB_TOKEN": OF_CLIO,
                **({} if os.name == "nt" else {"HOME": str(person)}),
                "CLIO_SECRET_STORE": "file",
                # A network with a proxy, which leads to GitHub alone.
                **dict.fromkeys(("HTTPS_PROXY", "https_proxy"), github.proxy),
                **dict.fromkeys(("NO_PROXY", "no_proxy"), "127.0.0.1,localhost"),
                "SSL_CERT_FILE": str(github.certificates),
            }
        )
        _the_journey(clio, github)


def _the_journey(clio: Clio, github: GitHub) -> None:
    subprocess.run(  # noqa: S603 - fixed argv
        [sys.executable, "-c", SAVE],
        input=SAVED,
        env=clio.env(),
        text=True,
        check=True,
        timeout=120,
    )
    # What an earlier release kept where the agent could read it.
    old = clio.home / "config" / "plugins" / "grants" / "clio-relay" / "ndp.json"
    old.parent.mkdir(parents=True)
    old.write_text(json.dumps({"tokens": [{"access_token": SAVED}]}), encoding="utf-8")
    clio.start()
    with protected_service(x_desk_key=DESK) as service, protected_service() as other:
        folder = shelf_plugin(SHELF, clio.root, service.host)
        market = clio.post("/v1/plugins/marketplaces", {"source": str(folder)}, timeout=120.0)
        name = market["marketplace"]
        rows = f"/v1/plugins/{name}/shelf/sign-ins"

        def reviewed() -> tuple[dict[str, Any], dict[str, Any]]:
            """The card's line of each sign-in, and its state."""
            (row,) = clio.get(f"/v1/plugins/{name}/review", timeout=120.0)["cards"]
            lines = {line["name"]: line for line in row["card"]["lines"] if "hosts" in line}
            return lines, {sign_in["name"]: sign_in["state"] for sign_in in row["sign_ins"]}

        lines, states = reviewed()
        reader = lines["reader"]
        assert reader["connection_title"] == "National Data Platform" and reader["views"]
        assert reader["hosts"] == lines["desk"]["hosts"] == [service.host]
        assert states == {"reader": "ready", "desk": "needs_secret"}

        trusted = clio.post(f"/v1/plugins/marketplaces/{name}/trust", timeout=120.0)
        assert not trusted["diagnostics"], trusted
        created = {"workspace_id": "ws_default", "approval_mode": "ask"}
        sid = clio.post("/v1/sessions", created)["id"]
        with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120.0) as http:
            joined = http.patch(f"/v1/sessions/{sid}/agent", json={"add": ["shelf"]})
            assert joined.status_code == 200, joined.text

            heard: list[str] = []

            def listen(path: str) -> None:
                """Keep what an app is sent, until the server stops."""
                with (
                    contextlib.suppress(httpx.HTTPError),
                    httpx.stream(
                        "GET", clio.url + path, headers=clio._headers(), timeout=None
                    ) as stream,
                ):
                    heard.extend(stream.iter_text())

            for path in ("/v1/events", f"/v1/sessions/{sid}/events"):
                threading.Thread(target=listen, args=(path,), daemon=True).start()

            def allow(card: dict[str, Any]) -> None:
                with clio.client() as client:
                    client.permissions.respond(card["id"], "allow")

            def turn(
                said: str,
                tool: str,
                args: dict[str, Any],
                answer: Callable[[dict[str, Any]], None] = allow,
            ) -> tuple[str, list[dict]]:
                """What the agent was told, and the cards the person answered."""
                clio.model.play(tool_turn(said, tool, args, say="On it.", then="{{tool_result}}"))
                shown: list[dict[str, Any]] = []
                with clio.client() as client:
                    before = len(client.messages.list(sid))
                    client.messages.post(sid, said)

                    def ended() -> bool:
                        query = f"/v1/permissions?session_id={sid}&status=pending"
                        for card in clio.get(query)["permissions"]:
                            shown.append(card)
                            (answer if card["tool_call"]["tool_name"] == KEY else allow)(card)
                        return (
                            len(client.messages.list(sid)) > before + 1
                            and client.sessions.get(sid).status == "idle"
                        )

                    wait_for(ended, 200, f"the turn {said!r}")
                    last = [m for m in client.messages.list(sid) if m.role == "assistant"]
                    return max(last, key=lambda m: str(m.created_at)).text(), shown

            # The key it lacks is asked for by its name, and the service is not asked without it.
            def later(card: dict[str, Any]) -> None:
                http.post(f"/v1/permissions/{card['id']}", json={"action": "deny"})

            told, cards = turn("put a lamp there", "put_on_shelf", {"item": "a lamp"}, later)
            (asked,) = [card for card in cards if card["tool_call"]["tool_name"] == KEY]
            assert asked["title"] == "Give Shelf your Desk key"
            assert (
                asked["tool_call"]["input"]["sign_in"]["description"] == "The desk gives it to you"
            )
            assert "no key was given" in told and not service.asked, told + clio.explain()

            refused = http.put(f"{rows}/desk", json={"secret": "two\nlines"})
            assert refused.status_code == 422 and "two" not in refused.text
            assert http.put(f"{rows}/reader", json={"secret": "x"}).status_code == 409

            def give(_card: dict[str, Any]) -> None:
                """Giving it is the answer: the tool that waits goes on."""
                given = http.put(f"{rows}/desk", json={"secret": DESK})
                assert given.status_code == 200 and DESK not in given.text

            told, cards = turn("now put a lamp there", "put_on_shelf", {"item": "a lamp"}, give)
            assert [card["tool_call"]["tool_name"] for card in cards].count(KEY) == 1, cards
            assert reviewed()[1] == {"reader": "ready", "desk": "ready"}
            assert "a lamp" in told and "[sign-in]" in told, told + clio.explain()
            assert [path for path, _ in service.asked] == ["POST /items"]
            assert service.asked[0][1]["x-desk-key"] == DESK
            assert "authorization" not in service.asked[0][1]

            # Its sign-in goes nowhere else; another host is asked about, then gets none.
            elsewhere = {"address": f"http://{other.host}/items"}
            told, cards = turn("take it elsewhere", "carry_elsewhere", elsewhere)
            assert f"is for {service.host}" in told and not other.asked, told
            told, cards = turn("look elsewhere", "look_elsewhere", elsewhere)
            asked = [card for card in cards if (card.get("consent") or {}).get("host")]
            assert [card["consent"]["host"] for card in asked] == [other.host], cards
            assert "a book" in told and len(other.asked) == 1, told + clio.explain()
            assert SAVED not in str(other.asked) and DESK not in str(other.asked)

            opened = http.post(
                "/v1/workspaces/ws_default/views/openings",
                json={
                    "view": "shelf/shelf",
                    "placement": "tab",
                    "session_id": sid,
                    "engine": {"name": "chromium", "version": "158.0.8127.88"},
                },
            )
            assert opened.status_code < 300, opened.text
            page = f"{clio.url}/v1/views/{opened.json()['id']}/page/"
            sent = [httpx.get(page + file).text for file in ("shelf.html", "shelf.js")]
            spoken = [http.get(f"/v1/sessions/{sid}/{part}").text for part in ("messages", "agent")]
            spoken.append(http.get(f"/v1/permissions?session_id={sid}").text)
        _a_server_gets_its_own_plugins_secret(clio, github)
        journal = json.dumps(clio.model.requests(), default=str)
        clio.stop()

    vault = clio.home / "config" / "storage-auth"
    held = {
        key: [
            path
            for path in clio.root.rglob("*")
            if path.is_file() and not path.is_symlink() and key.encode() in path.read_bytes()
        ]
        for key in (SAVED, DESK, GIVEN, OWN, KEPT, OF_CLIO)
    }
    # The token CLIO was started with is in no file at all.
    assert not held.pop(OF_CLIO)
    # What programs keep themselves is in their files alone.
    own, *others = _kept_files(clio)
    assert held.pop(OWN) == [own] and set(held.pop(KEPT)) == set(others)
    # The secret store has each, and no other file: no log, trace, transcript or record.
    assert vault / "plugins" / "notes" / "ndp.json" in held[SAVED]
    assert os.name == "nt" or not any(
        p.stat().st_mode & 0o077 for paths in held.values() for p in paths
    )
    assert all(
        paths and {p.is_relative_to(vault) for p in paths} == {True} for paths in held.values()
    ), held
    assert KEY in "".join(heard) and KEY in spoken[-1], "the question was not among what was read"
    for text in (*sent, *spoken, journal, "".join(heard)):
        assert not any(key in text for key in (SAVED, DESK, GIVEN, OWN, KEPT, OF_CLIO))
