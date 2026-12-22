"""The host port each fenced server's loopback port was published on, kept across CLIO restarts.

:class:`~clio_agent.runtime.fence_loopback.LoopbackPublisher` lives in one CLIO process. An
address it gave out (``127.0.0.1:<host port>``) is held well past that process: a connector
value, a ParaView scene's saved manifest, a view's saved opening call, the agent's own
notes. A service that outlives CLIO, such as relay's detached pvserver forward, is still
listening on the same in-fence port when CLIO starts again. So the host port is recorded
per server (:func:`~clio_agent.runtime.fence_ownership.server_identity`) and in-fence port,
and the next process publishes that port on it again when it is free. The record of a port
whose publication was released (its listener closed for good) is dropped.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from clio_agent.platform_paths import atomic_write_text

logger = logging.getLogger(__name__)

FILE_NAME = "fence-loopback-ports.json"


def default_path() -> Path:
    """Where this CLIO home records its published host ports."""

    from clio_agent import paths  # noqa: PLC0415

    return paths.user_state_dir() / FILE_NAME


class HostPorts:
    """``{server identity: {in-fence port: host port}}``, saved on every change."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._ports: dict[str, dict[int, int]] = self._load()

    def _load(self) -> dict[str, dict[int, int]]:
        if self.path is None or not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("fence loopback ports unreadable path=%s error=%r", self.path, exc)
            return {}
        found: dict[str, dict[int, int]] = {}
        for row in raw.get("ports", []) if isinstance(raw, dict) else []:
            if not isinstance(row, dict):
                continue
            identity, port, host = row.get("server"), row.get("port"), row.get("host_port")
            if isinstance(identity, str) and isinstance(port, int) and isinstance(host, int):
                found.setdefault(identity, {})[port] = host
        return found

    def _save(self) -> None:
        if self.path is None:
            return
        rows = [
            {"server": identity, "port": port, "host_port": host}
            for identity, ports in sorted(self._ports.items())
            for port, host in sorted(ports.items())
        ]
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.path, json.dumps({"ports": rows}, indent=1), file_mode=0o600)
        except OSError as exc:
            logger.warning("fence loopback ports not saved path=%s error=%r", self.path, exc)

    def get(self, identity: str, port: int) -> int:
        """The host port ``identity``'s ``port`` was last published on (0: none)."""

        with self._lock:
            return self._ports.get(identity, {}).get(port, 0)

    def ports(self, identity: str) -> dict[int, int]:
        """Every recorded ``{in-fence port: host port}`` of ``identity``."""

        with self._lock:
            return dict(self._ports.get(identity, {}))

    def put(self, identity: str, port: int, host_port: int) -> None:
        with self._lock:
            held = self._ports.setdefault(identity, {})
            if held.get(port) == host_port:
                return
            held[port] = host_port
            self._save()

    def drop(self, identity: str, port: int, host_port: int) -> None:
        """Forget ``identity``'s ``port`` if it is still recorded on ``host_port``."""

        with self._lock:
            held = self._ports.get(identity, {})
            if held.get(port) != host_port:
                return
            del held[port]
            if not held:
                self._ports.pop(identity, None)
            self._save()
