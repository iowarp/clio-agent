"""The start-up banner: what a script's agent runs as, and who chose each value.

The connection line comes first, once per server however many agents use it
(:func:`print_server`); the rest is printed once per agent instance. All of it goes to
stderr.
"""

from __future__ import annotations

import sys
import threading
import weakref
from typing import TYPE_CHECKING

from clio import definition, run_settings
from clio.settings import SettingValue
from clio_agent.client.connection import print_connection

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.run_settings import Run
    from clio_agent.client.client import ClioClient
    from clio_agent.client.types import Session

_FROM = {"default": "the folder this script runs from"}
NOBODY_ASKED = (
    'nobody is asked: permissions are granted (deny rules apply), questions get "not available".'
)

_lock = threading.Lock()
#: The open clients whose server's line was printed.
_printed: weakref.WeakSet[ClioClient] = weakref.WeakSet()


def print_server(client: ClioClient) -> None:
    """Print how this script holds ``client``'s server, unless it said so already."""

    with _lock:
        url = client.options.base_url
        if any(not known.closed and known.options.base_url == url for known in _printed):
            return
        _printed.add(client)
    print_connection(client)


def composition(cls: type[Agent]) -> str:
    """What ``cls`` is made of: ``standard + ndp - browser``."""

    from clio.agent import Agent  # noqa: PLC0415 - it imports what runs an agent lazily

    if "__shipped__" in cls.__dict__:
        return "a shipped agent"
    parent = next((klass for klass in cls.__mro__ if "__shipped__" in klass.__dict__), None)
    base = parent.__name__.lower() if parent is not None else "core agent"
    inherited = (
        [str(row.ref) for row in parent.spec().plugins]
        if parent is not None and issubclass(parent, Agent)
        else [str(plugin) for plugin in Agent.plugins]
    )
    carried = [str(row.ref) for row in cls.spec().plugins]
    kept = {ref.partition("@")[0] for ref in carried}
    added = [ref for ref in carried if ref not in inherited]
    dropped = [ref for ref in inherited if ref.partition("@")[0] not in kept]
    text = base + (f" + {', '.join(added)}" if added else "")
    text += f" - {', '.join(dropped)}" if dropped else ""
    brought = definition.described(cls)
    return text + (f"; {', '.join(brought)} from the script" if brought else "")


def print_run(
    run: Run,
    agent_ref: str,
    model: SettingValue,
    workspace: SettingValue,
    *,
    earlier: Session | None = None,
) -> None:
    """Print the agent, model and workspace of ``run``, its settings' lines, and that
    nobody is asked.

    ``earlier`` is the session being continued, which keeps the agent it has.
    """

    made_of = composition(run.agent) if earlier is None else "the earlier session's agent"
    rows = [
        ("agent", f"{agent_ref}  ({made_of})", ""),
        ("model", str(model.value), model.source),
        ("workspace", str(workspace.value), _FROM.get(workspace.source, workspace.source)),
    ]
    for module, lines in run_settings.defining("banner"):
        unset = module.banner_values(run) if hasattr(module, "banner_values") else {}
        owned = {name: SettingValue(value, "server") for name, value in unset.items()}
        owned |= {name: run.settings[name] for name in module.SETTINGS if name in run.settings}
        rows += lines(owned)
    text = [f"clio: {label:<10} {value:<38} {source}".rstrip() for label, value, source in rows]
    if run_settings.fields("session_fields", run.settings).get("unattended", True):
        text.append(f"clio: {NOBODY_ASKED}")
    print("\n".join(text), file=sys.stderr, flush=True)


__all__ = ["NOBODY_ASKED", "composition", "print_run", "print_server"]
