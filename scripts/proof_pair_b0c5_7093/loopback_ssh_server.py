"""Disposable user-space loopback OpenSSH-compatible server for #1437 Desktop proof.

Binds strictly to 127.0.0.1 on an ephemeral port with an in-memory Ed25519 host key.
No OS accounts, no Windows sshd service, no global machine settings, no command execution.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

import asyncssh

READY_MARKER = "__CLIO_SSH_READY__"


class EventRecorder:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text("", encoding="utf-8")

    def emit(self, kind: str, **payload: Any) -> None:
        record = {"event": kind, **payload}
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")


class SyntheticSshServer(asyncssh.SSHServer):
    def __init__(
        self,
        recorder: EventRecorder,
        pass_token: str,
        mfa_step1: str,
        mfa_step2: str,
    ) -> None:
        self._recorder = recorder
        self._pass_token = pass_token
        self._mfa_step1 = mfa_step1
        self._mfa_step2 = mfa_step2
        self._conn: asyncssh.SSHServerConnection | None = None
        self._username: str = ""
        self._mfa_stage: int = 0

    def connection_made(self, conn: asyncssh.SSHServerConnection) -> None:
        self._conn = conn
        self._recorder.emit("connection_made")

    def begin_auth(self, username: str) -> bool:
        self._username = username
        self._mfa_stage = 0
        self._recorder.emit("begin_auth", username=username)
        return True

    def password_auth_supported(self) -> bool:
        return self._username in ("synth-pass", "synth-fail")

    def validate_password(self, username: str, password: str) -> bool:
        accepted = username == "synth-pass" and password == self._pass_token
        self._recorder.emit(
            "auth_attempt",
            username=username,
            method="password",
            accepted=accepted,
        )
        if not accepted and self._conn is not None:
            # Disconnect after the first bad attempt so OpenSSH surfaces a single deterministic failure.
            self._conn.disconnect(
                asyncssh.DISC_NO_MORE_AUTH_METHODS_AVAILABLE,
                "Permission denied (synthetic test credential rejected).",
            )
        return accepted

    def kbdint_auth_supported(self) -> bool:
        return self._username == "synth-mfa"

    def get_kbdint_challenge(self, username: str, lang: str, submethods: str):
        self._mfa_stage = 1
        self._recorder.emit("kbdint_challenge", username=username, step=1)
        return ("Synthetic verification", "", "en-US", [("Synthetic step-1 code: ", False)])

    def validate_kbdint_response(self, username: str, responses: list[str]):
        answer = responses[0] if responses else ""
        if self._mfa_stage == 1:
            ok = answer == self._mfa_step1
            self._recorder.emit(
                "auth_attempt",
                username=username,
                method="keyboard_interactive",
                step=1,
                accepted=ok,
            )
            if not ok:
                if self._conn is not None:
                    self._conn.disconnect(
                        asyncssh.DISC_NO_MORE_AUTH_METHODS_AVAILABLE,
                        "Permission denied (synthetic MFA step-1 rejected).",
                    )
                return False
            self._mfa_stage = 2
            self._recorder.emit("kbdint_challenge", username=username, step=2)
            return ("Synthetic verification", "", "en-US", [("Synthetic step-2 OTP: ", False)])

        ok = self._mfa_stage == 2 and answer == self._mfa_step2
        self._recorder.emit(
            "auth_attempt",
            username=username,
            method="keyboard_interactive",
            step=2,
            accepted=ok,
        )
        if not ok and self._conn is not None:
            self._conn.disconnect(
                asyncssh.DISC_NO_MORE_AUTH_METHODS_AVAILABLE,
                "Permission denied (synthetic MFA step-2 rejected).",
            )
        return ok

    def connection_requested(
        self, dest_host: str, dest_port: int, orig_host: str, orig_port: int
    ) -> bool:
        self._recorder.emit(
            "forward_request",
            kind="direct-tcpip",
            username=self._username,
            dest_host=dest_host,
            dest_port=dest_port,
        )
        return False

    def server_requested(self, listen_host: str, listen_port: int) -> bool:
        self._recorder.emit(
            "forward_request",
            kind="tcpip-forward",
            username=self._username,
            listen_host=listen_host,
            listen_port=listen_port,
        )
        return False


async def handle_process(
    recorder: EventRecorder, process: asyncssh.SSHServerProcess[str]
) -> None:
    username = process.get_extra_info("username") or ""
    command = process.command or ""
    recorder.emit(
        "exec_request",
        username=username,
        contains_ready_marker=READY_MARKER in command,
        command_len=len(command),
    )
    # Emit only the readiness marker expected by ssh_transport.rs; never execute anything.
    process.stdout.write(f"{READY_MARKER}\r\n")
    await process.stdout.drain()

    # Hold the channel open until the client closes it, auditing whether any deploy commands arrive.
    try:
        while True:
            chunk = await process.stdin.read(4096)
            if not chunk:
                break
            recorder.emit(
                "stdin_after_ready",
                username=username,
                length=len(chunk),
                has_clio_begin="__CLIO_BEGIN_" in chunk,
            )
    except (asyncssh.BreakReceived, asyncssh.TerminalSizeChanged, EOFError):
        pass
    finally:
        process.exit(0)


async def run_server(args: argparse.Namespace) -> None:
    recorder = EventRecorder(args.events_file)
    host_key = asyncssh.generate_private_key("ssh-ed25519")

    server = await asyncssh.create_server(
        lambda: SyntheticSshServer(
            recorder=recorder,
            pass_token=args.pass_token,
            mfa_step1=args.mfa_step1,
            mfa_step2=args.mfa_step2,
        ),
        host="127.0.0.1",
        port=0,
        server_host_keys=[host_key],
        process_factory=lambda proc: handle_process(recorder, proc),
        encoding="utf-8",
    )

    sockets = server.sockets
    if not sockets:
        raise RuntimeError("Loopback SSH server did not bind any socket")
    port = int(sockets[0].getsockname()[1])

    ready_payload = {
        "host": "127.0.0.1",
        "port": port,
        "pid": os.getpid(),
    }
    args.ready_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_ready = args.ready_file.with_suffix(".tmp")
    tmp_ready.write_text(json.dumps(ready_payload, indent=2), encoding="utf-8")
    tmp_ready.replace(args.ready_file)
    recorder.emit("server_ready", host="127.0.0.1", port=port)

    stop_event = asyncio.Event()

    def _stop(*_ignored: object) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    try:
        await stop_event.wait()
    finally:
        server.close()
        await server.wait_closed()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready-file", type=Path, required=True)
    parser.add_argument("--events-file", type=Path, required=True)
    parser.add_argument("--pass-token", default="synth-test-pass-ok")
    parser.add_argument("--mfa-step1", default="synth-mfa-1")
    parser.add_argument("--mfa-step2", default="synth-mfa-2")
    args = parser.parse_args()
    asyncio.run(run_server(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
