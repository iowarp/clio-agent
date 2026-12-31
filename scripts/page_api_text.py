"""The parts of the builder's ``references/view.md`` that come from the view kit itself.

The kit is built in gact-tui, and with it ``page-api.json``: every call, handler and export with
its arguments, the shapes they take, the CSS variables, and the icons the app has for a tab and for
a page's control (gact-tui ``packages/view-kit/scripts/page-api.mjs`` reads them from the sources).
It lies with the kit's copy in ``gact/views/kit/``, so the reference tells what the kit of this
server does. :func:`filled` puts it between the marks in the reference; the words around them are
written by hand. ``gen_sdk_reference.py`` writes it, and its ``--check`` fails when it is stale.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
API = REPO / "src/clio_agent/gact/views/kit/page-api.json"
VIEW = REPO / "src/clio_agent/plugins/builtin/builder/skills/capture/references/view.md"

_MARKED = re.compile(r"(?<=^<!-- kit: )([\w ]+)( -->\n).*?(?=^<!-- /kit -->$)", re.M | re.S)
#: Those of the kit here, and those ``gen_hook_reference.py`` fills.
_MARKS = re.compile(r"^<!-- /?(?:kit|hooks).*? -->\n", re.M)


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _code(text: str) -> str:
    return f"`{_cell(text)}`" if text else ""


def _table(title: str, rows: list[Mapping[str, str]]) -> str:
    lines = [f"| {title} | Answers | What it does |", "| --- | --- | --- |"]
    lines += [f"| {_code(r['call'])} | {_code(r['answers'])} | {_cell(r['does'])} |" for r in rows]
    return "\n".join(lines) + "\n"


def _wrapped(words: list[str]) -> str:
    """Names in lines of a readable length."""

    lines = [""]
    for word in words:
        if len(lines[-1]) + len(word) > 96:
            lines.append("")
        lines[-1] += f"{word}, "
    return "\n".join(line.rstrip() for line in lines).rstrip(",") + ".\n"


def _shapes(api: Mapping[str, Any]) -> str:
    lines = [f"{shape['name']} = {shape['type']}" for shape in api["shapes"]]
    reasons = " | ".join(f"'{reason}'" for reason in api["errorReasons"])
    lines.append(f"ViewRequestError = {{ message, reason: {reasons} }}")
    return "```text\n" + "\n".join(lines) + "\n```\n"


def _variables(api: Mapping[str, Any]) -> str:
    """``--space-1``, ``-2``...: the ones that differ in their last word stand together."""

    told, before = [], ""
    for name in api["variables"]:
        stem, _, last = name.rpartition("-")
        told.append(f"`-{last}`" if stem == before else f"`{name}`")
        before = stem
    return _wrapped(told)


def _calls(api: Mapping[str, Any]) -> str:
    values = [
        {"call": f"view.{value['name']}", "answers": value["type"], "does": value["does"]}
        for value in api["values"]
    ]
    return _table("Call", [*values, *api["calls"]])


_PARTS: Mapping[str, Callable[[Mapping[str, Any]], str]] = {
    "exports": lambda api: _table("Import", api["exports"]),
    "calls": _calls,
    "handlers": lambda api: _table("Handler", api["handlers"]),
    "shapes": _shapes,
    "variables": _variables,
    "tab icons": lambda api: _wrapped(api["tabIcons"]),
    "control icons": lambda api: _wrapped(api["controlIcons"]),
}


def filled() -> str:
    """``references/view.md`` with every marked part as the kit has it now."""

    api = json.loads(API.read_text(encoding="utf-8"))
    text = VIEW.read_text(encoding="utf-8")
    told = [match[1] for match in _MARKED.finditer(text)]
    if sorted(told) != sorted(_PARTS):
        raise SystemExit(f"{VIEW.name} has the parts {told}, and needs each of {sorted(_PARTS)}.")
    return _MARKED.sub(lambda match: f"{match[1]}{match[2]}{_PARTS[match[1]](api)}", text)


def without_marks(text: str) -> str:
    """A text for readers who do not change it."""

    return _MARKS.sub("", text)
