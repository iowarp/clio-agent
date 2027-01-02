#!/usr/bin/env python3
"""What every plugin and agent resolves to, recorded so a rewrite can prove it changed nothing.

An acceptance tool for the ``plugin-platform`` branch (acceptance 12 of
``docs/design/sdk/plugin-platform/files-plan.md``), not a test::

    python scripts/plugin_baseline.py --write   # record tests/fixtures/plugin_baseline/
    python scripts/plugin_baseline.py --check   # compare; exit 1 and say what differs

It loads the built-in plugins, the pinned marketplace and the marketplace's own test
fixtures, and resolves every agent file. Each plugin's file holds its parts whole, in
order: tools with the description and argument schema a model gets, hooks, prompt
fragments, injections, subagents, flows, peers, commands, catalogs, workflows, tabs; and what it
resolves to alone beside ``core``. Each agent's file holds its resolution, with the texts
that are already in the plugins' files as digests.

What a rewrite of the loader must change is left out: install locations (``root``,
``path``), where a Python part lives (``module``, ``attr``), and digests of files. A
version is recorded, but a different one is only noted. Plugins the marketplace pins in
another repository are not read, since that needs the network.

Everything runs in a child process with a scrubbed environment and an empty home, so
neither the person's settings nor their keys reach the result.
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio.agent import AgentSpec
    from clio_agent.plugins.records import PluginRecord
    from clio_agent.plugins.resolve import Catalog, Resolution

REPO = Path(__file__).resolve().parents[1]
MARKETPLACE = REPO / "external" / "clio-agent-marketplace"
BASELINE = REPO / "tests" / "fixtures" / "plugin_baseline"

#: Set in the child process: its environment is already the scrubbed one.
_CHILD = "CLIO_BASELINE_CHILD"
#: What the child keeps of the caller's environment.
_KEPT = ("PATH", "PYTHONPATH", "LANG", "LC_ALL")

#: The fields of each row that are compared, per table of ``PluginRecord.to_dict()``.
ROWS: dict[str, tuple[str, ...]] = {
    "tools": (
        "name",
        "kind",
        "title",
        "description",
        "read_only",
        "bookkeeping",
        "subject",
        "defer",
        "callers",
        "permission",
        "timeout_s",
        "input_schema",
    ),
    "hooks": (
        "id",
        "event",
        "kind",
        "command",
        "args",
        "tools",
        "timeout_ms",
        "before",
        "after",
        "fail_closed",
        "dialect",
        "offline",
    ),
    "fragments": (
        "id",
        "section",
        "when_tools",
        "when_plugins",
        "when_session",
        "when_providers",
        "when_models",
        "generate",
        "body",
    ),
    "subagents": (
        "id",
        "description",
        "plugins",
        "tools",
        "prefers",
        "flow",
        "max_iters",
        "structured_outputs",
        "internal",
        "derive",
        "effects",
        "prompt",
    ),
    "flows": ("id", "description", "shape"),
    "skills": ("id", "description"),
    "commands": ("id", "description", "label", "handler", "aliases"),
    "workflows": ("id", "description", "inputs", "steps"),
    "catalogs": ("id",),
    "kernel_bindings": ("name", "requires", "text"),
    "diagnostics": ("severity", "code", "message"),
}
#: The fields compared as they are.
VALUES = (
    "id",
    "version",
    "marketplace",
    "kind",
    "format",
    "description",
    "keywords",
    "category",
    "platforms",
    "requires",
    "members",
    "follows",
    "model",
    "prefers",
    "disclosure",
    "host",
    "peers",
    "workflow_state",
    "python_pending",
)
#: What a part or a plugin can say since the ``Plugin`` class: compared, and written only
#: where one says it, so that a plugin that says none of it keeps its file.
SAID: dict[str, tuple[str, ...]] = {
    "": (
        "reminders",
        "roles",
        "settings",
        "tabs",
        "viewers",
        "data",
        "mentions",
        "pages",
        "network",
        "capabilities",
        "requirements",
        "npm_requirements",
        "runtimes",
    ),
    "tools": ("replaces",),
    "hooks": ("title", "may", "timeout", "purposes", "shows", "env"),
    "commands": ("title", "arguments"),
    "skills": ("text",),
}
#: Left out: a rewrite of the loader must change these.
DROPPED = {
    "": {"root", "executable_digest", "text_digest"},
    "tools": {"module", "attr"},
    "hooks": {"module", "attr"},
    "flows": {"module", "attr"},
    "fragments": {"path"},
    "skills": {"path"},
    "commands": {"path", "module", "attr"},
    "workflows": {"path"},
    "catalogs": {"path"},
    "kernel_bindings": {"source", "digest", "host"},
    "diagnostics": {"plugin"},
}
#: Noted when they differ, without failing the check.
NOTED = ("version",)


# -- shared with model_request_baseline.py -------------------------------- #


def run_scrubbed(script: str, argv: Sequence[str]) -> int | None:
    """Run ``script`` again with none of the person's settings; ``None`` in that child.

    The child gets an empty home, no keys and a random hash seed, so an order that
    depends on hashing shows up as a difference instead of hiding. Its folder has a path
    of the same length every time: some text sent to a model is cut at a length.
    """

    # Being told to stop ends what was started, as leaving normally does.
    signal.signal(signal.SIGTERM, lambda _number, _frame: sys.exit(143))
    if os.environ.get(_CHILD):
        return None
    # Letters and digits only, and always eight of them: a name that starts with an
    # underscore is split by a conversation's list of paths, and a longer one moves where a
    # summary cuts a line. Either makes the baseline report a difference that is not one.
    scratch = Path("/tmp") / f"clio-baseline-{secrets.token_hex(4)}"
    scratch.mkdir(mode=0o700)
    try:
        env = {name: os.environ[name] for name in _KEPT if name in os.environ}
        env["PYTHONPATH"] = os.pathsep.join(
            [str(REPO / "src"), *filter(None, [env.get("PYTHONPATH", "")])]
        )
        env.update(
            {
                _CHILD: str(scratch),
                "HOME": str(scratch / "person"),
                "CLIO_AGENT_HOME": str(scratch / "home"),
                "CLIO_RUNTIME_STATE_DIR": str(scratch / "runtime"),
                "CLIO_SECRET_STORE": "memory",
                "CLIO_SKIP_BACKGROUND_PACKAGE_PREP": "1",
                "CLIO_BROWSER_PREPARE_AT_START": "0",
                # Without an address, a desktop library starts a bus daemon nobody ends.
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/dev/null",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        (scratch / "person").mkdir()
        child = subprocess.Popen(  # noqa: S603 - this script again
            [sys.executable, "-B", script, *argv], env=env, cwd=REPO
        )
        try:
            return child.wait()
        finally:
            child.terminate()  # no effect on a child that has ended
            child.wait()
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def scratch() -> Path:
    """The child's own disposable folder."""

    return Path(os.environ[_CHILD])


def text_of(value: Any) -> str:
    """The one way a value is written; the order of keys is kept, since it is compared."""

    return json.dumps(value, indent=1, ensure_ascii=False) + "\n"


def differences(old: Any, new: Any, where: str = "") -> Iterator[str]:
    """What changed from ``old`` to ``new``, one readable line (or text difference) each."""

    if isinstance(old, dict) and isinstance(new, dict):
        for key in old:
            place = f"{where}.{key}" if where else str(key)
            if key not in new:
                yield f"{place}: gone (was {_short(old[key])})"
            else:
                yield from differences(old[key], new[key], place)
        for key in new:
            if key not in old:
                yield f"{where}.{key}: new ({_short(new[key])})".lstrip(".")
        if old.keys() == new.keys() and list(old) != list(new):
            yield f"{where}: order of keys {list(old)} -> {list(new)}"
    elif isinstance(old, list) and isinstance(new, list):
        yield from _list_differences(old, new, where)
    elif old != new or type(old) is not type(new):
        if isinstance(old, str) and isinstance(new, str) and max(len(old), len(new)) > 100:
            lines = difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1)
            yield f"{where}: the text differs\n      " + "\n      ".join(list(lines)[2:40])
        else:
            yield f"{where}: {_short(old)} -> {_short(new)}"


def _list_differences(old: list[Any], new: list[Any], where: str) -> Iterator[str]:
    names_old, names_new = [_name(row) for row in old], [_name(row) for row in new]
    named = all(names_old + names_new) and len({*names_old}) == len(old)
    if not named or len({*names_new}) != len(new):
        if len(old) != len(new):
            yield f"{where}: {len(old)} entries -> {len(new)}"
        for index, pair in enumerate(zip(old, new, strict=False)):
            yield from differences(*pair, f"{where}[{index}]")
        return
    for name in names_old:
        if name not in names_new:
            yield f"{where}: {name} is gone"
    for name in names_new:
        if name not in names_old:
            yield f"{where}: {name} is new"
    kept_old = [name for name in names_old if name in names_new]
    kept_new = [name for name in names_new if name in names_old]
    if kept_old != kept_new:
        moved = [index for index, name in enumerate(kept_old) if name != kept_new[index]]
        span = slice(moved[0], moved[-1] + 1)
        yield f"{where}: order {kept_old[span]} -> {kept_new[span]}"
    after = dict(zip(names_new, new, strict=True))
    for name, row in zip(names_old, old, strict=True):
        if name in after and isinstance(row, dict):
            yield from differences(row, after[name], f"{where}[{name}]")


def _name(row: Any) -> str:
    if isinstance(row, str):
        return row
    return str(row.get("id") or row.get("name") or "") if isinstance(row, dict) else ""


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 160 else f"{text[:157]}..."


def write_or_check(
    folder: Path, files: Mapping[str, Any], *, check: bool, noted: Sequence[str] = ()
) -> int:
    """Record ``files`` (path to value) under ``folder``, or compare them with what is there.

    A difference in a top-level field of ``noted`` is printed without failing.
    """

    if not check:
        shutil.rmtree(folder, ignore_errors=True)
        for name, value in files.items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text_of(value), encoding="utf-8")
        size = sum(len(text_of(value).encode()) for value in files.values())
        print(f"recorded {len(files)} files, {size / 1024:.0f} KB, in {folder}")
        return 0
    recorded = {
        path.relative_to(folder).as_posix(): json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(folder.rglob("*.json"))
    }
    if not recorded:
        print(f"nothing is recorded in {folder}; run --write on the code to compare with")
        return 2
    changed = 0
    # Plugins first: what changed in one changes the agents that have it.
    for name in sorted({*recorded, *files}, key=lambda name: ("/agents/" in name, name)):
        if name not in files or name not in recorded:
            changed += 1
            print(f"{name}: {'gone' if name not in files else 'new'}")
            continue
        # Through JSON, as the recorded side came.
        old, new = recorded[name], json.loads(text_of(files[name]))
        for key in noted:
            if isinstance(old, dict) and old.get(key) != new.get(key):
                print(f"{name}: note: {key} {old.get(key)} -> {new.get(key)}")
                old[key] = new.get(key)
        if rows := list(differences(old, new)):
            changed += 1
            print(f"{name}: {len(rows)} difference(s)")
            for row in rows:
                print(f"    {row}")
    print(f"{len(files)} compared with {len(recorded)} recorded: {changed} differ")
    return 1 if changed else 0


# -- the plugins ---------------------------------------------------------- #


def _digest(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()[:16]


class _Reader:
    """Turns records and resolutions into what is compared."""

    def __init__(self, builtin_tools: Mapping[str, Any], roots: Mapping[str, str]) -> None:
        self.builtin_tools = builtin_tools
        #: Absolute folders a value may name, longest first, and what stands for each.
        self.roots = sorted(roots.items(), key=lambda row: -len(row[0]))
        #: Fields the code has and this script neither compares nor leaves out on purpose.
        self.unknown: set[str] = set()

    def plain(self, value: Any, *, ordered: bool = False) -> Any:
        """``value`` as JSON data: folders named, keys sorted unless their order counts."""

        if isinstance(value, Mapping):
            keys = list(value) if ordered else sorted(value, key=str)
            return {str(key): self.plain(value[key], ordered=ordered) for key in keys}
        if isinstance(value, (list, tuple)):
            return [self.plain(row, ordered=ordered) for row in value]
        if isinstance(value, str):
            for root, name in self.roots:
                value = value.replace(root, name)
            return str(value)
        return value

    def plugin(self, record: PluginRecord) -> dict[str, Any]:
        from clio_agent.injections.declarations import read_dir  # noqa: PLC0415

        data = record.to_dict()
        self._note("", data, {*VALUES, *ROWS, *SAID[""], "mcp_servers"})
        out: dict[str, Any] = {key: self.plain(data.get(key)) for key in VALUES}
        out |= {key: self.plain(data[key]) for key in SAID[""] if data.get(key)}
        for table, fields in ROWS.items():
            out[table] = [self._row(table, fields, row) for row in data.get(table) or ()]
        for table in ("skills", "commands", "catalogs"):
            for row, source in zip(out[table], data[table], strict=True):
                row["content"] = self._content(record.root, str(source.get("path") or ""))
        out["injections"] = [
            {key: value for key, value in self.plain(asdict(row)).items() if key != "path"}
            for row in read_dir(
                Path(record.root) / "ai.iowarp.clio" / "injections", plugin=record.id
            )
        ]
        # A list: the order of servers is the order of their tools.
        out["mcp_servers"] = [
            {"name": name, "spec": self.plain(spec)} for name, spec in data["mcp_servers"].items()
        ]
        return out

    def _row(self, table: str, fields: Sequence[str], row: Mapping[str, Any]) -> dict[str, Any]:
        said = SAID.get(table, ())
        self._note(table, row, {*fields, *said})
        # A schema, a flow's inputs and a subagent's outputs reach the model in their order.
        out = {
            key: self.plain(row.get(key), ordered=key in {"input_schema", "structured_outputs"})
            for key in fields
        }
        out |= {key: self.plain(row[key]) for key in said if row.get(key) not in ("", None, (), [])}
        if table == "tools" and row.get("kind") == "native":
            if built := self.builtin_tools.get(str(row["name"])):
                out["title"] = out["title"] or built.title
                out["description"] = self.plain(built.description)
                out["input_schema"] = self.plain(built.input_schema, ordered=True)
            else:
                out["description"] = "built with the agent that runs: see model_request_baseline"
        return out

    def _note(self, table: str, row: Mapping[str, Any], known: set[str]) -> None:
        for key in {*row} - known - DROPPED.get(table, set()):
            self.unknown.add(f"{table}.{key}".lstrip("."))

    @staticmethod
    def _content(root: str, path: str) -> str:
        """A digest of the file, or of every file of the folder (a skill, a catalog)."""

        if not path:
            return ""
        place = Path(root) / path  # an absolute path replaces the root
        place = place.parent if place.name == "SKILL.md" else place
        inside = sorted(place.rglob("*")) if place.is_dir() else [place]
        rows = [
            f"{file.relative_to(place).as_posix()} {_digest(file.read_bytes())}"
            for file in inside
            if file.is_file() and "__pycache__" not in file.parts
        ]
        return _digest("\n".join(rows))

    def resolution(self, resolved: Resolution, *, whole: bool) -> dict[str, Any]:
        """``resolved``; ``whole`` adds settings and the prompt's text to the names."""

        body = resolved.to_dict()
        prompt = body["prompt"]
        out: dict[str, Any] = {
            "plugins": [f"{row['marketplace']}/{row['id']}" for row in body["plugins"]],
            "tools": [row["name"] for row in body["tools"]],
            "mcp_servers": list(body["mcp_servers"]),
            "skills": [row["id"] for row in body["skills"]],
            "hooks": [row["id"] for row in body["hooks"]],
            "subagents": [row["id"] for row in body["subagents"]],
            "flows": [row["id"] for row in body["flows"]],
            "catalogs": [row["id"] for row in body["catalogs"]],
            "commands": [row["id"] for row in body["commands"]],
            "kernel_bindings": [row["name"] for row in body["kernel_bindings"]],
            "prompt": [
                {
                    "id": fragment["id"],
                    "section": section["section"],
                    "reaches": {
                        key: fragment[key]
                        for key in ("when_tools", "session", "providers", "models")
                        if key in fragment
                    },
                    "text": _digest(self.plain(fragment["text"])),
                }
                for section in prompt["sections"]
                for fragment in section["fragments"]
            ],
            "diagnostics": [f"{row['code']}: {row['message']}" for row in body["diagnostics"]],
        }
        if not whole:
            return out
        agent = {key: value for key, value in body["agent"].items() if key != "spec_checksum"}
        settings = ("defer", "callers", "permission", "read_only", "title", "kind", "plugin")
        servers = {
            name: {key: value for key, value in row.items() if key not in {"root", "spec"}}
            for name, row in body["mcp_servers"].items()
        }
        return {
            "version": agent.pop("version"),
            "agent": self.plain(agent),
            **out,
            "plugin_provenance": {
                row["id"]: f"{row['provenance']['source']} via {row['provenance']['via']}"
                for row in body["plugins"]
            },
            "removed": self.plain(body["removed"]),
            "tool_settings": [
                {"name": row["name"], **{key: self.plain(row.get(key)) for key in settings}}
                for row in body["tools"]
            ],
            "server_settings": self.plain(servers),
            "model": self.plain(body["model"]),
            "workflow_state": self.plain(body["workflow_state"]),
            "prompt_text": self.plain(prompt["text"]),
        }


def _resolved(
    reader: _Reader, resolve: Callable[[], Resolution], *, whole: bool = False
) -> dict[str, Any]:
    from clio_agent.plugins.resolve import ResolutionError  # noqa: PLC0415

    try:
        return reader.resolution(resolve(), whole=whole)
    except ResolutionError as exc:
        return {"refused": [f"{row.code}: {row.message}" for row in exc.diagnostics]}


def _beside_core(record: PluginRecord) -> AgentSpec:
    """An agent with ``core`` and this plugin."""

    from clio.agent import AgentSpec, PluginSelection  # noqa: PLC0415
    from clio.versions import PluginRef  # noqa: PLC0415

    selected = [PluginSelection(PluginRef.parse("core"), "core")]
    if record.id != "core":
        ref = PluginRef(record.id, "", record.marketplace)
        selected.append(PluginSelection(ref, "baseline"))
    return AgentSpec(
        id="baseline",
        version="0.0.0",
        name="Baseline",
        role="one plugin beside core",
        description="",
        flow={"id": "react", "options": {}},
        plugins=tuple(selected),
        layers=("core", "baseline"),
    )


def collect() -> tuple[dict[str, Any], set[str]]:
    """Every plugin's and agent's file, and the fields this script does not know."""

    from clio_agent.gact.catalog_tool_schemas import builtin_tool_rows  # noqa: PLC0415
    from clio_agent.plugins.builtin_records import builtin_records  # noqa: PLC0415
    from clio_agent.plugins.marketplace import read_marketplace  # noqa: PLC0415
    from clio_agent.plugins.resolve import (  # noqa: PLC0415
        Catalog,
        resolve_agent,
        resolve_subagent,
    )
    from clio_agent.plugins.service import native_tool_names, ui_catalog_text  # noqa: PLC0415

    builtin = builtin_records()
    markets = [
        read_marketplace(MARKETPLACE, trusted=True),
        read_marketplace(MARKETPLACE / "testing", trusted=True),
    ]
    default = markets[0]
    reader = _Reader(
        {row.name: row for row in asyncio.run(builtin_tool_rows())},
        {str(MARKETPLACE): "<marketplace>", str(REPO): "<repo>", str(scratch()): "<home>"},
    )

    def catalog(records: list[PluginRecord]) -> Catalog:
        return Catalog(
            records=records,
            trusted=lambda _record: True,
            native_tools=native_tool_names(),
            default_marketplace=default.name,
            generators={"ui_catalog": ui_catalog_text},
        )

    files: dict[str, Any] = {}

    def add_plugins(records: list[PluginRecord], known: Catalog) -> None:
        for record in records:
            spec = _beside_core(record)
            files[f"{record.marketplace}/plugins/{record.id}.json"] = {
                **reader.plugin(record),
                "beside_core": _resolved(
                    reader,
                    lambda spec=spec, record=record: resolve_agent(
                        known, spec, marketplace=record.marketplace
                    ),
                ),
            }

    add_plugins(builtin, catalog([*builtin, *default.plugins]))
    for market in markets:
        beside = [] if market is default else default.plugins
        known = catalog([*builtin, *beside, *market.plugins])
        add_plugins(market.plugins, known)
        files[f"{market.name}/marketplace.json"] = {
            "name": market.name,
            "plugins": [record.id for record in market.plugins],
            "agents": [spec.id for spec in market.agents],
            "diagnostics": [reader.plain(str(row)) for row in market.diagnostics],
        }
        for spec in market.agents:
            agent = resolve_agent(known, spec, marketplace=market.name)
            files[f"{market.name}/agents/{spec.id}.json"] = {
                **reader.resolution(agent, whole=True),
                "resolved_subagents": {
                    row["id"]: _resolved(
                        reader,
                        lambda known=known, agent=agent, name=row["id"]: resolve_subagent(
                            known, agent, name
                        ),
                    )
                    for row in agent.subagents
                },
            }
    return files, reader.unknown


def main(argv: Sequence[str] | None = None) -> int:
    """Record or compare; returns the process exit code."""

    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="record the baseline")
    mode.add_argument("--check", action="store_true", help="compare with the baseline")
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(arguments)
    code = run_scrubbed(__file__, arguments)
    if code is not None:
        return code
    files, unknown = collect()
    if unknown:
        print(f"not compared, because this script does not know them: {', '.join(sorted(unknown))}")
        if args.write:
            return 2
    return write_or_check(BASELINE, files, check=args.check, noted=NOTED)


if __name__ == "__main__":
    raise SystemExit(main())
