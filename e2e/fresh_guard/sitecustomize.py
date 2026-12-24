"""Proof-only guard: forbid remote DNS and TCP connections from the Python service."""

import ipaddress
import socket
import sys


def local(event, args):
    if event not in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname"}:
        return
    address = args[1] if event == "socket.connect" else args[0]
    host = address[0] if isinstance(address, tuple) else address
    if host in (None, "", "localhost", "0.0.0.0", "::", socket.gethostname()):
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise OSError("Offline hosted proof: nonlocal address refused")


sys.addaudithook(local)

import os
import threading
import time
from pathlib import Path


def install_delay(root):
    # Pause only the real worker waiting on a live model stream. Neither watchdog,
    # timers, cancellation state, stream handling nor production code is replaced.
    from concurrent.futures import Future

    result = Future.result

    def hold(owner):
        (root / (owner + "-held")).touch()
        until = time.monotonic() + 65
        while not (root / (owner + "-resume")).exists():
            if time.monotonic() > until:
                (root / "expired").touch()
                break
            time.sleep(0.01)

    def observe(self, timeout=None):
        frame = sys._getframe(1)
        if frame.f_code.co_name != "run_on_lm_loop" or not (root / "delay").exists():
            return result(self, timeout)
        from clio_agent.gact import context

        sid = context.active_session_id()
        token = context.active_app().state.turn_runner.cancellation(sid)
        worker = next(t for t in threading.enumerate() if t.name == "clio-session-" + sid)
        print(
            "PROOF_WORKER",
            threading.current_thread().name,
            worker.name,
            frame.f_code.co_filename,
            flush=True,
        )
        (root / "delay").unlink()
        cancelled = frame.f_locals["cancellation_requested"]

        def evidence():
            return f"{worker.name} token={token.is_set()} alive={worker.is_alive()} cancelled={cancelled()}"

        (root / "before").write_text(evidence())
        frame.f_locals["loop"].call_soon_threadsafe(hold, "transport")
        hold("session")
        (root / "after").write_text(evidence())

        def exited():
            worker.join(15)
            if not worker.is_alive():
                (root / "exited").touch()

        threading.Thread(target=exited, daemon=True).start()
        return result(self, timeout)

    Future.result = observe
    (root / "installed").touch()
    until = time.monotonic() + 240
    while (
        not (root / "delay").exists()
        and not (root / "session-held").exists()
        and time.monotonic() < until
    ):
        time.sleep(0.1)
    time.sleep(1)
    threads = {t.ident: t.name for t in threading.enumerate()}
    for tid, frame in sys._current_frames().items():
        stack = []
        while frame is not None:
            stack.append(Path(frame.f_code.co_filename).name + ":" + frame.f_code.co_name)
            frame = frame.f_back
        if threads.get(tid, "").startswith(("clio-session-", "clio-lm-loop")) or any(
            "run_on_lm_loop" in s for s in stack
        ):
            print("PROOF_STACK", threads.get(tid), stack[:24], flush=True)


if os.environ.get("WORKER_PROOF") and "serve" in sys.argv:
    threading.Thread(
        target=install_delay, args=(Path(os.environ["WORKER_PROOF"]),), daemon=True
    ).start()
