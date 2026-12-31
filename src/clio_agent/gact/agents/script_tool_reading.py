"""What a person sees of a value that the tool of a script or of another's plugin returned.

CLIO does not know the tool, so it leaves nothing out and gives no field a meaning: text
reads as text, records as a table, one record as its fields, with a list among them under its
name. The app shows the call's
arguments itself, and words a failure from the tool's message
(:mod:`clio_agent.gact.presentation_observer`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from clio_agent.tools.result_errors import ToolFailure

#: Rows of a table; the exact value is in Technical details.
_MAX_ROWS = 200
_MAX_COLUMNS = 8


def returned(_arguments: Mapping[str, Any], result: Any, _structured: Any) -> dict[str, Any]:
    """The presentation of a call that returned ``result``."""

    # A call that was refused or stopped has no result either: only the app knows which.
    if result is None or isinstance(result, ToolFailure):
        return {"summary": "", "blocks": []}
    summary = ""
    if isinstance(result, list):
        count = len(result)
        summary = f"{count} result{'s' if count != 1 else ''}" if count else "No results"
    if isinstance(result, str):
        body = {"type": "text", "text": result or "The function returned empty text."}
    elif isinstance(result, dict) and result:
        body = {"type": "markdown", "text": _record(result)}
    elif isinstance(result, list) and result:
        body = _list(result)
    elif isinstance(result, dict | list):
        kind = "list" if isinstance(result, list) else "record"
        body = {"type": "text", "text": f"The function returned an empty {kind}."}
    else:
        body = {"type": "text", "text": json.dumps(result)}
    return {"summary": summary, "blocks": [{"id": "returned", **body}]}


type _Presenter = Callable[[Mapping[str, Any], Any, Any], dict[str, Any]]


def about(
    parameter: str, presenter: _Presenter
) -> tuple[_Presenter, Callable[[Mapping[str, Any]], dict[str, Any]]]:
    """``presenter``, and the presentation of a call that began, both naming what the call is
    about: the value of ``parameter``."""

    def begun(arguments: Mapping[str, Any]) -> dict[str, Any]:
        value = arguments.get(parameter)
        if value in (None, "", [], {}):
            return {"summary": "", "blocks": []}
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return {
            "subject": "subject",
            "summary": "",
            "blocks": [{"id": "subject", "type": "text", "text": text}],
        }

    def shown(arguments: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
        named, view = begun(arguments), presenter(arguments, result, structured)
        return {**named, **view, "blocks": [*named["blocks"], *view["blocks"]]}

    return shown, begun


def _record(fields: Mapping[str, Any]) -> str:
    """One record: its values, then each of its lists under its name."""

    lists = {key: _list(value) for key, value in fields.items() if value and _is_list(value)}
    parts = [
        f"- **{_text(key)}:** {_cell(value)}" for key, value in fields.items() if key not in lists
    ]
    text = "\n".join(parts)
    for key, body in lists.items():
        shown = body["text"]
        if body["type"] == "code":
            shown = f"```{body['language']}\n{shown}\n```"
        text = f"{text}\n\n**{_text(key)}**\n\n{shown}".strip()
    return text


def _is_list(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str | bytes)


def _list(rows: Sequence[Any]) -> dict[str, Any]:
    shown = rows[:_MAX_ROWS]
    more = f"\n\n{len(rows) - len(shown)} more are in Technical details."
    more = more if len(rows) > len(shown) else ""
    if not any(isinstance(row, dict | list) for row in rows):
        return {"type": "markdown", "text": "\n".join(f"- {_cell(row)}" for row in shown) + more}
    if all(isinstance(row, dict) for row in rows):
        columns = list(dict.fromkeys(str(key) for row in rows for key in row))
        if 0 < len(columns) <= _MAX_COLUMNS:
            lines = [columns, ["---"] * len(columns)]
            lines += [[_cell(row[key]) if key in row else "" for key in columns] for row in shown]
            lines[0] = [_text(column) for column in columns]
            table = "\n".join(f"| {' | '.join(line)} |" for line in lines)
            return {"type": "markdown", "text": table + more}
    text = json.dumps(rows, indent=2, ensure_ascii=False)
    return {"type": "code", "language": "json", "text": text}


def _cell(value: Any) -> str:
    if isinstance(value, str):
        return _text(value) or "(empty)"
    text = json.dumps(value, ensure_ascii=False)
    return _text(text) if isinstance(value, dict | list) else text


def _text(value: Any) -> str:
    """``value`` as one line of Markdown that reads as it is written."""

    return re.sub(r"([\\`*_{}\[\]<>|~#])", r"\\\1", " ".join(str(value).split()))


__all__ = ["returned"]
