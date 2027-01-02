"""The generated pages of the website's section "Plugins", and the checks of its other pages.

Two pages are written here, for ``gen_sdk_reference.py``:

* ``plugins/reference.mdx``: every attribute, decorator, value, moment, power, call of
  ``PluginHost``, line of the card and finding, from the code that defines them;
* ``plugins/for-models.md``: the whole contract on one page, for a model that has to write a
  plugin and has nothing else. It is the text the builder plugin's own skill loads
  (``references/*.md`` and ``examples/``), put on one page, so CLIO and an outside model read
  the same words. Correct a mistake there, not on the page.

Of the pages people wrote, :func:`stale_blocks` checks that a ``python``, ``html``, ``js`` or
``css`` block is an excerpt of an example plugin, that a ``text`` block titled ``The card of
<plugin>`` is that plugin's card, and that a ``py`` fragment is Python that imports real names.
Each example is read as CLIO reads it, and must have no finding.
"""

from __future__ import annotations

import inspect
import re
import tempfile
from collections.abc import Callable, Iterator, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

import gen_hook_reference as hook_reference
from page_api_text import without_marks
from sdk_reference_groups import SAYS
from sdk_reference_text import (
    cell,
    code,
    commented,
    entry,
    plugin_attributes,
    prose,
    signature,
    summary,
    table,
)

from clio_agent.hooks._points import POINTS

REPO = Path(__file__).resolve().parents[1]
PAGES = REPO / "site" / "src" / "content" / "docs" / "docs" / "plugins"
REFERENCE = PAGES / "reference.mdx"
FOR_MODELS = PAGES / "for-models.md"
CAPTURE = REPO / "src/clio_agent/plugins/builtin/builder/skills/capture"
#: Where the plugins the pages show are.
EXAMPLES = (
    CAPTURE / "examples",
    REPO / "examples" / "plugins",
    REPO / "examples" / "pi-ports",
)
KIT = REPO / "src/clio_agent/gact/views/kit/view-kit.js"
SOURCE = "https://github.com/iowarp/clio-agent/blob/develop"

#: Public names of ``clio`` this page has in place of the Python reference.
VALUES = (
    "Tab Viewer ViewBytes Mention Skill Reminder Setting Role SignIn Subagent PromptFile McpServer Pack "
    "native_tool host_call"
).split()
DECORATORS = "tool hook command view_data".split()
WORDS = (
    "Power Capability Connection Runtime Platform RoleKind Shows Purpose Unattended Callers"
).split()
NAMES = ("Plugin", *DECORATORS, *VALUES, *WORDS)

#: What on a class puts each line on its card, by ``LineKind``.
CARD_LINES: Mapping[str, tuple[str, str]] = {
    "sees": ("Can see", "The moment of a hook (`On.tool_call` sees the tool calls), `data`, a viewer"),
    "changes": ("Can change, Can also", "`Power.change`, `Power.answer`, `Power.add` and the other powers in `may`"),
    "stops": ("Can stop, Can ask you about", "`Power.deny` and `Power.ask` in `may`"),
    "online": ("Connects to", "`network`, and the address of an MCP server"),
    "runs": ("Runs without asking", "`read_only=True` or `permission=Action.allow` on a tool"),
    "replaces": ("Replaces", "`replaces=` on a tool"),
    "starts": ("Starts", "`McpServer.stdio`, and a command of `hooks/hooks.json`"),
    "hands_work": ("Hands work to", "`peers`"),
    "secret": ("Uses", "`Secret.env` in the `env` or `headers` of an MCP server"),
    "identity": ("Uses", "`${CLIO_SSH_AGENT:-}` or `${CLIO_KERBEROS_TICKET:-}` in the `env` of an MCP server"),
    "connection": ("Uses", "`connections` in `plugin.json`"),
    "sign_in": ("Uses", "`sign_ins`"),
    "installs": ("Installs", "`requirements`"),
    "installs_npm": ("Installs", "`npm_requirements`"),
    "downloads": ("Downloads", "`runtimes`"),
    "requires": ("Needs, Contains", "`requires`, and `members` of a pack"),
    "uses": ("Works with CLIO to", "`capabilities`"),
    "behavior": ("What its author says it does", "`title=` and the docstring of a hook"),
    "view": ("Shows you", "`tabs` and `viewers`"),
    "names": ("Adds", "`mentions`"),
    "adds": ("Adds", "Every part no other line names, such as a skill, a command or a setting"),
    "own_access": ("Your own access", "A flow, a peer's launcher or a `host_call` function; every part where this computer has no sandbox that can confine a plugin"),
    "shares_sandbox": ("Your own access", "On Windows without its newer sandbox, a server or hook command whose program runs in no container of its own, such as Git or a `.cmd` file. While it runs, the agent's commands can read what the plugin keeps in its data folder"),
    "project": ("Comes with", "The place of the file: `.clio-agent/shared/plugins/` of a workspace"),
}  # fmt: skip

#: What to do about each finding, by its code. ``plugin check`` says it for the case at hand.
FIXES: Mapping[str, str] = {
    "plugin_attribute_unknown": "Correct the spelling. A name of your own starts with `_`.",
    "plugin_part_not_listed": "Add the function to its list on the class, such as `tools = [list_runs]`.",
    "plugin_part_wrong_kind": "Move it to the list of its kind: a `@hook` function goes in `hooks`.",
    "plugin_not_readable": "Write the value out: a literal, a call such as `Tab(...)`, or a name bound once. No loop, condition or helper function.",
    "plugin_class_missing": "Write one class that inherits from `Plugin`, in `plugin.py` or the one file.",
    "plugin_class_several": "Keep one `Plugin` class. The other needs a file of its own.",
    "plugin_id_taken": "Rename the class, or give it another `id`.",
    "plugin_import_failed": "Correct the line the message names: the file raised an error when it was loaded.",
    "plugin_part_missing": "Define the function, or put the file, where the class says it is.",
    "plugin_names_credential": "Take the file out of the plugin. Use `SignIn`, or `Secret.env` for a server.",
    "plugin_path_outside": "Copy the file into the plugin's folder, and write its path from there.",
    "requirements_failed": "Name a package that exists, with a version that does: of Python, one with a wheel for your system. A plugin package without its `npm-lock.json` is exported again.",
    "manifest_out_of_date": "Export the plugin again. Do not edit what the export wrote.",
    "capability_not_listed": "Add the capability: `capabilities = [Capability.records]`.",
    "part_needs_own_module": "Move the flow, launcher or `host_call` function to a module of its own beside `plugin.py`, without the plugin's packages.",
    "part_needs_installing": "Install the plugin in CLIO, or leave this part out of the script.",
    "plugin_variable_undeclared": 'Write a secret as `Secret.env("NAME")` in `env` or `headers`. For another value, list a `Setting` called `NAME`.',
    "hook_failure_unsaid": "Write `fail_closed=True` or `fail_closed=False`: [what each does](/docs/plugins/behaviors/#when-the-behavior-fails).",
    "hook_failure_stops_nothing": "Leave `fail_closed` out.",
    "manifest_key_unknown": "Correct the key, or update CLIO when it is from a newer version.",
    "manifest_invalid": "Correct the value the message names in `plugin.json`, `mcp.json` or `hooks/hooks.json`.",
}  # fmt: skip

#: What the check of a plugin's pages finds. ``page_check.py`` and ``make_plugin`` name them.
PAGE_FINDINGS: Mapping[str, tuple[str, str]] = {
    "page_script_inline": (
        "A script is inside the page, or an element has `onclick`. Neither ever runs.",
        'Put the code in a file: `<script type="module" src="page.js">`.',
    ),
    "page_file_missing": (
        "The page loads a file that is not in its folder.",
        "Correct the path, counted from the page, or add the file to the page's folder.",
    ),
    "page_import_unresolved": (
        "A script imports a package by its name, and the class does not state it.",
        "Add it to [`npm_requirements`](/docs/plugins/packages-and-programs/#npm-packages) with its version. Import the kit from `./@clio/view-kit.js`.",
    ),
    "page_host_not_listed": (
        "A warning: the page loads from a host the class does not list, so the person will be asked.",
        "Add the host to `network`, or put the file beside the page.",
    ),
    "plugin_name_differs": (
        "The name given to `make_plugin` is not the plugin's id.",
        "Name the class for it: `BeamNotes` is `beam-notes`.",
    ),
}  # fmt: skip

# --------------------------------------------------------------------------- #
# the reference
# --------------------------------------------------------------------------- #

HEADER = """\
---
title: "Plugin reference"
description: Every attribute of a plugin class, every decorator and value, the moments and powers of behaviors, what a plugin's code can call, the lines of its card and the findings of plugin check.
---

{/* Do not edit: scripts/gen_sdk_reference.py writes this page from the code. */}

What is imported comes from `clio` unless a section says otherwise. The pages before this one explain each part with an example.
"""


def _words(cls: type[StrEnum], *, columns: tuple[str, str] = ("Name", "Meaning")) -> list[str]:
    """An enumeration as a table, with the meaning its source gives beside each name."""

    said = commented(cls)
    names = [f"`{cls.__name__}.{word.name}`" for word in cls]
    if not said:
        return [f"One of {', '.join(names)}.", ""]
    # A name the source leaves without a comment says it all.
    plain = [f"{word.name.replace('_', ' ').capitalize()}." for word in cls]
    says = [cell(said.get(word.name, own)) for word, own in zip(cls, plain, strict=True)]
    return table(columns, list(zip(names, says, strict=True)))


def _clio(name: str) -> Any:
    import clio  # noqa: PLC0415

    return getattr(clio, name)


def _returned(decorator: Any, names: list[str]) -> list[str]:
    """What a decorated function may return: ``hook.ask(...)`` and its siblings."""

    word = "hook" if hasattr(decorator, "deny") else "command"
    rows = []
    for name in names:
        shown = " ".join(signature(name, getattr(decorator, name)).split())
        shown = shown.replace("( ", "(").replace(", )", ")").replace("|", "\\|")
        text = " ".join((inspect.getdoc(getattr(decorator, name)) or "").split())
        rows.append((f"`{word}.{shown}`", cell(text)))
    return table(("Return", "What it does"), rows)


def _moments() -> list[str]:
    """The points of behaviors, from the table the engine reads."""

    rows = [
        (
            f"`On.{row.point}`",
            f"{row.fires[0].upper()}{row.fires[1:]}",
            hook_reference.powers(row),
            hook_reference.changes(row),
            hook_reference.FAILS[row.fails] if row.actions else "",
            ", ".join(f"`{name}`" for name in hook_reference.given(row)),
        )
        for row in POINTS.values()
    ]
    columns = ("Moment", "When", "Powers", "What `hook.change` takes")
    return table(
        (*columns, "With `fail_closed`, when it fails", "In the event, beside the rest"), rows
    )


def _host() -> list[str]:
    """What a plugin's code can call, by capability."""

    from clio.host import CAPABILITIES, READ_ONLY  # noqa: PLC0415

    lines: list[str] = []
    for capability, protocol in CAPABILITIES.items():
        lines += [f"### `host.{capability}`", "", prose(summary(protocol)), ""]
        free = READ_ONLY.get(capability, frozenset())
        plain: list[str] = []
        rows: list[tuple[str, str]] = []
        for name, member in vars(protocol).items():
            if name.startswith("_"):
                continue
            if isinstance(member, property):
                says = prose(inspect.getdoc(member) or "").rstrip(".")
                plain.append(f"| `{name}` | {says.replace('|', chr(92) + '|')} |")
            elif inspect.isfunction(member):
                shown = " ".join(signature(name, member, drop_first=True).split())
                shown = shown.replace("( ", "(").replace(", )", ")").replace("|", "\\|")
                rows.append((f"`{shown}`", cell(summary(member))))
        if plain:
            lines += ["| Value | What it is |", "|---|---|", *plain, ""]
        if rows:
            lines += table(("Call, with `await`", "What it does"), rows)
        calls = [name for name in vars(protocol) if name in free]
        if calls and not plain:
            names = ", ".join(f"`{name}`" for name in calls)
            listed = " when the class lists the capability" if capability == "web" else ""
            lines += [f"A data function can call {names}{listed}.", ""]
    return lines


def _card() -> list[str]:
    from clio_agent.plugins.card import LineKind  # noqa: PLC0415

    rows = [
        (f"`{kind}`", *CARD_LINES[kind.value], cell(commented(LineKind)[kind.name]))
        for kind in LineKind
    ]
    return table(("Kind", "Its heading in the app", "What puts it there", "What it says"), rows)


def _findings() -> list[str]:
    from clio_agent.plugins.findings import FindingCode  # noqa: PLC0415

    said = commented(FindingCode)
    rows = [(f"`{kind}`", cell(said[kind.name]), FIXES[kind.value]) for kind in FindingCode]
    rows += [(f"`{name}`", *about) for name, about in PAGE_FINDINGS.items()]
    return table(("Code", "What is wrong", "What to do"), rows)


def render_reference() -> str:
    """The page ``plugins/reference.mdx``."""

    from clio.hooks import hook  # noqa: PLC0415
    from clio.host import HostReason  # noqa: PLC0415

    actions = (
        "ask deny change answer add route again compact finish follow_up note check revise"
    ).split()
    lines = [
        HEADER,
        "## The class",
        "",
        "A class that inherits from `Plugin`. An attribute that is in neither table is a mistake, "
        "unless its name starts with `_`.",
        "",
        *plugin_attributes(),
        "## Decorators",
        "",
    ]
    for name in DECORATORS:
        lines += entry(name, _clio(name)) if name != "command" else _command()
    lines += ["### What a behavior returns", "", "`None` lets the event go on as it is.", ""]
    lines += _returned(hook, actions)
    lines += ["## Moments of a behavior", ""]
    lines += [
        "The first argument of `@hook`. `may` lists the powers the behavior uses, and it can use no "
        "other. Every event has `session_id`, `turn_id` and `cwd`, the folder the conversation "
        "works in.",
        "",
        *_moments(),
    ]
    lines += ["## Values of the lists", ""]
    for name in VALUES:
        lines += entry(name, _clio(name)) if name not in _CALLED_ONLY else _function(name)
    lines += [
        "## Fixed words",
        "",
        'Each is written as a name, such as `Power.ask`. Its text (`"ask"`) is refused.',
        "",
    ]
    for name in WORDS:
        lines += [f"### `{name}`", "", prose(summary(_clio(name))), "", *_words(_clio(name))]
    lines += [
        "## PluginHost",
        "",
        "A function with a parameter annotated `PluginHost` is given one. Each part is there when "
        "`capabilities` on the class lists it.",
        "",
        *_host(),
        "### `HostError`",
        "",
        "What every failed call raises, from `clio.host`. `reason` is one of these:",
        "",
        *_words(HostReason, columns=("Reason", "Meaning")),
    ]
    lines += [
        "## Lines of the card",
        "",
        "In the order the card has them. `clio-agent plugin check --json` gives each with its "
        "`kind`.",
        "",
        *_card(),
        "## Findings",
        "",
        "`clio-agent plugin check`, the card and `make_plugin` give the same ones, with the file "
        "and the line.",
        "",
        *_findings(),
    ]
    return _joined(lines)


#: Functions whose docstring speaks to CLIO's own developers, and what to add of each.
_CALLED_ONLY: Mapping[str, str] = {
    "native_tool": "The options are those of `tool`.",
    "host_call": "`name` is the whole reserved name, such as `__stream_write__`. See [Script "
    "bindings](/docs/plugins/package/#script-bindings).",
}
#: Words of the source for what these pages call by another name.
_WORDING = {"kept in clio-core with": "kept with", "'s fence": "'s sandbox"}


def _function(name: str) -> list[str]:
    says = f"{SAYS[name]}. {_CALLED_ONLY[name]}"
    return [f"### `{name}`", "", *code(signature(name, _clio(name))), says, ""]


def _command() -> list[str]:
    command = _clio("command")
    return [
        "### `command`",
        "",
        *code(signature("command", command.__call__)),
        "Makes a function a command: `/name` runs it. `title` is what it does, in the list of "
        "commands, and `arguments` hints at what may follow the name. The function takes that "
        "text, and a `PluginHost` when it asks for one.",
        "",
        *_returned(command, ["prompt", "note", "draft"]),
    ]


def _joined(lines: list[str]) -> str:
    """The lines as a page: one empty line between paragraphs, and the pages' own words."""

    parts = re.split(r"(^```.*?^```$)", "\n".join(lines), flags=re.M | re.S)
    parts[::2] = [re.sub(r"\n{3,}", "\n\n", text) for text in parts[::2]]  # outside code
    for word, own in _WORDING.items():
        parts[::2] = [text.replace(word, own) for text in parts[::2]]
    return "".join(parts).rstrip() + "\n"


# --------------------------------------------------------------------------- #
# the page for models
# --------------------------------------------------------------------------- #

#: The references on the page, in order, and the sections of each that are about CLIO's own
#: way of making a plugin (its tools, its conversation) and not about the plugin.
REFERENCES: Mapping[str, tuple[str, ...]] = {
    "plugin-file": (),
    "tool": (),
    "hook": (),
    "view": ("Trying it",),
    "records": (),
    "access": ("Afterwards",),
    "command": (),
    "instructions": (),
    "skill": (),
    "subagent": (),
    "flow": (),
    "connection": (),
}
#: The complete plugins on the page.
SHOWN = ("ask_first.py", "notes-tab", "table-viewer")

FOR_MODELS_HEADER = """\
---
# Do not edit: scripts/gen_sdk_reference.py writes this page from the builder plugin's skill.
title: "Write a plugin: the whole contract on one page"
description: For a language model that has to write a CLIO plugin and has nothing else. The rules, every attribute, the calls of the view kit, three complete plugins, and the mistakes the checker reports with their fixes.
---

This page is enough to write a correct plugin for CLIO, an AI workspace for scientific data. It is the text CLIO's own agent reads when a person asks it for one.

A **plugin file** is what you write: one Python file, or a small folder with `plugin.py` in it. It holds one class that inherits from `Plugin` and lists what the plugin adds. A **plugin package** is the form that is shared and installed. `clio-agent plugin export` makes it from a plugin file: never write one by hand.

## How to work

1. Choose the part from the table below, and start from the complete plugin at the end of this page that is closest.
2. Write the file or the folder. In CLIO, give it to the tool `make_plugin(name, files)`, or `make_plugin(name, from_folder)` when its files are on disk already, and after that only the changes: `make_plugin(name, changes)`. Outside CLIO, save it in the folder `my-plugins/` of CLIO's configuration folder, or in `.clio-agent/shared/plugins/` of a project.
3. Check it. `make_plugin` answers with findings, and `try_plugin_page` shows a tab or a viewer with what went wrong in it. Outside CLIO, run `clio-agent plugin check PATH`, which prints the plugin's card and every mistake, with its line and what to write instead. Nothing of the plugin runs. Correct the file until there is no finding.
4. CLIO shows the person a card of what the plugin can see, change, stop and reach, and runs none of it before they accept. Do not tell them that it runs before they have.

## Which part

| What is wanted | Part | Read |
|---|---|---|
| Something that stays beside a conversation, or a page of its own | `Tab` | [Views](#views-a-tab-a-page-or-a-viewer) |
| Something several agents write to while the person watches | `Tab`, `@tool` | [Records several agents share](#records-several-agents-share) |
| Seeing a kind of file | `Viewer` | [Views](#views-a-tab-a-page-or-a-viewer) |
| A rule that must hold: ask first, refuse, hide | `@hook` | [Behavior](#behavior) |
| The same computation each time, for the agent to call | `@tool` | [Tool](#tool) |
| Something the person starts with `/name` | `@command` | [Command](#command) |
| A fact the agent needs in every request | `instructions` | [Instructions and reminders](#instructions-and-reminders) |
| A procedure for the agent to follow | `Skill` | [Skill](#skill) |
| Work for a specialist with its own prompt | `Subagent` | [Subagent](#subagent) |
| A fixed sequence with parallel work, checks or loops | `Flow` | [Flow](#flow) |
| A service that needs a key | `SignIn` | [What a plugin reaches](#what-a-plugin-reaches-and-its-card) |

Never write an MCP server for what a `@tool` does.

## Every attribute of the class

An attribute that is not in these tables is a mistake. One of your own starts with `_`.
"""


def _anchor(title: str) -> str:
    return re.sub(r"[^a-z0-9 -]", "", title.lower()).replace(" ", "-")


def _titles() -> dict[str, str]:
    found = {}
    for name in REFERENCES:
        text = (CAPTURE / "references" / f"{name}.md").read_text(encoding="utf-8")
        found[name] = text.partition("\n")[0].removeprefix("# ").strip()
    return found


def _adapted(name: str, drop: tuple[str, ...], titles: Mapping[str, str]) -> str:
    """A reference of the builder's as a section of the page.

    What only works inside CLIO's own skill goes: which files to load, and what to do with the
    result. A file it names becomes a link: another reference to its section, an example to
    its source.
    """

    text = without_marks((CAPTURE / "references" / f"{name}.md").read_text(encoding="utf-8"))
    for title in drop:
        text = re.sub(rf"^## {re.escape(title)}\n.*?(?=^## |\Z)", "", text, flags=re.M | re.S)
    text = re.sub(r"^Load the closest example whole.*?\n\n(?:- .*\n(?:  .*\n)*)+\n?", "", text, flags=re.M)  # fmt: skip
    text = re.sub(r"(?<=\n\n)Load\s+`examples/.*?\.\s+", "", text, flags=re.S)
    text = re.sub(r"\s+Load\s+`examples/.*?\.(?=\s)", "", text, flags=re.S)
    text = text.replace(" (`references/app.md`)", ", which its MCP server shows")

    def link(match: re.Match[str]) -> str:
        kind, path = match[1], match[2]
        if kind == "references":
            stem = path.removesuffix(".md")
            return f"[{titles[stem]}](#{_anchor(titles[stem])})"
        source = (CAPTURE / "examples" / path).relative_to(REPO).as_posix()
        return f"[the example `{path}`]({SOURCE}/{source})"

    text = re.sub(r"`(references|examples)/([\w./-]+?)/?`", link, text)
    # The table of the class's lists names the files of the parts without their folder.
    text = re.sub(
        r"`([\w-]+)\.md`",
        lambda match: (
            f"[{titles[match[1]]}](#{_anchor(titles[match[1]])})"
            if match[1] in titles
            else ("an MCP App" if match[1] == "app" else match[0])
        ),
        text,
    )
    return re.sub(r"^(#+) ", r"#\1 ", text, flags=re.M).strip()


def _example(name: str) -> list[str]:
    """One whole example, each file in a block of its own."""

    path = EXAMPLES[0] / name
    single = path.is_file()
    files = [path] if single else sorted(f for f in path.rglob("*") if f.is_file())
    files = [file for file in files if file.suffix != ".pyc"]
    files.sort(key=lambda file: file.name != "plugin.py")
    lines = [f"### `{name}`", ""]
    for file in files:
        title = name if single else f"{name}/{file.relative_to(path).as_posix()}"
        language = {".py": "python", ".js": "js", ".html": "html"}[file.suffix]
        lines += [f'```{language} title="{title}"', file.read_text("utf-8").rstrip(), "```", ""]
    return lines


def render_for_models() -> str:
    """The page ``plugins/for-models.md``."""

    titles = _titles()
    lines = [FOR_MODELS_HEADER, *plugin_attributes()]
    for name, drop in REFERENCES.items():
        lines += [_adapted(name, drop, titles), ""]
    lines += [
        "## Three complete plugins",
        "",
        "Each works as it is. A behavior that asks first, a tab with a tool and a data function, "
        "and a viewer for a file type.",
        "",
    ]
    for name in SHOWN:
        lines += _example(name)
    lines += ["## What the checker reports, and the fix", "", *_findings()]
    return _joined(lines)


# --------------------------------------------------------------------------- #
# checks
# --------------------------------------------------------------------------- #


def _blocks(page: Path) -> Iterator[tuple[str, str, str]]:
    """The language, the rest of the first line, and the code of each block, unindented."""

    text = page.read_text(encoding="utf-8")
    for match in re.finditer(r"^([ \t]*)```(\w+)([^\n]*)\n(.*?)^\1```", text, re.M | re.S):
        body = re.sub(rf"^{match[1]}", "", match[4], flags=re.M) if match[1] else match[4]
        yield match[2], match[3], body


def _plugins() -> dict[str, Path]:
    """Every example plugin, by its file's or folder's name."""

    return {
        path.name: path
        for root in EXAMPLES
        for path in sorted(root.iterdir())
        if (path.is_dir() and (path / "plugin.py").is_file())
        or (path.suffix == ".py" and "(Plugin):" in path.read_text(encoding="utf-8"))
    }


def _card_of(path: Path) -> tuple[list[str], list[str]]:
    """The card of a plugin as ``plugin check`` prints it, and what is wrong with the plugin."""

    from clio_agent.plugins.card import CardSetting, card  # noqa: PLC0415
    from clio_agent.plugins.card_text import card_text  # noqa: PLC0415
    from clio_agent.plugins.class_reader import PluginClassReader  # noqa: PLC0415
    from clio_agent.plugins.source import PluginSource  # noqa: PLC0415

    declaration = PluginClassReader().read(PluginSource.at(path))
    # The same on every computer: with a sandbox, and no size of a download.
    shown = card(declaration, CardSetting(can_confine=True))
    wrong = [f"{found.file}:{found.line}: {found.message}" for found in declaration.findings]
    return card_text(shown), wrong


def _fragment_findings(body: str) -> str:
    """What CLIO finds wrong with a fragment that is a whole plugin."""

    if "(Plugin):" not in body or "# refused" in body:  # that one shows a mistake
        return ""
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "fragment.py"
        file.write_text(body, encoding="utf-8")
        return "; ".join(_card_of(file)[1])


def stale_blocks(fragment_problem: Callable[[str], str]) -> list[str]:
    """What the pages show that is in no example, or is not so any more."""

    plugins = _plugins()
    texts = [
        file.read_text(encoding="utf-8")
        for root in EXAMPLES
        for file in root.rglob("*")
        if file.suffix in (".py", ".html", ".js", ".css", ".md")
    ]
    kit = KIT.read_text(encoding="utf-8")
    cards = {name: _card_of(path) for name, path in plugins.items()}
    problems = [f"{name}: {text}" for name, (_card, wrong) in cards.items() for text in wrong]
    for page in sorted([*PAGES.glob("*.mdx"), *PAGES.glob("*.md")]):
        if page == REFERENCE:
            continue
        for language, rest, body in _blocks(page):
            if language in ("python", "html", "js", "css"):
                if not any(body.strip() in text for text in texts):
                    problems.append(f"{page.name}: in no example plugin:\n{body}")
            elif language == "py" and (
                problem := fragment_problem(body) or _fragment_findings(body)
            ):
                problems.append(f"{page.name}: {problem}:\n{body}")
            elif named := re.search(r'title="The card of ([^"]+)"', rest):
                now = "\n".join(cards[named[1]][0]) if named[1] in cards else "no such example"
                if body.strip() != now.strip():
                    problems.append(f"{page.name}: the card of {named[1]} is now:\n{now}")
        for method in set(re.findall(r"`(?:await )?view\.(\w+)\(", page.read_text("utf-8"))):
            if not re.search(rf"\b{method}\b", kit):
                problems.append(f"{page.name}: the view kit has no {method}")
    return problems


def incomplete() -> list[str]:
    """Kinds of line and findings that have no words here, or words that have none of them."""

    from clio_agent.plugins.card import LineKind  # noqa: PLC0415
    from clio_agent.plugins.findings import FindingCode  # noqa: PLC0415

    source = "".join(
        (REPO / "src/clio_agent" / path).read_text(encoding="utf-8")
        for path in ("plugins/page_check.py", "gact/builder/checked.py")
    )
    problems = [
        f"scripts/plugin_pages.py: {what} differs for {', '.join(sorted(differs))}"
        for what, differs in (
            ("CARD_LINES", set(CARD_LINES) ^ {kind.value for kind in LineKind}),
            ("FIXES", set(FIXES) ^ {kind.value for kind in FindingCode}),
            ("PAGE_FINDINGS", {name for name in PAGE_FINDINGS if name not in source}),
        )
        if differs
    ]
    return problems


#: The pages this module writes.
GENERATED: Mapping[Path, Callable[[], str]] = {
    REFERENCE: render_reference,
    FOR_MODELS: render_for_models,
}
