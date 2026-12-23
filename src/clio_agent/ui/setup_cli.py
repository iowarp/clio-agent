"""``clio-agent setup <script.py>``: give a script what it needs on this machine, once.

Imports the script without running it, finds the agents it defines, asks the CLIO server
they run on what is missing (:mod:`clio.setup_check`) and takes the person through each: a
key or a plugin's input is typed here, a sign-in is finished in a browser. What is given is
saved in the server's vault, and the script then runs with nobody there.

    clio-agent setup triage.py                # ask for what is missing
    clio-agent setup triage.py --check        # only list it; exit 1 when something is
    clio-agent setup triage.py --from-env     # take each from the environment (CI)
"""

from __future__ import annotations

import argparse
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from clio.agent import Agent

#: What the script's ``__name__`` is while it is imported: never ``__main__``.
_MODULE = "__clio_setup__"


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def import_agents(script: Path) -> list[tuple[Agent, dict[str, Any]]]:
    """The agents ``script`` defines, each with the settings of the run that stopped the
    import (``{}`` for one that was only defined).

    The script is run up to its first ``Agent.run``, which is not made: a script without an
    ``if __name__ == "__main__":`` line stops there.
    """

    from clio.agent import Agent  # noqa: PLC0415 - loaded for this command alone
    from clio.setup_check import ScriptRan, collecting  # noqa: PLC0415

    module = ModuleType(_MODULE)
    module.__file__ = str(script)
    sys.modules[_MODULE] = module  # a dataclass or a pickle in the script looks it up
    sys.path.insert(0, str(script.parent))
    argv, sys.argv = sys.argv, [str(script)]
    found: list[tuple[Agent, dict[str, Any]]] = []
    try:
        with collecting():
            exec(compile(script.read_bytes(), str(script), "exec"), module.__dict__)  # noqa: S102
    except ScriptRan as ran:
        settings = {key: value for key, value in ran.settings.items() if key != "title"}
        found.append((ran.agent, settings))
    finally:
        sys.argv = argv
    running = {type(agent) for agent, _settings in found}
    made = [value for value in vars(module).values() if isinstance(value, Agent)]
    found += [(agent, {}) for agent in made if type(agent) not in running]
    seen = {type(agent) for agent, _settings in found}
    for value in vars(module).values():
        if isinstance(value, type) and issubclass(value, Agent) and value.__module__ == _MODULE:
            if value not in seen:
                found.append((value(), {}))
    return found


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clio-agent setup",
        description="Give a script the keys, sign-ins and inputs it needs on this machine.",
    )
    parser.add_argument("script", type=Path, help="The Python script that defines the agents")
    parser.add_argument("--check", action="store_true", help="Only list what is missing")
    parser.add_argument(
        "--from-env",
        action="store_true",
        help="Take each answer from an environment variable instead of asking",
    )
    return parser


def run_setup_cli(arguments: Sequence[str]) -> int:
    """Run the command; the exit code: 0 ready, 1 something is still missing, 2 a mistake."""

    options = _parser().parse_args(list(arguments))
    script: Path = options.script.expanduser().resolve()
    if not script.is_file():
        _say(f"clio-agent setup: there is no file {options.script}")
        return 2
    try:
        agents = import_agents(script)
    except Exception:  # noqa: BLE001 - the script's own error, shown as Python shows it
        traceback.print_exc()
        _say(f"clio-agent setup: {options.script} could not be imported (above).")
        return 2
    if not agents:
        _say(
            f"clio-agent setup: {options.script} defines no agent. It needs a class such as "
            "class Triage(Standard), outside of any function."
        )
        return 2
    _say(f"clio-agent setup: checking what {options.script} needs on this machine.")
    from clio_agent.client.errors import ClioSDKError  # noqa: PLC0415

    try:
        left = _set_up(agents, ask=not options.check, from_env=options.from_env)
    except ClioSDKError as exc:
        _say(f"clio-agent setup: {exc}")
        return 2
    except KeyboardInterrupt:
        _say("\nclio-agent setup: stopped. What was already given is saved.")
        return 130
    if left:
        _say("Still missing:\n" + "\n".join(f"  - {item}" for item in left))
        return 1
    _say(f"Done. Run it:  python {options.script}")
    return 0


def _set_up(agents: list[tuple[Agent, dict[str, Any]]], *, ask: bool, from_env: bool) -> list[Any]:
    """Go through every agent; what is still missing at the end, each thing once."""

    from clio import setup_check  # noqa: PLC0415

    left: dict[tuple[str, str, str], Any] = {}
    for agent, settings in agents:
        quiet = {"banner": False, **settings}
        missing = setup_check.check(agent, **quiet)
        if missing and ask:
            for item in missing:
                _say(f"  {item.kind:<8} {item.name:<34} {item.lacks}")
            if not from_env and not (sys.stdin is not None and sys.stdin.isatty()):
                _say(
                    "There is no terminal to ask in. Run this in one, or give the answers in "
                    "the environment with --from-env:\n"
                    + "\n".join(f"  {i.variable}  ({i.name})" for i in missing if i.variable)
                )
            else:
                prompt = setup_check.from_environment if from_env else None
                missing = setup_check.setup(agent, on_prompt=prompt, **quiet)
        left |= {(item.kind, item.name, item.lacks): item for item in missing}
    return list(left.values())


__all__ = ["import_agents", "run_setup_cli"]
