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
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        module = sys.modules.get("clio_agent.lm.engines.lm_loop")
        if hasattr(module, "run_on_lm_loop"):
            break
        time.sleep(0.05)
    else:
        return
    code = module.run_on_lm_loop.__code__
    lines = Path(code.co_filename).read_text(encoding="utf-8").splitlines()
    check = next(i for i, line in enumerate(lines, 1) if "if not cancellation_requested():" in line)

    def hold(owner):
        (root / (owner + "-held")).touch()
        until = time.monotonic() + 65
        while not (root / (owner + "-resume")).exists():
            if time.monotonic() > until:
                (root / "expired").touch()
                break
            time.sleep(0.01)

    def observe(co, lineno):
        if co is not code or lineno != check or not (root / "delay").exists():
            return
        frame = sys._getframe(1)
        worker = threading.current_thread()
        if not worker.name.startswith("clio-session-"):
            return
        (root / "delay").unlink()
        cancelled = frame.f_locals["cancellation_requested"]
        (root / "before").write_text(f"{worker.name} cancelled={cancelled()}")
        frame.f_locals["loop"].call_soon_threadsafe(hold, "transport")
        hold("session")
        (root / "after").write_text(f"{worker.name} cancelled={cancelled()}")

        def exited():
            worker.join(15)
            if not worker.is_alive():
                (root / "exited").touch()

        threading.Thread(target=exited, daemon=True).start()

    monitor = sys.monitoring
    monitor.use_tool_id(3, "proof_worker_delay")
    monitor.register_callback(3, monitor.events.LINE, observe)
    monitor.set_local_events(3, code, monitor.events.LINE)
    (root / "installed").touch()


if os.environ.get("WORKER_PROOF") and "serve" in sys.argv:
    threading.Thread(
        target=install_delay, args=(Path(os.environ["WORKER_PROOF"]),), daemon=True
    ).start()
