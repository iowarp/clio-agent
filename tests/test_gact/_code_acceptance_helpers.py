"""Shared harness and helpers for the deterministic Code acceptance suite."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent import paths
from clio_agent.gact.acp import (
    AcpEngineSpec,
    AcpModelProxy,
    AcpSupervisor,
    engines,
    register_custom_engine,
)
from clio_agent.gact.acp import proxy_session as proxy_session_mod
from clio_agent.gact.app import build_app
from clio_agent.providers.http_wire import WireRoute
from tests.equivalence.fake_agent import FakeClioAgent

FAKE_ACP_SERVER = Path(__file__).resolve().parent / "fake_acp_server.py"


class MockedAcpModelProxy(AcpModelProxy):
    """Loopback ACP model proxy backed by an offline mock HTTP upstream."""

    def __init__(self, **kwargs: Any) -> None:
        transport = httpx.MockTransport(
            lambda _req: httpx.Response(
                200,
                json={
                    "id": "cmpl_proxy",
                    "choices": [{"message": {"role": "assistant", "content": "proxied"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost_usd": 0.001},
                },
            )
        )
        super().__init__(**kwargs, upstream_transport=transport)


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return out.stdout.strip()


def init_git_repo(repo_dir: Path, *, seed_files: dict[str, str] | None = None) -> Path:
    """Create a committed git repository on branch ``main``."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    git(repo_dir, "init", "-b", "main")
    git(repo_dir, "config", "user.email", "tester@clio.local")
    git(repo_dir, "config", "user.name", "CLIO Tester")
    files = seed_files or {"README.md": "# test repo\n", "main.py": "x = 1\n"}
    for rel, content in files.items():
        target = repo_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(repo_dir, "add", ".")
    git(repo_dir, "commit", "-m", "initial commit")
    return repo_dir


def init_git_repo_with_remote(root: Path) -> tuple[Path, Path]:
    """Create a committed git repository paired with a local bare ``origin`` remote."""
    bare = root / "remote.git"
    bare.mkdir(parents=True, exist_ok=True)
    git(bare, "init", "--bare")
    repo = init_git_repo(root / "repo")
    git(repo, "remote", "add", "origin", str(bare))
    return repo, bare


def make_fake_fx_bin(tmp_path: Path) -> Path:
    """Write an executable shim that runs ``fake_acp_server.py`` as the ``fx`` binary."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    shim = tmp_path / "fake-fx"
    shim.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_ACP_SERVER}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return shim


def install_fake_fx(
    monkeypatch: Any,
    tmp_path: Path,
    *,
    resume: bool = True,
    steer_style: str = "fx",
    no_hooks: bool = False,
    sessions_file: Path | None = None,
    mock_proxy: bool = True,
) -> Path:
    """Point built-in ``fx`` (via ``CLIO_FX_BIN``) and custom ``fake-acp`` at the fake server."""
    shim = make_fake_fx_bin(tmp_path)
    monkeypatch.setenv("CLIO_FX_BIN", str(shim))
    monkeypatch.setenv("FAKE_ACP_RESUME", "1" if resume else "0")
    monkeypatch.setenv("FAKE_ACP_STEER_STYLE", steer_style)
    monkeypatch.setenv("FAKE_ACP_NO_HOOKS", "1" if no_hooks else "0")
    if sessions_file is not None:
        monkeypatch.setenv("FAKE_ACP_SESSIONS_FILE", str(sessions_file))
    else:
        monkeypatch.delenv("FAKE_ACP_SESSIONS_FILE", raising=False)
    register_custom_engine(
        AcpEngineSpec(
            id="fake-acp",
            name="Fake ACP (test)",
            command=sys.executable,
            args=(str(FAKE_ACP_SERVER),),
            auth_mode="native",
            supports_steer=True,
            supports_load=True,
            supports_images=True,
        )
    )
    if mock_proxy:
        monkeypatch.setattr(proxy_session_mod, "AcpModelProxy", MockedAcpModelProxy)
        monkeypatch.setattr(
            proxy_session_mod,
            "wire_route",
            lambda _pid, **_: WireRoute(
                "https://mock.upstream/v1",
                "openai-chat-completions",
                {"authorization": "Bearer sk-mock"},
            ),
        )
    return shim


def build_acceptance_app(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    sessions_path: Path | None = None,
    instance_home: Path | None = None,
    workspace: Path | None = None,
) -> FastAPI:
    """Build a real GACT FastAPI app with isolated state and unconfined test ACP supervisor."""
    home = instance_home or (tmp_path / "instance_home")
    home.mkdir(parents=True, exist_ok=True)
    ws = workspace or (tmp_path / "workspace")
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("CLIO_DEFAULT_WORKSPACE", str(ws))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setattr(paths, "instance_home", lambda: home, raising=False)
    monkeypatch.setattr(paths, "user_state_dir", lambda: home / "state", raising=False)
    monkeypatch.setattr(paths, "user_data_dir", lambda: home / "data", raising=False)
    app = build_app(
        sessions_path=sessions_path or (home / "sessions.json"),
        agent=FakeClioAgent(answer="unused"),
    )
    app.state.instance_home = home
    app.state.acp_supervisor = AcpSupervisor(app, instance_home=home, confine=False)
    return app


def until(check: Callable[[], Any], what: str, *, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


async def async_until(check: Callable[[], Any], what: str, *, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if found := check():
            return found
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def events_of(app: FastAPI, sid: str, kind: str, cursor: int = 0) -> list[dict[str, Any]]:
    return [
        ev.payload
        for ev in app.state.bus.session_events_since(sid, cursor=cursor + 1)
        if ev.type == kind
    ]


def read_ws_until(
    ws: Any, needle: str = "", *, control: str = ""
) -> tuple[str, list[dict[str, Any]]]:
    text, controls = "", []
    for _ in range(250):
        frame = ws.receive()
        if frame.get("bytes"):
            text += frame["bytes"].decode("utf-8", errors="replace")
        elif frame.get("text"):
            controls.append(json.loads(frame["text"]))
        if (needle and needle in text) or (
            control and controls and controls[-1]["type"] == control
        ):
            return text, controls
    raise AssertionError(f"never saw {needle!r}/{control!r} in {text!r} {controls!r}")


def upload_resource(
    app: FastAPI, name: str, data: bytes, workspace_id: str = "ws_default"
) -> dict[str, str]:
    store = app.state.resource_store
    record, _ = store.create_or_resume(
        workspace_id=workspace_id, name=name, declared_size=len(data)
    )
    return {"resource_id": store.append(record.id, offset=0, data=data).id}


def wait_interaction(
    client: TestClient, sid: str, kind: str, *, timeout: float = 10.0
) -> dict[str, Any]:
    def find() -> dict[str, Any] | None:
        resp = client.get(f"/v1/sessions/{sid}/interactions")
        if resp.status_code != 200:
            return None
        for row in resp.json().get("interactions", []):
            if row.get("kind") == kind and row.get("status") == "pending":
                return row
        return None

    return until(find, f"pending {kind} interaction on {sid}", timeout=timeout)


def saved_engines_guard() -> dict[str, AcpEngineSpec]:
    return dict(engines._CUSTOM_ENGINES)


def restore_engines(saved: dict[str, AcpEngineSpec]) -> None:
    engines._CUSTOM_ENGINES.clear()
    engines._CUSTOM_ENGINES.update(saved)
