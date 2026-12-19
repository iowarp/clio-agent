"""JARVIS ``Service`` package for deploying an ephemeral grant-backed CLIO agent."""

from __future__ import annotations

import json
import os
import posixpath
import re
import secrets
import shlex
import signal
import sys
import time
from pathlib import Path
from typing import Any

from jarvis_cd.core.pkg import Service  # type: ignore[import-not-found]
from jarvis_cd.shell import Exec, LocalExecInfo  # type: ignore[import-not-found]

SUPERVISOR = Path(__file__).resolve().parent / "supervisor.py"
READY_FILE = "clio-agent-ready.json"
STOP_FILE = "clio-agent-stop.json"
PID_FILE = "clio-agent-supervisor.pid"
LOG_FILE = "clio-agent.log"
DESCRIPTOR_FILE = "dataset-descriptor.json"
AUTHORIZATION_FILE = "service-authorization.token"
STOP_GRACE_SECONDS = 15


class ClioAgent(Service):
    """Run an ephemeral, tmpfs-isolated CLIO GACT server backed by a relay grant."""

    def _init(self) -> None:
        self._clio_service_exec: Any = None

    def _configure_menu(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "port",
                "msg": "Loopback TCP port for GACT (0 picks a free port)",
                "type": int,
                "default": 0,
            },
            {
                "name": "clio_python",
                "msg": "Absolute path to the Python interpreter with clio-agent installed",
                "type": str,
                "default": "",
            },
            {
                "name": "grant_bundle",
                "msg": "Optional path to a staged 0600 tmpfs grant bundle JSON",
                "type": str,
                "default": "",
            },
            {
                "name": "bootstrap_token",
                "msg": "Single-use bootstrap token claimed over issuer_socket (preferred, zero disk staging)",
                "type": str,
                "default": "",
            },
            {
                "name": "issuer_socket",
                "msg": "Path to the clio-relay clio.issuer.v1 Unix socket on the issuer host",
                "type": str,
                "default": "",
            },
            {
                "name": "issuer_host",
                "msg": "Hostname running the clio-relay issuer socket (e.g. login node)",
                "type": str,
                "default": "",
            },
            {
                "name": "workspace_dir",
                "msg": "Working directory for the remote CLIO agent session",
                "type": str,
                "default": "",
            },
            {
                "name": "state_dir",
                "msg": "Directory for non-secret supervisor ready/stop records and logs",
                "type": str,
                "default": "",
            },
            {
                "name": "start_timeout",
                "msg": "Seconds to wait for /v1/health before failing startup",
                "type": int,
                "default": 300,
            },
            {
                "name": "max_lifetime",
                "msg": "Optional maximum lifetime in seconds before clean self-stop",
                "type": int,
                "default": 1800,
            },
            {
                "name": "walltime",
                "msg": "Requested scheduler walltime in seconds",
                "type": int,
                "default": 1800,
            },
            {
                "name": "queue",
                "msg": "Optional scheduler queue/partition name",
                "type": str,
                "default": "",
            },
        ]

    def _configure(self, **kwargs: Any) -> None:
        if not self.config.get("state_dir"):
            self.config["state_dir"] = str(Path(self.shared_dir) / "clio_agent")
        if not self.config.get("clio_python"):
            self.config["clio_python"] = sys.executable

    def _state(self, filename: str) -> Path:
        return Path(self.config["state_dir"]) / filename

    def _read_json(self, filename: str) -> dict[str, Any] | None:
        path = self._state(filename)
        if not path.is_file():
            return None
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return loaded if isinstance(loaded, dict) else None

    def _runtime_path(self) -> str:
        return str(
            self.mod_env.get("JARVIS_SERVICE_RUNTIME_PATH")
            or self.env.get("JARVIS_SERVICE_RUNTIME_PATH")
            or ""
        )

    def _runtime_arguments(self, state_dir: Path) -> list[str]:
        if not (self._runtime_path() and self.mod_env.get("JARVIS_EXECUTION_ID")):
            return []
        from jarvis_cd.service_runtime import (  # type: ignore[import-not-found]  # noqa: PLC0415
            DatasetDescriptor,
            DatasetMember,
            ServiceRuntimeReporter,
            calculate_dataset_fingerprint,
        )

        workspace = str(self.config.get("workspace_dir") or "").strip()
        location = posixpath.normpath(workspace or Path(state_dir).resolve().as_posix())
        dataset_id = (
            re.sub(r"[^A-Za-z0-9._:-]", "-", f"{self.pkg_id}.clio-agent").lstrip("._:-")[:256]
            or "clio-agent.service"
        )
        members = (DatasetMember(index=0, location=location),)
        descriptor = DatasetDescriptor(
            dataset_id=dataset_id,
            kind="clio-agent",
            format="gact-http",
            members=members,
            fingerprint=calculate_dataset_fingerprint(
                dataset_id=dataset_id,
                kind="clio-agent",
                format="gact-http",
                members=members,
            ),
        )
        descriptor_path = state_dir / DESCRIPTOR_FILE
        descriptor_path.write_text(descriptor.to_json() + "\n", encoding="utf-8")
        token_path = state_dir / AUTHORIZATION_FILE
        token_path.unlink(missing_ok=True)
        fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as stream:
            stream.write(secrets.token_hex(32) + "\n")
        return [
            "--descriptor",
            str(descriptor_path),
            "--service-instance-id",
            ServiceRuntimeReporter.new_service_instance_id(),
            "--authorization-file",
            str(token_path),
        ]

    def start(self) -> None:
        state_dir = Path(self.config["state_dir"])
        state_dir.mkdir(parents=True, exist_ok=True)
        for name in (READY_FILE, STOP_FILE):
            self._state(name).unlink(missing_ok=True)
        argv = [
            sys.executable,
            "-u",
            str(SUPERVISOR),
            "--state-dir",
            str(state_dir),
            "--clio-python",
            str(self.config["clio_python"]),
            "--port",
            str(int(self.config.get("port") or 0)),
            "--grant-bundle",
            str(self.config.get("grant_bundle") or ""),
            "--bootstrap-token",
            str(self.config.get("bootstrap_token") or ""),
            "--issuer-socket",
            str(self.config.get("issuer_socket") or ""),
            "--issuer-host",
            str(self.config.get("issuer_host") or ""),
            "--workspace-dir",
            str(self.config.get("workspace_dir") or ""),
            "--start-timeout",
            str(int(self.config.get("start_timeout") or 300)),
            "--grace",
            str(STOP_GRACE_SECONDS),
        ]
        if self.config.get("max_lifetime"):
            argv += ["--max-lifetime", str(int(self.config["max_lifetime"]))]
        argv += self._runtime_arguments(state_dir)
        # JARVIS runs Service.start() in a background thread and keeps the
        # allocation alive for as long as start() blocks, detecting readiness
        # from ServiceLifecycle.READY written by supervisor.py.
        self._clio_service_exec = Exec(
            shlex.join(argv),
            LocalExecInfo(
                env=dict(self.mod_env or {}),
                cwd=str(state_dir),
                exec_async=False,
                hide_output=False,
                line_callback=self.runtime_line_callback(),
            ),
        )
        self._clio_service_exec.run()
        stop = self._read_json(STOP_FILE)
        ready = self._read_json(READY_FILE)
        if not ready and stop:
            cause = stop.get("cause") or {}
            raise RuntimeError(
                f"clio_agent failed to start: {cause.get('code', 'start_failed')}: "
                f"{cause.get('message', 'supervisor exited')}"
            )

    def stop(self) -> None:
        pid_path = self._state(PID_FILE)
        if not pid_path.is_file():
            return
        try:
            pid = int(pid_path.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            return
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + STOP_GRACE_SECONDS
        while time.monotonic() < deadline:
            if self._read_json(STOP_FILE):
                return
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.2)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def status(self) -> bool:
        pid_path = self._state(PID_FILE)
        if not pid_path.is_file():
            return False
        try:
            pid = int(pid_path.read_text(encoding="ascii").strip())
            os.kill(pid, 0)
        except (OSError, ValueError):
            return False
        return True

    def kill(self) -> None:
        self.stop()

    def clean(self) -> None:
        for name in (READY_FILE, STOP_FILE, PID_FILE, LOG_FILE):
            self._state(name).unlink(missing_ok=True)
