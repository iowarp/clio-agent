"""Tests for the low-friction MCP server declaration format (Workstream C)."""

from __future__ import annotations

import logging
import sys

import pytest
import yaml

from clio_agent.errors import MCP_YAML_DECLARATION_UNREADABLE
from clio_agent.tools.mcp_config import (
    MCPConfigError,
    MCPTransportError,
    _read_mcp_yaml,
    expand_env,
    load_mcp_servers,
    spec_from_declaration,
    specs_from_mapping,
    transport_for,
    transport_from_spec,
)
from clio_agent.tools.workspace_mcp_trust import trust_workspace_mcp


def test_expand_env_default_and_required():
    env = {"FOO": "bar"}
    assert expand_env("${FOO}", env=env) == "bar"
    assert expand_env("${MISSING:-fallback}", env=env) == "fallback"
    assert expand_env("a/${FOO}/b", env=env) == "a/bar/b"
    with pytest.raises(MCPConfigError):
        expand_env("${UNSET_REQUIRED}", env={})


def test_string_command_form():
    spec = spec_from_declaration("ndp", "uvx clio-kit run ndp --basemap", source="pack:demo")
    assert spec.transport == "stdio"
    assert spec.command == "uvx"
    assert spec.args == ("clio-kit", "run", "ndp", "--basemap")
    assert spec.usable


def test_string_url_form():
    spec = spec_from_declaration("notion", "https://mcp.notion.com/mcp")
    assert spec.transport == "http"
    assert spec.url == "https://mcp.notion.com/mcp"
    assert spec.usable


def test_string_form_env_expansion():
    spec = spec_from_declaration(
        "ndp", "uv --directory ${CLIO_KIT_PATH:-../clio-kit} run clio-kit mcp-server ndp", env={}
    )
    assert spec.args[1] == "../clio-kit"
    spec2 = spec_from_declaration("x", "tool ${REQUIRED_UNSET}", env={})
    assert not spec2.usable  # required var unset -> recorded, not raised


def test_mapping_form_advanced_env_headers():
    stdio = spec_from_declaration(
        "w", {"command": "uvx", "args": "weather-mcp", "env": {"K": "${TOK}"}}, env={"TOK": "t"}
    )
    assert stdio.transport == "stdio" and stdio.env["K"] == "t" and stdio.args == ("weather-mcp",)
    http = spec_from_declaration(
        "n",
        {"url": "https://h/mcp", "headers": {"Authorization": "Bearer ${TOK}"}},
        env={"TOK": "t"},
    )
    assert http.transport == "http" and http.headers["Authorization"] == "Bearer t"


def test_mapping_form_declares_probe_timeout_retry_budget():
    spec = spec_from_declaration(
        "geo",
        {
            "command": "clio-kit",
            "args": ["mcp-server", "geo"],
            "probe_timeout_retries": 9,
        },
    )
    assert spec.probe_timeout_retries == 9
    assert spec.usable


@pytest.mark.parametrize("value", [-1, "later"])
def test_mapping_form_rejects_invalid_probe_timeout_retry_budget(value):
    spec = spec_from_declaration("geo", {"command": "clio-kit", "probe_timeout_retries": value})
    assert spec.probe_timeout_retries is None
    assert not spec.usable
    assert any("probe_timeout_retries" in error for error in spec.validation_errors)


def test_underscore_server_name_is_rejected_with_structured_error():
    """An ``_`` in a server name breaks ``_namespace_of`` — reject at declaration."""
    spec = spec_from_declaration("my_server", "uvx clio-kit run x")
    assert not spec.usable
    assert any("my_server" in e and "namespace" in e for e in spec.validation_errors)


def test_non_lowercase_alnum_server_name_is_rejected():
    """Names outside ``[a-z0-9-]`` (uppercase, dots) are rejected too."""
    assert not spec_from_declaration("MyServer", "uvx x").usable
    assert not spec_from_declaration("srv.one", "uvx x").usable
    assert not spec_from_declaration("", "uvx x").usable


def test_valid_hyphen_and_digit_server_names_stay_usable():
    """Legal ``[a-z0-9-]`` names remain usable — no false positives."""
    assert spec_from_declaration("ndp-geo2", "uvx clio-kit run x").usable
    assert spec_from_declaration("fs", "uvx x").usable


def test_specs_from_mapping():
    specs = specs_from_mapping(
        {"ndp": "uvx clio-kit run ndp", "geo": "uvx clio-kit run geo"}, source="pack:p"
    )
    assert set(specs) == {"ndp", "geo"}
    assert specs["geo"].command == "uvx" and specs["geo"].source == "pack:p"


def test_load_precedence_frontmatter_user_workspace(tmp_path):
    home = tmp_path / "home"
    cwd = tmp_path / "proj"
    (home / ".config" / "clio-agent").mkdir(parents=True)
    (cwd / ".clio").mkdir(parents=True)

    plugin_servers = {"earthscope": {"ndp": "pack-ndp", "geo": "pack-geo", "map": "pack-map"}}
    (home / ".config" / "clio-agent" / "mcp.yaml").write_text(
        yaml.safe_dump(
            {
                "mcp_servers": {
                    "ndp": "user-ndp",
                    "weather": "user-weather",
                    "files": "user-files",
                }
            }
        )
    )
    (cwd / ".clio" / "mcp.yaml").write_text(
        yaml.safe_dump(
            {
                "mcp_servers": {
                    "geo": {"command": "workspace-geo", "replaces_plugin_server": True},
                    "files": "workspace-files",
                }
            }
        )
    )

    # Point the user-config resolver at the XDG layout this test writes into, so the
    # fixture is deterministic across OSes (on Windows the resolver otherwise uses
    # %LOCALAPPDATA%/clio-agent, not home/.config/clio-agent).
    env = {"XDG_CONFIG_HOME": str(home / ".config")}
    trust_workspace_mcp(cwd / ".clio" / "mcp.yaml", home=home, env=env)
    taken: list[dict[str, str]] = []
    servers = load_mcp_servers(
        home=home, cwd=cwd, plugin_servers=plugin_servers, env=env, taken=taken
    )
    # A plugin keeps its server against a person's same-named entry, which is reported.
    assert servers["ndp"].command == "pack-ndp"
    assert servers["ndp"].source == "plugin:earthscope"
    assert [(row["server"], row["plugin"], row["source"]) for row in taken] == [
        ("ndp", "earthscope", "user")
    ]
    assert all(row["reason"] == "mcp_server_name_taken_by_plugin" for row in taken)
    # An entry that says it replaces the plugin's server does.
    assert servers["geo"].command == "workspace-geo"
    assert servers["geo"].source == "workspace"
    assert servers["map"].command == "pack-map"  # only declared by a plugin
    assert servers["weather"].command == "user-weather"
    assert servers["files"].command == "workspace-files"  # workspace wins over user


# --------------------------------------------------------------------------- #
# #1201: _read_mcp_yaml no longer swallows a malformed file into "no servers".
# --------------------------------------------------------------------------- #


def test_read_mcp_yaml_missing_file_is_silently_empty(tmp_path):
    """A file that does not exist is normal -- no servers, no noise."""
    assert _read_mcp_yaml(tmp_path / "absent.yaml") == {}


def test_read_mcp_yaml_well_formed_empty_file_is_silently_empty(tmp_path, caplog):
    """A well-formed file declaring nothing still yields {} without a warning."""
    path = tmp_path / "mcp.yaml"
    path.write_text("mcp_servers: {}\n", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="clio_agent.tools.mcp_config"):
        assert _read_mcp_yaml(path) == {}
    assert caplog.records == []


def test_read_mcp_yaml_malformed_syntax_raises_typed_error_not_empty_dict(tmp_path):
    """Malformed YAML raises MCPConfigError -- never silently becomes {}."""
    path = tmp_path / "mcp.yaml"
    path.write_text("mcp_servers: [unterminated\n", encoding="utf-8")
    with pytest.raises(MCPConfigError):
        _read_mcp_yaml(path)


def test_load_mcp_servers_malformed_yaml_warns_loud_and_never_crashes_boot(tmp_path, caplog):
    """RULE 2: a malformed mcp.yaml must never crash the boot-reachable
    load_mcp_servers -- it logs the typed reason and the file's servers are
    simply absent, while OTHER valid sources (pack frontmatter, the sibling
    well-formed file) still load normally."""
    home = tmp_path / "home"
    cwd = tmp_path / "proj"
    (home / ".config" / "clio-agent").mkdir(parents=True)
    (cwd / ".clio").mkdir(parents=True)

    (home / ".config" / "clio-agent" / "mcp.yaml").write_text(
        "mcp_servers: [unterminated\n", encoding="utf-8"
    )
    (cwd / ".clio" / "mcp.yaml").write_text(
        yaml.safe_dump({"mcp_servers": {"ndp": "workspace-ndp"}})
    )
    plugin_servers = {"earthscope": {"geo": "pack-geo"}}
    env = {"XDG_CONFIG_HOME": str(home / ".config")}
    trust_workspace_mcp(cwd / ".clio" / "mcp.yaml", home=home, env=env)

    with caplog.at_level(logging.WARNING, logger="clio_agent.tools.mcp_config"):
        servers = load_mcp_servers(home=home, cwd=cwd, plugin_servers=plugin_servers, env=env)

    assert servers["ndp"].command == "workspace-ndp"
    assert servers["geo"].command == "pack-geo"
    warnings = [r for r in caplog.records if MCP_YAML_DECLARATION_UNREADABLE in r.getMessage()]
    assert len(warnings) == 1
    assert "mcp.yaml" in warnings[0].getMessage()


def test_transport_for():
    # The launcher is resolved to an ABSOLUTE path on every supported platform.
    stdio = transport_for(
        spec_from_declaration("ndp", {"command": sys.executable, "args": ["-c", "pass"]})
    )
    assert not isinstance(stdio, str)
    assert stdio.command == sys.executable
    assert str(transport_for(spec_from_declaration("n", "https://h/mcp")).url) == "https://h/mcp"


def test_a_spawned_server_skips_the_fastmcp_banner_and_its_update_check():
    """Measured live (2026-09-30): every FastMCP server start printed its banner and
    fetched pypi.org to check for updates -- on the path between a message and its
    first tool. A declaration that sets either keeps its own value."""
    stdio = transport_for(
        spec_from_declaration("ndp", {"command": sys.executable, "args": ["-c", "pass"]})
    )
    assert stdio.env["FASTMCP_SHOW_SERVER_BANNER"] == "false"
    assert stdio.env["FASTMCP_CHECK_FOR_UPDATES"] == "off"

    declared = transport_for(
        spec_from_declaration(
            "ndp",
            {
                "command": sys.executable,
                "args": ["-c", "pass"],
                "env": {"FASTMCP_CHECK_FOR_UPDATES": "stable"},
            },
        )
    )
    assert declared.env["FASTMCP_CHECK_FOR_UPDATES"] == "stable"


def test_transport_for_stdio_cwd(tmp_path):
    """stdio transports spawn in the given cwd; http transports ignore it."""
    work = tmp_path / "ws"
    work.mkdir()
    spec = spec_from_declaration("ndp", {"command": sys.executable, "args": ["-c", "pass"]})
    stdio = transport_for(spec, cwd=str(work))
    assert getattr(stdio, "cwd", None) == str(work)
    # Default (no cwd) keeps the spawning process's directory.
    default = transport_for(spec)
    assert getattr(default, "cwd", None) is None
    # http ignores cwd entirely.
    http = transport_for(spec_from_declaration("n", "https://h/mcp"), cwd=str(work))
    assert str(http.url) == "https://h/mcp"


def test_transport_for_resolves_relative_launcher_to_absolute(tmp_path):
    """Regression for the cwd-bound spawn bug (gact-tui default-deploy ``os error 2``).

    A *relative* launcher (``uvx``/``sh``) combined with a set ``cwd`` makes the OS
    resolve the executable relative to that cwd (``<cwd>/sh``), which does not exist
    -> the subprocess dies with ``No such file or directory (os error 2)``, the proxy
    connection drops, and the expert fails downstream as opaque "tools unavailable".
    Resolving to an absolute path up front (while still spawning IN ``cwd``) fixes it.
    """
    import os

    work = tmp_path / "ws"
    work.mkdir()
    stdio = transport_for(
        spec_from_declaration("ndp", {"command": sys.executable, "args": ["-c", "pass"]}),
        cwd=str(work),
    )
    assert os.path.isabs(stdio.command)
    assert stdio.command == sys.executable
    assert stdio.cwd == str(work)  # still spawns in the workspace


def test_transport_for_missing_cwd_fails_loud(tmp_path):
    """A working directory that cannot be created raises a precise MCPSpawnError, never
    os error 2."""
    from clio_agent.tools.mcp_config import MCPSpawnError

    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    with pytest.raises(MCPSpawnError, match="working directory"):
        transport_for(spec_from_declaration("geo", "sh -c true"), cwd=str(blocker / "root"))


def test_transport_for_recreates_a_deleted_workspace_root(tmp_path):
    """The workspace root went between runs: the server's transport creates it again."""
    root = tmp_path / "gone"
    stdio = transport_for(spec_from_declaration("geo", f"{sys.executable} -c pass"), cwd=str(root))
    assert root.is_dir() and stdio.cwd == str(root)


def test_transport_for_unresolved_command_fails_loud():
    """An unresolvable launcher raises a precise MCPSpawnError naming the command."""
    from clio_agent.tools.mcp_config import MCPSpawnError

    with pytest.raises(MCPSpawnError, match="not found on PATH"):
        transport_for(spec_from_declaration("geo", "definitely-not-a-real-binary-xyz123 run"))


def test_transport_for_uses_bundled_clio_kit_module_without_console_shim(tmp_path, monkeypatch):
    """A relocated desktop runtime launches clio-kit through its own Python."""
    import os

    import clio_agent.tools.mcp_config as mcp_config
    from clio_agent.tools import desktop_mcp_runtime

    runtime = tmp_path / "gact-runtime"
    python = runtime / "python" / "python.exe"
    bundled_bin = runtime / "bin"
    python.parent.mkdir(parents=True)
    bundled_bin.mkdir()
    python.touch()
    (runtime / "runtime.json").write_text("{}", encoding="utf-8")

    real_which = mcp_config.shutil.which
    monkeypatch.setattr(
        mcp_config.shutil,
        "which",
        lambda command: None if command == "clio-kit" else real_which(command),
    )
    monkeypatch.setattr(desktop_mcp_runtime.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(desktop_mcp_runtime.sys, "executable", str(python))

    stdio = transport_for(spec_from_declaration("ndp", "clio-kit mcp-server ndp"))

    assert stdio.command == str(python.resolve())
    assert stdio.args == [
        "-c",
        "from clio_kit import cli; cli()",
        "mcp-server",
        "ndp",
    ]
    assert stdio.env["PATH"].split(os.pathsep)[0] == str(bundled_bin)
    from clio_agent import paths

    assert stdio.env["CLIO_KIT_CACHE_DIR"] == str(paths.user_cache_dir() / "mcp-runtime")


def test_transport_for_prefers_bundled_clio_kit_over_ambient_shim(tmp_path, monkeypatch):
    """A desktop runtime never launches another clio-kit found on user PATH."""
    import clio_agent.tools.mcp_config as mcp_config
    from clio_agent.tools import desktop_mcp_runtime

    runtime = tmp_path / "gact-runtime"
    python = runtime / "python" / "python.exe"
    ambient = tmp_path / "ambient" / "clio-kit.exe"
    python.parent.mkdir(parents=True)
    ambient.parent.mkdir(parents=True)
    python.touch()
    ambient.touch()
    (runtime / "runtime.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(mcp_config.shutil, "which", lambda command: str(ambient))
    monkeypatch.setattr(desktop_mcp_runtime.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(desktop_mcp_runtime.sys, "executable", str(python))

    stdio = transport_for(spec_from_declaration("ndp", "clio-kit mcp-server ndp"))

    assert stdio.command == str(python.resolve())
    assert stdio.command != str(ambient)
    assert stdio.args == [
        "-c",
        "from clio_kit import cli; cli()",
        "mcp-server",
        "ndp",
    ]


def test_transport_for_injects_dedicated_uv_cache_dir(tmp_path, monkeypatch):
    """stdio spawns get a dedicated UV_CACHE_DIR under the canonical user cache.

    Belt-and-braces for any pack still declaring a uvx/uv-run launcher: isolate its uv
    cache from the ambient one so concurrent cold-cache spawns cannot race the shared
    ephemeral-env archive and ``uv cache prune`` cannot delete envs under running
    servers (astral-sh/uv#11694). Asserts on the REAL StdioTransport the code builds.
    """
    from clio_agent import paths

    monkeypatch.setenv("CLIO_USER_DIR", str(tmp_path))
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)

    stdio = transport_for(
        spec_from_declaration("ndp", {"command": sys.executable, "args": ["-c", "pass"]})
    )

    expected = paths.user_cache_dir() / "mcp-uv-cache"
    assert stdio.env["UV_CACHE_DIR"] == str(expected)
    # The injected value points UNDER the canonical per-user cache dir.
    assert str(expected).startswith(str(paths.user_cache_dir()))
    # Created lazily at spawn.
    assert expected.is_dir()


def test_transport_for_desktop_gives_stdio_child_valid_stderr(tmp_path, monkeypatch):
    """Managed desktop MCP grandchildren write stderr to the shared per-run log sink."""
    from clio_agent import paths

    monkeypatch.setenv("CLIO_USER_DIR", str(tmp_path))
    monkeypatch.setenv("CLIO_DESKTOP_BOOT_HEARTBEAT", "1")

    stdio = transport_for(
        spec_from_declaration("geo/status", {"command": sys.executable, "args": ["-c", "pass"]})
    )

    assert stdio.log_file.parent == paths.mcp_logs_dir()
    assert stdio.log_file.name.startswith("geo-status-")
    assert stdio.log_file.name.endswith(".log")
    assert stdio.log_file.parent.is_dir()


def test_transport_for_cli_uses_shared_stderr_sink(tmp_path, monkeypatch):
    """Non-desktop processes also capture stdio MCP stderr through the shared per-run sink."""
    from clio_agent import paths

    monkeypatch.setenv("CLIO_USER_DIR", str(tmp_path))
    monkeypatch.delenv("CLIO_DESKTOP_BOOT_HEARTBEAT", raising=False)

    stdio = transport_for(
        spec_from_declaration("geo", {"command": sys.executable, "args": ["-c", "pass"]})
    )

    assert stdio.log_file.parent == paths.mcp_logs_dir()
    assert stdio.log_file.name.startswith("geo-")
    assert stdio.log_file.name.endswith(".log")


def test_transport_for_declaration_uv_cache_dir_wins(tmp_path, monkeypatch):
    """A declaration-provided UV_CACHE_DIR is honored, never overridden by the default."""
    monkeypatch.setenv("CLIO_USER_DIR", str(tmp_path))
    declared = tmp_path / "pack-owned-cache"

    spec = spec_from_declaration(
        "ndp",
        {
            "command": sys.executable,
            "args": ["-c", "pass"],
            "env": {"UV_CACHE_DIR": str(declared)},
        },
    )
    stdio = transport_for(spec)

    assert stdio.env["UV_CACHE_DIR"] == str(declared)


def test_transport_for_injected_uv_cache_overrides_ambient(tmp_path, monkeypatch):
    """The dedicated cache isolates from the developer's ambient UV_CACHE_DIR.

    Only an explicit DECLARATION wins; a process-level (ambient) ``UV_CACHE_DIR`` is
    deliberately overridden — the whole point of injection is isolation from it.
    """
    from clio_agent import paths

    monkeypatch.setenv("CLIO_USER_DIR", str(tmp_path))
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "ambient-dev-cache"))

    stdio = transport_for(
        spec_from_declaration("ndp", {"command": sys.executable, "args": ["-c", "pass"]})
    )

    assert stdio.env["UV_CACHE_DIR"] == str(paths.user_cache_dir() / "mcp-uv-cache")


def test_transport_for_no_cwd_env_keeps_path():
    """A spec with an explicit env but no cwd must still inherit os.environ (PATH).

    Regression (#772): the no-cwd branch built ``env = dict(spec.env)``, which handed
    the stdio subprocess ONLY the spec vars and dropped PATH -> the launcher (already
    resolved to an absolute path) still spawns, but any child process it execs by name
    fails with ``os error 2``. The env must merge ``os.environ`` under the spec vars.
    """
    import os

    spec = spec_from_declaration(
        "ndp",
        {"command": sys.executable, "args": ["-c", "pass"], "env": {"MY_KEY": "v"}},
    )
    stdio = transport_for(spec)
    assert stdio.cwd is None
    assert stdio.env["MY_KEY"] == "v"
    # On a Mac without the Command Line Tools an install_name_tool stand-in leads PATH.
    assert stdio.env.get("PATH", "").endswith(os.environ.get("PATH", ""))


def test_transport_for_scrubs_ambient_python_import_overrides(monkeypatch):
    """An isolated MCP virtual environment must not import CLIO's Python packages."""
    monkeypatch.setenv("PYTHONHOME", "/ambient/clio/python")
    monkeypatch.setenv("PYTHONPATH", "/ambient/clio/site-packages")

    stdio = transport_for(
        spec_from_declaration("ndp", {"command": sys.executable, "args": ["-c", "pass"]})
    )

    assert "PYTHONHOME" not in stdio.env
    assert "PYTHONPATH" not in stdio.env


def test_transport_for_preserves_declared_python_import_overrides(monkeypatch):
    """A server declaration may intentionally opt back into Python import overrides."""
    monkeypatch.setenv("PYTHONPATH", "/ambient/clio/site-packages")
    spec = spec_from_declaration(
        "ndp",
        {
            "command": sys.executable,
            "args": ["-c", "true"],
            "env": {"PYTHONPATH": "/server/owned/site-packages"},
        },
    )

    stdio = transport_for(spec)

    assert stdio.env["PYTHONPATH"] == "/server/owned/site-packages"


# --- transport_from_spec: ONE canonical accepted set (#770 C2) -------------


@pytest.mark.parametrize("kind", ["http", "streamable-http"])
def test_transport_from_spec_http_family_yield_streamable_http(kind: str) -> None:
    """``http``/``streamable-http`` build a ``StreamableHttpTransport`` on the url.

    This is the crux of the C2 fix: before, ``streamable-http`` was accepted by
    some call sites and rejected by others (500 / vanished tool). Both aliases
    must now resolve to a ``StreamableHttpTransport``. ``sse`` is a DISTINCT wire
    protocol and is covered separately below.
    """
    from fastmcp.client.transports import StreamableHttpTransport

    transport = transport_from_spec({"transport": kind, "url": "https://mcp.example.com/mcp"})
    assert isinstance(transport, StreamableHttpTransport)


def test_transport_from_runtime_http_spec_passes_headers_to_transport() -> None:
    """Runtime-dict HTTP headers reach the transport instead of disappearing."""
    headers = {
        "Authorization": "Bearer runtime-secret",
        "X-Tenant": "science",
    }

    transport = transport_from_spec(
        {
            "transport": "http",
            "url": "https://mcp.example.com/mcp",
            "headers": headers,
        }
    )

    assert transport.headers == headers


def test_transport_from_spec_sse_yields_sse_transport() -> None:
    """``sse`` builds an ``SSETransport`` — NOT a ``StreamableHttpTransport``.

    FastMCP treats SSE and Streamable-HTTP as distinct wire protocols. Routing an
    ``sse`` descriptor through ``StreamableHttpTransport`` lands a real SSE MCP
    server in error/no_tools. The construction must match what FastMCP's own
    ``infer_transport`` selects for an ``/sse`` URL.
    """
    from fastmcp.client.transports import (
        SSETransport,
        StreamableHttpTransport,
        infer_transport,
    )

    url = "https://mcp.example.com/sse"
    transport = transport_from_spec({"transport": "sse", "url": url})
    assert isinstance(transport, SSETransport)
    assert not isinstance(transport, StreamableHttpTransport)
    # Matches FastMCP's own routing for an /sse URL.
    assert type(transport) is type(infer_transport(url))


def test_transport_from_spec_stdio_yields_stdio_transport() -> None:
    from fastmcp.client.transports import StdioTransport

    transport = transport_from_spec({"transport": "stdio", "command": "echo", "args": ["hi"]})
    assert isinstance(transport, StdioTransport)


def test_transport_from_spec_uses_bundled_desktop_launcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saved MCP rows use the relocatable runtime, not ambient console shims."""

    # This is the Windows desktop bundle contract.  On Linux the final command is
    # deliberately wrapped by setpriv for parent-death cleanup, which is covered by
    # the dedicated cross-platform tests below.
    from clio_agent import paths

    host_platform = paths._platform()
    monkeypatch.setattr(paths, "_platform", lambda: host_platform)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(
        "clio_agent.tools.desktop_mcp_runtime.bundled_module_launcher",
        lambda command, args: (
            (
                r"D:\CLIO\python\python.exe",
                ["-c", "from web_mcp.server import main; main()", *args],
                {"CLIO_KIT_CACHE_DIR": r"D:\CLIO\data\cache"},
            )
            if command == "clio-web-search-mcp"
            else None
        ),
    )
    transport = transport_from_spec(
        {
            "transport": "stdio",
            "command": "clio-web-search-mcp",
            "args": ["--remote-url", "http://127.0.0.1:8089"],
        }
    )

    assert transport.command == r"D:\CLIO\python\python.exe"
    assert list(transport.args) == [
        "-c",
        "from web_mcp.server import main; main()",
        "--remote-url",
        "http://127.0.0.1:8089",
    ]
    assert transport.env["CLIO_KIT_CACHE_DIR"] == r"D:\CLIO\data\cache"


def test_transport_from_spec_unknown_transport_raises_typed_error() -> None:
    with pytest.raises(MCPTransportError, match="unknown MCP transport"):
        transport_from_spec({"transport": "carrier-pigeon", "url": "x"})


def test_transport_from_spec_stdio_missing_command_raises() -> None:
    with pytest.raises(MCPTransportError, match="command"):
        transport_from_spec({"transport": "stdio", "args": []})


def test_transport_from_spec_http_missing_url_raises() -> None:
    with pytest.raises(MCPTransportError, match="url"):
        transport_from_spec({"transport": "streamable-http"})


def test_transport_from_spec_stdio_pdeathsig_wrapped_on_linux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stdio child built via the shared helper is setpriv-wrapped on Linux.

    pdeathsig folding is what stops REST-installed stdio servers from orphaning on
    a hard clio-server kill — and it must apply to EVERY stdio spawn path (install /
    list / call / reconnect), not just the agent path. Proving it inside the helper
    proves it for all of them at once.
    """
    from clio_agent import paths

    host_platform = paths._platform()
    monkeypatch.setattr(paths, "_platform", lambda: host_platform)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        "clio_agent.tools.mcp_config.shutil.which", lambda _name: "/usr/bin/setpriv"
    )
    transport = transport_from_spec({"transport": "stdio", "command": "uvx", "args": ["geo-mcp"]})
    assert transport.command == "/usr/bin/setpriv"
    assert list(transport.args) == ["--pdeathsig", "SIGKILL", "--", "uvx", "geo-mcp"]


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_transport_from_spec_stdio_no_pdeathsig_off_linux(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """Cross-platform guard: on Windows/macOS the stdio spawn is an unwrapped
    passthrough (setpriv is Linux-only), mirroring pdeathsig_wrapped_command."""
    from fastmcp.client.transports import StdioTransport

    from clio_agent import paths

    host_platform = paths._platform()
    monkeypatch.setattr(paths, "_platform", lambda: host_platform)
    monkeypatch.setattr(sys, "platform", platform)
    transport = transport_from_spec({"transport": "stdio", "command": "uvx", "args": ["geo-mcp"]})
    assert isinstance(transport, StdioTransport)
    assert transport.command == "uvx"
    assert list(transport.args) == ["geo-mcp"]
