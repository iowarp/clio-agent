"""Per-session ``FX_HOME`` preparation wiring ``vercel-labs/fx`` to CLIO's loopback model proxy."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

from clio_coder.fx_adapter import profile_settings
from clio_coder.types import CoderError

PROXY_TOKEN_ENV = "CLIO_MODEL_PROXY_TOKEN"


def session_home(instance_home: Path) -> Path:
    """Use the same private directory for native commands and ACP."""
    home = instance_home / "fx-home"
    if instance_home.is_symlink() or home.is_symlink():
        raise CoderError("Linked session home refused", reason="invalid_session_home")
    return home


def write_config(path: Path, settings: Mapping[str, Any]) -> None:
    """Replace a worker-visible file without following links left in its place."""
    staged = path.with_name(f".{path.name}.{uuid4().hex}")
    fd = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(settings, stream, indent=2)
            stream.write("\n")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def default_state_root() -> Path:
    if override := os.environ.get("CLIO_CODER_STATE_DIR", "").strip():
        return Path(override).expanduser()
    if home := os.environ.get("CLIO_AGENT_HOME", "").strip():
        return Path(home).expanduser() / "state" / "clio-coder"
    xdg = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "clio-coder"


def _safe_session_dir_name(session_id: str) -> str:
    cleaned = session_id.strip()
    if not cleaned:
        raise CoderError("session_id must not be empty", reason="invalid_session_id")
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:20]


def prepare_fx_home(
    session_id: str,
    *,
    proxy_url: str,
    proxy_token: str | None,
    model_id: str,
    protocol: str = "openai-chat-completions",
    proxy_token_env: str = PROXY_TOKEN_ENV,
    model_metadata: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    home_override: Path | None = None,
    env_home_path: str | None = None,
    extra_settings: Mapping[str, Any] | None = None,
) -> tuple[Path, dict[str, str]]:
    """Write ``settings.json`` with ``providers.clio_proxy`` and return ``(home_dir, env)``.

    The bearer token is never written to disk — ``settings.json`` references
    ``proxy_token_env`` and the short-lived revocable token is passed only in
    the child environment.
    """
    if home_override is not None:
        fx_home = home_override
    else:
        root = state_root or default_state_root()
        fx_home = root / "sessions" / _safe_session_dir_name(session_id)

    cache_dir = fx_home / "cache"
    tmp_dir = fx_home / "tmp"
    for directory in (fx_home, cache_dir, tmp_dir):
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    token_env = proxy_token_env.strip() or PROXY_TOKEN_ENV
    provider_entry: dict[str, Any] = {
        "protocol": protocol,
        "base_url": proxy_url,
        "fetch_models": True,
        "auth": {"type": "none"} if proxy_token is None else {"type": "bearer", "env": token_env},
    }
    if model_metadata:
        clean_meta = {
            k: v
            for k, v in model_metadata.items()
            if k in {"context_window", "max_output_tokens", "supports_vision", "reasoning_efforts"}
            and v is not None
        }
        if clean_meta:
            provider_entry["model_metadata"] = {model_id: clean_meta}

    settings: dict[str, Any] = {
        "providers": {"clio_proxy": provider_entry},
        **profile_settings(),
    }
    if extra_settings:
        for key, value in extra_settings.items():
            if key != "providers":
                settings[key] = value

    write_config(fx_home / "settings.json", settings)

    home_str = env_home_path if env_home_path is not None else str(fx_home)
    cache_str = f"{home_str.rstrip('/')}/cache" if env_home_path is not None else str(cache_dir)
    tmp_str = f"{home_str.rstrip('/')}/tmp" if env_home_path is not None else str(tmp_dir)

    env: dict[str, str] = {
        "FX_HOME": home_str,
        "FX_PROVIDER": "clio_proxy",
        "FX_MODEL": model_id,
        "FX_PERMISSION_MODE": "ask",
        "XDG_CACHE_HOME": cache_str,
        "TMPDIR": tmp_str,
        "TMP": tmp_str,
        "TEMP": tmp_str,
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }
    if proxy_token is not None:
        env[token_env] = proxy_token
    return fx_home, env


def remove_fx_home(session_id: str, *, state_root: Path | None = None) -> bool:
    root = state_root or default_state_root()
    fx_home = root / "sessions" / _safe_session_dir_name(session_id)
    if not fx_home.exists():
        return False
    shutil.rmtree(fx_home)
    return True
