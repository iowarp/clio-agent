"""How a name of ``clio`` is written on a reference page: its text, signature and entry.

``gen_sdk_reference.py`` and ``plugin_pages.py`` make their pages from these.
"""

from __future__ import annotations

import dataclasses
import enum
import importlib
import inspect
import re
import textwrap
from collections.abc import Callable
from typing import Any

from annotationlib import Format
from sdk_reference_groups import (
    ARGUMENTS,
    METHOD_SAYS,
    METHODS,
    NOT_CALLED,
    OTHER_KEYS,
    SAYS,
    TYPES,
    Section,
)

WIDTH = 88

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
    """The fields of a class, or the names of an enumeration, that ``#:`` comments describe."""

    found: dict[str, str] = {}
    held: list[str] = []
    for line in textwrap.dedent(inspect.getsource(cls)).splitlines():
        text = line.strip()
        if text.startswith("#:"):
            held.append(text[2:].strip())
        elif held:
            if field := re.match(r"(\w+)(?:: | = )", text):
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
        return [*lines, prose(SAYS[name]), "", *plugin_attributes()]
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


def plugin_attributes() -> list[str]:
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
