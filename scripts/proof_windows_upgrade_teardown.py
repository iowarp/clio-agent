"""Hosted Windows bundled Desktop upgrade and last-client teardown proof.

Runs strictly on an isolated hosted Windows runner using synthetic data only.
Supports two explicitly distinguished upgrade mechanisms:

- ``signed-inapp-update``: installs an official published baseline bundle
  (``v0.9.6.6`` or ``v0.9.7.6``), runs a synthetic MCP tool-calling chat,
  and triggers a real signed in-app update via WebView2 CDP invoking Tauri's
  ``plugin:updater|check`` -> ``plugin:updater|download`` ->
  ``plugin:updater|install`` against the public GitHub release feed while the
  baseline Desktop and backend are running.
- ``manual-overinstall``: installs an official published baseline bundle
  (``v0.9.7.6``), runs a synthetic MCP tool-calling chat, and runs an approved
  nonpublishing candidate NSIS installer over the live running installation.

In both modes it verifies:
1. Public feed inspection (explicitly separated from upgrade proof).
2. Real in-place replacement of Desktop binary, ``gact-runtime.pack.json``,
   ``bundled-runtime/pack.sha256``, unpacked runtime, and ``clio_agent.__version__``.
3. Preexisting session continuity and a follow-up MCP tool-calling turn in the
   same preexisting session.
4. Genuine other-client lease preservation on real Desktop Quit (``quit_clio``):
   Desktop, GACT server, workers, MCP servers and GACT listener retire while
   ``clio-core`` remains alive for the live external client lease.
5. True last-client real Desktop Quit (``quit_clio``): zero owned Desktop,
   WebView2, launcher, GACT server, worker, MCP or ``clio-core`` processes and
   zero of their TCP listeners remain.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import winreg
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import psutil
from websockets.sync.client import connect as ws_connect

FEED_URLS = {
    "latest.json": "https://github.com/iowarp/clio-agent/releases/latest/download/latest.json",
    "latest-lite.json": (
        "https://github.com/iowarp/clio-agent/releases/latest/download/latest-lite.json"
    ),
}
MODEL_ID = "clio-scripted"
PRESET_ID = "lm_studio"
DEFAULT_CORE_PORT = 9413
CORE_PORT_BLOCK = 6


def _log(msg: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    print(f"[proof {stamp}] {msg}", flush=True)


def _file_sha256(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_listening(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _listening_sockets(ports: set[int] | None = None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for conn in psutil.net_connections(kind="tcp"):
        if conn.status != psutil.CONN_LISTEN or not conn.laddr:
            continue
        port = int(conn.laddr.port)
        if ports is not None and port not in ports:
            continue
        name = "?"
        exe = ""
        if conn.pid:
            try:
                proc = psutil.Process(conn.pid)
                name = proc.name()
                exe = proc.exe()
            except psutil.Error:
                pass
        rows.append(
            {
                "pid": conn.pid,
                "name": name,
                "exe": exe,
                "ip": conn.laddr.ip,
                "port": port,
            }
        )
    return rows


def _describe_proc(proc: psutil.Process) -> dict[str, Any]:
    info: dict[str, Any] = {"pid": proc.pid}
    try:
        info["name"] = proc.name()
    except psutil.Error:
        info["name"] = "?"
    try:
        info["exe"] = proc.exe()
    except psutil.Error:
        info["exe"] = ""
    try:
        info["cmdline"] = proc.cmdline()
    except psutil.Error:
        info["cmdline"] = []
    try:
        info["create_time"] = round(proc.create_time(), 3)
    except psutil.Error:
        info["create_time"] = None
    try:
        info["ppid"] = proc.ppid()
    except psutil.Error:
        info["ppid"] = None
    return info


def _is_alive_pinned(pid: int, create_time: float | None) -> bool:
    try:
        proc = psutil.Process(pid)
        if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if create_time is not None and abs(proc.create_time() - create_time) > 2.0:
            return False
        return True
    except psutil.Error:
        return False


def _inspect_public_feeds() -> dict[str, Any]:
    results: dict[str, Any] = {"not_upgrade_proof": True, "feeds": {}}
    for name, url in FEED_URLS.items():
        req = Request(url, headers={"User-Agent": "clio-upgrade-proof/1.0"})
        with urlopen(req, timeout=30) as resp:
            payload = json.load(resp)
        win = (payload.get("platforms") or {}).get("windows-x86_64") or {}
        win_url = str(win.get("url") or "")
        sig = str(win.get("signature") or "")
        is_bundled = win_url.endswith("_x64-setup-bundled.exe")
        results["feeds"][name] = {
            "url": url,
            "version": payload.get("version"),
            "pub_date": payload.get("pub_date"),
            "windows_x86_64_url": win_url,
            "windows_x86_64_is_bundled": is_bundled,
            "signature_present": bool(sig.strip()),
        }
        if not is_bundled or not sig.strip():
            raise RuntimeError(f"Public feed {name} invalid for Windows bundled update: {win}")
    return results


def _read_install_registry() -> dict[str, str]:
    found: dict[str, str] = {}
    candidates = [
        r"Software\IOWarp\CLIO Desktop",
        r"Software\iowarp\CLIO Desktop",
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall\CLIO Desktop",
    ]
    for subkey in candidates:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey) as key:
                vals: dict[str, Any] = {}
                idx = 0
                while True:
                    try:
                        vname, vdata, _ = winreg.EnumValue(key, idx)
                        vals[vname or "(Default)"] = str(vdata)
                        idx += 1
                    except OSError:
                        break
                found[subkey] = json.dumps(vals)
        except OSError:
            continue
    return found


def _scripted_module() -> Any:
    path = Path(__file__).resolve().with_name("scripted_model_server.py")
    spec = importlib.util.spec_from_file_location("clio_proof_scripted_model", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Missing scripted model server at {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MultiTurnScriptedModel:
    """OpenAI-compatible scripted model serving three distinct MCP read_file turns."""

    def __init__(self) -> None:
        scripted = _scripted_module()
        self.script = scripted.Script(
            {
                "rules": [
                    # Rules are ordered newest-turn-first because the agent embeds prior
                    # turn text inside the compiled user prompt for multi-turn sessions.
                    {
                        "when": {"user": "final quit check code", "step": 0},
                        "reply": {
                            "text": "Reading quit notes.",
                            "calls": [
                                {"name": "read_file", "arguments": {"path": "quit_notes.txt"}}
                            ],
                        },
                    },
                    {
                        "when": {"user": "post-upgrade verification code", "step": 0},
                        "reply": {
                            "text": "Reading upgrade notes.",
                            "calls": [
                                {"name": "read_file", "arguments": {"path": "upgrade_notes.txt"}}
                            ],
                        },
                    },
                    {
                        "when": {"user": "baseline meeting code", "step": 0},
                        "reply": {
                            "text": "Reading baseline notes.",
                            "calls": [
                                {"name": "read_file", "arguments": {"path": "baseline_notes.txt"}}
                            ],
                        },
                    },
                    {
                        "when": {"after_tool": "read_file"},
                        "reply": {"text": "File says: {{tool_result}}"},
                    },
                ],
                "default": {"text": "Nothing is scripted for that."},
            }
        )
        self.server = scripted.Server(
            0, self.script, model=MODEL_ID, context_length=131072, delay_s=0.0, verbose=False
        )
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def journal(self) -> str:
        with self.script.lock:
            return json.dumps(list(self.script.journal)[-8:], default=str)[-4000:]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _http_call(url: str, token: str, method: str = "GET", body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    with urlopen(Request(url, data=data, headers=headers, method=method), timeout=30) as resp:
        return json.load(resp)


def _http_call_when_up(
    url: str, token: str, method: str, body: Any, deadline: float
) -> Any:
    while True:
        try:
            return _http_call(url, token, method, body)
        except HTTPError as err:
            if err.code != 503 or time.monotonic() > deadline:
                detail = err.read().decode("utf-8", "replace")[:2000]
                raise RuntimeError(f"{method} {url} -> {err.code}: {detail}") from err
        except (URLError, ConnectionError, TimeoutError):
            if time.monotonic() > deadline:
                raise
        time.sleep(2)


def _texts(parts: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for part in parts or []:
        if part.get("type") == "text" and part.get("text"):
            out.append(str(part["text"]))
        out.extend(_texts(part.get("content") or []))
    return out


def _tool_names(messages: list[dict[str, Any]]) -> list[str]:
    stack = [part for msg in messages for part in msg.get("parts") or []]
    names: list[str] = []
    while stack:
        part = stack.pop()
        if part.get("tool_name"):
            names.append(str(part["tool_name"]))
        stack.extend(part.get("content") or [])
    return names


def _healthy_arc(health: dict[str, Any]) -> bool:
    integrations = health.get("integrations")
    if not isinstance(integrations, list):
        return str(health.get("status", "")).lower() in {"ok", "ready", "healthy"}
    rows = {row["name"]: row for row in integrations if isinstance(row, dict) and "name" in row}
    for name in ("clio_core_attach", "arc"):
        row = rows.get(name)
        if row is None:
            return False
        if row.get("required") and row["status"] != "ready":
            raise RuntimeError(
                f"Packaged {name} failed: {row.get('reason')}: {row.get('detail')}"
            )
        if row["status"] != "ready":
            return False
    return True


def _backend_connection(proc: psutil.Process) -> tuple[str, str, int] | None:
    try:
        args = proc.cmdline()
        if "clio_agent.gact" not in args or "--port" not in args:
            return None
        port = int(args[args.index("--port") + 1])
        token = proc.environ().get("CLIO_AUTH_TOKEN", "")
    except psutil.Error:
        return None
    if not token or not 0 < port < 65536:
        return None
    return f"http://127.0.0.1:{port}", token, port


def _find_desktop_processes(install_dir: Path) -> list[psutil.Process]:
    target = (install_dir / "clio-desktop.exe").resolve()
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            exe = proc.info.get("exe") or ""
            if exe and Path(exe).resolve() == target:
                found.append(proc)
        except (OSError, psutil.Error):
            continue
    return found


def _find_processes_under(root: Path, *, webview_dir: Path | None = None) -> list[psutil.Process]:
    root_norm = str(root.resolve()).lower()
    wv_norm = str(webview_dir.resolve()).lower() if webview_dir else None
    self_pid = os.getpid()
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            if proc.pid == self_pid:
                continue
            exe = (proc.info.get("exe") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            if exe.startswith(root_norm) or root_norm in cmd:
                found.append(proc)
            elif wv_norm and wv_norm in cmd:
                found.append(proc)
            elif "ai.iowarp.clio.desktop" in cmd and "msedgewebview2" in (
                (proc.info.get("name") or "").lower()
            ):
                found.append(proc)
        except psutil.Error:
            continue
    return found


def _find_core_processes(since: float) -> list[psutil.Process]:
    self_pid = os.getpid()
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
        try:
            if proc.pid == self_pid:
                continue
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            name = (proc.info.get("name") or "").lower()
            ctime = proc.info.get("create_time") or 0
            if ctime >= since - 2 and any(
                tok in cmd or tok in name for tok in ("clio_run", "clio-run", "chimaera")
            ):
                found.append(proc)
        except psutil.Error:
            continue
    return found


def _query_backend_metadata(backend_proc: psutil.Process) -> dict[str, Any]:
    exe = Path(backend_proc.exe()).resolve()
    env = dict(backend_proc.environ())
    code = (
        "import json, socket, clio_agent\n"
        "sdir = ''\n"
        "try:\n"
        "    from clio_agent.arc.clio_core_config import runtime_state_dir\n"
        "    sdir = str(runtime_state_dir())\n"
        "except Exception:\n"
        "    try:\n"
        "        from clio_agent import paths\n"
        "        sdir = str(paths.host_state_dir() / 'core-runtime' / socket.gethostname())\n"
        "    except Exception:\n"
        "        sdir = ''\n"
        "print(json.dumps({'version': clio_agent.__version__, 'runtime_state_dir': sdir}))\n"
    )
    res = subprocess.run(
        [str(exe), "-c", code],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    parsed = json.loads(res.stdout.strip().splitlines()[-1])
    parsed["python_exe"] = str(exe)
    parsed["bundled_runtime_dir"] = env.get("GACT_BUNDLED_RUNTIME_DIR", "")
    parsed["clio_agent_home"] = env.get("CLIO_AGENT_HOME", "")
    parsed["clio_core_port"] = env.get("CLIO_CORE_PORT", "")
    return parsed


def _read_core_pidfile(state_dir: Path) -> tuple[int | None, float | None]:
    pidfile = state_dir / "clio-runtime.pid"
    if not pidfile.is_file():
        return None, None
    try:
        parts = pidfile.read_text(encoding="utf-8").strip().split()
        pid = int(parts[0])
        ctime = float(parts[1]) if len(parts) > 1 else None
        return pid, ctime
    except (OSError, ValueError):
        return None, None


def _tree_pids(root_pid: int) -> set[int]:
    pids = {int(root_pid)}
    try:
        for child in psutil.Process(int(root_pid)).children(recursive=True):
            pids.add(child.pid)
    except psutil.Error:
        pass
    return pids


def _process_listening_sockets(pid: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        proc = psutil.Process(int(pid))
        for conn in proc.net_connections(kind="inet"):
            if conn.status == psutil.CONN_LISTEN and conn.laddr:
                rows.append(
                    {
                        "pid": proc.pid,
                        "name": proc.name(),
                        "ip": conn.laddr.ip,
                        "port": conn.laddr.port,
                    }
                )
    except psutil.Error:
        pass
    return rows


def _read_boot_log_since(boot_log: Path, offset: int) -> str:
    if not boot_log.is_file():
        return ""
    try:
        data = boot_log.read_bytes()
    except OSError:
        return ""
    if offset < 0 or offset > len(data):
        offset = 0
    return data[offset:].decode("utf-8", "replace")


def _credential_file_exists(state_dir: Path, port: int) -> bool:
    # state_dir is <host_state_dir>/core-runtime/<host>; credentials live at
    # <host_state_dir>/gact-servers/<port>.json.
    candidates = [
        state_dir.parent.parent / "gact-servers" / f"{port}.json",
        state_dir / "gact-servers" / f"{port}.json",
    ]
    return any(p.is_file() for p in candidates)


def _list_client_leases(state_dir: Path) -> dict[str, str]:
    reg = state_dir / "clio-runtime.clients"
    if not reg.is_dir():
        return {}
    out: dict[str, str] = {}
    for item in sorted(reg.iterdir()):
        if item.is_file():
            try:
                out[item.name] = item.read_text(encoding="utf-8").strip()
            except OSError:
                out[item.name] = "<unreadable>"
    return out


class CdpClient:
    """Minimal synchronous Chrome DevTools Protocol client for WebView2."""

    def __init__(self, port: int) -> None:
        self.port = port
        self._msg_id = 0

    def wait_for_target(self, *, timeout: float = 90.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last_err: str | None = None
        while time.monotonic() < deadline:
            try:
                with urlopen(f"http://127.0.0.1:{self.port}/json", timeout=3) as resp:
                    targets = json.load(resp)
                for target in targets:
                    if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                        url = str(target.get("url") or "")
                        if "tauri" in url or url.startswith("http"):
                            return target
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
            time.sleep(1.0)
        raise TimeoutError(f"WebView2 CDP target not ready on port {self.port}: {last_err}")

    def eval_js(
        self, expression: str, *, timeout: float = 90.0, allow_disconnect: bool = False
    ) -> Any:
        target = self.wait_for_target(timeout=min(30.0, timeout))
        ws_url = str(target["webSocketDebuggerUrl"])
        self._msg_id += 1
        req_id = self._msg_id
        payload = json.dumps(
            {
                "id": req_id,
                "method": "Runtime.evaluate",
                "params": {
                    "expression": expression,
                    "awaitPromise": True,
                    "returnByValue": True,
                },
            }
        )
        try:
            with ws_connect(ws_url, open_timeout=15, close_timeout=5) as ws:
                ws.send(payload)
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    remaining = max(0.5, deadline - time.monotonic())
                    raw = ws.recv(timeout=remaining)
                    msg = json.loads(raw)
                    if msg.get("id") != req_id:
                        continue
                    if "error" in msg:
                        raise RuntimeError(f"CDP protocol error: {msg['error']}")
                    result = msg.get("result") or {}
                    if "exceptionDetails" in result:
                        raise RuntimeError(
                            f"CDP JS exception: {json.dumps(result['exceptionDetails'])}"
                        )
                    return (result.get("result") or {}).get("value")
        except Exception as exc:  # noqa: BLE001
            if allow_disconnect:
                return {"disconnected": True, "reason": str(exc)}
            raise
        raise TimeoutError(f"CDP Runtime.evaluate timed out after {timeout}s")

    def wait_tauri_ready(self, *, timeout: float = 90.0) -> str:
        deadline = time.monotonic() + timeout
        last_err: str | None = None
        while time.monotonic() < deadline:
            try:
                version = self.eval_js(
                    "(async () => { "
                    "if (!window.__TAURI_INTERNALS__) return null; "
                    "return await window.__TAURI_INTERNALS__.invoke('plugin:app|version'); "
                    "})()",
                    timeout=15.0,
                )
                if version:
                    return str(version)
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)
            time.sleep(1.0)
        raise TimeoutError(f"Tauri IPC did not become ready over CDP: {last_err}")

    def invoke(
        self,
        cmd: str,
        args: dict[str, Any] | None = None,
        *,
        timeout: float = 60.0,
        allow_disconnect: bool = False,
    ) -> Any:
        args_json = json.dumps(args or {})
        expr = (
            "(async () => { "
            f"return await window.__TAURI_INTERNALS__.invoke({json.dumps(cmd)}, {args_json}); "
            "})()"
        )
        return self.eval_js(expr, timeout=timeout, allow_disconnect=allow_disconnect)


def _run_nsis(installer: Path, install_dir: Path, *, downloads: Path | None = None) -> dict[str, Any]:
    env = dict(os.environ)
    if downloads is not None:
        env["CLIO_INSTALL_DOWNLOADS"] = str(downloads.resolve())
    started = time.perf_counter()
    proc = subprocess.Popen(
        [str(installer), "/S", f"/D={install_dir}"],
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        rc = proc.wait(timeout=900)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        raise RuntimeError(f"NSIS installer {installer.name} timed out after 900s") from exc
    elapsed = round(time.perf_counter() - started, 3)
    if rc != 0:
        raise RuntimeError(f"NSIS installer {installer.name} exited with code {rc}")
    return {"installer": installer.name, "exit_code": rc, "seconds": elapsed}


WV2_POLICY_SUBKEY = r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
WV2_POLICY_VALUE_NAME = "clio-desktop.exe"


def _set_hosted_webview2_cdp_policy(cdp_port: int) -> bool:
    """Configure HKLM WebView2 AdditionalBrowserArguments on ephemeral GitHub Actions runners.

    WebView2 Runtime >=150 drops WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS and HKCU policy for
    elevated processes (GitHub windows-latest runners run elevated; MicrosoftEdge/WebView2Feedback#5645,
    tauri-apps/wry#1782). HKLM policy scoped to clio-desktop.exe survives both elevation and
    NSIS RunAsUser relaunches.
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return False
    args_val = f"--remote-debugging-port={cdp_port} --remote-allow-origins=*"
    with winreg.CreateKeyEx(
        winreg.HKEY_LOCAL_MACHINE,
        WV2_POLICY_SUBKEY,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.SetValueEx(key, WV2_POLICY_VALUE_NAME, 0, winreg.REG_SZ, args_val)
    return True


def _clear_hosted_webview2_cdp_policy() -> None:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        with winreg.OpenKeyEx(
            winreg.HKEY_LOCAL_MACHINE,
            WV2_POLICY_SUBKEY,
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, WV2_POLICY_VALUE_NAME)
    except OSError:
        pass


def _launch_desktop(
    install_dir: Path,
    *,
    cdp_port: int,
    webview_dir: Path,
    log_path: Path,
    downloads: Path | None = None,
) -> subprocess.Popen[bytes]:
    desktop_exe = (install_dir / "clio-desktop.exe").resolve(strict=True)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLIO_", "GACT_", "WEBVIEW2_"))
    }
    env["CLIO_AGENT_HOME"] = str((install_dir / "data" / "clio-agent").resolve())
    env["CLIO_ARC_CTE_FILE_CAPACITY"] = "64MB"
    env["CLIO_ARC_CTE_RAM_CAPACITY"] = "64MB"
    env["CLIO_ENV_FILE_LOADED"] = "1"
    env["CLIO_GACT_URL"] = "http://127.0.0.1:9"
    env["WEBVIEW2_USER_DATA_FOLDER"] = str(webview_dir.resolve())
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        f"--remote-debugging-port={cdp_port} --remote-allow-origins=*"
    )
    if downloads is not None:
        env["CLIO_INSTALL_DOWNLOADS"] = str(downloads.resolve())
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_path.open("ab")
    return subprocess.Popen(
        [str(desktop_exe)],
        cwd=str(install_dir),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def _wait_desktop_and_backend(
    install_dir: Path,
    *,
    exclude_desktop_pids: set[int] | None = None,
    exclude_backend_pids: set[int] | None = None,
    timeout: float = 900.0,
) -> tuple[psutil.Process, psutil.Process, str, str, int, dict[str, Any]]:
    exclude_desktop = exclude_desktop_pids or set()
    exclude_backend = exclude_backend_pids or set()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        desktops = [
            p for p in _find_desktop_processes(install_dir) if p.pid not in exclude_desktop
        ]
        for desktop in desktops:
            try:
                children = desktop.children(recursive=True)
            except psutil.Error:
                continue
            for cand in children:
                if cand.pid in exclude_backend:
                    continue
                conn = _backend_connection(cand)
                if conn is None:
                    continue
                url, token, port = conn
                try:
                    caps = _http_call(f"{url}/v1/capabilities", token)
                    if not isinstance(caps, dict) or not caps.get("contract_version"):
                        continue
                    health = _http_call(f"{url}/v1/health", token)
                    if _healthy_arc(health):
                        return desktop, cand, url, token, port, health
                except Exception:  # noqa: BLE001
                    continue
        time.sleep(2.0)
    raise TimeoutError(f"Desktop/backend under {install_dir} did not become healthy within {timeout}s")


def _read_pack_state(install_dir: Path) -> dict[str, Any]:
    pack_manifest_path = install_dir / "gact-runtime.pack.json"
    pack_sha_path = install_dir / "data" / "bundled-runtime" / "pack.sha256"
    runtime_json_path = install_dir / "data" / "bundled-runtime" / "gact-runtime" / "runtime.json"
    return {
        "desktop_exe_sha256": _file_sha256(install_dir / "clio-desktop.exe"),
        "pack_manifest_exists": pack_manifest_path.is_file(),
        "pack_manifest": (
            json.loads(pack_manifest_path.read_text(encoding="utf-8"))
            if pack_manifest_path.is_file()
            else None
        ),
        "pack_sha256_file": (
            pack_sha_path.read_text(encoding="utf-8").strip() if pack_sha_path.is_file() else None
        ),
        "runtime_json": (
            json.loads(runtime_json_path.read_text(encoding="utf-8"))
            if runtime_json_path.is_file()
            else None
        ),
    }


def _send_turn_and_verify(
    base_url: str,
    token: str,
    model: MultiTurnScriptedModel,
    *,
    session_id: str | None,
    filename: str,
    secret_token: str,
    question: str,
    ensure_provider: bool = True,
    timeout: float = 300.0,
) -> dict[str, Any]:
    started = time.perf_counter()
    deadline = time.monotonic() + timeout
    if ensure_provider:
        _http_call_when_up(
            f"{base_url}/v1/providers/servers",
            token,
            "POST",
            {"preset_id": PRESET_ID, "address": model.address},
            deadline,
        )
    workspace = _http_call_when_up(
        f"{base_url}/v1/workspaces/ws_default", token, "GET", None, deadline
    )
    ws_root = Path(str(workspace["root_path"]))
    (ws_root / filename).write_text(f"Verification token: {secret_token}\n", encoding="utf-8")
    if session_id is None:
        session = _http_call_when_up(
            f"{base_url}/v1/sessions",
            token,
            "POST",
            {"workspace_id": "ws_default", "title": "Windows upgrade continuity proof", "unattended": True},
            deadline,
        )
        session_id = str(session["id"])
        before_ids: set[str] = set()
    else:
        existing = _http_call_when_up(
            f"{base_url}/v1/sessions/{session_id}/messages", token, "GET", None, deadline
        ).get("messages", [])
        before_ids = {str(m.get("id")) for m in existing if m.get("id")}

    _http_call_when_up(
        f"{base_url}/v1/sessions/{session_id}/messages",
        token,
        "POST",
        {
            "parts": [{"type": "text", "text": question}],
            "model": {"provider_id": PRESET_ID, "model_id": MODEL_ID},
        },
        deadline,
    )
    answer = ""
    tools: list[str] = []
    while time.monotonic() < deadline:
        time.sleep(1.5)
        status = _http_call(f"{base_url}/v1/sessions/{session_id}", token).get("status")
        if status in {"running", "stopping"}:
            continue
        messages = _http_call(f"{base_url}/v1/sessions/{session_id}/messages", token).get(
            "messages", []
        )
        new_messages = [m for m in messages if str(m.get("id") or "") not in before_ids]
        new_assistant = [
            m
            for m in new_messages
            if m.get("role") == "assistant" and m.get("stop_reason")
        ]
        if not new_assistant:
            continue
        new_assistant.sort(key=lambda m: str(m.get("created_at", "")))
        last = new_assistant[-1]
        if last.get("stop_reason") != "end_turn" or last.get("error_info"):
            raise RuntimeError(
                f"Turn failed ({last.get('stop_reason')}): {last.get('error_info')}"
            )
        answer = "\n".join(_texts(last.get("parts") or []))
        tools = sorted(set(_tool_names(new_messages)))
        break
    else:
        raise TimeoutError(f"Turn timed out after {timeout}s: {model.journal()}")

    if secret_token not in answer:
        raise RuntimeError(f"Expected token {secret_token!r} in answer, got {answer!r}")
    if not any(name.endswith("read_file") for name in tools):
        raise RuntimeError(f"Expected read_file MCP tool call, saw {tools}")
    return {
        "session_id": session_id,
        "secret_token": secret_token,
        "tools": tools,
        "seconds": round(time.perf_counter() - started, 3),
        "passed": True,
    }


def _snapshot_tree(
    desktop: psutil.Process,
    install_dir: Path,
    webview_dir: Path,
    state_dir: Path,
    gact_port: int,
    core_port: int,
    since: float,
) -> dict[str, Any]:
    procs_by_pid: dict[int, psutil.Process] = {}
    try:
        procs_by_pid[desktop.pid] = desktop
        for child in desktop.children(recursive=True):
            procs_by_pid[child.pid] = child
    except psutil.Error:
        pass
    for p in _find_processes_under(install_dir, webview_dir=webview_dir):
        procs_by_pid[p.pid] = p
    core_pid, core_ctime = _read_core_pidfile(state_dir)
    if core_pid and _is_alive_pinned(core_pid, core_ctime):
        try:
            cp = psutil.Process(core_pid)
            procs_by_pid[cp.pid] = cp
            for child in cp.children(recursive=True):
                procs_by_pid[child.pid] = child
        except psutil.Error:
            pass
    for cp in _find_core_processes(since):
        procs_by_pid[cp.pid] = cp
    ports = {gact_port, *range(core_port, core_port + CORE_PORT_BLOCK)}
    return {
        "processes": [_describe_proc(p) for p in procs_by_pid.values()],
        "listeners": _listening_sockets(ports),
        "core_pid": core_pid,
        "core_create_time": core_ctime,
        "client_leases": _list_client_leases(state_dir),
    }


def _spawn_external_client_lease(state_dir: Path) -> subprocess.Popen[str]:
    """Start a real live external Python process (outside installDir) with a valid core lease."""
    script = (
        "import os, sys, time, psutil\n"
        "from pathlib import Path\n"
        "reg = Path(sys.argv[1]) / 'clio-runtime.clients'\n"
        "reg.mkdir(parents=True, exist_ok=True)\n"
        "pid = os.getpid()\n"
        "ctime = psutil.Process(pid).create_time()\n"
        "lease = reg / str(pid)\n"
        "lease.write_text(repr(ctime), encoding='utf-8')\n"
        "print(f'READY {pid} {ctime}', flush=True)\n"
        "try:\n"
        "    while True:\n"
        "        time.sleep(0.5)\n"
        "finally:\n"
        "    try:\n"
        "        lease.unlink(missing_ok=True)\n"
        "    except OSError:\n"
        "        pass\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(state_dir)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline().strip()
    if not line.startswith("READY "):
        err = proc.stderr.read() if proc.stderr else ""
        raise RuntimeError(f"External lease client failed to start: {line!r} {err!r}")
    return proc


def _wait_processes_exit(
    targets: list[dict[str, Any]], *, timeout: float = 60.0
) -> tuple[list[dict[str, Any]], float]:
    started = time.perf_counter()
    deadline = time.monotonic() + timeout
    while True:
        alive = [
            t
            for t in targets
            if _is_alive_pinned(int(t["pid"]), t.get("create_time"))
        ]
        if not alive or time.monotonic() >= deadline:
            return alive, round(time.perf_counter() - started, 3)
        time.sleep(0.25)


def _extract_boot_log_tail(boot_log: Path, max_lines: int = 120) -> list[str]:
    if not boot_log.is_file():
        return []
    lines = boot_log.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


def _force_cleanup_remaining(
    install_dir: Path, webview_dir: Path, since: float
) -> None:
    procs = _find_processes_under(install_dir, webview_dir=webview_dir) + _find_core_processes(
        since
    )
    seen: dict[int, psutil.Process] = {p.pid: p for p in procs}
    for proc in seen.values():
        try:
            proc.terminate()
        except psutil.Error:
            pass
    time.sleep(2.0)
    for proc in seen.values():
        try:
            if proc.is_running():
                proc.kill()
        except psutil.Error:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=["signed-inapp-update", "manual-overinstall"],
        required=True,
    )
    parser.add_argument("--baseline-tag", required=True)
    parser.add_argument("--baseline-installer", type=Path, required=True)
    parser.add_argument("--baseline-downloads", type=Path, required=True)
    parser.add_argument("--candidate-installer", type=Path, default=None)
    parser.add_argument("--candidate-downloads", type=Path, default=None)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument(
        "--require-clean-shutdown",
        action="store_true",
        help="Fail if last-client Quit did not complete clean Python lifespan shutdown without hard-killing clio-core.",
    )
    parser.add_argument(
        "--allow-same-python-version",
        action="store_true",
        help=(
            "Allow clio_agent.__version__ to match baseline when over-installing a "
            "pre-bump candidate on top of the current public release (still enforces "
            "desktop_exe_sha256, pack manifest/sha256, app_version, and zero survivors)."
        ),
    )
    args = parser.parse_args()

    work_dir = args.work_dir.resolve()
    evidence_dir = args.evidence_dir.resolve()
    install_dir = work_dir / "clio-installed"
    webview_dir = work_dir / "webview2-data"
    work_dir.mkdir(parents=True, exist_ok=True)
    evidence_dir.mkdir(parents=True, exist_ok=True)

    boot_log = (
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "ai.iowarp.clio.desktop"
        / "logs"
        / "backend-boot.log"
    )
    run_started = time.time()
    cdp_port = _free_tcp_port()
    model = MultiTurnScriptedModel()

    receipt: dict[str, Any] = {
        "schema": 1,
        "upgrade_mechanism": (
            "signed_in_app_update"
            if args.mode == "signed-inapp-update"
            else "manual_over_install"
        ),
        "baseline_tag": args.baseline_tag,
        "install_dir": str(install_dir),
        "cdp_port": cdp_port,
        "status": "running",
        "errors": [],
    }
    external_client: subprocess.Popen[str] | None = None
    wv2_policy_set = False

    try:
        wv2_policy_set = _set_hosted_webview2_cdp_policy(cdp_port)
        receipt["webview2_hklm_cdp_policy"] = wv2_policy_set
        if wv2_policy_set:
            _log(
                f"Configured ephemeral runner HKLM WebView2 CDP policy for "
                f"{WV2_POLICY_VALUE_NAME} on port {cdp_port}"
            )

        # 1. Public feed inspection (explicitly distinguished from upgrade proof)
        _log("Inspecting public release feeds (latest.json and latest-lite.json)...")
        receipt["feed_inspection"] = _inspect_public_feeds()

        # 2. Install baseline NSIS silently
        _log(f"Installing baseline {args.baseline_tag} into {install_dir}...")
        install_res = _run_nsis(
            args.baseline_installer.resolve(strict=True),
            install_dir,
            downloads=args.baseline_downloads,
        )
        registry_after_baseline = _read_install_registry()
        _log(f"Baseline installed in {install_res['seconds']}s; registry keys: {list(registry_after_baseline)}")

        # 3. Boot baseline Desktop with WebView2 CDP
        _log("Launching baseline Desktop...")
        _launch_desktop(
            install_dir,
            cdp_port=cdp_port,
            webview_dir=webview_dir,
            log_path=evidence_dir / "baseline-desktop.log",
            downloads=args.baseline_downloads,
        )
        base_desktop, base_backend, base_url, base_token, base_port, base_health = (
            _wait_desktop_and_backend(install_dir, timeout=900.0)
        )
        cdp = CdpClient(cdp_port)
        base_app_version = cdp.wait_tauri_ready(timeout=120.0)
        try:
            base_update_mode = cdp.invoke("managed_runtime_update_mode", timeout=15.0)
        except Exception as exc:  # noqa: BLE001
            base_update_mode = f"unavailable:{exc}"

        base_meta = _query_backend_metadata(base_backend)
        state_dir = Path(base_meta["runtime_state_dir"]).resolve()
        core_port = int(base_meta["clio_core_port"] or DEFAULT_CORE_PORT)
        base_pack = _read_pack_state(install_dir)

        # 4. Run Turn 1 synthetic chat with real MCP read_file tool call
        baseline_secret = f"base-{secrets.token_hex(4)}"
        _log("Running baseline Turn 1 (real MCP read_file)...")
        turn1 = _send_turn_and_verify(
            base_url,
            base_token,
            model,
            session_id=None,
            filename="baseline_notes.txt",
            secret_token=baseline_secret,
            question="What is the baseline meeting code in baseline_notes.txt?",
        )
        session_id = str(turn1["session_id"])
        before_upgrade_snap = _snapshot_tree(
            base_desktop, install_dir, webview_dir, state_dir, base_port, core_port, run_started
        )
        receipt["baseline"] = {
            "install": install_res,
            "registry": registry_after_baseline,
            "app_version": base_app_version,
            "runtime_update_mode": base_update_mode,
            "backend_metadata": base_meta,
            "pack_state": base_pack,
            "desktop_pid": base_desktop.pid,
            "desktop_create_time": round(base_desktop.create_time(), 3),
            "backend_pid": base_backend.pid,
            "backend_create_time": round(base_backend.create_time(), 3),
            "gact_port": base_port,
            "core_port": core_port,
            "runtime_state_dir": str(state_dir),
            "turn1": turn1,
            "snapshot_before_upgrade": before_upgrade_snap,
            "health_version": base_health.get("version"),
        }
        _log(
            f"Baseline ready: app={base_app_version}, python={base_meta['version']}, "
            f"session={session_id}, core_pid={before_upgrade_snap['core_pid']}"
        )

        # 5. Execute upgrade WHILE baseline Desktop + backend + MCP + core are LIVE
        old_desktop_pid = base_desktop.pid
        old_desktop_ct = round(base_desktop.create_time(), 3)
        old_backend_pid = base_backend.pid
        old_backend_ct = round(base_backend.create_time(), 3)

        if args.mode == "signed-inapp-update":
            _log("Triggering REAL signed in-app update via plugin:updater|check/download/install...")
            t_upgrade = time.perf_counter()
            check_res = cdp.invoke("plugin:updater|check", {"timeout": 60000}, timeout=90.0)
            if not check_res or not isinstance(check_res, dict) or "rid" not in check_res:
                raise RuntimeError(
                    f"Signed in-app updater check found NO update from {base_app_version}: {check_res!r}"
                )
            _log(
                f"Updater found update: {check_res.get('currentVersion')} -> "
                f"{check_res.get('version')} (rid={check_res.get('rid')})"
            )
            dl_expr = (
                "(async () => { "
                "const events = []; "
                "let total = 0; let downloaded = 0; let finished = false; "
                "const chId = window.__TAURI_INTERNALS__.transformCallback((msg) => { "
                "  const ev = (msg && msg.message) || msg; "
                "  if (ev && ev.event === 'Started') total = (ev.data && ev.data.contentLength) || 0; "
                "  else if (ev && ev.event === 'Progress') downloaded += (ev.data && ev.data.chunkLength) || 0; "
                "  else if (ev && ev.event === 'Finished') finished = true; "
                "  events.push(ev ? ev.event : 'unknown'); "
                "}); "
                "const bytesRid = await window.__TAURI_INTERNALS__.invoke('plugin:updater|download', { "
                f"  rid: {int(check_res['rid'])}, onEvent: '__CHANNEL__:' + chId, timeout: 180000 "
                "}); "
                "return { bytesRid, total, downloaded, finished, eventCount: events.length }; "
                "})()"
            )
            dl_res = cdp.eval_js(dl_expr, timeout=240.0)
            _log(
                f"Signed download + minisign signature verified: "
                f"bytes={dl_res.get('downloaded')}/{dl_res.get('total')} bytesRid={dl_res.get('bytesRid')}"
            )
            install_call = cdp.invoke(
                "plugin:updater|install",
                {
                    "updateRid": int(check_res["rid"]),
                    "bytesRid": int(dl_res["bytesRid"]),
                    "restartAfterInstall": True,
                },
                timeout=60.0,
                allow_disconnect=True,
            )
            _log(f"plugin:updater|install dispatched ({install_call}); waiting for NSIS + relaunch...")

            old_still, old_wait_s = _wait_processes_exit(
                [
                    {"pid": old_desktop_pid, "create_time": old_desktop_ct},
                    {"pid": old_backend_pid, "create_time": old_backend_ct},
                ],
                timeout=180.0,
            )
            _log(
                f"Old baseline processes wait ({old_wait_s}s): remaining={len(old_still)}"
            )
            new_desktop, new_backend, new_url, new_token, new_port, new_health = (
                _wait_desktop_and_backend(
                    install_dir,
                    exclude_desktop_pids={old_desktop_pid},
                    exclude_backend_pids={old_backend_pid},
                    timeout=900.0,
                )
            )
            transition_s = round(time.perf_counter() - t_upgrade, 3)

            # Confirm target runtime archive was NOT pre-staged in baseline downloads
            new_pack_tmp = _read_pack_state(install_dir)
            new_asset_name = str((new_pack_tmp.get("pack_manifest") or {}).get("asset") or "")
            prestaged_target = (
                bool(new_asset_name)
                and (args.baseline_downloads / new_asset_name).exists()
            )
            # Check whether NSIS RunAsUser relaunched with CDP inherited
            inherited_cdp = False
            new_app_version = None
            try:
                new_app_version = cdp.wait_tauri_ready(timeout=20.0)
                inherited_cdp = True
            except Exception:  # noqa: BLE001
                inherited_cdp = False

            receipt["upgrade_transition"] = {
                "mechanism": "signed_in_app_update",
                "updater_check": {
                    "currentVersion": check_res.get("currentVersion"),
                    "version": check_res.get("version"),
                    "date": check_res.get("date"),
                    "windows_url": (
                        ((check_res.get("rawJson") or {}).get("platforms") or {})
                        .get("windows-x86_64", {})
                        .get("url")
                    ),
                },
                "updater_download": dl_res,
                "updater_install_ipc_result": install_call,
                "old_baseline_remaining_after_nsis": old_still,
                "old_baseline_exit_seconds": old_wait_s,
                "transition_seconds": transition_s,
                "relaunched_desktop_pid": new_desktop.pid,
                "relaunched_desktop_exe": new_desktop.exe(),
                "relaunched_in_place": (
                    Path(new_desktop.exe()).resolve()
                    == (install_dir / "clio-desktop.exe").resolve()
                ),
                "relaunched_inherited_cdp": inherited_cdp,
                "target_runtime_prestaged_in_downloads": prestaged_target,
                "runtime_downloaded_from_release_manifest": not prestaged_target,
            }
        else:
            assert args.candidate_installer is not None
            assert args.candidate_downloads is not None
            _log(
                "Running MANUAL over-install of candidate NSIS installer while baseline is LIVE..."
            )
            t_upgrade = time.perf_counter()
            overinstall_res = _run_nsis(
                args.candidate_installer.resolve(strict=True),
                install_dir,
                downloads=args.candidate_downloads,
            )
            post_nsis_old_desktop = _is_alive_pinned(old_desktop_pid, old_desktop_ct)
            post_nsis_old_backend = _is_alive_pinned(old_backend_pid, old_backend_ct)
            core_pid_before = before_upgrade_snap.get("core_pid")
            core_ct_before = before_upgrade_snap.get("core_create_time")
            post_nsis_core = (
                _is_alive_pinned(int(core_pid_before), core_ct_before)
                if core_pid_before
                else False
            )
            _log(
                f"Manual over-install NSIS done in {overinstall_res['seconds']}s: "
                f"old_desktop_alive={post_nsis_old_desktop}, old_backend_alive={post_nsis_old_backend}, "
                f"core_alive={post_nsis_core}"
            )
            _launch_desktop(
                install_dir,
                cdp_port=cdp_port,
                webview_dir=webview_dir,
                log_path=evidence_dir / "candidate-desktop.log",
                downloads=args.candidate_downloads,
            )
            new_desktop, new_backend, new_url, new_token, new_port, new_health = (
                _wait_desktop_and_backend(
                    install_dir,
                    exclude_desktop_pids={old_desktop_pid},
                    exclude_backend_pids={old_backend_pid},
                    timeout=900.0,
                )
            )
            new_app_version = cdp.wait_tauri_ready(timeout=120.0)
            inherited_cdp = True
            receipt["upgrade_transition"] = {
                "mechanism": "manual_over_install",
                "baseline_running_when_overinstall_started": True,
                "nsis_overinstall": overinstall_res,
                "post_nsis_old_desktop_alive": post_nsis_old_desktop,
                "post_nsis_old_backend_alive": post_nsis_old_backend,
                "post_nsis_core_alive": post_nsis_core,
                "transition_seconds": round(time.perf_counter() - t_upgrade, 3),
                "relaunched_desktop_pid": new_desktop.pid,
                "relaunched_desktop_exe": new_desktop.exe(),
                "relaunched_in_place": (
                    Path(new_desktop.exe()).resolve()
                    == (install_dir / "clio-desktop.exe").resolve()
                ),
                "relaunched_inherited_cdp": inherited_cdp,
            }

        # 6. Verify full in-place replacement and preexisting session continuity
        new_meta = _query_backend_metadata(new_backend)
        new_state_dir = Path(new_meta["runtime_state_dir"]).resolve()
        new_core_port = int(new_meta["clio_core_port"] or DEFAULT_CORE_PORT)
        new_pack = _read_pack_state(install_dir)

        old_survivors = [
            p
            for p in [
                {"pid": old_desktop_pid, "create_time": old_desktop_ct, "role": "old_desktop"},
                {"pid": old_backend_pid, "create_time": old_backend_ct, "role": "old_backend"},
            ]
            if _is_alive_pinned(int(p["pid"]), p["create_time"])
        ]

        # Preexisting session continuity check
        sessions_list = _http_call(f"{new_url}/v1/sessions", new_token)
        session_items = (
            sessions_list.get("sessions", sessions_list)
            if isinstance(sessions_list, dict)
            else sessions_list
        )
        found_preexisting = any(
            isinstance(s, dict) and str(s.get("id")) == session_id for s in session_items
        )
        pre_msgs = _http_call(
            f"{new_url}/v1/sessions/{session_id}/messages", new_token
        ).get("messages", [])
        pre_text = "\n".join(
            "\n".join(_texts(m.get("parts") or [])) for m in pre_msgs
        )
        turn1_token_preserved = baseline_secret in pre_text

        # Check whether provider server config persisted across upgrade
        providers_after = _http_call(f"{new_url}/v1/providers", new_token)
        provider_preserved = model.address in json.dumps(providers_after)

        upgrade_secret = f"upg-{secrets.token_hex(4)}"
        _log("Running post-upgrade Turn 2 in the SAME preexisting session...")
        turn2 = _send_turn_and_verify(
            new_url,
            new_token,
            model,
            session_id=session_id,
            filename="upgrade_notes.txt",
            secret_token=upgrade_secret,
            question="What is the post-upgrade verification code in upgrade_notes.txt?",
            ensure_provider=not provider_preserved,
        )

        # Assertions on in-place replacement
        replacements = {
            "desktop_exe_sha256_changed": (
                new_pack["desktop_exe_sha256"] != base_pack["desktop_exe_sha256"]
            ),
            "pack_manifest_sha256_changed": (
                (new_pack["pack_manifest"] or {}).get("sha256")
                != (base_pack["pack_manifest"] or {}).get("sha256")
            ),
            "pack_sha256_matches_new_manifest": (
                new_pack["pack_sha256_file"]
                == (new_pack["pack_manifest"] or {}).get("sha256")
            ),
            "pack_sha256_changed": (
                new_pack["pack_sha256_file"] != base_pack["pack_sha256_file"]
            ),
            "python_inside_bundled_runtime": (
                str(Path(new_meta["python_exe"]).resolve())
                .lower()
                .startswith(
                    str((install_dir / "data" / "bundled-runtime" / "gact-runtime").resolve()).lower()
                )
            ),
            "clio_agent_version_changed": new_meta["version"] != base_meta["version"],
            "app_version_changed": (
                new_app_version != base_app_version if new_app_version is not None else None
            ),
            "zero_old_baseline_survivors": len(old_survivors) == 0,
        }

        receipt["post_upgrade"] = {
            "app_version": new_app_version,
            "backend_metadata": new_meta,
            "pack_state": new_pack,
            "desktop_pid": new_desktop.pid,
            "backend_pid": new_backend.pid,
            "gact_port": new_port,
            "core_port": new_core_port,
            "runtime_state_dir": str(new_state_dir),
            "health_version": new_health.get("version"),
            "old_baseline_survivors": old_survivors,
            "replacement_checks": replacements,
            "session_continuity": {
                "session_id": session_id,
                "preexisting_session_found": found_preexisting,
                "preexisting_turn1_token_preserved": turn1_token_preserved,
                "provider_config_preserved": provider_preserved,
                "turn2": turn2,
            },
        }
        _log(f"Post-upgrade checks: {replacements}")

        # Ensure we have a live CDP-attached upgraded Desktop before running real quit_clio checks.
        if not inherited_cdp:
            _log(
                "NSIS RunAsUser relaunched without inherited CDP env; retiring that instance and "
                "relaunching upgraded Desktop with CDP enabled for real quit_clio teardown proof..."
            )
            _force_cleanup_remaining(install_dir, webview_dir, run_started)
            time.sleep(2.0)
            _launch_desktop(
                install_dir,
                cdp_port=cdp_port,
                webview_dir=webview_dir,
                log_path=evidence_dir / "upgraded-cdp-desktop.log",
            )
            new_desktop, new_backend, new_url, new_token, new_port, _ = (
                _wait_desktop_and_backend(install_dir, timeout=300.0)
            )
            new_app_version = cdp.wait_tauri_ready(timeout=120.0)
            receipt["post_upgrade"]["app_version_from_cdp_relaunch"] = new_app_version
            receipt["post_upgrade"]["replacement_checks"]["app_version_changed"] = (
                new_app_version != base_app_version
            )
            new_meta = _query_backend_metadata(new_backend)
            new_state_dir = Path(new_meta["runtime_state_dir"]).resolve()
            new_core_port = int(new_meta["clio_core_port"] or DEFAULT_CORE_PORT)

        # 7. Genuine other-client lease preservation check on real Desktop Quit (quit_clio)
        _log("Starting genuine external second client lease before real Desktop Quit...")
        external_client = _spawn_external_client_lease(new_state_dir)
        ext_pid = external_client.pid
        before_other_lease_snap = _snapshot_tree(
            new_desktop, install_dir, webview_dir, new_state_dir, new_port, new_core_port, run_started
        )
        core_pid_lease = before_other_lease_snap.get("core_pid")
        core_ct_lease = before_other_lease_snap.get("core_create_time")
        if not core_pid_lease:
            raise RuntimeError(
                f"Expected live clio-core daemon pidfile in {new_state_dir} before other-lease quit"
            )

        core_tree_pids = _tree_pids(int(core_pid_lease))
        ext_tree_pids = _tree_pids(ext_pid)
        core_listeners_before_other = _process_listening_sockets(int(core_pid_lease))
        core_tcp_ports_before_other = {int(r["port"]) for r in core_listeners_before_other}

        app_targets_other = [
            p
            for p in before_other_lease_snap["processes"]
            if int(p["pid"]) not in core_tree_pids
            and int(p["pid"]) not in ext_tree_pids
            and not any(
                tok in " ".join(p.get("cmdline") or []).lower()
                or tok in str(p.get("name") or "").lower()
                for tok in ("clio_run", "clio-run", "chimaera")
            )
        ]
        _log(
            f"Invoking REAL Desktop Quit (quit_clio) with external lease PID {ext_pid} active "
            f"(app_targets={len(app_targets_other)}, core_pid={core_pid_lease}, "
            f"core_tree={sorted(core_tree_pids)}, core_tcp_ports={sorted(core_tcp_ports_before_other)})..."
        )
        cdp.invoke("quit_clio", {}, timeout=30.0, allow_disconnect=True)
        other_app_survivors, other_quit_s = _wait_processes_exit(app_targets_other, timeout=60.0)
        time.sleep(2.5)
        core_preserved = _is_alive_pinned(int(core_pid_lease), core_ct_lease)
        gact_listener_after_other = _port_listening(new_port)
        core_listeners_after_other = _process_listening_sockets(int(core_pid_lease))
        core_tcp_ports_after_other = {int(r["port"]) for r in core_listeners_after_other}
        core_listener_preserved = (
            core_tcp_ports_before_other.issubset(core_tcp_ports_after_other)
            if core_tcp_ports_before_other
            else None
        )

        # Clean up external second client lease before true last-client Quit test
        external_client.terminate()
        try:
            external_client.wait(timeout=10)
        except subprocess.TimeoutExpired:
            external_client.kill()
        (new_state_dir / "clio-runtime.clients" / str(ext_pid)).unlink(missing_ok=True)
        external_client = None

        receipt["other_lease_quit"] = {
            "external_client_pid": ext_pid,
            "external_client_exe": sys.executable,
            "core_tree_pids": sorted(core_tree_pids),
            "before_quit_snapshot": before_other_lease_snap,
            "before_quit_core_listeners": core_listeners_before_other,
            "quit_trigger": "tauri_ipc:quit_clio",
            "quit_seconds": other_quit_s,
            "after_quit_owned_app_survivors": other_app_survivors,
            "after_quit_gact_listener_alive": gact_listener_after_other,
            "after_quit_core_daemon_preserved": core_preserved,
            "after_quit_core_listeners": core_listeners_after_other,
            "after_quit_core_listener_preserved": core_listener_preserved,
            "core_transport": (
                "tcp" if core_tcp_ports_before_other else "local_ipc_no_tcp_listener"
            ),
        }
        _log(
            f"Other-lease quit done in {other_quit_s}s: app_survivors={len(other_app_survivors)}, "
            f"gact_listening={gact_listener_after_other}, core_preserved={core_preserved}, "
            f"core_listeners_before={len(core_listeners_before_other)}, "
            f"core_listeners_after={len(core_listeners_after_other)}"
        )

        # 8. True last-client real Desktop Quit (quit_clio) full teardown proof
        _log("Relaunching upgraded Desktop as SOLE client for true last-client Quit proof...")
        _launch_desktop(
            install_dir,
            cdp_port=cdp_port,
            webview_dir=webview_dir,
            log_path=evidence_dir / "last-client-desktop.log",
        )
        final_desktop, final_backend, final_url, final_token, final_port, _ = (
            _wait_desktop_and_backend(install_dir, timeout=300.0)
        )
        cdp.wait_tauri_ready(timeout=120.0)
        final_meta = _query_backend_metadata(final_backend)
        final_state_dir = Path(final_meta["runtime_state_dir"]).resolve()
        final_core_port = int(final_meta["clio_core_port"] or DEFAULT_CORE_PORT)

        quit_secret = f"quit-{secrets.token_hex(4)}"
        _log("Running Turn 3 (real MCP read_file) right before last-client Quit...")
        turn3 = _send_turn_and_verify(
            final_url,
            final_token,
            model,
            session_id=session_id,
            filename="quit_notes.txt",
            secret_token=quit_secret,
            question="What is the final quit check code in quit_notes.txt?",
        )

        before_final_snap = _snapshot_tree(
            final_desktop,
            install_dir,
            webview_dir,
            final_state_dir,
            final_port,
            final_core_port,
            run_started,
        )
        _log(
            f"Before last-client Quit: processes={len(before_final_snap['processes'])}, "
            f"listeners={len(before_final_snap['listeners'])}, "
            f"leases={list(before_final_snap['client_leases'])}"
        )

        core_pid_final = before_final_snap.get("core_pid")
        core_listeners_before_last = (
            _process_listening_sockets(int(core_pid_final)) if core_pid_final else []
        )
        boot_log_offset = boot_log.stat().st_size if boot_log.is_file() else 0

        _log("Invoking REAL last-client Desktop Quit (quit_clio)...")
        cdp.invoke("quit_clio", {}, timeout=30.0, allow_disconnect=True)
        final_survivors, final_quit_s = _wait_processes_exit(
            before_final_snap["processes"], timeout=60.0
        )
        time.sleep(3.0)

        # Full system forensic sweep after last-client Quit
        install_dir_survivors = [
            _describe_proc(p) for p in _find_processes_under(install_dir, webview_dir=webview_dir)
        ]
        core_survivors = [_describe_proc(p) for p in _find_core_processes(run_started)]
        final_ports = {
            final_port,
            *range(final_core_port, final_core_port + CORE_PORT_BLOCK),
            *(int(r["port"]) for r in before_final_snap.get("listeners") or []),
            *(int(r["port"]) for r in core_listeners_before_last),
        }
        listener_survivors = _listening_sockets(final_ports)
        last_quit_boot_segment = _read_boot_log_since(boot_log, boot_log_offset)
        last_quit_boot_lines = last_quit_boot_segment.splitlines()
        managed_shutdown_requested_logged = (
            "managed.shutdown_requested" in last_quit_boot_segment
        )
        runtime_released_logged = (
            "runtime.release_after_drain outcome=released" in last_quit_boot_segment
        )
        managed_shutdown_complete_logged = (
            "managed.shutdown_complete owner=desktop outcome=exit" in last_quit_boot_segment
        )
        core_hard_kill_logged = "required a hard kill on quit" in last_quit_boot_segment
        credential_file_removed = not _credential_file_exists(final_state_dir, final_port)

        receipt["last_client_quit"] = {
            "turn3": turn3,
            "before_quit_snapshot": before_final_snap,
            "before_quit_core_listeners": core_listeners_before_last,
            "quit_trigger": "tauri_ipc:quit_clio",
            "quit_seconds": final_quit_s,
            "after_quit_recorded_survivors": final_survivors,
            "after_quit_install_dir_survivors": install_dir_survivors,
            "after_quit_core_survivors": core_survivors,
            "after_quit_listener_survivors": listener_survivors,
            "after_quit_remaining_leases": _list_client_leases(final_state_dir),
            "clean_shutdown_checks": {
                "managed_shutdown_requested_logged": managed_shutdown_requested_logged,
                "runtime_released_logged": runtime_released_logged,
                "managed_shutdown_complete_logged": managed_shutdown_complete_logged,
                "core_hard_kill_logged": core_hard_kill_logged,
                "credential_file_removed": credential_file_removed,
            },
            "boot_log_last_quit_lines": last_quit_boot_lines[-80:],
        }
        _log(
            f"Last-client quit done in {final_quit_s}s: recorded_survivors={len(final_survivors)}, "
            f"install_dir_survivors={len(install_dir_survivors)}, "
            f"core_survivors={len(core_survivors)}, listener_survivors={len(listener_survivors)}, "
            f"runtime_released={runtime_released_logged}, "
            f"shutdown_complete={managed_shutdown_complete_logged}, "
            f"core_hard_kill={core_hard_kill_logged}, cred_removed={credential_file_removed}"
        )

        # Evaluate overall pass/fail strictly
        failures: list[str] = []
        for check_name, passed in replacements.items():
            if check_name == "clio_agent_version_changed" and args.allow_same_python_version:
                continue
            if passed is not True:
                failures.append(f"replacement_check:{check_name}={passed}")
        if not found_preexisting:
            failures.append("session_continuity:preexisting_session_missing")
        if not turn1_token_preserved:
            failures.append("session_continuity:turn1_token_missing")
        if other_app_survivors:
            failures.append(f"other_lease_quit:app_survivors={len(other_app_survivors)}")
        if gact_listener_after_other:
            failures.append("other_lease_quit:gact_listener_still_open")
        if not core_preserved:
            failures.append("other_lease_quit:core_daemon_not_preserved")
        if core_listener_preserved is False:
            failures.append("other_lease_quit:core_listener_not_preserved")
        if final_survivors:
            failures.append(f"last_client_quit:recorded_survivors={len(final_survivors)}")
        if install_dir_survivors:
            failures.append(f"last_client_quit:install_dir_survivors={len(install_dir_survivors)}")
        if core_survivors:
            failures.append(f"last_client_quit:core_survivors={len(core_survivors)}")
        if listener_survivors:
            failures.append(f"last_client_quit:listener_survivors={len(listener_survivors)}")
        if args.require_clean_shutdown:
            if not runtime_released_logged:
                failures.append("last_client_quit:runtime_release_not_logged")
            if not managed_shutdown_complete_logged:
                failures.append("last_client_quit:managed_shutdown_complete_not_logged")
            if core_hard_kill_logged:
                failures.append("last_client_quit:core_required_hard_kill")
            if not credential_file_removed:
                failures.append("last_client_quit:credential_file_not_removed")

        receipt["failures"] = failures
        receipt["status"] = "passed" if not failures else "failed"
    except Exception as exc:  # noqa: BLE001
        receipt["status"] = "error"
        receipt["errors"].append(f"{type(exc).__name__}: {exc}")
        _log(f"ERROR: {type(exc).__name__}: {exc}")
    finally:
        if external_client is not None:
            try:
                external_client.terminate()
                external_client.wait(timeout=5)
            except Exception:  # noqa: BLE001
                external_client.kill()
        model.close()
        if boot_log.is_file():
            try:
                (evidence_dir / "backend-boot.log").write_bytes(boot_log.read_bytes())
            except OSError:
                pass
        (evidence_dir / "proof-receipt.json").write_text(
            json.dumps(receipt, indent=2, default=str), encoding="utf-8"
        )
        # Only force-cleanup after the receipt has recorded any survivors honestly
        _force_cleanup_remaining(install_dir, webview_dir, run_started)
        if wv2_policy_set:
            _clear_hosted_webview2_cdp_policy()

    print(json.dumps(receipt, indent=2, default=str))
    return 0 if receipt["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
