"""Where the person's relay Compute sites are, for the shipped network rule that lets relay in.

clio-relay holds its own ssh connections to the sites the person added on its Compute page
(``sites.yaml`` in the plugin's data folder). Under the sandbox those connections leave
through CLIO's chokepoint, which asks before reaching a private, link-local or loopback
address, as a lab or campus login host usually is. The shipped rule
``relay-sites`` allows them with the special host subject :data:`RELAY_SITES`, which
matches the host and port of every site the person added and of the jump hosts in between,
as their own ``ssh -G <profile>`` reports them (relay reads the same answer to dial). Any
other host still asks. The rule is an ordinary, editable permission policy.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

#: The domain-rule host subject naming every site the person added to relay.
RELAY_SITES = ":relay_sites"
RELAY_PLUGIN = "clio-relay"
#: How long a resolved answer stands while the files it came from are unchanged.
_TTL_S = 60.0
_SSH_G_TIMEOUT_S = 5.0
#: Jump hosts of jump hosts are followed this deep.
_JUMP_DEPTH = 3

_lock = threading.Lock()
_cache: tuple[tuple[Any, ...], float, frozenset[tuple[str, int]]] | None = None


def sites_file() -> Path:
    """relay's ``sites.yaml`` (``CLIO_RELAY_CONFIG_DIR`` is ``${PLUGIN_DATA}/config``)."""

    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415

    return plugin_store_root() / "data" / RELAY_PLUGIN / "config" / "sites.yaml"


def _ssh_destinations(path: Path) -> list[tuple[str, str | None, str]]:
    """``(ssh_profile, ssh_config, ssh_command)`` of every way in that ``sites.yaml`` names."""

    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return []
    found: list[tuple[str, str | None, str]] = []
    for entry in loaded if isinstance(loaded, list) else ():
        if not isinstance(entry, Mapping):
            continue
        alternatives = entry.get("alternatives")
        configs = [entry.get("config")]
        if isinstance(alternatives, Mapping):
            configs.extend(alternatives.values())
        for config in configs:
            if not isinstance(config, Mapping):
                continue
            profile = config.get("ssh_profile")
            if isinstance(profile, str) and profile.strip():
                config_file = config.get("ssh_config")
                command = config.get("ssh_command")
                found.append(
                    (
                        profile.strip(),
                        config_file if isinstance(config_file, str) and config_file else None,
                        command if isinstance(command, str) and command else "ssh",
                    )
                )
    return found


def _split_jump(spec: str) -> tuple[str, int | None]:
    """``[user@]host[:port]`` or ``ssh://[user@]host[:port]`` → ``(destination, port)``."""

    text = spec.strip().removeprefix("ssh://")
    head, sep, tail = text.rpartition(":")
    if sep and tail.isdigit() and "]" not in tail:
        return head, int(tail)
    return text, None


def _bare_host(destination: str) -> str:
    return destination.rpartition("@")[2].strip("[]")


def _ssh_g(
    program: str, destination: str, port: int | None, config_file: str | None
) -> dict[str, str]:
    args = [program, "-G"]
    if config_file:
        args += ["-F", os.path.expanduser(config_file)]
    if port is not None:
        args += ["-p", str(port)]
    args.append(destination)
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=_SSH_G_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("relay sites: ssh -G %s failed error=%r", destination, exc)
        return {}
    if completed.returncode != 0:
        return {}
    values: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        key, _sep, value = line.strip().partition(" ")
        values.setdefault(key.lower(), value.strip())
    return values


def _endpoints(
    destination: str,
    port: int | None,
    config_file: str | None,
    command: str,
    depth: int = 0,
) -> set[tuple[str, int]]:
    """The host and port ``destination`` is dialled at, and those of its jump hosts."""

    program = shutil.which(command) or shutil.which("ssh")
    values = _ssh_g(program, destination, port, config_file) if program else {}
    host = (values.get("hostname") or _bare_host(destination)).strip("[]").lower()
    try:
        resolved_port = int(values.get("port") or port or 22)
    except ValueError:
        resolved_port = port or 22
    found = {(host, resolved_port)} if host else set()
    jumps = values.get("proxyjump", "")
    if depth < _JUMP_DEPTH and jumps and jumps.lower() != "none":
        for jump in jumps.split(","):
            jump_destination, jump_port = _split_jump(jump)
            if jump_destination:
                found |= _endpoints(jump_destination, jump_port, config_file, command, depth + 1)
    return found


def _stamp(paths: Iterable[Path]) -> tuple[Any, ...]:
    stamp: list[Any] = []
    for path in paths:
        try:
            status = path.stat()
            stamp.append((str(path), status.st_mtime_ns, status.st_size))
        except OSError:
            stamp.append((str(path), None, None))
    return tuple(stamp)


def site_endpoints() -> frozenset[tuple[str, int]]:
    """Every ``(host, port)`` relay dials for the sites the person added (cached)."""

    global _cache
    path = sites_file()
    stamp = _stamp([path, Path.home() / ".ssh" / "config"])
    now = time.monotonic()
    with _lock:
        if _cache is not None and _cache[0] == stamp and now - _cache[1] < _TTL_S:
            return _cache[2]
        found: set[tuple[str, int]] = set()
        for profile, config_file, command in _ssh_destinations(path):
            destination, port = _split_jump(profile)
            found |= _endpoints(destination, port, config_file, command)
        result = frozenset(found)
        _cache = (stamp, now, result)
        return result


def reaches_site(host: str, port: int) -> bool:
    """Whether ``host:port`` is where relay reaches one of the person's sites."""

    name = host.strip().strip("[]").lower()
    return bool(name) and (name, int(port)) in site_endpoints()


__all__ = ["RELAY_SITES", "reaches_site", "site_endpoints", "sites_file"]
