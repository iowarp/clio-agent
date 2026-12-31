"""A scripted first chat against a packaged CLIO backend, for the bundle smokes.

The smokes prove the shipped bundle boots; this proves it also serves a person's first
chat: a conversation is opened, the person asks about a file in the workspace, the
packaged agent calls its file tool and answers with the file's content. The model is
``scripts/scripted_model_server.py`` running in the smoke's own process, so no provider
account or network is involved. Only the standard library is used: the smokes run with
``uv run --no-project``.

The packaged backend runs agent-less (``--no-agent``) and ignores ``CLIO_LM_*``: as a
person does in the app, the smoke saves the model's server under Settings > Providers
(as LM Studio's address) and sends its first message with that model selected.

    model = ScriptedModel()
    receipt = first_chat(url, token, model)  # once the backend is ready

:func:`open_hdf5` opens an HDF5 file as the app does. Its plugin's Python packages come with the
bundle, so it must work in a backend started with :func:`no_network`.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import secrets
import threading
import time
import zlib
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MODEL_ID = "clio-scripted"
PRESET_ID = "lm_studio"
QUESTION = "What is the meeting code in notes.txt?"
_TOKEN = f"plover-{secrets.token_hex(4)}"


def _scripted_module() -> Any:
    path = Path(__file__).resolve().with_name("scripted_model_server.py")
    spec = importlib.util.spec_from_file_location("clio_smoke_scripted_model", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("scripts/scripted_model_server.py is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ScriptedModel:
    """The scripted OpenAI-compatible model on a free loopback port."""

    def __init__(self) -> None:
        scripted = _scripted_module()
        self.script = scripted.Script(
            {
                "rules": [
                    {
                        "when": {"user": "meeting code", "step": 0},
                        "reply": {
                            "text": "Reading your notes.",
                            "calls": [{"name": "read_file", "arguments": {"path": "notes.txt"}}],
                        },
                    },
                    {
                        "when": {"after_tool": "read_file"},
                        "reply": {"text": "Your notes say: {{tool_result}}"},
                    },
                ],
                "default": {"text": "Nothing is scripted for that."},
            }
        )
        self.server = scripted.Server(
            0, self.script, model=MODEL_ID, context_length=131072, delay_s=0.0, verbose=False
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def address(self) -> str:
        """This server's OpenAI-compatible base URL, as a person types it in Providers."""
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def journal(self) -> str:
        with self.script.lock:
            return json.dumps(list(self.script.journal)[-6:], default=str)[-4000:]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _call(url: str, token: str, method: str = "GET", body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    with urlopen(Request(url, data=data, headers=headers, method=method), timeout=30) as reply:
        return json.load(reply)


def _call_when_up(url: str, token: str, method: str, body: Any, deadline: float) -> Any:
    """Retry while the server still answers 503 "starting" or drops the connection."""
    while True:
        try:
            return _call(url, token, method, body)
        except HTTPError as error:
            if error.code != 503 or time.monotonic() > deadline:
                detail = error.read().decode("utf-8", "replace")[:2000]
                raise RuntimeError(f"{method} {url} answered {error.code}: {detail}") from error
        except (URLError, ConnectionError, TimeoutError):
            if time.monotonic() > deadline:
                raise
        time.sleep(2)


def _texts(parts: list[dict[str, Any]]) -> list[str]:
    found: list[str] = []
    for part in parts or []:
        if part.get("type") == "text" and part.get("text"):
            found.append(str(part["text"]))
        found.extend(_texts(part.get("content") or []))
    return found


def _tool_names(messages: list[dict[str, Any]]) -> list[str]:
    stack = [part for message in messages for part in message.get("parts") or []]
    names: list[str] = []
    while stack:
        part = stack.pop()
        if part.get("tool_name"):
            names.append(str(part["tool_name"]))
        stack.extend(part.get("content") or [])
    return names


def first_chat(
    base: str, token: str, model: ScriptedModel, *, timeout: float = 300
) -> dict[str, Any]:
    """Open a conversation, ask about a file and require the answer that came from it."""
    started = time.perf_counter()
    deadline = time.monotonic() + timeout
    _call_when_up(
        f"{base}/v1/providers/servers",
        token,
        "POST",
        {"preset_id": PRESET_ID, "address": model.address},
        deadline,
    )
    workspace = _call_when_up(f"{base}/v1/workspaces/ws_default", token, "GET", None, deadline)
    root = Path(str(workspace["root_path"]))
    (root / "notes.txt").write_text(f"The meeting code is {_TOKEN}.\n", encoding="utf-8")
    session = _call_when_up(
        f"{base}/v1/sessions",
        token,
        "POST",
        {"workspace_id": "ws_default", "title": "Packaged first chat", "unattended": True},
        deadline,
    )
    sid = session["id"]
    # While the agent is still being built the server refuses the message with 503
    # "starting"; the person's app waits and sends it again, and so does the smoke.
    _call_when_up(
        f"{base}/v1/sessions/{sid}/messages",
        token,
        "POST",
        {
            "parts": [{"type": "text", "text": QUESTION}],
            "model": {"provider_id": PRESET_ID, "model_id": MODEL_ID},
        },
        deadline,
    )
    answer = ""
    tools: list[str] = []
    while time.monotonic() < deadline:
        time.sleep(1)
        status = _call(f"{base}/v1/sessions/{sid}", token).get("status")
        if status in {"running", "stopping"}:
            continue
        messages = _call(f"{base}/v1/sessions/{sid}/messages", token).get("messages", [])
        finished = [m for m in messages if m.get("role") == "assistant" and m.get("stop_reason")]
        if not finished:
            continue
        finished.sort(key=lambda m: str(m.get("created_at", "")))
        last = finished[-1]
        if last.get("stop_reason") != "end_turn" or last.get("error_info"):
            raise RuntimeError(
                f"The packaged first chat ended {last.get('stop_reason')}: {last.get('error_info')}"
            )
        answer = "\n".join(_texts(last.get("parts") or []))
        tools = sorted(set(_tool_names(messages)))
        break
    else:
        journal = model.journal()
        raise TimeoutError(f"The packaged first chat did not finish within {timeout}s {journal}")
    if _TOKEN not in answer:
        journal = model.journal()
        raise RuntimeError(
            f"The packaged first chat did not answer from the file: {answer!r} {journal}"
        )
    if not any(name.endswith("read_file") for name in tools):
        raise RuntimeError(f"The packaged first chat made no read_file call (tools: {tools})")
    return {
        "first_chat": "passed",
        "first_chat_seconds": round(time.perf_counter() - started, 3),
        "first_chat_tools": tools,
    }


#: An HDF5 file with one dataset, ``energy``: the 32-bit integers 1, 2 and 3.
_HDF5 = (
    "eNrr9HBx4+WS4mIAAQ4OBhYGAQZk8B8KWlhR+TD5BCjNCKU7oPQKJpg4I1hOAiouCDUfXV1IkKsrSPV/NACzx4YF"
    "QnMwjIKRCDxcHQNAdASUD0ulJ5hQ1aXmpRalVyLSoweF9jIysELMYoTxISmZkREiwAxVh6AFwEoFgAkVkmQVwCQr"
    "MOWCxJmYmBgh6RhiDjOjATRl86DZPGFQxgPYD1D/Bvv5u4ByNyxPKjCPplNyAADKFC6r"
)


def no_network() -> dict[str, str]:
    """Environment of a backend that reaches this computer only: its proxy is not there."""
    dead = dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"), "http://127.0.0.1:9")
    local = {"NO_PROXY": "127.0.0.1,localhost"}
    return {key: value for name, value in (dead | local).items() for key in (name, name.lower())}


def open_hdf5(base: str, token: str) -> dict[str, Any]:
    """Open an HDF5 file in its viewer and require its tree and values.

    The first use installs the packages of the viewer's plugin.
    """
    started = time.perf_counter()
    deadline = time.monotonic() + 120
    workspace = _call_when_up(f"{base}/v1/workspaces/ws_default", token, "GET", None, deadline)
    path = Path(str(workspace["root_path"])) / "run.h5"
    path.write_bytes(zlib.decompress(base64.b64decode(_HDF5)))
    openings = f"{base}/v1/workspaces/ws_default/views/openings"
    opening = _call(
        openings,
        token,
        "POST",
        {
            "engine": {"name": "chromium", "version": "158.0.0.0"},
            "view": "hdf5/arrays",
            "placement": "viewer",
            "session_id": None,
            "file": {"kind": "workspace_file", "path": path.name},
        },
    )
    data = f"{openings}/{opening['id']}/data"
    tree = json.loads(_data(f"{data}/objects", token, {"paths": ["/"]}))
    asked = {"path": "/energy", "form": "json", "start": 0}
    values = json.loads(_data(f"{data}/values", token, asked))
    if "energy" not in json.dumps(tree) or values != [1, 2, 3]:
        raise RuntimeError(f"The packaged HDF5 viewer read {tree} and {values}")
    return {"hdf5_file": "passed", "hdf5_file_seconds": round(time.perf_counter() - started, 3)}


def _data(url: str, token: str, args: dict[str, Any]) -> bytes:
    """What a data function of the opened view answers; its own words when it fails."""
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    request = Request(url, json.dumps({"args": args}).encode(), headers, method="POST")
    try:
        with urlopen(request, timeout=180) as reply:
            return bytes(reply.read())
    except HTTPError as error:
        raise RuntimeError(f"{url} answered {error.code}: {error.read().decode()}") from error
