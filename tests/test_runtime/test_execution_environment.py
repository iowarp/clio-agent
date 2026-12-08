"""Prepared tools are scoped to the workspace and preserve project environments."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from clio_agent.runtime import execution_environment as execution
from clio_agent.runtime import session_scratch


@pytest.fixture(autouse=True)
def _uv_cache_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep uv's cache where it is named; its short stand-in is tested on its own."""
    monkeypatch.setattr(session_scratch, "short_uv_cache", lambda cache: cache)


@pytest.fixture(autouse=True)
def _no_fence_ssh_overlay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave out the fence's SSH routing, which depends on the host's fence and ``ssh``
    (``test_fence_ssh`` covers it): these tests are about the workspace's own tools."""
    from clio_agent.runtime import fence_ssh

    monkeypatch.setattr(fence_ssh, "fence_ssh_environment", lambda environment: {})


def _without_clio_tools(environment: dict[str, str]) -> dict[str, str]:
    """The environment less CLIO's own interpreter and uv (tested on their own)."""
    return {k: v for k, v in environment.items() if k not in execution.CLIO_TOOL_VARIABLES}


def test_prepared_shell_uses_uv_python_and_pnpm_without_host_tools(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    cache = tmp_path / "cache"
    workspace.mkdir()
    cache.mkdir()
    runtime = {
        "uv": str(tmp_path / "bundled" / "uv"),
        "python": str(cache / "python"),
        "node": str(cache / "node"),
        "office_root": str(cache / "office"),
        "python_argv": [
            "bundled uv",
            "run",
            "--no-project",
            "--python",
            "prepared python",
            "python",
        ],
        "javascript": {"status": "ready", "pnpm_argv": ["prepared node", "pinned pnpm"]},
    }
    execution.publish_environment(workspace, runtime, cache)
    environment = execution.shell_environment(workspace)
    assert environment["CLIO_EXECUTION_PYTHON"] == str(cache / "python")
    assert "UV_PYTHON" not in environment
    assert environment["PATH"].split(os.pathsep)[0] == str(cache / "shell-bin")
    assert _without_clio_tools(execution.shell_environment(tmp_path / "different")) == {}
    assert environment["CLIO_PYTHON"] == str(cache / "python")  # run_code's interpreter
    scratch = workspace / ".tmp" / "clio-documents"
    assert Path(runtime["scratch_directory"]) == scratch
    assert scratch.is_dir()
    for key in ("TEMP", "TMP", "TMPDIR"):
        assert Path(environment[key]).resolve() == scratch.resolve()  # maybe a short alias
    assert Path(environment["CLIO_DOCUMENT_SCRATCH"]) == scratch
    assert Path(environment["UV_CACHE_DIR"]) == scratch / "uv-cache"
    suffix = ".cmd" if os.name == "nt" else ""
    assert "--no-project" in (cache / "shell-bin" / f"python{suffix}").read_text()
    assert "pinned pnpm" in (cache / "shell-bin" / f"pnpm{suffix}").read_text()
    environment["PATH"] = "untrusted"
    assert execution.shell_environment(workspace)["PATH"] != "untrusted"


def test_bundle_discovery_survives_relocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "runtime.json").write_text("{}")
    monkeypatch.delenv("GACT_BUNDLED_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(
        execution.sys, "executable", str(tmp_path / "python" / "bin" / "python3.13")
    )
    assert execution.bundled_root() == tmp_path


def test_login_shell_restores_managed_tools_and_keeps_host_profile_path() -> None:
    command = execution.posix_command(
        "python script.py", {"CLIO_EXECUTION_PATH": "/managed tools/bin:/node/bin"}
    )
    assert command == "export PATH='/managed tools/bin:/node/bin':\"$PATH\"\npython script.py"
    assert execution.posix_command("python script.py", {}) == "python script.py"


def test_workspace_scratch_refuses_a_redirect_outside_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.runtime.document_stack.process import DocumentError, scratch_root

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside"
    original = Path.resolve

    def resolve(path: Path, strict: bool = False) -> Path:
        if path == workspace / ".tmp" / "clio-documents":
            return outside
        return original(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(DocumentError, match="escapes the active workspace"):
        scratch_root(workspace)
    assert not outside.exists()


def test_scratch_path_can_be_checked_before_creating_it(tmp_path: Path) -> None:
    from clio_agent.runtime.document_stack.process import scratch_root

    root = scratch_root(tmp_path, create=False)
    assert root == tmp_path / ".tmp" / "clio-documents"
    assert not root.exists()


def test_shell_keeps_the_existing_host_github_cli_and_account_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/host/bin")
    monkeypatch.setenv("GH_CONFIG_DIR", "/host/account")
    monkeypatch.setattr(execution.shutil, "which", lambda name, *, path: "/host/bin/gh")

    def lookup() -> Path | None:
        raise AssertionError("An existing host gh takes precedence over the managed CLI")

    monkeypatch.setattr(execution, "installed_github_cli", lookup)
    assert _without_clio_tools(execution.shell_environment(tmp_path)) == {}
    assert os.environ["GH_CONFIG_DIR"] == "/host/account"


def test_shell_can_find_installed_gh_before_document_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/host/bin")
    monkeypatch.setattr(execution.shutil, "which", lambda name, *, path: None)
    executable = tmp_path / "managed cli" / "gh"
    monkeypatch.setattr(execution, "installed_github_cli", lambda: executable)
    environment = _without_clio_tools(execution.shell_environment(tmp_path / "workspace"))
    assert environment == {
        "PATH": os.pathsep.join([str(executable.parent), "/host/bin"]),
        "CLIO_EXECUTION_PATH": str(executable.parent),
    }
    assert os.environ["PATH"] == "/host/bin"


def test_github_fallback_retains_prepared_workspace_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = {"PATH": "/prepared/bin", "CLIO_EXECUTION_PATH": "/prepared/bin"}
    monkeypatch.setitem(execution._ENVIRONMENTS, tmp_path.resolve(), original)
    monkeypatch.setattr(execution.shutil, "which", lambda name, *, path: None)
    executable = tmp_path / "gh" / "gh"
    monkeypatch.setattr(execution, "installed_github_cli", lambda: executable)
    environment = _without_clio_tools(execution.shell_environment(tmp_path))
    expected = os.pathsep.join([str(executable.parent), "/prepared/bin"])
    assert environment == {"PATH": expected, "CLIO_EXECUTION_PATH": expected}
    assert original == {"PATH": "/prepared/bin", "CLIO_EXECUTION_PATH": "/prepared/bin"}


def test_shell_without_any_gh_still_runs_other_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(execution.shutil, "which", lambda name, *, path: None)
    monkeypatch.setattr(execution, "installed_github_cli", lambda: None)
    assert _without_clio_tools(execution.shell_environment(tmp_path)) == {}


def test_shell_gh_reads_clios_github_link_when_linked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.runtime import github_cli_account

    token = "ghu_" + "a" * 36
    root = tmp_path / "gh-account"
    monkeypatch.setattr(github_cli_account, "account_config_dir", lambda: root)
    monkeypatch.setenv("GH_CONFIG_DIR", "/host/account")
    monkeypatch.setattr(execution.shutil, "which", lambda name, *, path: "/host/bin/gh")
    assert github_cli_account.write_account(token)
    environment = _without_clio_tools(execution.shell_environment(tmp_path / "workspace"))
    assert environment == {"GH_CONFIG_DIR": str(root)}  # a file, never the token itself
    assert github_cli_account.remove_account()
    assert _without_clio_tools(execution.shell_environment(tmp_path / "workspace")) == {}


def test_every_shell_names_clios_own_python_and_uv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host may have no Python or uv; CLIO brings its own, and a command (a plugin's
    server, for one) uses those, with uv's cache kept in CLIO's scratch."""
    import sys

    from clio_agent.gact.infrastructure import native_service_platform

    bundled_uv = tmp_path / "runtime" / "bin" / "uv"
    monkeypatch.setattr(execution.shutil, "which", lambda name, *, path: None)
    monkeypatch.setattr(execution, "installed_github_cli", lambda: None)
    monkeypatch.setattr(
        native_service_platform, "clio_tool", lambda name, python=None: str(bundled_uv)
    )
    monkeypatch.setattr(execution, "_session_temp", lambda _sid: {"TMPDIR": str(tmp_path / "s")})
    environment = execution.shell_environment(tmp_path / "workspace")
    assert environment["CLIO_PYTHON"] == sys.executable  # nothing prepared: CLIO's own
    assert environment["CLIO_UV"] == str(bundled_uv)
    # One cache per machine, shared by every workspace's sessions, never per session folder.
    from clio_agent import paths

    shared = paths.shared_uv_cache_dir()
    assert environment["UV_CACHE_DIR"] == str(shared)
    assert shared.is_dir()  # created before the fence, which rules only on existing paths
    assert execution.shell_environment(tmp_path / "other")["UV_CACHE_DIR"] == str(shared)
    # uv locks its Python folder even to find a Python, so it is CLIO's granted one, and
    # a Python it installs is not added to the person's PATH or registry.
    pythons = paths.shared_uv_python_dir()
    assert environment["UV_PYTHON_INSTALL_DIR"] == str(pythons)
    assert pythons.is_dir()
    assert environment["UV_PYTHON_INSTALL_BIN"] == "0"
    assert environment["UV_PYTHON_INSTALL_REGISTRY"] == "0"
    from clio_agent.tools import write_scope

    monkeypatch.setattr(write_scope, "active_tool_read_only", lambda: True)
    environment = execution.shell_environment(tmp_path / "workspace")
    assert environment["UV_CACHE_DIR"] == str(tmp_path / "s" / "uv-cache")  # read-only: scratch
    assert environment["UV_PYTHON_INSTALL_DIR"] == str(tmp_path / "s" / "uv-python")
    monkeypatch.setattr(write_scope, "active_tool_read_only", lambda: False)
    # A plan-mode kernel says so itself: its fence grants only scratch and temp.
    environment = execution.shell_environment(tmp_path / "workspace", read_only=True)
    assert environment["UV_CACHE_DIR"] == str(tmp_path / "s" / "uv-cache")
    prepared = {"CLIO_EXECUTION_PYTHON": "/clio/python/bin/python", "UV_CACHE_DIR": "/ws/.tmp/uv"}
    monkeypatch.setitem(execution._ENVIRONMENTS, (tmp_path / "w2").resolve(), prepared)
    environment = execution.shell_environment(tmp_path / "w2")
    assert environment["CLIO_PYTHON"] == "/clio/python/bin/python"  # the run_code interpreter
    assert environment["UV_CACHE_DIR"] == "/ws/.tmp/uv"  # the prepared cache is kept


def test_shared_uv_cache_unavailable_falls_back_to_the_workspace_cache_with_a_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No silent fallback: a shared folder that cannot be created is traced with a typed
    reason, and the shell keeps the workspace's own (fence-granted) cache."""
    from clio_agent import paths
    from clio_agent.runtime import trace

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr(paths, "shared_uv_cache_dir", lambda: blocker / "uv-shared")
    events: list[str] = []
    monkeypatch.setattr(trace, "event", lambda tag, msg, *args: events.append(msg % args))

    cache = execution.shared_uv_cache(tmp_path / "workspace")

    assert cache == paths.workspace_cache_dir(tmp_path / "workspace") / "uv-cache"
    assert len(events) == 1
    assert "reason=shared_uv_cache_create_failed" in events[0]
    assert str(blocker / "uv-shared") in events[0]


def test_bundled_runtime_children_never_write_bytecode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A signed bundle stays sealed even when the supervisor did not apply runtime.json env."""
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.setattr(execution.sys, "dont_write_bytecode", False)
    monkeypatch.setenv("GACT_BUNDLED_RUNTIME_DIR", str(tmp_path / "missing"))
    monkeypatch.setattr(execution.sys, "executable", str(tmp_path / "host" / "bin" / "python"))

    assert execution.protect_bundled_runtime() is False
    assert "PYTHONDONTWRITEBYTECODE" not in os.environ

    (tmp_path / "runtime.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GACT_BUNDLED_RUNTIME_DIR", str(tmp_path))

    assert execution.protect_bundled_runtime() is True
    assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"
    assert execution.sys.dont_write_bytecode is True
