#!/usr/bin/env python3
"""Write the website's Reference page of the Python SDK from the code, and check the pages.

    uv run python scripts/gen_sdk_reference.py            # write the page
    uv run python scripts/gen_sdk_reference.py --check    # fail when something is stale (CI)

The page is ``site/src/content/docs/docs/python/reference.mdx``. Names, signatures, arguments
and methods come from ``clio``; the order of the sections, and what to say where a docstring
speaks to CLIO's own developers, from ``sdk_reference_groups.py``. ``--check`` fails when

* a public name (``clio.__all__``) has no entry, or an entry has no public name;
* the page is not what the code gives now;
* a ``python`` block of a page of that category is not in a script of ``examples/sdk/``
  (each of which a journey in ``e2e/`` runs), or a ``py`` block, which shows a fragment, is
  not Python or imports a name that does not exist.
"""

from __future__ import annotations

import argparse
import ast
import dataclasses
import enum
import importlib
import inspect
import re
import sys
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from annotationlib import Format
from sdk_reference_groups import (
    ARGUMENTS,
    METHOD_SAYS,
    METHODS,
    NOT_CALLED,
    OTHER_KEYS,
    SAYS,
    SECTIONS,
    TYPES,
    Section,
)

REPO = Path(__file__).resolve().parents[1]
PAGES = REPO / "site" / "src" / "content" / "docs" / "docs" / "python"
TARGET = PAGES / "reference.mdx"
EXAMPLES = REPO / "examples" / "sdk"
WIDTH = 88

HEADER = """\
---
title: "Reference"
description: Every public name of the Python module clio, with its arguments, grouped as the pages of this category are.
---

{/* Do not edit: scripts/gen_sdk_reference.py writes this page. */}

Everything here is imported from `clio` unless its section says otherwise. Each section links to the page that explains its names.

Needs CLIO newer than 0.9.7.8.
"""


# --------------------------------------------------------------------------- #
# text
# --------------------------------------------------------------------------- #


def prose(text: str) -> str:
    """A docstring's text as MDX: one line, its markup as Markdown, its braces harmless."""

    text = " ".join(text.split())
    text = re.sub(r":(?:class|func|meth|data|mod|attr):`~?([^`]+)`", _role, text)
    text = text.replace("``", "`").replace(" — ", ": ").replace("::", ":")
    parts = re.split(r"(`[^`]*`)", text)
    for at in range(0, len(parts), 2):  # what is outside code
        parts[at] = re.sub(r"([{}<])", r"\\\1", parts[at])
    return "".join(parts).strip()


def _role(match: re.Match[str]) -> str:
    return f"`{match[1].rsplit('.', 1)[-1]}`"


def cell(text: str) -> str:
    return prose(text).replace("|", "\\|")


def table(columns: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    lines = [f"| {' | '.join(columns)} |", f"|{'---|' * len(columns)}"]
    return [*lines, *(f"| {' | '.join(row)} |" for row in rows), ""]


def summary(value: Any) -> str:
    """The first paragraph of the docstring."""

    return (inspect.getdoc(value) or "").split("\n\n")[0]


def described(doc: str) -> dict[str, str]:
    """The entries of a docstring's ``Args`` and ``Attributes`` sections."""

    found: dict[str, str] = {}
    for section in re.finditer(r"^(?:Args|Attributes):\n((?:[ ]+.*\n?|\n)+)", doc, re.MULTILINE):
        body = textwrap.dedent(section[1])
        for entry in re.split(r"\n(?=\S)", body.strip("\n")):
            name, colon, text = entry.partition(":")
            if colon and re.fullmatch(r"\*{0,2}\w+", name):
                found[name.lstrip("*")] = text.strip()
    return found


def commented(cls: type) -> dict[str, str]:
    """The fields of ``cls`` described by ``#:`` comments above them."""

    found: dict[str, str] = {}
    held: list[str] = []
    for line in textwrap.dedent(inspect.getsource(cls)).splitlines():
        text = line.strip()
        if text.startswith("#:"):
            held.append(text[2:].strip())
        elif held:
            if field := re.match(r"(\w+): ", text):
                found[field[1]] = " ".join(held)
            held = []
    return found


# --------------------------------------------------------------------------- #
# signatures
# --------------------------------------------------------------------------- #


def signature(name: str, value: Callable[..., Any], *, drop_first: bool = False) -> str:
    """``name(...)`` as Python writes it, over several lines when it is long."""

    shown = inspect.signature(value, annotation_format=Format.STRING).parameters.values()
    given = [p for p in shown if not p.name.startswith("_")][1 if drop_first else 0 :]
    listed: list[str] = []
    for parameter in given:
        if parameter.kind is parameter.KEYWORD_ONLY and "*" not in listed:
            if not any(p.kind is p.VAR_POSITIONAL for p in given):
                listed.append("*")
        listed.append(_parameter(parameter))
    line = f"{name}({', '.join(listed)})"
    if len(line) <= WIDTH:
        return line
    return f"{name}(\n" + "".join(f"    {text},\n" for text in listed) + ")"


def _parameter(parameter: inspect.Parameter) -> str:
    stars = {parameter.VAR_POSITIONAL: "*", parameter.VAR_KEYWORD: "**"}.get(parameter.kind, "")
    text = f"{stars}{parameter.name}"
    # Annotations are text twice over where the module postpones them.
    kind = (
        inspect.formatannotation(parameter.annotation)
        if isinstance(parameter.annotation, type) and parameter.annotation is not parameter.empty
        else str(parameter.annotation).strip("'\"")
        if parameter.annotation is not parameter.empty
        else ""
    )
    kind = kind.replace(" | _NotGiven", "")
    for alias, meaning in TYPES.items():
        kind = re.sub(rf"(?<!\w){alias}(?!\w)", lambda _: meaning, kind)  # noqa: B023
    if kind and kind != "Any":
        text += f": {kind.replace(chr(39), chr(34))}"
    if parameter.default is parameter.empty:
        return text
    shown = repr(parameter.default).replace("'", '"')
    return f"{text} = {'...' if shown.startswith('<') else shown}"


def code(text: str) -> list[str]:
    return ["```py", text, "```", ""]


def fields_of(value: Any) -> list[str]:
    """The public fields of a record class."""

    if hasattr(value, "model_fields"):
        return [
            name for name in value.model_fields if name != "error" or value.__name__ != "ErrorInfo"
        ]
    if dataclasses.is_dataclass(value):
        return [f.name for f in dataclasses.fields(value) if not f.name.startswith("_")]
    return []


def properties(cls: type) -> list[str]:
    """What ``cls`` and its bases add to a plain event, as properties."""

    from clio_agent.client.events import StreamEvent  # noqa: PLC0415

    found: list[str] = []
    for owner in cls.__mro__:
        if owner is StreamEvent:
            break
        found += [n for n, v in vars(owner).items() if isinstance(v, property) and n not in found]
    return found


# --------------------------------------------------------------------------- #
# entries
# --------------------------------------------------------------------------- #


def entry(name: str, value: Any) -> list[str]:
    """One name in full."""

    lines = [f"### `{name}`", ""]
    if not isinstance(value, type) and not inspect.isroutine(value) and name != "hook":
        return [*lines, prose(SAYS[name]), "", *_members(name, value), *_values(name, value)]
    if name == "Agent":
        return [*lines, prose(SAYS[name]), "", *_agent(), *_members(name, value)]
    if name == "Plugin":
        return [*lines, prose(SAYS[name]), "", *_plugin()]
    call = value.__call__ if name == "hook" else value
    if isinstance(value, type) and issubclass(value, enum.Enum):
        lines += [prose(summary(value)), ""]
        return [
            *lines,
            f"One of {', '.join(f'`{name}.{member.name}`' for member in value)}.",
            "",
        ]  # noqa: E501
    if name not in NOT_CALLED:
        lines += code(signature(name, call))
    lines += [prose(SAYS.get(name) or summary(value)), ""]
    said = described(f"{inspect.getdoc(value) or ''}\n\n{inspect.getdoc(call) or ''}")
    if isinstance(value, type):
        said = commented(value) | said
    said |= ARGUMENTS.get(name, {})
    order = fields_of(value) or list(said)
    head = "Attribute" if name in NOT_CALLED else "Argument"
    if rows := [(f"`{key}`", cell(said[key])) for key in order if key in said]:
        lines += table((head, "Meaning"), rows)
    if name in NOT_CALLED and (plain := [key for key in order if key not in said]):
        listed = ", ".join(f"`{key}`" for key in plain)
        lines += [f"{'Also' if rows else 'Attributes'}: {listed}.", ""]
    return [*lines, *_members(name, value)]


def _members(name: str, value: Any) -> list[str]:
    """The methods and properties :data:`METHODS` lists for a class."""

    if name not in METHODS:
        return []
    lines: list[str] = []
    owner = value if isinstance(value, type) else type(value)
    for method in METHODS[name]:
        member = inspect.getattr_static(owner, method)
        if isinstance(member, property) or type(member).__name__ == "cached_property":
            lines.append(f"- `.{method}`: {_says(name, method, member)}")
            continue
        if name == "Agent" and method != "spec":  # forwarded to a function of clio.running
            function = getattr(importlib.import_module("clio.running"), method)
            text = signature(method, function, drop_first=True)
        else:
            function = member.__func__ if isinstance(member, classmethod | staticmethod) else member
            text = signature(method, function, drop_first=not isinstance(member, staticmethod))
        text = " ".join(text.split()).replace("( ", "(").replace(", )", ")")
        lines.append(f"- `{text}`: {_says(name, method, function)}")
        if name == "McpServer":
            lines += [
                "",
                *table(
                    ("Argument", "Meaning"),
                    [
                        (f"`{k}`", cell(v))
                        for k, v in described(inspect.getdoc(function) or "").items()
                    ],
                ),
            ]  # noqa: E501
    return [*lines, ""]


def _says(name: str, method: str, member: Any) -> str:
    text = prose(METHOD_SAYS.get(f"{name}.{method}") or summary(member))
    return re.sub(r"[:.]$", "", text) + "."


def _values(name: str, value: Any) -> list[str]:
    """What a constant holds, for the ones that are a list to choose from."""

    if name == "HOOK_EVENTS":
        return [", ".join(f"`{event}`" for event in value) + ".", ""]
    if name == "PROVIDER_CLASSES":
        rows = []
        for provider_id, cls in value.items():
            takes = [p for p in inspect.signature(cls).parameters if p != "model"]
            key = re.search(r"else ``(\w+)`` in the environment", inspect.getdoc(cls) or "")
            how = f"`{key[1]}`" if key else "None" if "api_base" in takes else "A sign-in"
            how = OTHER_KEYS.get(provider_id, how)
            takes_text = ", ".join(f"`{p}`" for p in takes) or "None"
            rows.append((f"`{cls.__name__}`", f"`{provider_id}`", how, takes_text))
        return table(("Class", "Provider id", "Key", "Takes besides the model"), rows)
    return []


def _agent() -> list[str]:
    """What an agent class may set: what it is, and its settings."""

    from clio.definition import Owner, modules  # noqa: PLC0415
    from clio.settings import known_settings  # noqa: PLC0415

    says = {
        "id": "Its address; default: the class name in kebab case",
        "name": "What it is called; default: the class name",
        "role": "What it is told it is; default: the docstring's first sentence",
        "description": "Shown where a person picks an agent; default: the docstring",
        "version": "Its version; default: `0.0.0`",
        "flow": "What each message runs; default: `react`, the agent's own loop",
        "plugins": "Added to what the parent class carries",
        "without": "Dropped from what the parent class carries",
        "requires": "What it needs of a model (`Requires`)",
        "prefers": "What it would like of a model (`Prefers`)",
    }
    for module in modules(Owner.agent):
        says |= {name: _capital(str(text)) for name, text in module.ATTRIBUTES.items()}
    lines = ["Attributes that say what the agent is. Only a class can set them:", ""]
    lines += table(("Attribute", "Meaning"), [(f"`{k}`", cell(v)) for k, v in says.items()])
    lines += ["Settings that say how it runs. A class, an instance or a run can give them:", ""]
    settings = [(f"`{k}`", _capital(cell(v))) for k, v in known_settings().items()]
    return [
        *lines,
        *table(("Setting", "Meaning"), settings),
        "Methods, on the class and on an instance:",
        "",
    ]  # noqa: E501


def _plugin() -> list[str]:
    """What a plugin class may list, and the facts it may state."""

    from clio.definition import Owner, facts, modules  # noqa: PLC0415

    lines: list[str] = []
    others = [module for module in modules(Owner.plugin) if module is not facts]
    for head, found in (("What it brings:", others), ("What it is:", [facts])):
        rows = [
            (f"`{name}`", _capital(cell(text)))
            for module in found
            for name, text in module.ATTRIBUTES.items()
        ]
        lines += [head, "", *table(("Attribute", "Meaning"), rows)]
    return lines


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def row(section: Section, name: str, value: Any) -> tuple[str, ...]:
    """One name as a table's row."""

    from clio_agent.client.events import StreamEvent  # noqa: PLC0415

    says = cell(SAYS[name])
    last = section.columns[2] if len(section.columns) > 2 else ""
    if last == "A kind of":
        kinds = [f"`{base.__name__}`" for base in value.__bases__ if base is not object]
        return f"`{name}`", says, ", ".join(kinds)
    if not last:
        return f"`{name}`", says
    if isinstance(value, type) and issubclass(value, StreamEvent):
        found = properties(value)
    else:
        found = fields_of(value)
    return f"`{name}`", says, ", ".join(f"`{f}`" for f in found)


def _title(link: str) -> str:
    """The title of the page a link goes to."""

    path = PAGES.parents[1] / link.partition("#")[0].strip("/")
    page = next(p for p in (path.with_suffix(".mdx"), path / "index.mdx") if p.is_file())
    found = re.search(r"^title: (.+)$", page.read_text(encoding="utf-8"), re.MULTILINE)
    assert found is not None, page
    return found[1].strip("\"'")


def render() -> str:
    """The whole page."""

    lines = [HEADER]
    for section in SECTIONS:
        module = importlib.import_module(section.module)
        lines += [f"## {section.title}", ""]
        more = f"Explained in [{_title(section.page)}]({section.page})."
        lines += [" ".join(filter(None, [section.intro, more])), ""]
        for name in section.names:
            lines += entry(name, getattr(module, name))
        if section.table:
            rows = [row(section, name, getattr(module, name)) for name in section.table]
            lines += table(section.columns, rows)
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).rstrip() + "\n"


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #


def unlisted() -> list[str]:
    """What is wrong between ``clio.__all__`` and the sections."""

    import clio  # noqa: PLC0415

    public = set(clio.__all__)
    listed = [n for s in SECTIONS if s.module == "clio" for n in (*s.names, *s.table)]
    elsewhere = {n for s in SECTIONS if s.module != "clio" for n in (*s.names, *s.table)}
    providers = {cls.__name__ for cls in clio.PROVIDER_CLASSES.values()}  # one table
    modules = {"data"}  # a section of its own
    problems = [
        f"clio.{name} is public and has no entry: add it to a section of "
        "scripts/sdk_reference_groups.py"
        for name in sorted(public - set(listed) - elsewhere - providers - modules)
    ]
    problems += [
        f"{name} has an entry and is not in clio.__all__" for name in listed if name not in public
    ]
    problems += [
        f"{name} has two entries" for name in sorted({n for n in listed if listed.count(n) > 1})
    ]
    return problems


def blocks(page: Path, language: str) -> Iterator[str]:
    for match in re.finditer(rf"^```{language}\n(.*?)^```", page.read_text("utf-8"), re.M | re.S):
        yield match[1]


def stale_blocks() -> list[str]:
    """The code of the category's pages that is in no example, or is wrong."""

    examples = [path.read_text(encoding="utf-8") for path in EXAMPLES.glob("*.py")]
    problems = []
    for page in sorted(PAGES.glob("*.mdx")):
        for block in blocks(page, "python"):
            if not any(block in example for example in examples):
                problems.append(f"{page.name}: in no script of examples/sdk/:\n{block}")
        for block in blocks(page, "py"):
            if page != TARGET and (problem := _fragment_problem(block)):
                problems.append(f"{page.name}: {problem}:\n{block}")
    return problems


def _fragment_problem(block: str) -> str:
    try:
        tree = ast.parse(block)
    except SyntaxError as exc:
        return f"not Python ({exc.msg}, line {exc.lineno})"
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").partition(".")[0] == "clio":
            module = importlib.import_module(str(node.module))
            for alias in node.names:
                if not hasattr(module, alias.name):
                    return f"{node.module} has no {alias.name}"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument("--check", action="store_true", help="write nothing; fail when stale")
    args = parser.parse_args()
    problems = unlisted()
    text = "" if problems else render()
    if text and not args.check:
        TARGET.write_text(text, encoding="utf-8")
        print(f"wrote {TARGET.relative_to(REPO)}")
    if text and (not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != text):
        problems.append(
            f"{TARGET.relative_to(REPO)} is stale; run: "
            "uv run python scripts/gen_sdk_reference.py, then "
            "node site/scripts/export-docs-markdown.mjs"
        )
    problems += stale_blocks()
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems and args.check:
        print("the Python SDK's reference and the code on its pages match the source")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
