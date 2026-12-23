"""``sandbox``: the write fence, and what a run's commands may write, see and reach.

Whether there is a fence is one value for a whole server, decided when it starts, so
``sandbox=False`` and ``sandbox=True`` are launch settings: the first runs on a server
started without it, the second asks for one that has it and stops where this machine cannot
enforce one. The parts of a :class:`~clio.sandbox.Sandbox` belong to the session.

``result.settings["sandbox"]`` is a dict: ``state`` (``"on (codex)"``, ``"off"``), ``write``,
``env`` (``None``: everything but credentials) and ``network``, which holds ``allow``
(``None``: the workspace's rules), ``enforced`` (whether this machine keeps a command from
going around the rules) and ``mechanism``. ``sources`` says who gave each part.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any

from clio.run_settings import Run, _session
from clio.sandbox import Sandbox
from clio.settings import SettingValue

_READ_TIMEOUT_S = 180.0
_WRITE, _ENV, _NETWORK = "sandbox.write", "sandbox.env", "sandbox.network"
SETTINGS = {"sandbox": "what commands may write, see and reach (Sandbox, or True or False)"}
FIXED = ("sandbox",)


@dataclass(frozen=True, repr=False)
class _Asked:
    """What the layers ask for, joined, and then what is in force."""

    fence: bool | None = None
    parts: Sandbox = Sandbox()
    #: What ``result.settings`` shows, once the server is known.
    state: dict[str, Any] | None = None

    def __repr__(self) -> str:
        """As the script wrote it, for a message about the launch setting."""

        return repr(self.parts if self.fence is None else self.fence)


class _Wanted:
    """What an agent asks for, compared with what an earlier session has."""

    def __init__(self, asked: _Asked) -> None:
        self.asked = asked

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, dict):
            return NotImplemented
        fence, parts = self.asked.fence, self.asked.parts
        folders = {os.path.realpath(os.path.expanduser(folder)) for folder in parts.write or ()}
        hosts = None if parts.network is None else [str(h) for h in parts.network.hosts]
        return (
            (fence is None or fence is str(other["state"]).startswith("on"))
            and folders <= set(other["write"])
            and (parts.env is None or list(parts.env) == other["env"])
            and (hosts is None or hosts == other["network"]["allow"])
        )

    __hash__ = None  # type: ignore[assignment]


def check(name: str, value: Any) -> _Asked:
    if isinstance(value, bool):
        return _Asked(fence=value)
    if isinstance(value, Sandbox):
        return _Asked(parts=value)
    if isinstance(value, _Asked):  # joined from several layers (:func:`combine`)
        return value
    raise TypeError(
        f"{name} is True, False, or Sandbox(write=[...], env=[...], network=...); got {value!r}"
    )


def combine(name: str, nearer: Any, farther: Any) -> _Asked:
    """Each part from the nearest layer that gives it."""

    near, far = check(name, nearer), check(name, farther)

    def part(own: Any, other: Any) -> Any:
        return other if own is None else own

    return _Asked(
        fence=part(near.fence, far.fence),
        parts=Sandbox(
            write=part(near.parts.write, far.parts.write),
            env=part(near.parts.env, far.parts.env),
            network=part(near.parts.network, far.parts.network),
        ),
    )


def launch_settings(given: dict[str, Any]) -> dict[str, Any]:
    from clio_agent.client.launch import SANDBOX_KEY  # noqa: PLC0415

    asked = given.get("sandbox")
    return {} if asked is None or asked.fence is None else {SANDBOX_KEY: asked.fence}


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    asked = given.get("sandbox")
    if asked is None:
        return {}
    parts = asked.parts
    settings: dict[str, Any] = {}
    if parts.write is not None:
        settings[_WRITE] = list(parts.write)
    if parts.env is not None:
        settings[_ENV] = list(parts.env)
    if parts.network is not None:
        settings[_NETWORK] = {"allow": [str(host) for host in parts.network.hosts]}
    return _session.block(settings)


def launched(run: Run, given: dict[str, Any]) -> None:
    """Put the sandbox's real state in the run's settings, whoever chose it.

    Raises:
        ServerSetupError: The run asks for the fence and this server has none.
    """

    from clio_agent.client.connection import ServerSetupError  # noqa: PLC0415

    asked = given.get("sandbox") or _Asked()
    # A server still busy with its own start can take a while over its first answers.
    row = run.client._request("GET", "/v1/system/sandbox", timeout=_READ_TIMEOUT_S).json()
    if asked.fence is True and not row.get("active"):
        raise ServerSetupError(
            f"{run.agent.__name__} asks for sandbox=True, and this server's commands run "
            f"without a write fence: {row.get('detail') or row.get('reason')}. Leave sandbox= "
            "out to run without one, or set the fence up (clio sandbox status says how)."
        )
    parts = asked.parts
    state = {
        "state": _state(row),
        "write": list(parts.write or ()),
        "env": None if parts.env is None else list(parts.env),
        "network": {
            "allow": None if parts.network is None else [str(h) for h in parts.network.hosts],
            **row["network"],
        },
    }
    row_given = run.settings.get("sandbox")
    who = row_given.source if row_given is not None and row_given.value is not None else "server"
    own = {
        "state": asked.fence,
        "write": parts.write,
        "env": parts.env,
        "network": parts.network,
    }
    state["sources"] = {name: "server" if value is None else who for name, value in own.items()}
    run.settings["sandbox"] = SettingValue(replace(asked, state=state), who)


def on_session(run: Run, given: dict[str, Any]) -> None:
    """Show the parts as the session has them: folders resolved, and an earlier session's own."""

    asked = given.get("sandbox")
    if asked is None or asked.state is None:
        return
    state = {**asked.state, "sources": dict(asked.state["sources"])}
    for part, key in (("write", _WRITE), ("env", _ENV), ("network", _NETWORK)):
        value = _session.effective(run, key)
        if part == "network":
            state[part] = {**state[part], "allow": None if value is None else value["allow"]}
        else:
            state[part] = value
    shown = SettingValue(replace(asked, state=state), run.settings["sandbox"].source)
    run.settings["sandbox"] = shown


def _state(row: dict[str, Any]) -> str:
    if row.get("active"):
        return f"on ({row.get('mechanism') or 'mechanism not reported'})"
    reason = str(row.get("reason") or "")
    return "off" if reason in ("", "disabled_by_config") else f"off ({reason})"


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("sandbox")
    if row is None or row.value is None or row.value.state is None:
        return []
    state = row.value.state
    who = state["sources"]
    lines = [("sandbox", state["state"], who["state"])]
    if state["write"]:
        lines.append(("may write", ", ".join(state["write"]), who["write"]))
    if state["env"] is not None:
        listed = ", ".join(state["env"])
        lines.append(("variables", f"the basic ones{', ' if listed else ''}{listed}", who["env"]))
    if state["network"]["allow"] is not None:
        hosts = ", ".join(state["network"]["allow"])
        lines.append(("network", f"{f'only {hosts}' if hosts else 'none'}", who["network"]))
        if not state["network"]["enforced"]:
            lines.append(("", _held_loosely(state["network"]["mechanism"]), ""))
    return lines


def _held_loosely(mechanism: str) -> str:
    """What the network list does on a machine that cannot hold a command to it."""

    if mechanism == "none":
        return "(CLIO's own tools keep to it; this machine does not hold commands to it)"
    return "(this machine does not enforce it: a program that ignores the proxy goes around it)"


def show(name: str, value: Any) -> Any:
    """What is in force; before the server said so, what is asked for."""

    if not isinstance(value, _Asked):
        return value
    return _Wanted(value) if value.state is None else value.state
