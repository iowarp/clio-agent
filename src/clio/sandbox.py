"""The sandbox of a run: folders its commands may write, variables they see, hosts it reaches.

::

    class Builder(StandardAgent):
        "Builds and tests the project."

        sandbox = Sandbox(
            write=["~/.cache/uv"],
            env=["CARGO_HOME", "CI"],
            network=Network(allow=["pypi.org", "files.pythonhosted.org"]),
        )

``sandbox`` is a setting (:mod:`clio.run_settings.sandbox`): a class, an instance or a run
gives it, and it lasts for one session and its subagents. ``sandbox=False`` runs without
the write fence, on a server the script starts.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Host:
    """A host the run may reach.

    Args:
        name: Its name or address, without ``https://``. ``*.example.org`` is every host
            below ``example.org``, and not that one.
        port: Only this port. Default: any.
    """

    name: str
    port: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip() or "/" in self.name:
            raise ValueError(f"Host takes a host's name, such as 'pypi.org'; got {self.name!r}")
        if self.port is None:
            return
        if isinstance(self.port, bool) or not isinstance(self.port, int):
            raise TypeError(f"Host port takes a number; got {self.port!r}")
        if not 0 < self.port < 65536:
            raise ValueError(f"Host port is from 1 to 65535; got {self.port}")

    def __str__(self) -> str:
        if self.port is None:
            return self.name
        # An IPv6 address needs brackets in front of a port.
        name = f"[{self.name}]" if ":" in self.name else self.name
        return f"{name}:{self.port}"


@dataclass(frozen=True, init=False)
class Network:
    """The hosts a run may reach, and no others::

        Network(allow=["pypi.org", Host("github.com", port=22)])
        Network.allow("pypi.org")      # the same, shorter
        Network.none()                 # no host at all

    A host outside the list is refused at once; the agent reads ``egress_not_allowed``.
    The model is always reachable: the server calls it, not the run.

    Args:
        allow: Hosts, by name or as :class:`Host`.

    Raises:
        TypeError: ``allow`` is not a list of hosts.
        ValueError: An entry is a URL or no host.
    """

    hosts: tuple[Host, ...]

    def __init__(self, *, allow: Iterable[Host | str]) -> None:
        if isinstance(allow, str | Host) or not isinstance(allow, Iterable):
            raise TypeError(f"Network(allow=...) takes a list of hosts; got {allow!r}")
        hosts = tuple(dict.fromkeys(_host(entry) for entry in allow))
        object.__setattr__(self, "hosts", hosts)

    @classmethod
    def allow(cls, *hosts: Host | str) -> Network:
        """Only ``hosts``."""

        if not hosts:
            raise ValueError("Network.allow() takes at least one host; for none, Network.none()")
        return cls(allow=hosts)

    @classmethod
    def none(cls) -> Network:
        """No host at all."""

        return cls(allow=())

    def __str__(self) -> str:
        return "only " + ", ".join(map(str, self.hosts)) if self.hosts else "none"


def _host(entry: Any) -> Host:
    if isinstance(entry, Host):
        return entry
    if not isinstance(entry, str):
        raise TypeError(f"a host is its name or a Host(...); got {entry!r}")
    name, colon, port = entry.rpartition(":")
    if colon and port.isdecimal() and (":" not in name or name.endswith("]")):
        return Host(name.strip("[]"), port=int(port))
    return Host(entry)


@dataclass(frozen=True, init=False)
class Sandbox:
    """What a run's commands may write, see and reach.

    What is left out stays as the server has it, and as a class gives it when an instance
    or a run gives only other parts.

    Args:
        write: Folders to write besides the workspace, as full paths or from ``~``, on the
            server's machine. They hold for shell commands, the scripts the agent writes
            and the file tools, and are created when they do not exist.
        env: The variables of the server's environment its commands and scripts see, by
            name or pattern (``"SLURM_*"``), besides the basic ones such as ``PATH`` and
            ``HOME``. Without it they see all but CLIO's own credentials and the model
            providers' keys. These are names: a value is never sent.
        network: The hosts the run may reach (:class:`Network`).

    Raises:
        TypeError: A part is of the wrong kind.
        ValueError: A folder is relative.
    """

    write: tuple[str, ...] | None
    env: tuple[str, ...] | None
    network: Network | None

    def __init__(
        self,
        *,
        write: Iterable[str | os.PathLike[str]] | None = None,
        env: Iterable[str] | None = None,
        network: Network | None = None,
    ) -> None:
        if network is not None and not isinstance(network, Network):
            raise TypeError(
                "Sandbox(network=...) takes Network(allow=[...]) or Network.none(); "
                f"got {network!r}"
            )
        folders = None if write is None else tuple(map(_folder, _listed("write", write)))
        names = None if env is None else tuple(map(_variable, _listed("env", env)))
        object.__setattr__(self, "write", folders)
        object.__setattr__(self, "env", names)
        object.__setattr__(self, "network", network)


def _listed(part: str, value: Any) -> Iterable[Any]:
    if isinstance(value, str | os.PathLike | dict) or not isinstance(value, Iterable):
        raise TypeError(f"Sandbox({part}=...) takes a list; got {value!r}")
    return value


def _folder(value: Any) -> str:
    if not isinstance(value, str | os.PathLike):
        raise TypeError(f"Sandbox(write=...): a folder is a path; got {value!r}")
    text = os.fspath(value)
    if not isinstance(text, str) or not (text.startswith("~") or Path(text).is_absolute()):
        raise ValueError(
            f"Sandbox(write=...): {text!r} is relative. Give the full path, or one from ~, as "
            "the server's machine has it"
        )
    return text


def _variable(value: Any) -> str:
    if not isinstance(value, str) or not value or "=" in value:
        raise ValueError(
            f"Sandbox(env=...) takes the names of variables, such as 'CI'; got {value!r}. Their "
            "values come from the environment the server was started with"
        )
    return value


__all__ = ["Host", "Network", "Sandbox"]
