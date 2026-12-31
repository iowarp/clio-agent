"""Before a call writes where plugins and the records of trust live: the person is asked once.

:mod:`clio_agent.runtime.plugin_places` says which places those are and what keeps a fenced
child out of them. Two kinds of call are not kept out by a fence, and wait here:

* a file tool, which runs in CLIO's own process;
* a command or another tool's call that names such a place, where the fence of this computer
  cannot close a folder inside a writable one, or there is no fence.

A yes is for this one call. It asks on every approval mode, as a plugin's own question does;
in a script's run the setting ``trust.unattended`` answers
(:mod:`clio_agent.gact.unattended_trust`). Without a yes the tool itself refuses the write
(``plugin_place_protected``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from clio_agent.gact.gate_decision import GateDecision
from clio_agent.runtime import plugin_places, sandbox

__all__ = ["ask", "written_places"]

_FILE_TOOLS = frozenset({"fs_write_file", "fs_edit_file"})
_INSTEAD = (
    "Change a plugin with make_plugin, which shows the person the change. Do not look for "
    "another way to write there."
)


def written_places(name: str, args: Mapping[str, Any]) -> list[str]:
    """The closed places this call would write that no fence keeps it out of, by path."""

    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415
    from clio_agent.tools.file_policy import FileAccessPolicy  # noqa: PLC0415

    base = Path(get_active_tool_workspace_root() or Path.cwd())
    if name in _FILE_TOOLS:
        given = args.get("path")
        named = [base / Path(given).expanduser()] if isinstance(given, str) and given else []
        policy = FileAccessPolicy.from_env()
        roots: tuple[Path, ...] = (*policy.allowed_roots, *policy.write_roots)
        return _closed(named, roots)
    state = sandbox.current_state()
    active = state is not None and state.active
    mechanism = state.mechanism if state is not None else sandbox.MECHANISM_NONE
    if plugin_places.holds(mechanism, active):
        return []
    named = _named(name, args, base)
    if not named:
        return []
    profile = sandbox.PROFILE_SHELL if name == "shell_bash" else sandbox.PROFILE_FLEET
    roots = sandbox.effective_write_roots(profile, workspace_root=str(base))
    found = _closed(named, roots)
    if active:  # what is outside its territory the fence refuses by itself
        found = [path for path in found if _inside(Path(path), roots)]
    return found


def _named(name: str, args: Mapping[str, Any], base: Path) -> list[Path]:
    """The paths a command names, or another tool's call says that it writes."""

    from clio_agent.runtime import sandbox_outside  # noqa: PLC0415
    from clio_agent.runtime.command_paths import placed_paths  # noqa: PLC0415
    from clio_agent.tools.tool_path_contract import (  # noqa: PLC0415
        ACCESS_WRITE,
        MACHINE_LOCAL,
        call_paths,
    )

    if name == "shell_bash":
        if sandbox_outside.requested(name, args):
            return []  # the person is asked about exactly that command
        cwd = args.get("cwd")
        start = Path(cwd).expanduser() if isinstance(cwd, str) and cwd else base
        return list(placed_paths(str(args.get("command") or ""), start))
    return [
        base / Path(value).expanduser()
        for _arg, spec, value in call_paths(name, args)
        if spec.machine == MACHINE_LOCAL and spec.access == ACCESS_WRITE
        if isinstance(value, str) and value and "://" not in value
    ]


def _closed(named: list[Path], roots: tuple[Path, ...]) -> list[str]:
    found = [path for path in named if plugin_places.place_of(path, roots) is not None]
    return list(dict.fromkeys(str(path.resolve(strict=False)) for path in found))


def _inside(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(root.resolve(strict=False)) for root in roots)


def ask(
    app: Any,
    session_id: str,
    name: str,
    paths: list[str],
    person: Callable[[dict[str, Any]], GateDecision],
) -> GateDecision:
    """Whether this one call may write ``paths``.

    Args:
        app: The app.
        session_id: The conversation.
        name: The tool.
        paths: What :func:`written_places` gave.
        person: Asks the person with the card it is given.
    """

    from clio.settings import UnattendedTrust  # noqa: PLC0415
    from clio_agent.gact import unattended_trust  # noqa: PLC0415
    from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

    shown = ", ".join(Path(path).name for path in paths)
    question = f"Allow changing {shown}?"
    why = (
        "It is among CLIO's plugins, settings and records of what you trusted. CLIO changes a "
        "plugin only with a card that shows you the change; this call would write the file "
        "directly. A yes is for this call alone."
    )
    if is_unattended(app, session_id):
        about = unattended_trust.TrustQuestion(
            unattended_trust.TrustAbout.file, subject=", ".join(paths), question=question
        )
        alone = unattended_trust.answer_alone(app, session_id, about)
        if alone is UnattendedTrust.refuse:
            return GateDecision.deny(
                f"{plugin_places.REASON}: "
                + unattended_trust.refused_message(f"changing {', '.join(paths)}"),
                reason=unattended_trust.REASON_REFUSED,
            )
        if alone is UnattendedTrust.accept:
            return _opened(name, paths, GateDecision.allow())
    answer = person(
        {
            "kind": "native",
            "permission_title": f"Change {shown}",
            "summary": f"{question} {why}",
            "answers": ["allow", "deny"],
            "trust_question": True,
        }
    )
    if answer == "allow":
        return _opened(name, paths, answer)
    said = f" They said: {answer.message}" if answer.message else ""
    return GateDecision.deny(
        f"{plugin_places.REASON}: {', '.join(paths)} was not changed: the person did not allow "
        f"it. {_INSTEAD}{said}",
        reason=plugin_places.REASON,
        answers=answer.answers,
    )


def _opened(name: str, paths: list[str], decision: GateDecision) -> GateDecision:
    if name in _FILE_TOOLS:
        for path in paths:
            plugin_places.open_once(path)
    return decision
