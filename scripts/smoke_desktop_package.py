"""Boot an installed Linux/Windows Desktop and its actual packaged backend.

The installer/extractor must run first. No development server or replacement
runtime is supplied: Desktop owns runtime extraction, launch and authentication.
It checks startup and a first chat answered by the scripted model
(``smoke_first_chat.py``) and, with ``--offline``, an HDF5 file opened without a network,
not visual rendering or an updater installation.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import time
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_first_chat import ScriptedModel, first_chat, no_network, open_hdf5  # noqa: E402


def private_core_port() -> int:
    """Reuse the build smoke's five-port reservation for this private daemon."""
    path = Path(__file__).resolve().parents[1] / "install/arc_smoke.py"
    spec = importlib.util.spec_from_file_location("clio_package_arc_smoke", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("The package ARC port probe is missing")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return int(module._free_core_port_block())


def healthy_arc(health: dict[str, Any]) -> bool:
    """Require an attached core and live ARC, rather than only an answering API."""
    rows = {row["name"]: row for row in health.get("integrations", [])}
    for name in ("clio_core_attach", "arc"):
        row = rows.get(name)
        if row is None:
            return False
        if row.get("required") and row["status"] != "ready":
            raise ValueError(f"Packaged {name} failed: {row.get('reason')}: {row.get('detail')}")
        if row["status"] != "ready":
            return False
    return True


def slow_boot_steps(health: dict[str, Any]) -> dict[str, float]:
    """The server's startup steps of a second or more, so a slow launch says where it went."""
    steps = (health.get("boot") or {}).get("steps") or []
    return {step["name"]: step["seconds"] for step in steps if step["seconds"] >= 1}


def backend_connection(process: psutil.Process) -> tuple[str, str] | None:
    """Read only the launched descendant's endpoint and transient auth credential."""
    try:
        args = process.cmdline()
        if "clio_agent.gact" not in args or "--port" not in args:
            return None
        port = int(args[args.index("--port") + 1])
        token = process.environ().get("CLIO_AUTH_TOKEN", "")
    except psutil.AccessDenied:
        # A short-lived helper macOS will not let us read (seen mid-exec); not the backend.
        return None
    if not token or not 0 < port < 65536:
        return None
    return f"http://127.0.0.1:{port}", token


def stop_owned(process: psutil.Process, observed: list[psutil.Process]) -> None:
    """Stop the launched Desktop and its current descendants, never host-wide services."""
    try:
        children = process.children(recursive=True)
    except psutil.NoSuchProcess:
        children = []
    owned = list({item.pid: item for item in [process, *reversed(children), *observed]}.values())
    for child in owned:
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            continue
    alive = wait_owned(owned, timeout=10)
    for child in alive:
        try:
            child.kill()
        except psutil.NoSuchProcess:
            continue
    alive = wait_owned(alive, timeout=5)
    if alive:
        raise RuntimeError(f"Packaged process cleanup did not finish: {[p.pid for p in alive]}")


def run_cores(state_dir: Path, *, since: float) -> list[psutil.Process]:
    """This run's clio-core daemon, which leaves the Desktop's process tree on purpose.

    The daemon is spawned detached so it outlives one backend; once its launcher exits it
    is nobody's descendant. The run's private runtime state dir records it in
    ``clio-runtime.pid`` (``<pid> <create time>``); it is this run's only when it
    started after the launch.
    """
    try:
        pid = int((state_dir / "clio-runtime.pid").read_text(encoding="utf-8").split()[0])
        daemon = psutil.Process(pid)
        if daemon.create_time() >= since - 1:
            return [daemon]
    except (OSError, ValueError, IndexError, psutil.Error):
        pass
    return []


def wait_owned(processes: list[psutil.Process], *, timeout: float) -> list[psutil.Process]:
    """Poll identity-pinned processes without Linux pidfd waits on exited threads."""
    deadline = time.monotonic() + timeout
    while True:
        alive = []
        for process in processes:
            try:
                if process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
                    alive.append(process)
            except psutil.NoSuchProcess:
                continue
        if not alive or time.monotonic() >= deadline:
            return alive
        processes = alive
        time.sleep(0.05)


def measure_quit(
    process: psutil.Process, observed: list[psutil.Process], *, since: float, grace: float = 60
) -> dict[str, Any]:
    """Quit the Desktop the way the OS does at logout (SIGTERM) and time it.

    On Windows ``terminate`` is a hard kill, so there this measures a killed Desktop:
    whether its backend and clio-core still go away on their own. Records how long the
    Desktop and everything it started took to exit, whether any of it had to be killed,
    and whether a clio-core daemon started by this run is left.
    """
    started = time.perf_counter()
    process.terminate()
    alive = wait_owned([process, *observed], timeout=grace)
    seconds = round(time.perf_counter() - started, 3)
    left = [_describe(item) for item in alive]
    cores = []
    for item in psutil.process_iter(["pid", "cmdline", "create_time"]):
        command = " ".join(item.info["cmdline"] or [])
        if (item.info["create_time"] or 0) >= since - 1 and (
            "clio_run" in command or "chimaera" in command
        ):
            cores.append(_describe(item))
    return {
        "quit_seconds": None if alive else seconds,
        "quit_forced": bool(alive),
        "left_running_after_quit": left,
        "clio_core_left_running": cores,
    }


def _describe(process: psutil.Process) -> dict[str, Any]:
    try:
        return {"pid": process.pid, "name": process.name()}
    except psutil.Error:
        return {"pid": process.pid, "name": "?"}


def file_sha256(path: Path) -> str:
    """Hash the installed Desktop executable for the qualification receipt."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require_bundled_python(process: psutil.Process) -> str:
    """Reject fallback installations or a development interpreter masquerading as a package."""
    directory = process.environ().get("GACT_BUNDLED_RUNTIME_DIR", "")
    if not directory:
        raise ValueError("Desktop backend did not inherit a bundled runtime directory")
    runtime = Path(directory).resolve(strict=True)
    manifest = json.loads((runtime / "runtime.json").read_text(encoding="utf-8"))
    expected = (runtime / manifest["exec"][0]).resolve(strict=True)
    actual = Path(process.exe()).resolve(strict=True)
    if not expected.is_relative_to(runtime) or not actual.samefile(expected):
        raise ValueError(
            "Desktop launched an interpreter outside its packaged runtime: "
            f"expected={expected}, actual={actual}, runtime={runtime}"
        )
    return str(actual)


def smoke(
    desktop: Path,
    evidence: Path,
    *,
    timeout: int = 180,
    boot_log: Path | None = None,
    agent_home: Path | None = None,
    quit: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Require a real child backend, authenticated capabilities and surviving Desktop.

    ``offline`` starts it without a network, and opens an HDF5 file as well.
    """
    desktop = desktop.resolve(strict=True)
    evidence.mkdir(parents=True, exist_ok=False)
    state_dir = (evidence / "core-supervision").resolve()
    env = {
        key: value for key, value in os.environ.items() if not key.startswith(("CLIO_", "GACT_"))
    }
    # A Windows setup without its runtime archive unpacks it on first launch from the
    # installer's downloads, so that handoff must reach the launched Desktop.
    if downloads := os.environ.get("CLIO_INSTALL_DOWNLOADS"):
        env["CLIO_INSTALL_DOWNLOADS"] = downloads
    env.update(
        CLIO_AGENT_HOME=str(agent_home.resolve() if agent_home else evidence / "agent"),
        CLIO_DESKTOP_HOME=str(evidence / "desktop-state"),
        CLIO_RUNTIME_STATE_DIR=str(state_dir),
        CLIO_ARC_CTE_DIR=str(evidence / "cte"),
        CLIO_CORE_PORT=str(private_core_port()),
        CLIO_ARC_CTE_FILE_CAPACITY="64MB",
        CLIO_ARC_CTE_RAM_CAPACITY="64MB",
        CLIO_SECRET_STORE=os.environ.get("CLIO_SECRET_STORE", "memory"),
        CLIO_ENV_FILE_LOADED="1",
        # Prevent attach-first from finding any unrelated CLIO on the test host.
        CLIO_GACT_URL="http://127.0.0.1:9",
    )
    if offline:
        env.update(no_network())
    model = ScriptedModel()
    tokens: set[str] = set()
    observed: dict[int, psutil.Process] = {}
    log_path = evidence / "desktop.log"
    started = time.time()
    launched_at = time.perf_counter()
    ready_seconds: float | None = None
    with log_path.open("wb") as log:
        child = subprocess.Popen(
            [str(desktop)],
            cwd=evidence,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        process = psutil.Process(child.pid)
        try:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    raise RuntimeError(f"Desktop exited during startup ({child.returncode})")
                for candidate in process.children(recursive=True):
                    observed[candidate.pid] = candidate
                    try:
                        connection = backend_connection(candidate)
                        if connection is None:
                            continue
                        url, token = connection
                        tokens.add(token)
                        request = Request(
                            url + "/v1/capabilities", headers={"Authorization": f"Bearer {token}"}
                        )
                        with urlopen(request, timeout=2) as response:
                            capabilities = json.load(response)
                        if not isinstance(capabilities, dict) or not capabilities.get(
                            "contract_version"
                        ):
                            raise ValueError("Packaged backend returned invalid capabilities")
                        health_request = Request(
                            url + "/v1/health", headers={"Authorization": f"Bearer {token}"}
                        )
                        with urlopen(health_request, timeout=5) as response:
                            health = json.load(response)
                        # Ready is what the server says it is: a first chat works. The
                        # full doctor rows below follow well after, on purpose:
                        # the first doctor pass waits until the server is idle.
                        if ready_seconds is None and health.get("readiness") == "ready":
                            ready_seconds = time.perf_counter() - launched_at
                        if ready_seconds is None or not healthy_arc(health):
                            continue
                        (evidence / "health.json").write_text(
                            json.dumps(health, indent=2), encoding="utf-8"
                        )
                        # Only paths and readiness metadata: never retain command lines,
                        # process environments or the transient authentication token.
                        (evidence / "backend.json").write_text(
                            json.dumps(
                                {
                                    "pid": candidate.pid,
                                    "python": candidate.exe(),
                                    "runtime": candidate.environ().get("GACT_BUNDLED_RUNTIME_DIR"),
                                    "contract_version": capabilities["contract_version"],
                                },
                                indent=2,
                            ),
                            encoding="utf-8",
                        )
                        executable = require_bundled_python(candidate)
                    except (
                        psutil.NoSuchProcess,
                        URLError,
                        TimeoutError,
                        ConnectionError,
                        HTTPException,
                    ):
                        # A server still starting can reset or drop the connection.
                        continue
                    health_seconds = time.perf_counter() - launched_at
                    chat = first_chat(url, token, model)
                    if offline:
                        chat.update(open_hdf5(url, token))
                    # Readiness alone can precede an immediate native WebView crash.
                    try:
                        status = child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        result = {
                            "status": "passed",
                            "backend_ready_seconds": round(ready_seconds, 3),
                            "health_report_seconds": round(health_seconds, 3),
                            "slow_boot_steps": slow_boot_steps(health),
                            "survival_observation_seconds": 10,
                            "system": platform.platform(),
                            "desktop": str(desktop),
                            "backend_python": executable,
                            "desktop_sha256": file_sha256(desktop),
                            "contract_version": capabilities["contract_version"],
                            "backend_owned_by_desktop": True,
                            **chat,
                            "updater_install_qualified": False,
                        }
                        if quit:
                            result.update(
                                measure_quit(process, list(observed.values()), since=started)
                            )
                        return result
                    raise RuntimeError(f"Desktop exited after backend readiness ({status})")
                time.sleep(0.1)
            raise TimeoutError(f"Desktop did not launch its packaged backend within {timeout}s")
        finally:
            try:
                for core in run_cores(state_dir, since=started):
                    observed.setdefault(core.pid, core)
                stop_owned(process, list(observed.values()))
                child.wait(timeout=5)
            finally:
                model.close()
                log.close()
                logs = [(log_path, log_path)]
                if boot_log is not None and boot_log.is_file():
                    if boot_log.stat().st_mtime >= started - 1:
                        logs.append((boot_log, evidence / "boot.log"))
                for source, destination in logs:
                    sanitized = source.read_text(errors="replace")
                    for token in tokens:
                        sanitized = sanitized.replace(token, "[redacted]")
                    destination.write_text(sanitized, encoding="utf-8")
    # The caller retains the directory on both success and failure.


def main() -> None:
    """Run against one installed executable and retain sanitized startup evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("desktop", type=Path)
    parser.add_argument("--evidence-dir", required=True, type=Path)
    parser.add_argument(
        "--timeout",
        type=int,
        default=180,
        help="Startup deadline in seconds; cold installs must include managed package setup.",
    )
    parser.add_argument("--boot-log", type=Path, help="Native boot log for this installed app")
    parser.add_argument(
        "--agent-home", type=Path, help="Reuse this installation's managed packages"
    )
    parser.add_argument(
        "--quit",
        action="store_true",
        help="After readiness, quit the Desktop with SIGTERM and record how it shut down",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Start the Desktop without a network, and open an HDF5 file too",
    )
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    try:
        result = smoke(
            args.desktop,
            args.evidence_dir.resolve(),
            timeout=args.timeout,
            boot_log=args.boot_log,
            agent_home=args.agent_home,
            quit=args.quit,
            offline=args.offline,
        )
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        if args.evidence_dir.is_dir():
            (args.evidence_dir / "failure.json").write_text(
                json.dumps({"status": "failed", "error": str(error)}, indent=2), encoding="utf-8"
            )
        raise
    text = json.dumps(result, indent=2)
    (args.evidence_dir / "receipt.json").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
