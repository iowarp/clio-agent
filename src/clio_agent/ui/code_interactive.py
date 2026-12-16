"""``clio code -i``: attach the local TTY to a server-fenced interactive fx PTY."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from websockets import ConnectionClosed, Subprotocol, connect

from clio_agent.gact.workspaces import DEFAULT_WORKSPACE_ID

logger = logging.getLogger(__name__)
_SIGNALS = (signal.SIGWINCH, signal.SIGTERM, signal.SIGHUP)
_SIG_ERR = (NotImplementedError, ValueError, OSError)


def _resolve_thread(client: Any, args: argparse.Namespace, resume_id: str) -> dict[str, Any]:
    def ls(q: dict[str, str] | None = None) -> list[dict[str, Any]]:
        rows = client._request("GET", "/v1/code/sessions", params=q).json().get("sessions") or ()
        return [dict(s) for s in rows]

    if resume_id:
        hits = [s for s in ls() if str(s.get("id") or "").startswith(resume_id)]
        fb = hits[0] if len(hits) == 1 else None
        if hit := next((s for s in hits if s.get("id") == resume_id), fb):
            return hit
        ids = ", ".join(str(s["id"]) for s in hits[:5])
        msg = f"ambiguous prefix {resume_id!r}: {ids}" if hits else f"thread not found: {resume_id}"
        raise ValueError(msg)

    cmd = ["git", "rev-parse", "--show-toplevel"]
    out = subprocess.run(cmd, capture_output=True, text=True, check=False).stdout.strip()
    raw = args.repo or out
    repo = str(Path(raw).expanduser().resolve()) if raw else ""
    if args.continue_latest:
        if not (found := (ls({"repo_root": repo}) if repo else []) or ls()):
            raise ValueError("no existing Code thread to continue; run 'clio code -i' first")
        return max(found, key=lambda s: str(s.get("updated_at") or s.get("created_at") or ""))

    prov, _, mod = args.model.partition("/")
    body: dict[str, Any] = {"workspace_id": args.workspace, "create_worktree": True}
    body.update(repo_path=repo or str(Path.cwd().resolve()), engine_id="fx")
    if prov and mod:
        body["model"] = {"provider_id": prov, "model_id": mod}
    return dict(client._request("POST", "/v1/code/sessions", json=body).json())


async def _attach(ws_uri: str, headers: dict[str, str]) -> tuple[int | None, str | None, bool]:
    """Bridge local TTY stdin/stdout and SIGWINCH to the remote PTY WebSocket."""
    import termios  # noqa: PLC0415
    import tty  # noqa: PLC0415

    in_fd, loop = sys.stdin.fileno(), asyncio.get_running_loop()
    saved = termios.tcgetattr(in_fd) if os.isatty(in_fd) else None
    out_q: asyncio.Queue[str | None] = asyncio.Queue()
    exit_code: int | None = None
    error: str | None = None
    terminated = False

    def on_stdin() -> None:
        try:
            raw = os.read(in_fd, 4096)
        except BlockingIOError:
            return
        except OSError:
            raw = b""
        if raw:
            out_q.put_nowait(json.dumps({"type": "input", "data": raw.decode("utf-8", "replace")}))
        else:
            with contextlib.suppress(OSError, ValueError):  # stdin fd closed
                loop.remove_reader(in_fd)

    def on_resize() -> None:
        c, r = shutil.get_terminal_size((80, 24))
        out_q.put_nowait(json.dumps({"type": "resize", "cols": max(2, c), "rows": max(1, r)}))

    def on_term() -> None:
        nonlocal terminated
        terminated = True
        out_q.put_nowait(None)

    async def send_loop(ws: Any) -> None:
        while (frame := await out_q.get()) is not None:
            await ws.send(frame)

    async def recv_loop(ws: Any) -> None:
        nonlocal exit_code, error
        async for msg in ws:
            if isinstance(msg, bytes):
                sys.stdout.buffer.write(msg)
                sys.stdout.buffer.flush()
            else:
                with contextlib.suppress(ValueError):  # ignore malformed control frame
                    data = json.loads(msg)
                    if isinstance(data, dict) and data.get("type") == "exit":
                        rc = data.get("exit_code")
                        exit_code = rc if isinstance(rc, int) else 0
                        return
                    if isinstance(data, dict) and data.get("type") == "error":
                        error = str(data.get("message") or data.get("reason") or "terminal error")
                        return

    try:
        sub = [Subprotocol("clio.terminal.v1")]
        async with connect(ws_uri, subprotocols=sub, additional_headers=headers or None) as ws:
            if saved:
                tty.setraw(in_fd)
            with contextlib.suppress(OSError, ValueError):  # non-selectable stdin (e.g. /dev/null)
                loop.add_reader(in_fd, on_stdin)
            for sig, fn in zip(_SIGNALS, (on_resize, on_term, on_term), strict=True):
                with contextlib.suppress(*_SIG_ERR):  # non-main thread
                    loop.add_signal_handler(sig, fn)
            tasks = [loop.create_task(send_loop(ws)), loop.create_task(recv_loop(ws))]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    except ConnectionClosed as exc:
        if exit_code is None and not terminated:
            error = f"terminal stream disconnected ({exc.reason or f'code {exc.code}'})"
    finally:
        with contextlib.suppress(OSError, ValueError):  # stdin fd teardown
            loop.remove_reader(in_fd)
        for sig in _SIGNALS:
            with contextlib.suppress(*_SIG_ERR):  # signal teardown
                loop.remove_signal_handler(sig)
        if saved:
            with contextlib.suppress(OSError, termios.error):  # best-effort TTY restore on exit
                termios.tcsetattr(in_fd, termios.TCSADRAIN, saved)
    return exit_code, error, terminated


def run_interactive_code(arguments: Sequence[str]) -> int:
    """Run ``clio code -i [--continue | resume <thread>]`` and return the exit code."""
    from clio_agent.client import ClioAPIError, ClioClient, ClioOptions, ClioSDKError  # noqa: PLC0415

    p = argparse.ArgumentParser(prog="clio code -i")
    p.add_argument("target", nargs="*", help="optional 'resume <thread>'")
    p.add_argument("-c", "--continue", dest="continue_latest", action="store_true")
    for flag in ("--url", "--repo", "--model", "--who"):
        p.add_argument(flag, default="")
    p.add_argument("--workspace", default=DEFAULT_WORKSPACE_ID)
    args, client = p.parse_args(list(arguments)), None
    try:
        if sys.platform == "win32":
            raise ValueError("requires a POSIX terminal.")
        t = args.target
        if t and not ((len(t) == 2 and t[0] == "resume") or (len(t) == 1 and t[0] != "resume")):
            raise ValueError("expected 'resume <thread>' or no positional arguments")
        resume_id = t[-1].strip() if t else ""
        if resume_id and args.continue_latest:
            raise ValueError("pass either --continue or 'resume <thread>', not both")
        opts = ClioOptions(url=args.url, banner=False, require_provider=False)
        client = ClioClient(opts, timeout=180.0)
        thread = _resolve_thread(client, args, resume_id)
        sid, (c, r) = str(thread["id"]), shutil.get_terminal_size((80, 24))
        cols, rows = max(2, c), max(1, r)
        prov, _, mod = args.model.partition("/")
        who = args.who.strip() or os.environ.get("USER") or "cli"
        req: dict[str, Any] = {"who": who, "cols": cols, "rows": rows}
        if prov and mod:
            req["provider_id"], req["model_id"] = prov, mod
        url = f"/v1/code/sessions/{sid}/interactive"
        lease = client._request("POST", url, json=req).json()
        base = client.options.base_url.rstrip("/").replace("http", "ws", 1)
        path = str(lease["stream_path"])
        ws_uri = f"{base}{path}{'&' if '?' in path else '?'}cols={cols}&rows={rows}"
        tok = client.options.resolved_token()
        hdrs = {"Authorization": f"Bearer {tok}"} if tok else {}
        code, error, terminated = asyncio.run(_attach(ws_uri, hdrs))
        if terminated:
            try:
                client._request("DELETE", url, ok_statuses=(404,))
            except (ClioSDKError, OSError) as exc:
                logger.warning("code_interactive_close reason=delete sid=%s err=%r", sid, exc)
        if error:
            print(f"\nclio code -i: {error}", file=sys.stderr)
        meta = (thread.get("metadata") or {}).get("code") or {}
        br = str(meta.get("branch") or "")
        wt = str(meta.get("worktree_path") or meta.get("repo_root") or "")
        changes = "changes: unavailable"
        try:
            st = client._request("GET", f"/v1/code/sessions/{sid}/git/status").json()
            br, wt = str(st.get("branch") or br), str(st.get("worktree_path") or wt)
            files = st.get("files") or []
            ins = sum(int(f.get("insertions") or 0) for f in files)
            dels = sum(int(f.get("deletions") or 0) for f in files)
            n = len(files)
            changes = f"changes: {n} file(s), +{ins} -{dels}" if n else "changes: clean"
        except (ClioSDKError, OSError, ValueError) as exc:
            logger.warning("code_interactive_summary reason=git_status sid=%s err=%r", sid, exc)
        print(f"\nthread: {sid}\nbranch: {br or '(detached)'}\nworktree: {wt}\n{changes}")
        return 143 if terminated else (code if code is not None else (1 if error else 0))
    except (ClioAPIError, ClioSDKError, ValueError) as exc:
        msg = f"({exc.error}): {exc.info.message}" if isinstance(exc, ClioAPIError) else f": {exc}"
        print(f"clio code -i{msg}", file=sys.stderr)
        return 2
    finally:
        if client is not None:
            client.close()


__all__ = ["run_interactive_code"]
