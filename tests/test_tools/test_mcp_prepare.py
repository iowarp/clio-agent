"""MCP server preparation is separate from its start (B3).

Pins: a ``uv run --project`` server runs from CLIO's environment, never the plugin
folder's ``.venv``; provisioning is its own short command whose inputs are recorded so
an unchanged environment is never rebuilt; failures are typed; clio-kit preparation is
used only when the installed launcher offers it; and every preparation has one visible,
waitable state.
"""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.tools import mcp_prepare
from clio_agent.tools.desktop_mcp_runtime import CLIO_KIT_ENTRY
from clio_agent.tools.mcp_config import MCPServerSpec


@pytest.fixture(autouse=True)
def _cache_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cache = tmp_path / "cache"
    monkeypatch.setattr("clio_agent.paths.user_cache_dir", lambda: cache)
    yield cache
    for namespace in ("spot", "geo", "a", "b"):
        mcp_prepare.forget(namespace)


@pytest.fixture
def _unconfined(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the provisioning command as composed (the fence is covered elsewhere)."""

    def wrap(command: str, args: list[str], **_kw: Any) -> Any:
        return SimpleNamespace(
            command=command, args=list(args), env_overlay={}, popen_kwargs={}, release=lambda: None
        )

    monkeypatch.setattr("clio_agent.runtime.sandbox.wrap_confined", wrap)
    monkeypatch.setattr("clio_agent.runtime.sandbox.effective_write_roots", lambda *a, **k: ())


def _uv_spec(project: Path, *extra: str, env: dict[str, str] | None = None, uv: str = "uv") -> Any:
    return MCPServerSpec(
        name="spot",
        transport="stdio",
        command=uv,
        args=("run", *extra, "--project", str(project), "spot-mcp", "--flag"),
        env=env or {},
    )


#: The fake launchers below are POSIX shell scripts.
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX shell launchers")


def _fake_launcher(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


# --------------------------------------------------------------------------- #
# Where a uv project's environment lives                                      #
# --------------------------------------------------------------------------- #


def test_a_uv_project_server_runs_from_clios_environment(tmp_path: Path, _cache_root: Path) -> None:
    project = tmp_path / "plugin" / "impl"
    spec = _uv_spec(project)

    env = mcp_prepare.uv_project_environment(spec.command, spec.args, spec.env)

    target = Path(env["UV_PROJECT_ENVIRONMENT"])
    assert target.parent == _cache_root / "mcp-project-envs"
    assert target.name.startswith("plugin-"), "named after the plugin, not 'impl'"
    assert not str(target).startswith(str(project)), "never inside the plugin folder"
    # Stable: every spawn of the server and its provisioning agree on it.
    assert mcp_prepare.uv_project_environment(spec.command, spec.args, spec.env) == env


def test_the_spawn_environment_carries_the_redirect(tmp_path: Path) -> None:
    from clio_agent.tools.mcp_environment import stdio_environment

    spec = _uv_spec(tmp_path / "proj")
    env = stdio_environment(spec.env, command=spec.command, args=spec.args)

    assert env["UV_PROJECT_ENVIRONMENT"] == str(mcp_prepare.project_environment_dir(spec.args[2]))


@pytest.mark.parametrize(
    "case",
    ["declared", "no_sync", "not_uv"],
)
def test_the_redirect_leaves_declared_and_binding_environments_alone(
    case: str, tmp_path: Path
) -> None:
    project = tmp_path / "proj"
    if case == "declared":
        spec = _uv_spec(project, env={"UV_PROJECT_ENVIRONMENT": "/own/env"})
    elif case == "no_sync":
        spec = _uv_spec(project, "--no-sync")
    else:
        spec = MCPServerSpec(name="geo", transport="stdio", command="clio-kit", args=("x",))
    assert mcp_prepare.uv_project_environment(spec.command, spec.args, spec.env) == {}


# --------------------------------------------------------------------------- #
# Provisioning plans                                                          #
# --------------------------------------------------------------------------- #


def test_uv_sync_keeps_only_the_options_sync_understands(tmp_path: Path) -> None:
    spec = _uv_spec(tmp_path / "p", "--with", "extra-pkg", "--frozen", "--no-dev", "-q")

    plan = mcp_prepare.provision_plan(spec, "/bin/uv")

    assert isinstance(plan, mcp_prepare.ProvisionPlan)
    assert plan.argv == (
        "/bin/uv",
        "sync",
        "--frozen",
        "--no-dev",
        "--project",
        str(tmp_path / "p"),
    )
    assert plan.env["UV_PROJECT_ENVIRONMENT"] == plan.marker_dir
    assert plan.fingerprint


def test_a_no_sync_launcher_has_nothing_to_provision(tmp_path: Path) -> None:
    spec = _uv_spec(tmp_path / "p", "--no-sync")
    assert mcp_prepare.provision_plan(spec, "/bin/uv") == mcp_prepare.PROVISION_NOT_APPLICABLE


def test_clio_kit_prepares_only_when_the_launcher_offers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = MCPServerSpec(
        name="geo", transport="stdio", command="clio-kit", args=("mcp-server", "geo")
    )
    monkeypatch.setattr(mcp_prepare, "launcher_supports_prepare", lambda command: False)
    assert (
        mcp_prepare.provision_plan(spec, "/bin/clio-kit")
        == mcp_prepare.PROVISION_UNSUPPORTED_LAUNCHER
    )

    monkeypatch.setattr(mcp_prepare, "launcher_supports_prepare", lambda command: True)
    plan = mcp_prepare.provision_plan(spec, "/bin/clio-kit")
    assert isinstance(plan, mcp_prepare.ProvisionPlan)
    assert plan.argv == ("/bin/clio-kit", "mcp-server", "--prepare", "geo")


@posix_only
def test_prepare_support_is_read_from_the_launchers_help(tmp_path: Path) -> None:
    new = _fake_launcher(tmp_path / "new", "clio-kit", "echo '  --prepare  Build only'")
    old = _fake_launcher(tmp_path / "old", "clio-kit", "echo '  -b, --branch TEXT'")

    assert mcp_prepare.launcher_supports_prepare(str(new)) is True
    assert mcp_prepare.launcher_supports_prepare(str(old)) is False


def test_any_other_launcher_has_nothing_to_provision() -> None:
    spec = MCPServerSpec(name="geo", transport="stdio", command="node", args=("server.js",))
    assert mcp_prepare.provision_plan(spec, "/bin/node") == mcp_prepare.PROVISION_NOT_APPLICABLE


_GIT_SOURCE = "clio-relay @ git+https://example.invalid/clio-relay@3d0ff6b"


@pytest.mark.parametrize(
    ("command", "args", "warm"),
    [
        (
            "uvx",
            ("--from", _GIT_SOURCE, "clio-relay", "serve"),
            ("/bin/uvx", "--from", _GIT_SOURCE, "python", "-c", "pass"),
        ),
        (
            "C:\\Tools\\uvx.EXE",
            ("--python", "3.13", "weather-mcp", "--port", "1"),
            ("/bin/uvx", "--python", "3.13", "--from", "weather-mcp", "python", "-c", "pass"),
        ),
        (
            "uv",
            ("tool", "run", "--with=extra", "-q", "kicad-mcp"),
            ("/bin/uv", "tool", "run", "--with=extra", "-q", "--from", "kicad-mcp")
            + ("python", "-c", "pass"),
        ),
    ],
)
def test_windows_builds_a_uvx_environment_without_starting_the_server(
    monkeypatch: pytest.MonkeyPatch, command: str, args: tuple[str, ...], warm: tuple[str, ...]
) -> None:
    """Outside the fence the environment, a git clone included, is built; the server is not run."""

    monkeypatch.setattr(mcp_prepare, "builds_outside_fence", lambda: True)
    spec = MCPServerSpec(name="relay", transport="stdio", command=command, args=args)

    plan = mcp_prepare.provision_plan(spec, warm[0])

    assert isinstance(plan, mcp_prepare.ProvisionPlan)
    assert plan.argv == warm
    assert "(environment only)" in mcp_prepare._plan_label(plan)


@pytest.mark.parametrize(
    ("outside", "args"),
    [
        (True, ("--some-new-option", "x", "weather-mcp")),
        (True, ("--from", _GIT_SOURCE)),
        (False, ("--from", _GIT_SOURCE, "clio-relay", "serve")),
    ],
)
def test_a_uvx_launcher_is_never_guessed_at(
    monkeypatch: pytest.MonkeyPatch, outside: bool, args: tuple[str, ...]
) -> None:
    """An unmodeled option, no server command, or a fence that hosts builds: no plan."""

    monkeypatch.setattr(mcp_prepare, "builds_outside_fence", lambda: outside)
    spec = MCPServerSpec(name="relay", transport="stdio", command="uvx", args=args)

    assert mcp_prepare.provision_plan(spec, "/bin/uvx") == mcp_prepare.PROVISION_NOT_APPLICABLE


# --------------------------------------------------------------------------- #
# Provisioning runs                                                           #
# --------------------------------------------------------------------------- #


@posix_only
@pytest.mark.usefixtures("_unconfined")
def test_provisioning_runs_once_then_reads_its_marker(tmp_path: Path) -> None:
    calls = tmp_path / "calls.txt"
    # The marker is honoured only beside a complete environment: pyvenv.cfg and an
    # interpreter, as uv writes them.
    uv = _fake_launcher(
        tmp_path / "bin",
        "uv",
        f'echo "$@" >> {calls}\nmkdir -p "$UV_PROJECT_ENVIRONMENT/bin"\n'
        'touch "$UV_PROJECT_ENVIRONMENT/pyvenv.cfg" "$UV_PROJECT_ENVIRONMENT/bin/python"',
    )
    project = tmp_path / "plugin" / "impl"
    project.mkdir(parents=True)
    (project / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    spec = _uv_spec(project, uv=str(uv))

    assert mcp_prepare.provision("spot", spec) == mcp_prepare.PROVISIONED
    assert mcp_prepare.provision("spot", spec) == mcp_prepare.PROVISION_CACHED
    assert calls.read_text(encoding="utf-8").count("sync") == 1
    assert not (project / ".venv").exists(), "nothing is written into the plugin folder"

    # A changed project is provisioned again.
    (project / "pyproject.toml").write_text("[project]\nname='y'\n", encoding="utf-8")
    assert mcp_prepare.provision("spot", spec) == mcp_prepare.PROVISIONED
    assert calls.read_text(encoding="utf-8").count("sync") == 2


@posix_only
@pytest.mark.usefixtures("_unconfined")
def test_a_failed_provision_is_typed_with_the_commands_output(tmp_path: Path) -> None:
    uv = _fake_launcher(tmp_path / "bin", "uv", "echo 'error: no solution' >&2\nexit 2")
    project = tmp_path / "proj"
    project.mkdir()
    spec = _uv_spec(project, uv=str(uv))

    with pytest.raises(mcp_prepare.PrepareError) as raised:
        mcp_prepare.provision("spot", spec)

    assert raised.value.reason == mcp_prepare.PROVISION_FAILED
    assert "exited 2" in raised.value.detail
    assert "no solution" in raised.value.detail
    # A failure leaves no marker: the next preparation tries again.
    assert not any(Path(mcp_prepare.project_environment_dir(str(project))).glob("*.json"))


def test_concurrent_provisions_of_one_build_are_single_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    spec = _uv_spec(project)
    started, release, runs = threading.Event(), threading.Event(), []

    def slow_build(*_args: Any) -> None:
        runs.append(1)
        started.set()
        assert release.wait(10)

    monkeypatch.setattr("clio_agent.runtime.macos_clt.real_which", lambda _c: "/bin/uv")
    monkeypatch.setattr(mcp_prepare, "_run_provision", slow_build)
    outcomes: list[str] = []
    first = threading.Thread(target=lambda: outcomes.append(mcp_prepare.provision("spot", spec)))
    first.start()
    assert started.wait(10)
    second = threading.Thread(target=lambda: outcomes.append(mcp_prepare.provision("spot", spec)))
    second.start()
    second.join(0.5)
    assert second.is_alive(), "the second provision waits on the first"
    release.set()
    first.join(10)
    second.join(10)

    assert runs == [1]
    assert outcomes == [mcp_prepare.PROVISIONED, mcp_prepare.PROVISIONED]


def test_a_stopped_turn_stops_waiting_and_leaves_the_build_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.errors import CancellationError
    from clio_agent.runtime.cancellation import cancellation_checker

    project = tmp_path / "proj"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    spec = _uv_spec(project)
    started, release, finished, stop = (threading.Event() for _ in range(4))

    def slow_build(*_args: Any) -> None:
        started.set()
        assert release.wait(10)
        finished.set()

    monkeypatch.setattr("clio_agent.runtime.macos_clt.real_which", lambda _c: "/bin/uv")
    monkeypatch.setattr(mcp_prepare, "_run_provision", slow_build)
    errors: list[BaseException] = []

    def stopped_caller() -> None:
        with cancellation_checker(stop.is_set):
            try:
                mcp_prepare.provision("spot", spec)
            except BaseException as exc:  # noqa: BLE001 - recorded for the assertion
                errors.append(exc)

    caller = threading.Thread(target=stopped_caller)
    caller.start()
    assert started.wait(10)
    stop.set()
    caller.join(2)

    assert not caller.is_alive(), "Stop settles while the build still runs"
    assert len(errors) == 1 and isinstance(errors[0], CancellationError)
    assert errors[0].details.get("left_behind") is True
    assert not finished.is_set()
    release.set()
    assert finished.wait(10), "the build goes on and completes"


def test_a_missing_launcher_is_typed(tmp_path: Path) -> None:
    spec = _uv_spec(tmp_path / "p", uv=str(tmp_path / "nowhere" / "uv"))
    with pytest.raises(mcp_prepare.PrepareError) as raised:
        mcp_prepare.provision("spot", spec)
    assert raised.value.reason == mcp_prepare.LAUNCHER_MISSING


def test_a_remote_server_has_nothing_to_provision() -> None:
    spec = MCPServerSpec(name="geo", transport="http", url="https://example.invalid/mcp")
    assert mcp_prepare.provision("geo", spec) == mcp_prepare.PROVISION_NOT_APPLICABLE


# --------------------------------------------------------------------------- #
# The desktop runtime's bundled clio-kit (no console script on PATH)          #
# --------------------------------------------------------------------------- #


def _bundle(
    monkeypatch: pytest.MonkeyPatch, launcher: tuple[str, list[str], dict[str, str]] | None
) -> None:
    monkeypatch.setattr(
        "clio_agent.tools.desktop_mcp_runtime.bundled_module_launcher",
        lambda _command, _args: launcher,
    )
    monkeypatch.setenv("PATH", "")


def test_the_bundled_web_adapter_needs_no_launcher_on_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A DMG/NSIS install has no ``clio-kit`` on PATH; the web namespace still prepares."""

    _bundle(
        monkeypatch,
        ("/rt/python/bin/python3.14", ["-c", "from web_mcp.server import main; main()"], {}),
    )
    spec = MCPServerSpec(
        name="web", transport="stdio", command="clio-kit", args=("mcp-server", "web")
    )
    assert mcp_prepare.provision("web", spec) == mcp_prepare.PROVISION_NOT_APPLICABLE


def test_a_bundled_clio_kit_server_prepares_through_the_runtime_interpreter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = (
        "/rt/python/bin/python3.14",
        ["-c", CLIO_KIT_ENTRY, "mcp-server", "geo"],
        {"PATH": "/rt/bin", "CLIO_KIT_CACHE_DIR": "/cache/mcp-runtime"},
    )
    seen: list[Any] = []
    monkeypatch.setattr(
        mcp_prepare, "launcher_supports_prepare", lambda prefix: seen.append(prefix) or True
    )

    plan = mcp_prepare.bundled_provision_plan(launcher)

    assert isinstance(plan, mcp_prepare.ProvisionPlan)
    assert seen == [("/rt/python/bin/python3.14", "-c", CLIO_KIT_ENTRY)]
    assert plan.argv == (
        "/rt/python/bin/python3.14",
        "-c",
        CLIO_KIT_ENTRY,
        "mcp-server",
        "--prepare",
        "geo",
    )
    assert plan.env == launcher[2]

    monkeypatch.setattr(mcp_prepare, "launcher_supports_prepare", lambda prefix: False)
    assert (
        mcp_prepare.bundled_provision_plan(launcher) == mcp_prepare.PROVISION_UNSUPPORTED_LAUNCHER
    )


@posix_only
@pytest.mark.usefixtures("_unconfined")
def test_provisioning_a_bundled_clio_kit_server_runs_without_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = tmp_path / "calls.txt"
    python = _fake_launcher(
        tmp_path / "rt",
        "python3.14",
        f'echo "$@ cache=$CLIO_KIT_CACHE_DIR" >> {calls}\necho "  --prepare  Build only"',
    )
    cache = tmp_path / "mcp-runtime"
    _bundle(
        monkeypatch,
        (
            str(python),
            ["-c", CLIO_KIT_ENTRY, "mcp-server", "geo"],
            {"CLIO_KIT_CACHE_DIR": str(cache)},
        ),
    )
    spec = MCPServerSpec(
        name="geo", transport="stdio", command="clio-kit", args=("mcp-server", "geo")
    )

    assert mcp_prepare.provision("geo", spec) == mcp_prepare.PROVISIONED
    lines = calls.read_text(encoding="utf-8").splitlines()
    assert f"-c {CLIO_KIT_ENTRY} mcp-server --help cache=" in lines[0]
    assert lines[-1] == f"-c {CLIO_KIT_ENTRY} mcp-server --prepare geo cache={cache}"


def test_without_a_bundle_a_missing_clio_kit_is_still_typed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _bundle(monkeypatch, None)
    # CLIO's own environment ships clio-kit; here that copy is missing too (a shipped
    # launcher is never looked up on PATH, and PATH is empty).
    monkeypatch.setattr(
        "clio_agent.runtime.managed_launchers.managed_launcher", lambda _command: None
    )
    spec = MCPServerSpec(
        name="geo", transport="stdio", command="clio-kit", args=("mcp-server", "geo")
    )
    with pytest.raises(mcp_prepare.PrepareError) as raised:
        mcp_prepare.provision("geo", spec)
    assert raised.value.reason == mcp_prepare.LAUNCHER_MISSING


def test_failures_are_classified_by_phase() -> None:
    from clio_agent.tools.mcp_config import MCPSpawnError
    from clio_agent.tools.mcp_server_progress import NoProgressTimeout

    stall = NoProgressTimeout("connect", "no_progress", 30.0, 30.0)
    assert mcp_prepare.classify(stall, "provision") == mcp_prepare.PROVISION_NO_PROGRESS
    assert mcp_prepare.classify(stall, "launch") == mcp_prepare.START_NO_PROGRESS
    assert mcp_prepare.classify(MCPSpawnError("x"), "launch") == mcp_prepare.LAUNCHER_MISSING
    assert mcp_prepare.classify(ConnectionError("x"), "connect") == mcp_prepare.START_FAILED
    assert set(mcp_prepare.reason_catalog()) >= {
        mcp_prepare.PROVISION_FAILED,
        mcp_prepare.START_FAILED,
        mcp_prepare.PROVISION_UNSUPPORTED_LAUNCHER,
    }


# --------------------------------------------------------------------------- #
# Visible state                                                               #
# --------------------------------------------------------------------------- #


def test_state_moves_through_phases_and_a_new_preparation_restarts_its_clock() -> None:
    mcp_prepare.record("geo", mcp_prepare.PREPARING, mcp_prepare.PHASE_PROVISION)
    mcp_prepare.record("geo", mcp_prepare.PREPARING, mcp_prepare.PHASE_LAUNCH, provision="x")
    first = mcp_prepare.preparation_state("geo")
    assert first is not None
    assert (first["state"], first["phase"], first["provision"]) == ("preparing", "launch", "x")

    mcp_prepare.record("geo", mcp_prepare.FAILED, "launch", reason="r", detail="d")
    failed = mcp_prepare.preparation_state("geo")
    assert failed is not None and (failed["reason"], failed["detail"]) == ("r", "d")

    mcp_prepare.record("geo", mcp_prepare.PREPARING, mcp_prepare.PHASE_PROVISION)
    again = mcp_prepare.preparation_state("geo")
    assert again is not None
    assert "reason" not in again and "provision" not in again
    assert again["started_at"] >= failed["started_at"]


def test_a_waiter_returns_when_the_preparation_finishes() -> None:
    mcp_prepare.record("a", mcp_prepare.PREPARING, mcp_prepare.PHASE_LAUNCH)
    timer = threading.Timer(
        0.05, mcp_prepare.record, args=("a", mcp_prepare.READY, "launch"), kwargs={"tool_count": 2}
    )
    timer.start()
    try:
        rows = mcp_prepare.wait_for_namespaces(["a", "b"], 30.0)
    finally:
        timer.cancel()
    assert rows["a"] is not None and rows["a"]["state"] == "ready" and rows["a"]["tool_count"] == 2
    assert rows["b"] is None, "a namespace never prepared is reported, not waited for"


def test_a_waiter_gives_up_at_its_timeout() -> None:
    mcp_prepare.record("a", mcp_prepare.PREPARING, mcp_prepare.PHASE_LAUNCH)
    rows = mcp_prepare.wait_for_namespaces(["a"], 0.05)
    assert rows["a"] is not None and rows["a"]["state"] == "preparing"
    assert mcp_prepare.is_preparing("a")
    mcp_prepare.forget("a")
    assert mcp_prepare.preparation_state("a") is None


def test_listing_observers_get_live_listings_and_a_key_replaces_its_observer() -> None:
    seen: list[tuple[str, list[str]]] = []
    mcp_prepare.observe_listings("t1", lambda ns, tools: seen.append(("old", sorted(tools))))
    mcp_prepare.observe_listings("t1", lambda ns, tools: seen.append((ns, sorted(tools))))
    try:
        mcp_prepare.notify_listed("geo", {"geo_x": object()})
    finally:
        mcp_prepare.observe_listings("t1", lambda ns, tools: None)
    assert seen == [("geo", ["geo_x"])]
