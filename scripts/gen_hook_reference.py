#!/usr/bin/env python3
"""Write what the documents say of hooks' points from the table the engine reads.

    uv run python scripts/gen_hook_reference.py            # write the parts
    uv run python scripts/gen_hook_reference.py --check    # fail when one is stale (CI)

The table is ``src/clio_agent/hooks/_points.py``; what an event holds comes from its class in
``src/clio/hooks/events.py`` and what a program reads from the envelope CLIO writes. Each document
has the parts it needs between two marks, ``<!-- hooks: points -->`` and ``<!-- /hooks -->`` (in an
``.mdx`` page ``{/* hooks: points */}`` and ``{/* /hooks */}``). The words around them are written by
hand. The generated pages of the website take their parts from here too: ``plugin_pages.py`` makes
the table of moments in ``plugins/reference.mdx``, and ``gen_sdk_reference.py`` puts the builder's
references on ``plugins/for-models.md``, so run that one after this one.
"""

from __future__ import annotations

import argparse
import dataclasses
import re
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from sdk_reference_text import cell, commented, prose, table

from clio.commands import command
from clio.hooks import HOOK_EVENTS, HookEvent, ModelView, On, Power, ViewRole
from clio.hooks.view import TextPart, ViewMessage
from clio.hooks.words import ChangeField
from clio_agent.hooks._config import DEFAULT_TIMEOUT_MS
from clio_agent.hooks._points import (
    POINTS,
    RENAMED,
    SEMANTIC_EVENT,
    HookPoint,
    ReleasedForm,
    WhenItFails,
)
from clio_agent.hooks._wire import envelope

REPO = Path(__file__).resolve().parents[1]
SITE = REPO / "site/src/content/docs/docs"
CAPTURE = REPO / "src/clio_agent/plugins/builtin/builder/skills/capture/references"

#: Fields every event has that say something at these points only.
SHARED: Mapping[On, tuple[str, ...]] = {
    On.tool_call: ("tool", "arguments"),
    On.tool_result: ("tool", "arguments"),
    On.stop: ("answer",),
    On.answer: ("answer",),
    On.turn_settled: ("answer",),
}
SHARED_SAYS: Mapping[str, str] = {
    "tool": "The full name of the tool, such as `shell_bash`.",
    "arguments": "The arguments of the call.",
    "answer": "The answer of the turn, as far as there is one.",
}
#: What ``fail_closed=True`` does, by what the table says of the point.
FAILS: Mapping[WhenItFails, str] = {
    WhenItFails.refuse: "It does not happen",
    WhenItFails.withhold: "The content is withheld",
    WhenItFails.nothing: "Nothing: it goes on",
}
#: How a program of ``hooks.json`` writes what it answers.
FORMS: Mapping[ReleasedForm, str] = {
    ReleasedForm.context: "`additionalContext`",
    ReleasedForm.deny: "`deny`",
    ReleasedForm.ask: "`ask`",
    ReleasedForm.defer: "`defer`",
    ReleasedForm.input: "`modify` with `input`",
    ReleasedForm.result: "`synthesize` with `result`",
    ReleasedForm.output: "`updatedToolOutput`",
    ReleasedForm.note: "`note`",
    ReleasedForm.check: "`check`",
    ReleasedForm.llm_response: "`llm_response`",
    ReleasedForm.model_override: "`modify` with `model_override`",
    ReleasedForm.request_patch: "`modify` with `request_patch`",
}
#: Points where a form is written in another way.
_FORMS_AT: Mapping[tuple[On, ReleasedForm], str] = {
    (On.answer, ReleasedForm.output): "`updatedAnswer`",
    (On.tool_result, ReleasedForm.deny): "`deny`, which the agent reads as an objection",
    (On.subagent_stop, ReleasedForm.deny): "`deny`, which sends the subagent back",
    (On.stop, ReleasedForm.deny): "`deny`, which sends the agent back to work",
    (On.before_model, ReleasedForm.llm_response): "`synthesize` with `llm_response`",
}
#: What stands in every envelope.
_ALWAYS = ("schema_version", "hook_id", "hook_event_name", "session_id", "turn_id", "cwd")


# --------------------------------------------------------------------------- #
# what the code says of a point
# --------------------------------------------------------------------------- #


def powers(row: HookPoint) -> str:
    """What a hook may do there, as ``may`` names it."""

    return ", ".join(f"`{word}`" for word in Power if word in row.actions) or "it only looks"


def changes(row: HookPoint) -> str:
    """What ``hook.change`` replaces there."""

    return ", ".join(f"`{name}`" for name in row.changes)


def given(row: HookPoint) -> dict[str, str]:
    """What the event of a point has beside the rest, and what each is."""

    everywhere = {field.name for field in dataclasses.fields(HookEvent)}
    said: dict[str, str] = {}
    for cls in reversed(row.payload.__mro__):
        if dataclasses.is_dataclass(cls):
            said |= commented(cls)
    found = {name: SHARED_SAYS[name] for name in SHARED.get(row.point, ())}
    if isinstance(vars(row.payload).get("text"), property):  # the prompt, by the point's own name
        found["text"] = (row.payload.text.__doc__ or "").strip()
    for field in dataclasses.fields(row.payload):
        if field.name not in everywhere:
            if field.name not in said:
                raise SystemExit(f"{row.payload.__name__}.{field.name} has no `#:` comment")
            found[field.name] = said[field.name]
    return found


def read_by_program(row: HookPoint) -> list[str]:
    """The keys of the envelope that a program gets for the point, beside those of every one."""

    sample: dict[str, Any] = {}
    if row.point in (On.before_model, On.after_model):
        said = ViewMessage(ViewRole.user, (TextPart("a", "a"),))
        sample["view"] = ModelView((said,))
    if row.point in (On.tool_call, On.tool_result):
        sample = {"tool_name": "a", "tool_input": {}}
    if isinstance(vars(row.payload).get("text"), property):
        sample["prompt"] = "a"
    body = envelope(row.payload(**sample), "a")
    keys = [f"`{key}`" for key in body if key not in (*_ALWAYS, "payload")]
    # ``answer`` is written for every point and says something at three.
    skipped = set() if "answer" in SHARED.get(row.point, ()) else {"answer"}
    return keys + [f"`payload.{key}`" for key in body.get("payload") or () if key not in skipped]


# --------------------------------------------------------------------------- #
# the parts
# --------------------------------------------------------------------------- #


def _points() -> list[str]:
    rows = [
        (
            f"`{row.event}`",
            f"`{row.point}`",
            cell(row.when),
            powers(row),
            changes(row),
            FAILS[row.fails] if row.actions else "",
        )
        for row in POINTS.values()
    ]
    rows.append((f"`{SEMANTIC_EVENT}`", "none", "Every semantic event", "it only looks", "", ""))
    columns = ("event in `hooks.json`", "`On.`", "when", "a hook may", "`change` replaces")
    return table((*columns, "when one with `fail_closed` fails"), rows)


def _events() -> list[str]:
    lines = []
    for row in POINTS.values():
        lines += [f"**`{row.point}`**: {cell(row.fires)}.", ""]
        lines += table(
            ("in the event", "what it is"),
            [(f"`ev.{name}`", cell(says)) for name, says in given(row).items()],
        )
    return lines


def _wire() -> list[str]:
    rows = []
    for row in POINTS.values():
        forms = [_FORMS_AT.get((row.point, form), FORMS[form]) for form in row.released]
        reads = ", ".join(read_by_program(row))
        rows.append((f"`{row.event}`", reads, ", ".join(forms) or "it only looks"))
    return table(("event", "beside the keys of every event", "answers with an effect"), rows)


def _names() -> list[str]:
    rows = [(f"`{point}`", f"`{event}`", RENAMED.get(On(point), "")) for point, event in _pairs()]
    return table(
        ("`On.`", "event in `hooks.json`", ""),
        [(on, event, f"the released name of `{now}`" if now else "") for on, event, now in rows],
    )


def _pairs() -> Iterator[tuple[str, str]]:
    yield from ((str(point), row.event) for point, row in POINTS.items())
    yield from ((str(old), HOOK_EVENTS[old]) for old in RENAMED)


def _moments() -> list[str]:
    rows = [(f"`On.{r.point}`", cell(r.when), powers(r), changes(r)) for r in POINTS.values()]
    return table(("Moment", "When", "Powers", "What `hook.change` takes"), rows)


def _for_programs() -> list[str]:
    rows = []
    for row in POINTS.values():
        forms = [_FORMS_AT.get((row.point, form), FORMS[form]) for form in row.released]
        rows.append((f"`{row.event}`", cell(row.when), ", ".join(forms) or "Nothing: it looks on"))
    return table(("Event", "When it fires", "What the program can answer"), rows)


def _failing() -> list[str]:
    def at(what: WhenItFails) -> str:
        named = [f"`{r.point}`" for r in POINTS.values() if r.fails is what and r.actions]
        return ", ".join(named)

    return [
        f"- What was asked about does not happen: {at(WhenItFails.refuse)}.",
        "- It has happened already, so the agent reads that the content was withheld: "
        f"{at(WhenItFails.withhold)}.",
        f"- There is nothing to stop, and the work goes on: {at(WhenItFails.nothing)}.",
        "",
    ]


def _limits() -> list[str]:
    return [
        "Python code has no time limit unless `timeout=` gives it one, in seconds. A program of "
        f"`hooks.json` has {DEFAULT_TIMEOUT_MS / 1000:g} seconds, or what its entry says in "
        "`timeoutMs`. One that passes its limit has failed.",
        "",
    ]


def _builder() -> list[str]:
    rows = [
        (
            f"`{row.point}`",
            cell(row.when),
            powers(row),
            changes(row),
            ", ".join(f"`{name}`" for name in given(row)),
        )
        for row in POINTS.values()
    ]
    return table(("`On.`", "When", "Powers", "`hook.change`", "In `ev`"), rows)


def _changes() -> list[str]:
    said = commented(ChangeField)
    used = {name for row in POINTS.values() for name in row.changes}
    return [*(f"- `{name}=`: {cell(said[name.name])}" for name in ChangeField if name in used), ""]


def _commands() -> list[str]:
    does = [
        (name, prose(getattr(command, name).__doc__ or "")) for name in ("prompt", "note", "draft")
    ]
    return [*(f"- `command.{name}(text)`: {says}" for name, says in does), ""]


PARTS: Mapping[str, Callable[[], list[str]]] = {
    "points": _points,
    "events": _events,
    "wire": _wire,
    "names": _names,
    "moments": _moments,
    "programs": _for_programs,
    "failing": _failing,
    "limits": _limits,
    "builder": _builder,
    "changes": _changes,
    "commands": _commands,
}
#: The documents, and the parts each must have.
DOCUMENTS: Mapping[Path, tuple[str, ...]] = {
    REPO / "docs/HOOKS.md": ("points", "failing", "limits", "events", "wire"),
    REPO / "docs/PLUGINS_AND_FLOWS.md": ("names",),
    SITE / "plugins/behaviors.mdx": ("moments", "failing", "limits"),
    SITE / "hooks-and-injections.mdx": ("programs",),
    CAPTURE / "hook.md": ("builder", "changes", "failing"),
    CAPTURE / "command.md": ("commands",),
}
_MARKED = re.compile(
    r"(?P<open>^(?:<!--|\{/\*) hooks: (?P<name>\w+) (?:-->|\*/\})\n)"
    r".*?(?P<close>^(?:<!--|\{/\*) /hooks (?:-->|\*/\})$)",
    re.M | re.S,
)


def filled(document: Path) -> str:
    """A document with every marked part as the code has it now."""

    text = document.read_text(encoding="utf-8")
    found = [match["name"] for match in _MARKED.finditer(text)]
    if sorted(found) != sorted(DOCUMENTS[document]):
        name, wants = document.relative_to(REPO), ", ".join(DOCUMENTS[document])
        raise SystemExit(f"{name} has the parts {found}, and needs each of: {wants}")
    # An empty line on both sides: in MDX a table beside a comment is no table.
    return _MARKED.sub(
        lambda match: "\n".join([match["open"], *PARTS[match["name"]]()]) + "\n" + match["close"],
        text,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="write nothing; fail when stale")
    args = parser.parse_args()
    stale = []
    for document in DOCUMENTS:
        text = filled(document)
        if text == document.read_text(encoding="utf-8"):
            continue
        name = document.relative_to(REPO)
        if args.check:
            stale.append(name)
        else:
            document.write_text(text, encoding="utf-8")
            print(f"wrote {name}")
    for name in stale:
        print(
            f"{name} is stale; run: uv run python scripts/gen_hook_reference.py, then "
            "scripts/gen_sdk_reference.py and node site/scripts/export-docs-markdown.mjs",
            file=sys.stderr,
        )
    if not stale and args.check:
        print("what the documents say of hooks matches the table of points")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main())
