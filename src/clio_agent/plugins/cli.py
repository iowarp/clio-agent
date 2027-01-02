"""``clio-agent plugin``: start, check, share, install, trust, update and inspect plugins.

clio-agent plugin new NAME [--tab|--npm|--viewer EXT|--tool|--behavior] [--here]
clio-agent plugin check PATH              what a file, folder or package can do, and its mistakes
clio-agent plugin export PATH --out DIR [--version V] [--author A] [--license L]
clio-agent plugin export PATH... [--check]  packages in a repository: up to date with their class?
clio-agent plugin check --installed NAME  ... on an installed marketplace
clio-agent plugin install SOURCE [--ref R] [--commit C] [--name N]
clio-agent plugin trust NAME              the explicit trust step
clio-agent plugin update NAME
clio-agent plugin uninstall NAME
clio-agent plugin list                    marketplaces and their plugins
clio-agent plugin agents                  installed agents, user agents included
clio-agent plugin resolve AGENT [--add P] [--remove P] [--prompt]
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.plugins.resolve import Delta, ResolutionError

if TYPE_CHECKING:
    from clio_agent.plugins.service import PluginService


def _print(data: Any, as_json: bool, text: str) -> None:
    print(json.dumps(data, indent=2, default=str) if as_json else text)


def run_plugin_cli(arguments: Sequence[str]) -> int:
    from clio_agent.env_file import load_project_env_file  # noqa: PLC0415
    from clio_agent.plugins.check import check  # noqa: PLC0415
    from clio_agent.plugins.service import AgentNotFound, PluginService  # noqa: PLC0415
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415

    load_project_env_file()
    parser = argparse.ArgumentParser(prog="clio-agent plugin")
    sub = parser.add_subparsers(dest="action", required=True)
    _new_and_export_arguments(sub)
    p_check = sub.add_parser(
        "check",
        help="Say what a plugin can do and what is wrong with it. Nothing of it runs.",
        description="Reads a plugin file, a folder or a package and prints its card (what it can "
        "see, change, stop and reach) and every mistake, with the line and what to write "
        "instead. Nothing of the plugin runs.",
    )
    p_check.add_argument("path", nargs="?", help="The file or folder")
    p_check.add_argument("--installed", default="", help="Check an installed marketplace instead")
    p_install = sub.add_parser("install", help="Install a marketplace or a plugin package.")
    p_install.add_argument("source", help="A folder, or the address of a Git repository")
    p_install.add_argument("--ref", default="", help="The branch or tag")
    p_install.add_argument("--commit", default="", help="The exact commit")
    p_install.add_argument("--name", default="", help="The name to install it under")
    for name, says in (
        ("trust", "Let the code of an installed marketplace run."),
        ("update", "Get the newest version of an installed marketplace."),
        ("uninstall", "Remove an installed marketplace."),
    ):
        sub.add_parser(name, help=says).add_argument("name")
    sub.add_parser("list", help="List the marketplaces and their plugins.")
    sub.add_parser("agents", help="List the agents, your own included.")
    p_resolve = sub.add_parser("resolve", help="Show the plugins an agent gets.")
    p_resolve.add_argument("agent", nargs="?", default="")
    p_resolve.add_argument("--add", action="append", default=[], help="A plugin to add")
    p_resolve.add_argument("--remove", action="append", default=[], help="A plugin to leave out")
    p_resolve.add_argument("--prompt", action="store_true", help="Print the agent's instructions")
    for p in sub.choices.values():
        p.add_argument("--json", action="store_true", help="Print data for a program")
    args = parser.parse_args(list(arguments))
    service = PluginService()
    try:
        if args.action == "new":
            return _new(args, service)
        if args.action == "export":
            return _export(args, service)
        if args.action == "check":
            if not args.path and not args.installed:
                parser.error("check needs PATH or --installed NAME")
            if args.installed:
                service.ensure_default_marketplace()
            report = check(
                Path(args.path) if args.path else None, installed=args.installed, service=service
            )
            _print(report.to_dict(), args.json, report.render())
            return 0 if report.ok else 1
        if args.action == "install":
            service.ensure_default_marketplace()
            summary = service.store.install(
                args.source, ref=args.ref, commit=args.commit, name=args.name
            )
            text = _install_text(summary)
            _print(summary, args.json, text)
            return 0
        if args.action == "trust":
            summary = service.store.trust(args.name)
            _print(
                summary,
                args.json,
                f"trusted {args.name}: {len(summary['plugins'])} plugins, {len(summary['agents'])} agents",
            )
            return 0
        if args.action == "update":
            summary = service.store.update(args.name)
            _print(summary, args.json, _install_text(summary))
            return 0
        if args.action == "uninstall":
            service.store.uninstall(args.name)
            _print({"uninstalled": args.name}, args.json, f"uninstalled {args.name}")
            return 0
        if args.action == "list":
            service.ensure_default_marketplace()
            markets = service.store.marketplaces()
            records = service.store.records()
            rows = []
            for name, entry in sorted(markets.items()):
                plugins = sorted(f"{r.id}@{r.version}" for r in records if r.marketplace == name)
                rows.append(
                    {
                        "name": name,
                        "trusted": entry.get("trusted"),
                        "source": entry.get("source"),
                        "commit": entry.get("commit"),
                        "plugins": plugins,
                    }
                )
            builtin = sorted(
                f"{r.id}@{r.version}" for r in records if r.marketplace == "clio-builtin"
            )
            rows.insert(
                0,
                {
                    "name": "clio-builtin",
                    "trusted": True,
                    "source": "clio-agent package",
                    "plugins": builtin,
                },
            )
            text = "\n".join(
                f"{r['name']} ({'trusted' if r['trusted'] else 'NOT TRUSTED'}) {r['source']}\n  "
                + ", ".join(str(plugin) for plugin in r["plugins"] or ())
                for r in rows
            )
            _print(rows, args.json, text)
            return 0
        if args.action == "agents":
            service.ensure_default_marketplace()
            rows = [entry.to_dict() for entry in service.agents()]
            _print(
                rows, args.json, "\n".join(f"{r['ref']}  {r['name']} {r['version']}" for r in rows)
            )
            return 0
        if args.action == "resolve":
            service.ensure_default_marketplace()
            resolution = service.resolve(
                args.agent, delta=Delta(tuple(args.add), tuple(args.remove)), pin=False
            )
            if args.prompt:
                text = resolution.prompt_text
            else:
                text = (
                    "\n".join(
                        f"{row['id']}@{row['version']} [{row['provenance']['label']}]"
                        for row in resolution.plugins
                    )
                    + "\nremoved: "
                    + ", ".join(
                        f"{r['id']} ({r['reason']} {r['because']})".strip()
                        for r in resolution.removed
                    )
                )
            _print(resolution.to_dict(), args.json, text)
            return 0
    except ResolutionError as exc:
        print("\n".join(f"error: {row}" for row in exc.diagnostics), file=sys.stderr)
        return 1
    except (StoreError, AgentNotFound) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


def _new_and_export_arguments(sub: Any) -> None:
    p_new = sub.add_parser(
        "new",
        help="Start a plugin of your own from a working one.",
        description="Writes a small plugin that works, for you to change. It goes into My "
        "plugins, where CLIO shows what it can do and asks before it runs any of it.",
    )
    p_new.add_argument("name", help="Its name, in lowercase with hyphens, such as lab-notes")
    kind = p_new.add_mutually_exclusive_group()
    kind.add_argument("--tool", action="store_true", help="With a tool CLIO can use (the default)")
    kind.add_argument("--tab", action="store_true", help="With a tab beside the conversation")
    kind.add_argument(
        "--npm", action="store_true", help="With a tab whose page imports a package from npm"
    )
    kind.add_argument("--viewer", metavar="EXT", help="With a viewer for files such as .cif")
    kind.add_argument(
        "--behavior", action="store_true", help="With a behavior that asks before something runs"
    )
    p_new.add_argument(
        "--here", action="store_true", help="Write it into this folder, not into My plugins"
    )
    p_export = sub.add_parser(
        "export",
        help="Write a plugin as a package, to share it.",
        description="Writes the package of a plugin, the form marketplaces hold and other hosts "
        "read, and says which parts run in any host, which only in CLIO, and which files were "
        "left out. Without --out it brings packages up to date where they are, for a repository "
        "that holds them with their class. Nothing of a plugin runs.",
    )
    p_export.add_argument(
        "path",
        nargs="+",
        help="The plugin file or folder; without --out, packages or folders that hold them",
    )
    place = p_export.add_mutually_exclusive_group()
    place.add_argument("--out", metavar="DIR", help="Where the package's folder goes")
    place.add_argument(
        "--check",
        action="store_true",
        help="Write nothing, and fail where a package is not what its class makes",
    )
    p_export.add_argument("--version", default="", help="Its version, such as 1.0.0")
    p_export.add_argument("--author", default="", help="Who made it")
    p_export.add_argument("--license", default="", help="Its license, such as MIT")


def _new(args: argparse.Namespace, service: PluginService) -> int:
    from clio_agent.plugins.examples import Example, started, write_started  # noqa: PLC0415
    from clio_agent.plugins.personal_state import my_plugins_folder  # noqa: PLC0415

    if args.viewer:
        example = Example.viewer
    else:
        named = (example for example in Example if getattr(args, example.name))
        example = next(named, Example.tool)
    folder = Path.cwd() if args.here else my_plugins_folder(service.store.root)
    try:
        files = started(args.name, example, args.viewer or "")
        path = write_started(files, folder, args.name)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    lines = [f"Wrote {path}"]
    if len(files) > 1:
        lines += [f"  {name}" for name in files]
    lines += [
        "Change it, then see what it can do and what is wrong with it:",
        f"  clio-agent plugin check {shlex.quote(str(path))}",
    ]
    if not args.here:
        lines.append(
            "CLIO shows it in your conversation and asks before it runs. Each saved change "
            "counts from your next message."
        )
    _print({"path": str(path), "files": sorted(files)}, args.json, "\n".join(lines))
    return 0


def _export(args: argparse.Namespace, service: PluginService) -> int:
    from clio_agent.plugins.export import ExportError, Sharing, export  # noqa: PLC0415
    from clio_agent.plugins.export_text import export_text  # noqa: PLC0415
    from clio_agent.plugins.source import PluginSource, SourceProblem  # noqa: PLC0415

    sharing = Sharing(version=args.version, author=args.author, license=args.license)
    if not args.out:
        if sharing != Sharing():
            print(
                "error: a package says these in its class. To add them, use --out", file=sys.stderr
            )
            return 1
        return _update(args)
    if len(args.path) > 1:
        print("error: --out takes one plugin", file=sys.stderr)
        return 1
    try:
        source = PluginSource.at(Path(args.path[0]))
        report = export(source, Path(args.out), sharing=sharing, store=service.store)
    except (SourceProblem, ExportError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _print(report.model_dump(mode="json"), args.json, export_text(report))
    return 0 if report.folder else 1


def _update(args: argparse.Namespace) -> int:
    from clio_agent.plugins.package_update import (  # noqa: PLC0415
        bring_up_to_date,
        packages,
        problems,
        update_text,
    )
    from clio_agent.plugins.source import SourceProblem  # noqa: PLC0415

    try:
        found = packages(Path(path) for path in args.path)
        rows = [problems(source) if args.check else bring_up_to_date(source) for source in found]
    except (SourceProblem, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _print(
        [row.model_dump(mode="json") for row in rows],
        args.json,
        update_text(rows, checked=args.check),
    )
    return 1 if any(row.findings for row in rows) else 0


def _install_text(summary: dict[str, Any]) -> str:
    lines = [
        f"installed {summary['marketplace']} ({summary['format']}): {len(summary['plugins'])} plugins, "
        f"{len(summary['agents'])} agents"
        + (
            ""
            if summary["trusted"]
            else f" -- run the trust step: clio-agent plugin trust {summary['marketplace']}"
        )
    ]
    if summary.get("pending_trust"):
        lines.append(
            "held until trusted (executable parts changed): " + ", ".join(summary["pending_trust"])
        )
    for row in summary.get("diagnostics") or []:
        lines.append(f"  {row['severity']}: {row['plugin']}: {row['message']} [{row['code']}]")
    for federated in summary.get("federated") or []:
        lines.append(_install_text(federated))
    return "\n".join(lines)
