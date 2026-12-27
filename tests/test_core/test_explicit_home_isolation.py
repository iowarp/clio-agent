"""Explicit CLIO home overrides isolate an instance from legacy stores (#2375).

Covers the shared path-resolution boundary (:mod:`clio_agent.paths`), the GACT app
store/trace/transcript/migration wiring (:mod:`clio_agent.gact.app`,
:mod:`clio_agent.gact.store_migrations`), and host Core runtime discovery
(:mod:`clio_agent.arc.home_runtime`, :mod:`clio_agent.arc.clio_core_effective_runtime`).
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from clio_agent import path_migration, paths
from clio_agent.arc import clio_core_config, clio_core_effective_runtime, home_runtime
from clio_agent.gact import conversation_restart_hold, store_migrations
from clio_agent.gact.app import build_app
from clio_agent.gact.sessions import SessionStore


@pytest.fixture(autouse=True)
def _fresh_home_runtime_selection() -> Iterator[None]:
    """Simulate a fresh process instead of inheriting the test worker's selected daemon."""
    home_runtime.reset()
    yield
    home_runtime.reset()


def _isolate_os_home(monkeypatch: pytest.MonkeyPatch, fake_home: Path) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("LOCALAPPDATA", str(fake_home / "AppData" / "Local"))
    monkeypatch.setenv("APPDATA", str(fake_home / "AppData" / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(fake_home / ".local" / "share"))
    monkeypatch.setenv("XDG_STATE_HOME", str(fake_home / ".local" / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(fake_home / ".cache"))


def _clear_home_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CLIO_AGENT_HOME",
        "CLIO_USER_DIR",
        "CLIO_AGENT_CONFIG_DIR",
        "CLIO_AGENT_DATA_DIR",
        "CLIO_AGENT_STATE_DIR",
        "CLIO_AGENT_CACHE_DIR",
        "CLIO_HOST_STATE_DIR",
        "CLIO_RUNTIME_STATE_DIR",
        "CLIO_SESSIONS_PATH",
        "CLIO_DESKTOP_MANAGED",
    ):
        monkeypatch.delenv(key, raising=False)


def _seed_legacy_cwd_store(cwd: Path) -> Path:
    legacy_root = cwd / ".clio" / "agent"
    (legacy_root / "arc").mkdir(parents=True)
    (legacy_root / "arc" / "sentinel.txt").write_text("legacy-arc", encoding="utf-8")
    (legacy_root / "messages").mkdir(parents=True)
    (legacy_root / "semantic_traces").mkdir(parents=True)
    (legacy_root / "artifact_provenance").mkdir(parents=True)

    session_id = "sess_legacy_unrelated"
    (legacy_root / "sessions.json").write_text(
        json.dumps(
            {
                session_id: {
                    "id": session_id,
                    "title": "Unrelated legacy session",
                    "created_at": 1700000000.0,
                    "updated_at": 1700000010.0,
                    "status": "running",
                    "metadata": {"status": "running"},
                }
            }
        ),
        encoding="utf-8",
    )
    (legacy_root / "messages" / f"{session_id}.json").write_text(
        json.dumps(
            [
                {
                    "id": "msg_1",
                    "role": "user",
                    "content": "legacy turn",
                    "created_at": 1700000001.0,
                }
            ]
        ),
        encoding="utf-8",
    )
    (legacy_root / "semantic_traces" / f"{session_id}.semantic.jsonl").write_text(
        json.dumps(
            {
                "event_type": "turn.started",
                "session_id": session_id,
                "seq": 1,
                "ts": 1700000001.0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (legacy_root / "message_intents.json").write_text(
        json.dumps(
            {
                session_id: {
                    "intent_id": "intent_legacy",
                    "text": "do not replay",
                }
            }
        ),
        encoding="utf-8",
    )
    return legacy_root


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


def test_explicit_home_isolates_app_stores_migrations_and_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fresh explicit CLIO_AGENT_HOME ignores cwd .clio/agent across start and restart."""
    _clear_home_env(monkeypatch)
    legacy_cwd = tmp_path / "repo_with_legacy"
    legacy_root = _seed_legacy_cwd_store(legacy_cwd)
    before = _snapshot_tree(legacy_root)

    fake_user_home = tmp_path / "fake_home"
    legacy_host_dir = fake_user_home / ".clio" / "hosts" / clio_core_config.host_key()
    legacy_host_dir.mkdir(parents=True)
    (legacy_host_dir / "state.json").write_text('{"pid": 99999}', encoding="utf-8")
    _isolate_os_home(monkeypatch, fake_user_home)

    explicit_home = tmp_path / "fresh_home"
    monkeypatch.setenv("CLIO_AGENT_HOME", str(explicit_home))
    monkeypatch.setenv("CLIO_HOST_STATE_DIR", str(explicit_home / "host-state"))
    monkeypatch.chdir(legacy_cwd)

    assert paths.arc_data_dir() == explicit_home / "data" / "arc"
    assert home_runtime.host_runtime_dir(create=False) == (
        explicit_home / "host-state" / "core-hosts" / clio_core_config.host_key()
    )
    assert clio_core_effective_runtime.runtime_state_path() == (
        explicit_home / "data" / "core-runtime" / clio_core_config.host_key()
    )
    assert clio_core_effective_runtime.runtime_state_path(
        env={
            "CLIO_AGENT_HOME": str(explicit_home / "other"),
            "CLIO_HOST_STATE_DIR": str(explicit_home / "host-state"),
        }
    ) == (explicit_home / "host-state" / "core-hosts" / clio_core_config.host_key())

    # First start and simulated restart must both remain isolated and leave legacy untouched.
    for _boot in range(2):
        app = build_app()
        assert app.state.sessions._path == explicit_home / "state" / "server" / "sessions.json"
        assert app.state.message_store._path == explicit_home / "state" / "server" / "messages"
        assert app.state.semantic_trace_backend.replay_paths == (
            explicit_home / "state" / "traces" / "semantic_traces",
        )
        assert app.state.context_files_path == (
            explicit_home / "state" / "server" / "context_files.json"
        )
        assert app.state.sessions.ids() == []
        assert app.state.message_store.session_ids() == []
        assert store_migrations._legacy_sessions_file(app) is None
        assert app.state.sessions.import_legacy() == {"sessions": 0}
        assert not conversation_restart_hold.is_held(app.state.sessions, "sess_legacy_unrelated")

    assert _snapshot_tree(legacy_root) == before


@pytest.mark.parametrize(
    ("env_var", "expected_arc_under_override", "expected_sessions_under_override"),
    [
        ("CLIO_USER_DIR", True, True),
        ("CLIO_AGENT_DATA_DIR", True, False),
        ("CLIO_AGENT_STATE_DIR", False, True),
    ],
)
def test_role_and_user_dir_overrides_isolate_their_own_legacy_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_var: str,
    expected_arc_under_override: bool,
    expected_sessions_under_override: bool,
) -> None:
    """CLIO_USER_DIR and role-specific overrides block legacy fallback for their own role."""
    _clear_home_env(monkeypatch)
    legacy_cwd = tmp_path / "repo_with_legacy"
    legacy_root = _seed_legacy_cwd_store(legacy_cwd)
    override = tmp_path / f"override_{env_var.lower()}"
    monkeypatch.setenv(env_var, str(override))
    monkeypatch.chdir(legacy_cwd)

    arc_dir = paths.arc_data_dir()
    app = build_app()
    sessions_path = app.state.sessions._path

    if expected_arc_under_override:
        assert override in arc_dir.parents or arc_dir == override
    else:
        assert arc_dir == legacy_root / "arc"

    assert sessions_path is not None
    if expected_sessions_under_override:
        assert override in sessions_path.parents
    else:
        assert sessions_path == legacy_root / "sessions.json"


def test_unset_home_preserves_legacy_cwd_and_host_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without an explicit home override, existing cwd .clio/agent and ~/.clio/hosts stay active."""
    _clear_home_env(monkeypatch)
    legacy_cwd = tmp_path / "repo_with_legacy"
    legacy_root = _seed_legacy_cwd_store(legacy_cwd)
    fake_user_home = tmp_path / "fake_home"
    legacy_host_dir = fake_user_home / ".clio" / "hosts" / clio_core_config.host_key()
    legacy_host_dir.mkdir(parents=True)
    _isolate_os_home(monkeypatch, fake_user_home)
    monkeypatch.chdir(legacy_cwd)

    assert paths.arc_data_dir() == legacy_root / "arc"
    assert home_runtime.host_runtime_dir(create=False) == legacy_host_dir
    unset_env = dict(os.environ)
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "other_process_home"))
    assert clio_core_effective_runtime.runtime_state_path(env=unset_env) == legacy_host_dir
    monkeypatch.delenv("CLIO_AGENT_HOME", raising=False)

    app = build_app()
    assert app.state.sessions._path == legacy_root / "sessions.json"
    assert app.state.message_store._path == legacy_root / "messages"
    assert app.state.semantic_trace_backend.replay_paths == (legacy_root / "semantic_traces",)
    assert store_migrations._legacy_sessions_file(app) == legacy_root / "sessions.json"


def test_direct_path_overrides_and_explicit_migration_remain_preserved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct path overrides still win over explicit home, and migrate-paths still plans moves."""
    _clear_home_env(monkeypatch)
    legacy_cwd = tmp_path / "repo_with_legacy"
    legacy_root = _seed_legacy_cwd_store(legacy_cwd)
    explicit_home = tmp_path / "explicit_home"
    monkeypatch.setenv("CLIO_AGENT_HOME", str(explicit_home))
    monkeypatch.chdir(legacy_cwd)

    # Direct CLIO_SESSIONS_PATH override wins even with CLIO_AGENT_HOME set.
    override_dir = tmp_path / "custom_sessions"
    override_dir.mkdir(parents=True)
    override_file = override_dir / "sessions.json"
    override_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLIO_SESSIONS_PATH", str(override_file))
    app_env = build_app()
    assert app_env.state.sessions._path == override_file
    assert store_migrations._legacy_sessions_file(app_env) == override_file
    monkeypatch.delenv("CLIO_SESSIONS_PATH", raising=False)

    # Explicit build_app(sessions_path=...) wins even if cwd has legacy sessions.json.
    direct_file = tmp_path / "direct_arg" / "sessions.json"
    app_arg = build_app(sessions_path=direct_file)
    assert app_arg.state.sessions._path == direct_file
    assert store_migrations._legacy_sessions_file(app_arg) is None

    # Explicit path migration continues to plan relocation from legacy server root.
    moves = path_migration.plan(server=legacy_cwd)
    sources = {m.source for m in moves}
    assert legacy_root / "sessions.json" in sources
    assert legacy_root / "arc" in sources


def test_legitimate_recovery_in_explicit_homes_own_store_is_not_suppressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sessions belonging to the explicit home's own store still participate in restart recovery."""
    _clear_home_env(monkeypatch)
    legacy_cwd = tmp_path / "repo_with_legacy"
    _seed_legacy_cwd_store(legacy_cwd)

    explicit_home = tmp_path / "own_home"
    monkeypatch.setenv("CLIO_AGENT_HOME", str(explicit_home))
    monkeypatch.chdir(legacy_cwd)

    app = build_app()
    own_sessions: SessionStore = app.state.sessions
    own = own_sessions.create(workspace_id="ws_test", title="Own session")
    own_sessions.update(own.id, status="running")

    # Restart hold still operates normally on the explicit home's own session.
    class _StubHistory:
        def pending_mail(self, _sid: str) -> tuple[object, ...]:
            return ()

    app.state.task_history = _StubHistory()
    held = conversation_restart_hold.hold(
        app,
        own.id,
        boot_id="boot_1",
        restarted_at="2026-07-01T00:00:00+00:00",
        interrupted=True,
        emit_marker=False,
    )
    assert held is True
    assert conversation_restart_hold.is_held(own_sessions, own.id) is True
    conversation_restart_hold.release(own_sessions, own.id, boot_id="boot_1")
    assert conversation_restart_hold.is_held(own_sessions, own.id) is False
    assert own_sessions.get("sess_legacy_unrelated") is None


def _clear_kit_storage_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "CLIO_KIT_DATA_DIR",
        "CLIO_KIT_CACHE_DIR",
        "CLIO_KIT_LEGACY_DATA_FALLBACK",
    ):
        monkeypatch.delenv(key, raising=False)


def test_clio_kit_data_dir_defaults_and_legacy_fallback_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default home gets user_data_dir/clio-kit + legacy fallback; explicit homes and overrides stay isolated."""
    from clio_agent.runtime.read_rules import runtime_read_roots
    from clio_agent.runtime.sandbox_roots import PROFILE_FLEET, effective_write_roots
    from clio_agent.tools import desktop_mcp_runtime
    from clio_agent.tools.mcp_environment import stdio_environment

    _clear_home_env(monkeypatch)
    _clear_kit_storage_env(monkeypatch)
    fake_user_home = tmp_path / "default_os_home"
    _isolate_os_home(monkeypatch, fake_user_home)

    # 1. Ordinary default home -> private durable subdir + opt-in legacy fallback.
    default_env = stdio_environment({}, command="clio-kit", args=["mcp-server", "geo"])
    expected_default = paths.kit_data_dir()
    assert expected_default == paths.user_data_dir() / "clio-kit"
    assert Path(default_env["CLIO_KIT_DATA_DIR"]) == expected_default
    assert expected_default.is_dir()
    assert Path(default_env["CLIO_KIT_DATA_DIR"]) != Path(default_env["CLIO_KIT_CACHE_DIR"])
    assert default_env.get("CLIO_KIT_LEGACY_DATA_FALLBACK") == "1"
    assert expected_default in runtime_read_roots()

    # Explicit opt-out ("0") on default home is preserved.
    opt_out = stdio_environment(
        {"CLIO_KIT_LEGACY_DATA_FALLBACK": "0"}, command="clio-kit", args=["mcp-server", "geo"]
    )
    assert opt_out.get("CLIO_KIT_LEGACY_DATA_FALLBACK") == "0"

    # Whitespace-only CLIO_KIT_DATA_DIR falls back to the CLIO home's durable subdir.
    blank_env = stdio_environment(
        {"CLIO_KIT_DATA_DIR": "   "}, command="clio-kit", args=["mcp-server", "geo"]
    )
    assert Path(blank_env["CLIO_KIT_DATA_DIR"]) == expected_default
    assert blank_env.get("CLIO_KIT_LEGACY_DATA_FALLBACK") == "1"

    # 2. Explicit CLIO_KIT_DATA_DIR override wins and disables implicit legacy fallback.
    custom_dir = tmp_path / "custom_kit_data"
    monkeypatch.setenv("CLIO_KIT_LEGACY_DATA_FALLBACK", "1")
    override_env = stdio_environment(
        {"CLIO_KIT_DATA_DIR": str(custom_dir)}, command="clio-kit", args=["mcp-server", "slicer"]
    )
    assert Path(override_env["CLIO_KIT_DATA_DIR"]) == custom_dir
    assert "CLIO_KIT_LEGACY_DATA_FALLBACK" not in override_env

    # 3. Explicit CLIO_AGENT_HOME / CLIO_USER_DIR / CLIO_AGENT_DATA_DIR stay strictly isolated.
    for env_var in ("CLIO_AGENT_HOME", "CLIO_USER_DIR", "CLIO_AGENT_DATA_DIR"):
        _clear_home_env(monkeypatch)
        _clear_kit_storage_env(monkeypatch)
        monkeypatch.setenv("CLIO_KIT_LEGACY_DATA_FALLBACK", "1")
        isolated_root = tmp_path / f"isolated_{env_var.lower()}"
        monkeypatch.setenv(env_var, str(isolated_root))

        isolated_env = stdio_environment({}, command="clio-kit", args=["mcp-server", "geo"])
        expected_isolated = paths.kit_data_dir()
        assert isolated_root in expected_isolated.parents
        assert Path(isolated_env["CLIO_KIT_DATA_DIR"]) == expected_isolated
        assert expected_isolated.is_dir()
        assert "CLIO_KIT_LEGACY_DATA_FALLBACK" not in isolated_env

    # 4. Sandbox roots create paths.kit_data_dir() on a fresh home before fence grants run.
    _clear_home_env(monkeypatch)
    _clear_kit_storage_env(monkeypatch)
    fresh_home = tmp_path / "fresh_sandbox_home"
    workspace = tmp_path / "sandbox_ws"
    workspace.mkdir()
    monkeypatch.setenv("CLIO_AGENT_HOME", str(fresh_home))
    assert not paths.kit_data_dir().exists()
    write_roots = effective_write_roots(PROFILE_FLEET, workspace_root=str(workspace))
    assert paths.user_data_dir().resolve() in write_roots
    assert paths.kit_data_dir().is_dir()

    # 5. Bundled desktop launcher parity: prepare_desktop_stdio preserves raw command & overrides.
    monkeypatch.setattr(
        desktop_mcp_runtime,
        "bundled_module_launcher",
        lambda _cmd, _args: (
            "bundled-python",
            ["-c", desktop_mcp_runtime.CLIO_KIT_ENTRY, "mcp-server", "geo"],
            {"CLIO_KIT_CACHE_DIR": str(fresh_home / "cache" / "mcp-runtime")},
        ),
    )
    _, _, bundled_default = desktop_mcp_runtime.prepare_desktop_stdio(
        "clio-kit", ["mcp-server", "geo"], None
    )
    assert Path(bundled_default["CLIO_KIT_DATA_DIR"]) == paths.kit_data_dir()
    assert "CLIO_KIT_LEGACY_DATA_FALLBACK" not in bundled_default

    _, _, bundled_override = desktop_mcp_runtime.prepare_desktop_stdio(
        "clio-kit",
        ["mcp-server", "geo"],
        {"CLIO_KIT_DATA_DIR": str(custom_dir)},
    )
    assert Path(bundled_override["CLIO_KIT_DATA_DIR"]) == custom_dir
    assert "CLIO_KIT_LEGACY_DATA_FALLBACK" not in bundled_override
