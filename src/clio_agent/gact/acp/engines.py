"""ACP engine catalog and model route resolution."""

from __future__ import annotations

import os
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from clio_agent.gact.acp.fx_packaging import resolve_fx_binary
from clio_agent.gact.acp.types import AcpEngineSpec, AcpEngineStatus, AcpError, AuthMode
from clio_agent.gact.acp.wsl_discovery import wsl_fx_status
from clio_agent.providers.custom_transports import CLAUDE_CODE_PROVIDER

_CUSTOM_ENGINES: dict[str, AcpEngineSpec] = {}
_BUILTIN_ENGINES: tuple[AcpEngineSpec, ...] = (
    AcpEngineSpec(
        id="fx",
        name="fx (bundled default)",
        command="fx",
        args=("acp",),
        auth_mode="proxy",
        supports_steer=True,
        supports_load=True,
        supports_images=True,
        ask_mode="ask",
    ),
    AcpEngineSpec(
        id="claude-code",
        name="Claude Code (ACP)",
        command="claude-agent-acp",
        alt_commands=("claude-code-acp",),
        auth_mode="native",
        supports_steer=True,
        supports_load=True,
        supports_images=True,
        home_dirs=(".claude",),
        auth_files=(".claude/.credentials.json",),
        auth_env=("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"),
        ask_mode="default",
    ),
)
_HOME_VARS = (
    (".claude/", "CLAUDE_CONFIG_DIR"),
    (".local/share/", "XDG_DATA_HOME"),
    (".local/state/", "XDG_STATE_HOME"),
    (".cache/", "XDG_CACHE_HOME"),
    (".config/", "XDG_CONFIG_HOME"),
)
_INSTALL_FIXES = {"claude-code": "npm install -g @agentclientprotocol/claude-agent-acp"}
PROVIDER_ENGINES = {CLAUDE_CODE_PROVIDER: "claude-code"}
_MODES_LISTING = ("modes", "availableModes", "id", "currentModeId", "session/set_mode", "modeId")
_MODELS_LISTING = (
    "models",
    "availableModels",
    "modelId",
    "currentModelId",
    "session/set_model",
    "modelId",
)


def _home_path(rel: str) -> Path:
    for prefix, var in _HOME_VARS:
        if f"{rel}/".startswith(prefix) and (base := os.environ.get(var)):
            return Path(base) / f"{rel}/".removeprefix(prefix).rstrip("/")
    return Path.home() / rel


def _status(spec: AcpEngineSpec) -> AcpEngineStatus:
    if spec.auth_mode == "proxy":
        auth_state, auth_detail = (
            "via_clio_proxy",
            "CLIO's model proxy supplies the session's provider login",
        )
    elif not spec.auth_files and not spec.auth_env:
        auth_state, auth_detail = (
            "unknown",
            "the engine reports its login only when a session starts",
        )
    else:
        home = Path.home()
        paths = [_home_path(rel) for rel in spec.auth_files]

        def shown(path: Path) -> str:
            return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)

        found = [shown(p) for p in paths if p.is_file()] + [
            f"${n}" for n in spec.auth_env if os.environ.get(n)
        ]
        auth_state, auth_detail = (
            ("credentials_found", ", ".join(found))
            if found
            else (
                "credentials_missing",
                f"log in with the engine first; checked {', '.join([shown(p) for p in paths] + [f'${n}' for n in spec.auth_env])}",
            )
        )
    if (in_wsl := wsl_fx_status(spec)) is not None:
        return replace(in_wsl, auth_state=auth_state, auth_detail=auth_detail)
    if spec.id == "claude-code":
        from clio_agent.providers.components.client_binary import claude_client  # noqa: PLC0415

        if not (cli := claude_client().path):
            return AcpEngineStatus(
                spec=spec,
                available=False,
                unavailable_reason="the Claude Code CLI (claude) is not installed",
                auth_state=auth_state,
                auth_detail=auth_detail,
                reason_code="claude_cli_not_found",
                fix="Install Claude Code (`npm install -g @anthropic-ai/claude-code`), then run `claude` once to sign in",
            )
        spec = replace(spec, env_overlay=(*spec.env_overlay, ("CLAUDE_CODE_EXECUTABLE", cli)))
    if spec.id == "fx" and spec.command == "fx":
        path, detail = resolve_fx_binary()
        resolved, reason = (str(path), "") if path is not None else (None, detail)
    elif Path(spec.command).is_absolute():
        resolved, reason = (
            (spec.command, "")
            if Path(spec.command).is_file()
            else (None, f"engine binary not found: {spec.command}")
        )
    else:
        names = (spec.command, *spec.alt_commands)
        found_bin = next((p for n in names if (p := shutil.which(n))), None)
        resolved, reason = (
            (found_bin, "")
            if found_bin
            else (None, f"{' or '.join(names)} binary not found on PATH")
        )
    missing = resolved is None and spec.id in _INSTALL_FIXES
    return AcpEngineStatus(
        spec=spec,
        available=resolved is not None,
        resolved_binary=resolved,
        unavailable_reason=reason,
        auth_state=auth_state,
        auth_detail=auth_detail,
        reason_code="engine_binary_missing" if missing else "",
        fix=_INSTALL_FIXES[spec.id] if missing else "",
    )


def native_write_roots(spec: AcpEngineSpec) -> list[Path]:
    return [_home_path(rel) for rel in spec.home_dirs]


def engine_for_model(provider_id: str) -> str:
    return PROVIDER_ENGINES.get(provider_id.strip(), "fx")


def choose_engine(code_meta: Mapping[str, Any], provider_id: str, engine_id: str = "") -> str:
    if explicit := engine_id.strip():
        return explicit
    if code_meta.get("engine_pinned") and (pinned := str(code_meta.get("engine_id") or "").strip()):
        return pinned
    return engine_for_model(provider_id)


def _setting_request(
    acp_sid: str,
    session_result: Any,
    category: str,
    listing: tuple[str, ...],
    want: str,
    *,
    unlisted: bool = False,
) -> tuple[str, dict[str, Any]] | str | None:
    res = session_result if isinstance(session_result, Mapping) else {}
    raw_options = res.get("configOptions")
    for opt in raw_options if isinstance(raw_options, list) else ():
        if not isinstance(opt, Mapping) or category not in (opt.get("category"), opt.get("id")):
            continue
        vals = [str(o.get("value")) for o in opt.get("options") or () if isinstance(o, Mapping)]
        if want in vals or unlisted:
            return (
                None
                if opt.get("currentValue") == want
                else (
                    "session/set_config_option",
                    {"sessionId": acp_sid, "configId": opt.get("id"), "value": want},
                )
            )
    key, entries, id_key, current_key, method, param = listing
    if isinstance(listed := res.get(key), Mapping):
        if want in [
            str(m.get(id_key)) for m in listed.get(entries) or () if isinstance(m, Mapping)
        ]:
            return (
                None
                if listed.get(current_key) == want
                else (method, {"sessionId": acp_sid, param: want})
            )
    return f"{category}_unmapped"


def mode_request(
    spec: AcpEngineSpec, acp_sid: str, res: Any
) -> tuple[str, dict[str, Any]] | str | None:
    return (
        _setting_request(acp_sid, res, "mode", _MODES_LISTING, spec.ask_mode)
        if spec.ask_mode
        else None
    )


def model_request(acp_sid: str, res: Any, model_id: str) -> tuple[str, dict[str, Any]] | str | None:
    return _setting_request(acp_sid, res, "model", _MODELS_LISTING, model_id, unlisted=True)


def known_coding_engines() -> frozenset[str]:
    """Engine ids valid on ``CodingEngine(..., engine=...)``: ``fx`` plus test custom engines."""
    return frozenset({"fx", *_CUSTOM_ENGINES})


def register_custom_engine(spec: AcpEngineSpec) -> None:
    if not spec.id.strip():
        raise ValueError("engine spec id must be non-empty")
    _CUSTOM_ENGINES[spec.id] = spec


def _catalog(
    extra: Sequence[AcpEngineSpec] | Mapping[str, AcpEngineSpec] | None = None,
) -> dict[str, AcpEngineSpec]:
    cat = {s.id: s for s in _BUILTIN_ENGINES} | _CUSTOM_ENGINES
    if extra is not None:
        cat.update(extra if isinstance(extra, Mapping) else {s.id: s for s in extra})
    return cat


def catalog_revision() -> tuple[Any, ...]:
    """Opaque freshness key reflecting env overrides, registered custom engines, and provider routes."""
    return (
        os.environ.get("CLIO_FX_BIN", ""),
        tuple(sorted(_CUSTOM_ENGINES.items())),
        tuple(sorted(PROVIDER_ENGINES.items())),
    )


def list_engines(
    extra_engines: Sequence[AcpEngineSpec] | Mapping[str, AcpEngineSpec] | None = None,
) -> list[AcpEngineStatus]:
    return [_status(s) for s in _catalog(extra_engines).values()]


def resolve_engine(
    engine_id: str,
    extra_engines: Sequence[AcpEngineSpec] | Mapping[str, AcpEngineSpec] | None = None,
) -> AcpEngineStatus:
    cat = _catalog(extra_engines)
    if (spec := cat.get(engine_id)) is None:
        raise AcpError(
            f"unknown ACP engine: {engine_id!r}",
            reason="unknown_engine",
            engine_id=engine_id,
            known=sorted(cat),
        )
    return _status(spec)


def code_engine_ready() -> bool:
    return resolve_engine("fx").available


def resolve_acp_model_route(
    app: Any,
    session: Any,
    *,
    provider_id: str = "",
    model_id: str = "",
    auth_mode: AuthMode = "proxy",
) -> tuple[str, str]:
    """Resolve ``(provider_id, model_id)``: explicit > session.model > session_defaults > native unknown."""

    def pair(raw: Any) -> tuple[str, str]:
        g = raw.get if isinstance(raw, Mapping) else lambda k, d="": getattr(raw, k, d)
        return str(g("provider_id") or "").strip(), str(g("model_id") or "").strip()

    exp_p, exp_m = provider_id.strip(), model_id.strip()
    if exp_p and not exp_m:
        raise ValueError("provider_id was specified without model_id")
    if exp_p and exp_m:
        return exp_p, exp_m
    sess_p, sess_m = pair(getattr(session, "model", None))
    if exp_m and (exp_p or sess_p):
        return exp_p or sess_p, exp_m
    if sess_p and sess_m:
        return sess_p, sess_m
    if (defaults := getattr(getattr(app, "state", None), "session_defaults", None)) is not None:
        dp, dm = pair(defaults.get() if callable(getattr(defaults, "get", None)) else defaults)
        if dp and dm:
            return dp, dm
    if auth_mode == "native":
        return "unknown", "unknown"
    raise AcpError(
        "no provider_id/model_id configured for proxy-authenticated ACP session",
        reason="model_unconfigured",
        auth_mode=auth_mode,
    )


__all__ = [
    "catalog_revision",
    "choose_engine",
    "code_engine_ready",
    "engine_for_model",
    "known_coding_engines",
    "list_engines",
    "mode_request",
    "model_request",
    "native_write_roots",
    "register_custom_engine",
    "resolve_acp_model_route",
    "resolve_engine",
]
