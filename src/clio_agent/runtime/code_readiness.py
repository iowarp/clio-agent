"""Doctor rows for Code: git, fx, the fence and the model route.

Code runs fx, the engine CLIO provisions, in a confined worktree. A turn needs four
things, and each row here reports one of them with the fix for what is missing:

* ``code_git``: the git Code threads run (a real git on PATH, else CLIO's bundled one).
* ``code_fx``: the fx binary, where it came from and its version.
* ``code_sandbox``: the fence rung, the Landlock ABI and whether the fence can admit
  the model proxy's loopback port, which fx needs to reach its model.
* ``code_model_proxy``: whether the model a new Code thread starts on (the session default
  in Settings > Session defaults, else the configured model, as Web and Desktop pick) has
  an HTTP route the proxy can forward fx's requests to, or, for a model whose own engine
  runs the thread (Claude Code), whether that engine is available.

``python -m clio_agent.runtime.code_readiness`` prints the rows; the ``clio`` launcher's
``doctor`` runs it with the installed interpreter.
"""

from __future__ import annotations

import argparse
import json
import shlex
import socket
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from clio_agent.runtime.status import IntegrationState, IntegrationStatus

_FX_VERSION_TIMEOUT_S = 10.0
_LOOPBACK_CONNECT_TIMEOUT_S = 2.0
_UNREADABLE_VERSION = ""


def fx_install_command() -> str:
    """The command that installs CLIO's pinned fx with this interpreter."""
    return f"{shlex.quote(sys.executable)} -m clio_agent.gact.acp"


def _row(
    name: str,
    state: IntegrationState,
    summary: str,
    next_action: str,
    details: dict[str, Any],
    *,
    source: str,
) -> IntegrationStatus:
    return IntegrationStatus(
        name=name,
        state=state,
        summary=summary,
        config_source=source,
        next_action=next_action,
        details=details,
        required=False,
    )


def read_fx_version(binary: Path, *, timeout_s: float | None = None) -> str:
    """``fx --version``'s first line, or ``""`` when the binary does not answer."""
    try:
        done = subprocess.run(  # noqa: S603 - a resolved binary path, no shell
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=_FX_VERSION_TIMEOUT_S if timeout_s is None else timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return _UNREADABLE_VERSION
    lines = done.stdout.strip().splitlines() if done.returncode == 0 else []
    return lines[0].strip() if lines else _UNREADABLE_VERSION


def probe_fx(
    *, env: Mapping[str, str] | None = None, cache_root: Path | None = None
) -> IntegrationStatus:
    """The ``code_fx`` row: found or not, from ``CLIO_FX_BIN``, CLIO's cache or ``PATH``."""
    from clio_agent.gact.acp import fx_packaging as fxp  # noqa: PLC0415

    install = fx_install_command()
    binary, source = fxp.resolve_fx_binary(env=env, cache_root=cache_root)
    details: dict[str, Any] = {"pinned_version": fxp.FX_RELEASE_VERSION, "source": source}
    if binary is None:
        if fxp.detect_platform_key() is None:
            details["reason"] = fxp.UNAVAILABLE_FOR_PLATFORM
            action = "Run CLIO inside WSL2, or set CLIO_FX_BIN to your own fx build."
        elif source == "packaged_checksum_mismatch":
            details["reason"] = source
            action = f"Reinstall the pinned fx: {install}"
        else:
            details["reason"] = "fx_not_found"
            action = f"Install the pinned fx: {install} (or set CLIO_FX_BIN)."
        return _row(
            "code_fx",
            IntegrationState.UNAVAILABLE,
            f"fx not usable: {source}.",
            action,
            details,
            source="runtime:code_readiness",
        )
    version = read_fx_version(binary)
    details.update(path=str(binary), version=version)
    origin = {"path": "PATH", "env:CLIO_FX_BIN": "CLIO_FX_BIN"}.get(source, "CLIO's cache")
    if not version:
        details["reason"] = "fx_version_unreadable"
        return _row(
            "code_fx",
            IntegrationState.DEGRADED,
            f"fx at {binary} ({origin}) did not answer `fx --version`.",
            f"Replace it with the pinned fx: {install}",
            details,
            source=source,
        )
    if version != fxp.FX_RELEASE_VERSION and source == "path":
        details["reason"] = "fx_version_unpinned"
        return _row(
            "code_fx",
            IntegrationState.DEGRADED,
            f"fx {version} from PATH ({binary}); CLIO is tested with {fxp.FX_RELEASE_VERSION}.",
            f"Install the pinned fx, which CLIO prefers to PATH: {install}",
            details,
            source=source,
        )
    return _row(
        "code_fx",
        IntegrationState.READY,
        f"fx {version} from {origin} ({binary}); it signs in through CLIO's model proxy.",
        "None.",
        details,
        source=source,
    )


def probe_code_sandbox() -> IntegrationStatus:
    """The ``code_sandbox`` row: the fence rung and whether it admits the model proxy port."""
    from clio_agent.gact.acp.jsonrpc_client import port_carving_state  # noqa: PLC0415
    from clio_agent.gact.acp.types import AcpError  # noqa: PLC0415
    from clio_agent.runtime import sandbox as sb  # noqa: PLC0415
    from clio_agent.runtime.sandbox_landlock import probe_landlock  # noqa: PLC0415

    state = sb.current_state()
    if state is None:
        return _row(
            "code_sandbox",
            IntegrationState.SKIPPED,
            "Confinement backend not resolved in this process.",
            "Run `clio doctor` or start the server to resolve the fence.",
            {"reason": sb.REASON_NOT_INSTALLED},
            source="runtime:sandbox",
        )
    landlock = probe_landlock()
    details: dict[str, Any] = {
        "mechanism": state.mechanism,
        "active": state.active,
        "reason": state.reason,
        "landlock_abi": landlock.abi,
        "landlock_available": landlock.available,
    }
    rung = f"{state.mechanism} fence" if state.active else "no OS fence"
    abi = f"Landlock ABI {landlock.abi}"
    if not state.active or state.mechanism == sb.MECHANISM_NONE:
        details["proxy_port"] = "not_fenced"
        return _row(
            "code_sandbox",
            IntegrationState.DEGRADED,
            f"{rung} ({state.reason}); {abi}. Code runs unconfined in its worktree.",
            "Run `clio sandbox setup` on Windows; on Linux install codex or use a kernel with "
            "Landlock (5.13+).",
            details,
            source="runtime:sandbox",
        )
    try:
        carved = port_carving_state([1])
    except AcpError as exc:
        details.update(proxy_port="refused", carve_reason=exc.reason)
        return _row(
            "code_sandbox",
            IntegrationState.DEGRADED,
            f"{rung}; {abi}. The fence cannot admit the model proxy port, so fx cannot reach "
            "its model.",
            "Use a kernel with Landlock ABI 4+ (Linux 6.7+).",
            details,
            source="runtime:sandbox",
        )
    carving = carved.mechanism if carved is not None else state.mechanism
    if carving == sb.MECHANISM_LANDLOCK and landlock.abi < 4:
        details.update(proxy_port="refused", carve_reason="landlock_net_unsupported")
        return _row(
            "code_sandbox",
            IntegrationState.DEGRADED,
            f"{rung}; {abi} cannot carve the model proxy port (ABI 4+ needed).",
            "Use a kernel with Landlock ABI 4+ (Linux 6.7+).",
            details,
            source="runtime:sandbox",
        )
    details.update(proxy_port="admitted", engine_fence=carving)
    via = f", fx under {carving}" if carving != state.mechanism else ""
    return _row(
        "code_sandbox",
        IntegrationState.READY,
        f"Code runs sandboxed ({rung}{via}); {abi} lets fx reach its model.",
        "None.",
        details,
        source="runtime:sandbox",
    )


def _codex_signed_in() -> bool:
    from clio_agent.providers.codex.credentials import (  # noqa: PLC0415
        CodexCredentialStore,
        codex_cli_signed_in,
    )

    return CodexCredentialStore().is_signed_in() or codex_cli_signed_in()


_ROUTE_FIXES: Mapping[str, str] = {
    "provider_has_no_http_wire": (
        "Pick a model from an HTTP provider (codex, anthropic, an OpenAI-compatible server) "
        "in Settings > Session defaults."
    ),
    "codex_login_required": "Run `codex login`, or sign in to Codex in Settings > Providers.",
}


def _session_default_model() -> tuple[str, str]:
    """The server's default ``(provider_id, model_id)`` for new sessions.

    A Code thread with no model of its own runs on this pair. The file is read, never
    written: the server's store quarantines a damaged file, which the doctor must not do.
    """
    from clio_agent.gact.sessions import _default_store_path  # noqa: PLC0415

    path = _default_store_path().parent / "session-defaults.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # Missing or damaged: the server starts with no default, so neither has the doctor.
        return "", ""
    if not isinstance(payload, Mapping):
        return "", ""
    return (
        str(payload.get("provider_id") or "").strip(),
        str(payload.get("model_id") or "").strip(),
    )


def _profile_api_base(cfg: Any, provider_id: str) -> str:
    """The configured endpoint, when the configured provider is ``provider_id``.

    The server seeds its default provider profile from this config and gives a Code
    thread that profile's endpoint only when the thread's provider is the same one.
    """
    from clio_agent.providers.lm_spec import LMSpec, same_provider_identity  # noqa: PLC0415

    spec = LMSpec(
        provider=str(getattr(cfg, "provider", "") or ""),
        model=str(getattr(cfg, "model", "") or ""),
        provider_id=str(getattr(cfg, "provider_id", "") or ""),
        server_id=str(getattr(cfg, "server_id", "") or ""),
    )
    if not same_provider_identity(provider_id, spec):
        return ""
    return str(getattr(cfg, "api_base", "") or "")


def probe_model_proxy() -> IntegrationStatus:
    """The ``code_model_proxy`` row: the session-default model's HTTP route for fx."""
    from clio_agent.config import load_config_from_env  # noqa: PLC0415
    from clio_agent.gact.acp.engines import engine_for_model  # noqa: PLC0415
    from clio_agent.providers.codex import constants as codex  # noqa: PLC0415
    from clio_agent.providers.codex.errors import CodexAuthError  # noqa: PLC0415
    from clio_agent.providers.http_wire import WireRouteError, wire_route  # noqa: PLC0415

    provider_id, model_id = _session_default_model()
    source = "session_defaults"
    try:
        cfg = load_config_from_env()
    except ValueError as exc:  # a bad value or a removed key (RemovedConfigKeyError)
        return _row(
            "code_model_proxy",
            IntegrationState.MISCONFIGURED,
            f"The model provider settings could not be loaded: {exc}.",
            "Fix the model provider in config.yaml or Settings > Providers.",
            {"provider_id": provider_id, "model_id": model_id, "reason": "provider_config_invalid"},
            source="config",
        )
    if not (provider_id and model_id):
        # Web and Desktop start a thread on the configured model when no session default is set.
        provider_id = str(getattr(cfg, "provider_id", "") or "").strip()
        model_id = str(getattr(cfg, "model", "") or "").strip()
        source = "config"
    if not (provider_id and model_id):
        return _row(
            "code_model_proxy",
            IntegrationState.DEGRADED,
            "No model is set, so a new Code thread has no model until you pick one.",
            "Run `clio` to open CLIO, then choose a model in Settings > Session defaults. "
            "Models from logins on this computer, such as `codex login`, are listed there.",
            {"reason": "model_unconfigured"},
            source="session_defaults",
        )
    details: dict[str, Any] = {"provider_id": provider_id, "model_id": model_id}
    ref = f"{provider_id}/{model_id}"
    if (engine_id := engine_for_model(provider_id)) != "fx":
        return _engine_row(engine_id, ref, details, source)
    try:
        if provider_id == codex.PROVIDER_ID:
            if not _codex_signed_in():
                raise WireRouteError(
                    "no Codex sign-in", reason="codex_login_required", provider_id=provider_id
                )
            protocol, api_base = "openai-responses", f"{codex.CODEX_BASE}/codex"
        else:
            # The route, not the provider, names the protocol: Copilot's depends on the model.
            route = wire_route(
                provider_id, model_id=model_id, api_base=_profile_api_base(cfg, provider_id)
            )
            protocol, api_base = route.protocol, route.api_base
        details["protocol"] = protocol
    except (WireRouteError, CodexAuthError) as exc:
        reason = exc.reason if isinstance(exc, WireRouteError) else "codex_auth_failed"
        details["reason"] = reason
        return _row(
            "code_model_proxy",
            IntegrationState.MISCONFIGURED,
            f"fx cannot reach the default model {ref}: {exc}.",
            _ROUTE_FIXES.get(reason, "Fix the provider's sign-in in Settings > Providers."),
            details,
            source=source,
        )
    details["api_base"] = api_base
    refused = _local_endpoint_refusal(api_base)
    if refused:
        details["reason"] = "model_endpoint_unreachable"
        return _row(
            "code_model_proxy",
            IntegrationState.DEGRADED,
            f"fx routes to {ref} at {api_base}, but nothing answers there ({refused}).",
            f"Start the {provider_id} server, "
            "or pick another model in Settings > Session defaults.",
            details,
            source=source,
        )
    contacted = "it answers" if _is_loopback_url(api_base) else "a remote host, not contacted"
    return _row(
        "code_model_proxy",
        IntegrationState.READY,
        f"fx routes to {ref} through the proxy ({protocol} at {api_base}; {contacted}).",
        "None.",
        details,
        source=source,
    )


def _engine_row(
    engine_id: str, ref: str, details: dict[str, Any], source: str
) -> IntegrationStatus:
    """The row for a default model whose own engine runs Code threads instead of fx."""
    from clio_agent.gact.acp.engines import resolve_engine  # noqa: PLC0415

    status = resolve_engine(engine_id)
    details.update(engine_id=engine_id, auth_state=status.auth_state)
    name = status.spec.name
    if not status.available:
        details["reason"] = status.reason_code or "engine_unavailable"
        return _row(
            "code_model_proxy",
            IntegrationState.MISCONFIGURED,
            f"Code threads on {ref} run {name}, which is unavailable: {status.unavailable_reason}.",
            status.fix
            or "Install the engine, or pick another model in Settings > Session defaults.",
            details,
            source=source,
        )
    details["binary"] = status.resolved_binary
    signed_out = status.auth_state == "credentials_missing"
    return _row(
        "code_model_proxy",
        IntegrationState.DEGRADED if signed_out else IntegrationState.READY,
        f"Code threads on {ref} run {name} ({status.resolved_binary}), which has no login "
        f"on this computer ({status.auth_detail})."
        if signed_out
        else f"Code threads on {ref} run {name} ({status.resolved_binary}) with its own "
        f"login, not the proxy ({status.auth_detail or status.auth_state}).",
        f"Sign in to {name} on this computer." if signed_out else "None.",
        details,
        source=source,
    )


def _is_loopback_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == "localhost" or host.startswith("127.") or host == "::1"


def _local_endpoint_refusal(url: str) -> str:
    """Why a model server on this computer does not accept connections ("" when it does).

    Only a loopback endpoint is dialled. A remote one may sit behind a proxy that a
    direct connection cannot pass, so not reaching it here would prove nothing.
    """
    if not _is_loopback_url(url):
        return ""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        with socket.create_connection(
            (parts.hostname or "127.0.0.1", port), timeout=_LOOPBACK_CONNECT_TIMEOUT_S
        ):
            return ""
    except OSError as exc:
        return exc.strerror or type(exc).__name__


_GIT_SOURCES = {"path": "on PATH", "bundled": "bundled with CLIO", "override": "from CLIO_GIT"}


def probe_git(env: Mapping[str, str] | None = None) -> IntegrationStatus:
    """The ``code_git`` row: the git Code threads run, as CLIO resolves it."""
    from clio_agent.runtime.git_executable import (  # noqa: PLC0415
        GitUnavailableError,
        resolve_git,
    )

    try:
        git = resolve_git(env)
    except GitUnavailableError as exc:
        return _row(
            "code_git",
            IntegrationState.UNAVAILABLE,
            "Code cannot start a thread without git",
            str(exc),
            {"reason": "git_not_found"},
            source="probe",
        )
    return _row(
        "code_git",
        IntegrationState.READY,
        f"git {_GIT_SOURCES.get(git.source, git.source)} ({git.path}).",
        "",
        {"path": str(git.path), "source": git.source},
        source="probe",
    )


def code_readiness_rows() -> list[IntegrationStatus]:
    """Every Code readiness row, in doctor order."""
    return [probe_git(), probe_fx(), probe_code_sandbox(), probe_model_proxy()]


def main(argv: list[str] | None = None) -> int:
    """Print the Code readiness rows; exit 1 when git, fx or its route is not ready."""
    parser = argparse.ArgumentParser(prog="python -m clio_agent.runtime.code_readiness")
    parser.add_argument("--json", action="store_true", help="print the rows as JSON")
    args = parser.parse_args(argv)
    from clio_agent.runtime.sandbox import install_sandbox  # noqa: PLC0415

    install_sandbox()  # this process spawns nothing; resolving makes the fence row real
    rows = code_readiness_rows()
    if args.json:
        print(json.dumps([row.to_dict() for row in rows], indent=2))
    else:
        for row in rows:
            print(f"  {row.state.value:<13} {row.name:<24} {row.summary}")
            if row.state is not IntegrationState.READY:
                print(f"  {'':<13} {'':<24} fix: {row.next_action}")
    blocking = {"code_git", "code_fx", "code_model_proxy"}
    ready = all(r.state is IntegrationState.READY for r in rows if r.name in blocking)
    return 0 if ready else 1


if __name__ == "__main__":
    raise SystemExit(main())
