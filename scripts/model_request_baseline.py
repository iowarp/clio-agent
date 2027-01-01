#!/usr/bin/env python3
"""What the model is sent in a conversation with no hooks, recorded before the hook rewrite.

An acceptance tool for the ``plugin-platform`` branch (acceptance 4 of the test cases in
``docs/design/sdk/plugin-platform/hooks-plan.md``: a conversation with no hooks sends the
same requests as a build without the layer), not a test. CI runs
``--check``, so what a change adds to every conversation is seen with the change::

    python scripts/model_request_baseline.py --write   # record tests/fixtures/model_request_baseline/
    python scripts/model_request_baseline.py --check   # compare; exit 1 and say what differs
    python scripts/model_request_baseline.py --check --with-hook   # the same, under a hook that
                                                                   # gives each request back

It starts a real ``clio-agent serve`` on an empty home with the scripted model of the
journeys (``e2e/conftest.py``), holds one conversation (a plain answer, a tool call, two
calls in one answer of which one fails, a picture, a subagent that calls a tool, a
compaction and an answer after it) and keeps every request body whole, in the order the
model received them. No model account is used and none is reachable, and no network is used:
the plugin that the default marketplace pins on GitHub, which the server counts for the
model once it is there, is never fetched.

A recorded body keeps the order of its keys. Only what differs between two runs of the same
code is replaced: ids by their kind and the order they first appear in, digests that cover
an id, the run's folder and the computer's name. A message or a list of tools that an
earlier request already had, exactly, is written once and named after that.
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import socket
import struct
import sys
import time
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "scripts"), str(REPO / "e2e")]

from plugin_baseline import (  # noqa: E402  # pyright: ignore[reportMissingImports]
    run_scrubbed,
    scratch,
    write_or_check,
)

if TYPE_CHECKING:
    from conftest import Clio

BASELINE = REPO / "tests" / "fixtures" / "model_request_baseline"

#: An id: its kind, then random letters.
_ID = re.compile(
    r"\b(?P<kind>[a-z]+)_(?:(?P<sub>user|asst|summary|injection)_)?(?P<value>[0-9a-f]{10,64})\b"
)
#: An id cut short with the text around it.
_CUT_ID = re.compile(r"\b(?P<kind>[a-z]+)_[0-9a-f]*(?=\.\.\.)")
_DIGEST = re.compile(r"\b[0-9a-f]{64}\b")
#: How long the conversation must stay silent, at its end, before the requests are taken.
QUIET_S = 5.0
TURN_S = 180.0


def _rules() -> list[dict[str, Any]]:
    """What the model answers. The child has no person message: its rules match its task."""

    def read(*paths: str) -> list[dict[str, Any]]:
        return [{"name": "read_file", "arguments": {"path": path}} for path in paths]

    delegate = {"spawns": [{"task": "Report what a.txt holds."}], "wait": True}
    return [
        {"when": {"user": "say hello"}, "reply": {"text": "Hello."}},
        {
            "when": {"user": "meeting code", "step": 0},
            "reply": {"text": "Reading your notes.", "calls": read("notes.txt")},
        },
        {"when": {"user": "meeting code"}, "reply": {"text": "The code is heron-41."}},
        {
            "when": {"user": "both files", "step": 0},
            "reply": {"text": "Reading both.", "calls": read("a.txt", "missing.txt")},
        },
        {"when": {"user": "both files"}, "reply": {"text": "One of them is missing."}},
        {"when": {"user": "this picture"}, "reply": {"text": "A red square."}},
        {
            "when": {"user": "delegate", "step": 0},
            "reply": {
                "text": "Delegating.",
                "calls": [{"name": "spawn_agents_parallel", "arguments": delegate}],
            },
        },
        {"when": {"user": "being compacted"}, "reply": {"text": "The work so far, in short."}},
        {"when": {"user": "delegate"}, "reply": {"text": "The child has answered."}},
        {"when": {"user": "still there"}, "reply": {"text": "Yes, still here."}},
        {
            "when": {"system": "Report what a.txt holds.", "step": 0},
            "reply": {"text": "Reading it.", "calls": read("a.txt")},
        },
        {
            "when": {"system": "Report what a.txt holds."},
            "reply": {"text": "It holds the word alpha."},
        },
    ]


def _picture() -> dict[str, Any]:
    """A red square, as the image part a client attaches."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        checked = kind + data
        return struct.pack(">I", len(data)) + checked + struct.pack(">I", zlib.crc32(checked))

    side = 8
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + b"\xc8\0\0" * side) * side))
        + chunk(b"IEND", b"")
    )
    return {
        "type": "image",
        "mime_type": "image/png",
        "data": base64.b64encode(png).decode("ascii"),
    }


#: A program on a model point that gives back what it got.
_ECHO = """\
import json, sys

event = json.load(sys.stdin)
said = {}
if event["hook_event_name"] == "BeforeModel":
    asked = event["model_request"]
    rows = [row for row in asked["messages"] if row["role"] != "system"]
    said = {"decision": "modify", "request_patch": {"messages": rows}}
print(json.dumps(said))
"""


def _give_back(clio: Clio) -> None:
    """Put the program on every request and every reply of ``clio``."""

    script, config = clio.root / "echo.py", clio.root / "hooks.json"
    script.write_text(_ECHO, encoding="utf-8")
    run = {"type": "command", "command": sys.executable, "args": [str(script)]}
    rows = [{"id": event, "on": [event], "run": run} for event in ("BeforeModel", "AfterModel")]
    config.write_text(json.dumps({"hooks": rows}), encoding="utf-8")
    clio.extra_env["CLIO_HOOKS_CONFIG"] = str(config)


def record(*, with_hook: bool = False) -> list[tuple[str, dict[str, Any]]]:
    """Hold the conversation; every request body with the step that caused it, in order."""

    from conftest import Clio, Model, scripted  # noqa: PLC0415

    sent: list[tuple[str, dict[str, Any]]] = []
    step = "start"
    answer = scripted.Handler._complete

    def keep(handler: Any, body: dict[str, Any]) -> None:
        sent.append((step, body))
        answer(handler, body)

    scripted.Handler._complete = keep  # type: ignore[method-assign]
    model = Model()
    model.play(_rules())
    root = scratch() / "clio"
    # Nothing beyond this computer answers: with or without a network, the same plugins.
    nowhere = "http://127.0.0.1:9"
    offline = {"http_proxy": nowhere, "https_proxy": nowhere, "no_proxy": "127.0.0.1,localhost"}
    clio = Clio(root, model, workspace=root / "workspace", extra_env=offline)
    if with_hook:
        _give_back(clio)
    try:
        clio.start()
        (clio.workspace / "notes.txt").write_text("The meeting code is heron-41.\n", "utf-8")
        (clio.workspace / "a.txt").write_text("alpha\n", "utf-8")
        session = clio.post("/v1/sessions", {"title": "Baseline", "approval_mode": "bypass"})["id"]
        turns: list[tuple[str, str, str, list[dict[str, Any]]]] = [
            ("plain-answer", "Please say hello.", "Hello.", []),
            ("tool-call", "What is the meeting code?", "The code is heron-41.", []),
            ("parallel-calls", "Read both files.", "One of them is missing.", []),
            ("picture", "What is in this picture?", "A red square.", [_picture()]),
            ("subagent", "Please delegate the check.", "The child has answered.", []),
        ]
        for step, text, expected, parts in turns:  # noqa: B007 - ``keep`` reads ``step``
            _say(clio, session, text, expected, parts)
        step = "compaction"
        _compact(clio, session)
        step = "after-compaction"
        _say(clio, session, "Are you still there?", "Yes, still here.", [])
        _until_quiet(sent)
        if with_hook:
            ran = clio.get(f"/v1/hooks?session_id={session}")["recent_invocations"]
            assert {row["status"] for row in ran} == {"completed"}, f"the hook did not run: {ran}"
    finally:
        clio.close()
        model.close()
    return sent


def _say(
    clio: Clio, session: str, text: str, expected: str, parts: Sequence[dict[str, Any]]
) -> None:
    """Send ``text`` and wait until the conversation rests on the ``expected`` answer."""

    from conftest import BUSY, wait_for  # noqa: PLC0415

    with clio.client() as client:
        client.messages.post(session, text, parts=list(parts))

        def answered() -> bool:
            _allow_programs(clio, session)
            newest = client.messages.list(session)[:1]
            texts = [part.text or "" for message in newest for part in message.parts]
            return expected in texts and clio.get(f"/v1/sessions/{session}")["status"] not in BUSY

        wait_for(answered, TURN_S, f"the answer to {text!r}")


def _allow_programs(clio: Clio, session: str) -> None:
    """Answer, as the person would, whether programs may run beside their sign-ins.

    The run's home is a temporary folder, which commands may write, so a service that cannot
    close what is made there later asks before its first program. The model is not told.
    """

    rows = clio.get(f"/v1/permissions?session_id={session}&status=pending")["permissions"]
    for row in rows:
        if (row.get("consent") or {}).get("scope") == "workspace_beside_sign_ins":
            clio.post(f"/v1/permissions/{row['id']}", {"action": "allow"})


def _compact(clio: Clio, session: str) -> None:
    """Compact now, once the last turn has let go of the conversation."""

    from conftest import wait_for  # noqa: PLC0415

    from clio_agent.client import ConflictError  # noqa: PLC0415

    with clio.client() as client:

        def compacted() -> bool:
            try:
                return bool(client.sessions.compact(session)["compacted"])
            except ConflictError:
                return False

        wait_for(compacted, TURN_S, "the compaction")


def _until_quiet(sent: list[Any]) -> None:
    """Wait for requests that follow the last answer, so that none is missed by chance."""

    count, since = len(sent), time.monotonic()
    while time.monotonic() - since < QUIET_S:
        time.sleep(0.2)
        if len(sent) != count:
            count, since = len(sent), time.monotonic()


class _Normalizer:
    """Replaces what differs between two runs of the same code, the same way throughout."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}
        self.counts: dict[str, int] = {}
        self.fixed = [
            (str(scratch()), "<run>"),
            (f"/{socket.gethostname()}/", "/<machine>/"),
            (f"Machine: {socket.gethostname()}\n", "Machine: <machine>\n"),
        ]

    def _ordinal(self, kind: str, value: str) -> str:
        if value not in self.names:
            self.counts[kind] = self.counts.get(kind, 0) + 1
            self.names[value] = f"{kind}-{self.counts[kind]}"
        return f"<{self.names[value]}>"

    def text(self, value: str) -> str:
        for old, new in self.fixed:
            value = value.replace(old, new)
        value = _ID.sub(lambda m: self._ordinal(m["sub"] or m["kind"], m["value"]), value)
        value = _CUT_ID.sub(lambda m: f"<{m['kind']}-cut>", value)
        return _DIGEST.sub(lambda m: self._ordinal("digest", m[0]), value)

    def value(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: self.value(row) for key, row in value.items()}
        if isinstance(value, list):
            return [self.value(row) for row in value]
        return self.text(value) if isinstance(value, str) else value


def _files(sent: Sequence[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """One file per request; what an earlier request had, exactly, is named instead."""

    normal = _Normalizer()
    seen: dict[str, str] = {}
    files: dict[str, Any] = {}

    def once(value: Any, place: str) -> Any:
        text = json.dumps(value, ensure_ascii=False)
        if text in seen:
            return f"as in {seen[text]}"
        seen[text] = place
        return value

    for number, (step, body) in enumerate(sent, start=1):
        name = f"{number:02d}-{step}"
        request = normal.value(body)
        for index, message in enumerate(request.get("messages") or []):
            request["messages"][index] = once(message, f"{name} messages[{index}]")
        if request.get("tools"):
            request["tools"] = once(request["tools"], f"{name} tools")
        files[f"{name}.json"] = request
    return files


def main(argv: Sequence[str] | None = None) -> int:
    """Record or compare; returns the process exit code."""

    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="record the requests")
    mode.add_argument("--check", action="store_true", help="compare with the recorded requests")
    parser.add_argument(
        "--with-hook",
        action="store_true",
        help="compare under a hook that gives every request back as it got it",
    )
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(arguments)
    if args.with_hook and args.write:
        parser.error("the recorded requests are those of a conversation with no hooks")
    code = run_scrubbed(__file__, arguments)
    if code is not None:
        return code
    return write_or_check(BASELINE, _files(record(with_hook=args.with_hook)), check=args.check)


if __name__ == "__main__":
    raise SystemExit(main())
