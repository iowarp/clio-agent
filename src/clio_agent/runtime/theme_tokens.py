"""Host theme-token publication for plugin-served pages and tools.

CLIO writes its resolved theme tokens (colors, typefaces, radius, and light/dark
variants) to ``<user_cache_dir>/theme/current.json`` and exposes that path as
``CLIO_THEME_FILE`` in workspace shells, code kernels, and plugin MCP servers.
Because ``user_cache_dir()`` sits inside :func:`clio_agent.runtime.read_rules.runtime_read_roots`,
confined child processes can read the token file even when ``read-anywhere`` is off.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import weakref
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from clio_agent import paths
from clio_agent.runtime import trace

THEME_FILE_VAR = "CLIO_THEME_FILE"
ColorScheme = Literal["light", "dark"]
ThemeListener = Callable[[dict[str, Any]], None]

_LOCK = threading.RLock()
_LISTENERS: list[weakref.ref[Any] | ThemeListener] = []

_DEFAULT_FONTS: dict[str, str] = {
    "typeface-ui": "'IBM Plex Sans', system-ui, -apple-system, 'Segoe UI', sans-serif",
    "typeface-voice": "'Literata Variable', 'Literata', 'Iowan Old Style', Georgia, serif",
    "typeface-heading": "'Literata Variable', 'Literata', 'Iowan Old Style', Georgia, serif",
    "typeface-mono": "'IBM Plex Mono', ui-monospace, 'SFMono-Regular', Menlo, monospace",
}

_DEFAULT_LENGTH: dict[str, str] = {"radius": "0.5rem"}

_NOTEBOOK_LIGHT_TOKENS: dict[str, str] = {
    "background": "#f3efe6",
    "foreground": "#2b2a26",
    "card": "#fbf8f1",
    "card-foreground": "#2b2a26",
    "popover": "#fffdf8",
    "popover-foreground": "#2b2a26",
    "secondary": "#ede7da",
    "secondary-foreground": "#2b2a26",
    "muted": "#ede7da",
    "muted-foreground": "#675f53",
    "faint": "#8a8378",
    "hover": "#ece6da",
    "accent": "#dcebe7",
    "accent-foreground": "#1f4f4b",
    "accent-border": "#a9cdc6",
    "border": "#ddd6c8",
    "input": "#c9c0ae",
    "ring": "#2f6f6a",
    "link": "#2f6f6a",
    "primary": "#2f6f6a",
    "primary-foreground": "#fbf8f1",
    "action": "#9a4a12",
    "destructive": "#b3261e",
    "destructive-foreground": "#8c1d18",
    "info": "#3a6690",
    "info-foreground": "#234b70",
    "success": "#2f6f6a",
    "success-foreground": "#1f4f4b",
    "warning": "#8a5d10",
    "warning-foreground": "#6e4e12",
    "chart-1": "#2f6f6a",
    "chart-2": "#b07a1e",
    "chart-3": "#a8472f",
    "chart-4": "#4f6d8f",
    "chart-5": "#847c6d",
    "category-1": "#2f6f6a",
    "category-2": "#b07a1e",
    "category-3": "#a8472f",
    "category-4": "#4f6d8f",
    "category-5": "#847c6d",
    "category-6": "#6b8e4e",
    "category-7": "#8c5a7a",
    "category-8": "#3f7c8c",
    "category-9": "#c08a5b",
    "category-10": "#5e6e3a",
    "category-11": "#c98593",
    "category-12": "#6a5f8e",
    "scale-low": "#3f7c8c",
    "scale-mid": "#b07a1e",
    "scale-high": "#7a3022",
    "syntax-foreground": "#2b2a26",
    "syntax-background": "#ede7da",
    "syntax-token-comment": "#6b655a",
}

_NOTEBOOK_DARK_TOKENS: dict[str, str] = {
    "background": "#1e1c19",
    "foreground": "#ece6da",
    "card": "#26231f",
    "card-foreground": "#ece6da",
    "popover": "#2f2c26",
    "popover-foreground": "#ece6da",
    "secondary": "#2a2823",
    "secondary-foreground": "#ece6da",
    "muted": "#2a2823",
    "muted-foreground": "#9c9588",
    "faint": "#6f695f",
    "hover": "#25231f",
    "accent": "#21403d",
    "accent-foreground": "#9fd3cb",
    "accent-border": "#2f5e58",
    "border": "#3a3630",
    "input": "#4a453d",
    "ring": "#5fa8a0",
    "link": "#74b8b0",
    "primary": "#5fa8a0",
    "primary-foreground": "#16211f",
    "action": "#e8a05f",
    "destructive": "#e5675c",
    "destructive-foreground": "#f2b8b5",
    "info": "#8db4da",
    "info-foreground": "#a9c7e6",
    "success": "#5fa8a0",
    "success-foreground": "#9fd3cb",
    "warning": "#e8c27a",
    "warning-foreground": "#e8c27a",
    "chart-1": "#5fa8a0",
    "chart-2": "#e8c27a",
    "chart-3": "#e8a595",
    "chart-4": "#8db4da",
    "chart-5": "#b3ac9f",
    "category-1": "#5fa8a0",
    "category-2": "#e8c27a",
    "category-3": "#e8a595",
    "category-4": "#8db4da",
    "category-5": "#b3ac9f",
    "category-6": "#a3c585",
    "category-7": "#c99ab8",
    "category-8": "#7fbccb",
    "category-9": "#ddb48c",
    "category-10": "#b5c27c",
    "category-11": "#d68c9a",
    "category-12": "#ab9fd6",
    "scale-low": "#7fbccb",
    "scale-mid": "#e8c27a",
    "scale-high": "#e8a595",
    "syntax-foreground": "#ece6da",
    "syntax-background": "#2a2823",
    "syntax-token-comment": "#9c9588",
}


def theme_file_path() -> Path:
    """Path to the published host theme-token file inside CLIO's readable cache root."""
    return paths.user_cache_dir() / "theme" / "current.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def default_theme_snapshot() -> dict[str, Any]:
    """CLIO's shipped default appearance (Notebook dark, plus its light/dark pair)."""
    light_variant = {
        "tokens": dict(_NOTEBOOK_LIGHT_TOKENS),
        "fonts": dict(_DEFAULT_FONTS),
        "length": dict(_DEFAULT_LENGTH),
    }
    dark_variant = {
        "tokens": dict(_NOTEBOOK_DARK_TOKENS),
        "fonts": dict(_DEFAULT_FONTS),
        "length": dict(_DEFAULT_LENGTH),
    }
    return {
        "version": 1,
        "updated_at": _now_iso(),
        "theme_id": "dark",
        "color_scheme": "dark",
        "tokens": dict(_NOTEBOOK_DARK_TOKENS),
        "fonts": dict(_DEFAULT_FONTS),
        "length": dict(_DEFAULT_LENGTH),
        "variants": {"light": light_variant, "dark": dark_variant},
    }


def _atomic_write_json(target: Path, payload: Mapping[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".theme-", suffix=".json", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def ensure_theme_file() -> Path:
    """Ensure ``current.json`` exists on disk and return its path."""
    target = theme_file_path()
    with _LOCK:
        if target.is_file():
            return target
        snapshot = default_theme_snapshot()
        try:
            _atomic_write_json(target, snapshot)
        except OSError as exc:
            trace.event(
                "HOST-THEME",
                "theme_file_seed_failed reason=theme_file_write_error path=%s error=%s: %s",
                target,
                type(exc).__name__,
                exc,
            )
        return target


def _clean_string_map(raw: Any, *, field_name: str, max_entries: int = 256) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{field_name} must be an object of string values")
    if len(raw) > max_entries:
        raise ValueError(f"{field_name} exceeds {max_entries} entries")
    cleaned: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key or len(key) > 80:
            raise ValueError(f"{field_name} contains an invalid token name")
        if not isinstance(value, str) or len(value) > 400 or "\n" in value or "\r" in value:
            raise ValueError(f"{field_name}.{key} must be a single-line string")
        cleaned[key] = value.strip()
    return cleaned


def _normalize_variant(raw: Any, *, label: str) -> dict[str, dict[str, str]]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{label} must be an object")
    tokens = _clean_string_map(raw.get("tokens") or {}, field_name=f"{label}.tokens")
    if not tokens:
        raise ValueError(f"{label}.tokens must not be empty")
    fonts = _clean_string_map(
        raw.get("fonts") if raw.get("fonts") is not None else _DEFAULT_FONTS,
        field_name=f"{label}.fonts",
        max_entries=16,
    )
    length = _clean_string_map(
        raw.get("length") if raw.get("length") is not None else _DEFAULT_LENGTH,
        field_name=f"{label}.length",
        max_entries=16,
    )
    return {"tokens": tokens, "fonts": fonts, "length": length}


def normalize_theme_snapshot(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a client-supplied host theme snapshot."""
    theme_id = payload.get("theme_id")
    if not isinstance(theme_id, str) or not theme_id.strip() or len(theme_id) > 64:
        raise ValueError("theme_id must be a non-empty string")
    scheme = payload.get("color_scheme")
    if scheme not in ("light", "dark"):
        raise ValueError("color_scheme must be 'light' or 'dark'")
    active = _normalize_variant(payload, label="theme")
    raw_variants = payload.get("variants")
    if isinstance(raw_variants, Mapping):
        light = (
            _normalize_variant(raw_variants["light"], label="variants.light")
            if "light" in raw_variants
            else (active if scheme == "light" else default_theme_snapshot()["variants"]["light"])
        )
        dark = (
            _normalize_variant(raw_variants["dark"], label="variants.dark")
            if "dark" in raw_variants
            else (active if scheme == "dark" else default_theme_snapshot()["variants"]["dark"])
        )
    else:
        defaults = default_theme_snapshot()["variants"]
        light = active if scheme == "light" else defaults["light"]
        dark = active if scheme == "dark" else defaults["dark"]
    return {
        "version": 1,
        "updated_at": _now_iso(),
        "theme_id": theme_id.strip(),
        "color_scheme": scheme,
        "tokens": active["tokens"],
        "fonts": active["fonts"],
        "length": active["length"],
        "variants": {"light": light, "dark": dark},
    }


def read_theme_snapshot() -> dict[str, Any]:
    """Read the current host theme snapshot, seeding defaults when absent or corrupt."""
    target = ensure_theme_file()
    try:
        loaded = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and loaded.get("color_scheme") in ("light", "dark"):
            return loaded
        reason = "invalid_shape"
    except (OSError, ValueError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
    trace.event(
        "HOST-THEME",
        "theme_file_fallback reason=theme_file_corrupt_or_unreadable path=%s detail=%s",
        target,
        reason,
    )
    snapshot = default_theme_snapshot()
    try:
        with _LOCK:
            _atomic_write_json(target, snapshot)
    except OSError:
        pass
    return snapshot


def current_color_scheme() -> ColorScheme:
    """Return ``'light'`` or ``'dark'`` from the current published host theme."""
    scheme = read_theme_snapshot().get("color_scheme")
    return "light" if scheme == "light" else "dark"


def subscribe_theme_changes(listener: ThemeListener) -> None:
    """Register an in-process callback notified when ``write_theme_snapshot`` commits."""
    with _LOCK:
        entry: weakref.ref[Any] | ThemeListener = (
            weakref.WeakMethod(listener) if hasattr(listener, "__self__") else listener
        )
        _LISTENERS.append(entry)


def write_theme_snapshot(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate, atomically persist, and broadcast a new host theme snapshot."""
    snapshot = normalize_theme_snapshot(payload)
    target = theme_file_path()
    with _LOCK:
        _atomic_write_json(target, snapshot)
        callbacks: list[ThemeListener] = []
        alive: list[weakref.ref[Any] | ThemeListener] = []
        for entry in _LISTENERS:
            if isinstance(entry, weakref.ref):
                resolved = entry()
                if resolved is not None:
                    alive.append(entry)
                    callbacks.append(resolved)
            else:
                alive.append(entry)
                callbacks.append(entry)
        _LISTENERS[:] = alive
    for callback in callbacks:
        try:
            callback(snapshot)
        except Exception as exc:  # noqa: BLE001
            trace.event(
                "HOST-THEME",
                "theme_listener_failed listener=%r error=%s: %s",
                callback,
                type(exc).__name__,
                exc,
            )
    return snapshot


__all__ = [
    "THEME_FILE_VAR",
    "ColorScheme",
    "current_color_scheme",
    "default_theme_snapshot",
    "ensure_theme_file",
    "normalize_theme_snapshot",
    "read_theme_snapshot",
    "subscribe_theme_changes",
    "theme_file_path",
    "write_theme_snapshot",
]
