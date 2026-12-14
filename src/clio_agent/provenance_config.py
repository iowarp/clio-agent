"""Agentic-provenance provider configuration — the ONE precedence ladder (#1247).

Both sides of the provenance split read the same decision: which agentic
providers are configured (new ``provenance.agentic.providers`` /
``CLIO_PROVENANCE_PROVIDERS``, with explicit-legacy ``trace.backend`` /
``CLIO_SEMANTIC_TRACE_BACKEND`` translation, then the default). Before this
module the ladder existed three times — ``gact/provenance/factory.py``,
``arc/memory.py``'s durable-trace decision, and the default literal — and the
copies could drift. ``arc/`` must stay free of gact imports, so the neutral
home is this top-level module; ``gact/provenance/factory.py`` re-exports its
public names unchanged.

The DEFAULT (``["jsonl"]`` — durable native provenance on) is decided HERE
and mirrored by ``config.defaults.yaml`` (drift-checked in CI by
``scripts/gen_env_reference.py --check``); change them together.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from clio_agent import conf, paths

logger = logging.getLogger(__name__)

AgenticStore = Literal["native", "flowcept", "none"]

_FLOWCEPT_WATERMARK_LOCK = threading.Lock()
_FLOWCEPT_PENDING: dict[str, set[str]] = {}
_FLOWCEPT_CONFIRMED_COUNT: dict[str, int] = {}


def configured_jsonl_root() -> Path:
    """Return the native JSONL journal directory (or configured path)."""
    raw = conf.resolve(
        "provenance.agentic.native.path",
        env="CLIO_PROVENANCE_NATIVE_PATH",
        default="",
        cast=conf.as_str,
    ).strip()
    if raw:
        return Path(raw)
    legacy = conf.resolve(
        "trace.path",
        env="CLIO_SEMANTIC_TRACE_PATH",
        default="",
        cast=conf.as_str,
    ).strip()
    if legacy:
        return Path(legacy)
    return paths.user_data_dir() / "traces"


def record_flowcept_pending(session_id: str, task_id: str) -> None:
    """Record a Flowcept task awaiting DB persistence confirmation for ``session_id``."""
    if not session_id or not task_id:
        return
    with _FLOWCEPT_WATERMARK_LOCK:
        _FLOWCEPT_PENDING.setdefault(session_id, set()).add(task_id)


def record_flowcept_confirmed(session_id: str, task_id: str) -> None:
    """Mark ``task_id`` confirmed in Flowcept DB and advance the session watermark."""
    if not session_id or not task_id:
        return
    with _FLOWCEPT_WATERMARK_LOCK:
        pending = _FLOWCEPT_PENDING.get(session_id)
        if pending is not None:
            pending.discard(task_id)
            if not pending:
                _FLOWCEPT_PENDING.pop(session_id, None)
        _FLOWCEPT_CONFIRMED_COUNT[session_id] = _FLOWCEPT_CONFIRMED_COUNT.get(session_id, 0) + 1


def flowcept_has_unconfirmed(session_id: str) -> bool:
    """Return True when Flowcept is active and ``session_id`` has unconfirmed tasks."""
    if configured_agentic_store() != "flowcept":
        return False
    with _FLOWCEPT_WATERMARK_LOCK:
        return bool(_FLOWCEPT_PENDING.get(session_id))


def flowcept_watermark_status(session_id: str) -> dict[str, Any]:
    """Return pending/confirmed counts for ``session_id``."""
    with _FLOWCEPT_WATERMARK_LOCK:
        return {
            "session_id": session_id,
            "pending_count": len(_FLOWCEPT_PENDING.get(session_id, ())),
            "confirmed_count": _FLOWCEPT_CONFIRMED_COUNT.get(session_id, 0),
        }


_DISABLED = {"", "none", "off", "disabled"}

#: Provider names that keep a REPLAYABLE native copy of the event stream.
_NATIVE_DURABLE = {"jsonl", "file", "native", "factory"}

_DUAL_STORE_WARNED = False


def _is_managed_policy_active() -> bool:
    checker = getattr(conf.store(), "managed_policy_active", None)
    return bool(checker()) if callable(checker) else bool(checker)


def configured_agentic_store() -> AgenticStore:
    """Resolve the single exclusive execution provenance store: ``native`` or ``flowcept``.

    Reads managed policy locks first, then ``provenance.agentic.store`` /
    ``CLIO_PROVENANCE_AGENTIC_STORE``. When unset, deterministically translates
    legacy ``provenance.agentic.providers`` (``["jsonl"]`` -> ``native``;
    ``["flowcept"]`` or ``["jsonl", "flowcept"]`` -> ``flowcept``) and
    ``trace.backend``. Never returns both ``native`` and ``flowcept``.
    """
    global _DUAL_STORE_WARNED  # noqa: PLW0603

    from clio_agent.policy.loader import locked_keys  # noqa: PLC0415

    locked = locked_keys()
    if "provenance.agentic.store" in locked:
        return _normalize_agentic_store(str(locked["provenance.agentic.store"]).strip().lower())

    store_file = conf.store().file_value("provenance.agentic.store")
    store_env = os.environ.get("CLIO_PROVENANCE_AGENTIC_STORE", "").strip()
    if store_file is not conf.UNSET or store_env:
        raw = str(store_file if store_file is not conf.UNSET else store_env).strip().lower()
        return _normalize_agentic_store(raw)

    # Legacy provenance.agentic.providers translation
    file_value = conf.store().file_value("provenance.agentic.providers")
    env_value = os.environ.get("CLIO_PROVENANCE_PROVIDERS", "").strip()
    if file_value is not conf.UNSET or env_value:
        raw_list = file_value if file_value is not conf.UNSET else env_value
        legacy_names = _normalize_provider_names(conf.as_csv(raw_list))
        if "flowcept" in legacy_names and "jsonl" in legacy_names:
            if not _DUAL_STORE_WARNED:
                _DUAL_STORE_WARNED = True
                logger.warning(
                    "provenance.agentic.providers listed both jsonl and flowcept; "
                    "provenance.agentic.store is now an exclusive choice (selecting "
                    "'flowcept' backed by the bounded Flowcept write-ahead spool)"
                )
            return "flowcept"
        if "flowcept" in legacy_names:
            return "flowcept"
        if "jsonl" in legacy_names:
            return "native"
        return "none"

    legacy_file = conf.store().file_value("trace.backend")
    legacy_env = os.environ.get("CLIO_SEMANTIC_TRACE_BACKEND", "").strip()
    if legacy_file is not conf.UNSET or legacy_env:
        legacy = str(legacy_file if legacy_file is not conf.UNSET else legacy_env).strip().lower()
        if legacy in _DISABLED:
            return "none"
        if legacy in {"file", "jsonl", "native"}:
            return "native"
        if legacy in {"factory", "python_factory", "custom"}:
            return "none"
        raise ValueError(f"unsupported semantic trace backend: {legacy}")

    resolved = conf.resolve(
        "provenance.agentic.store",
        env="CLIO_PROVENANCE_AGENTIC_STORE",
        default="native",
        cast=conf.as_str,
    )
    return _normalize_agentic_store(resolved)


def _normalize_agentic_store(raw: str) -> AgenticStore:
    token = raw.strip().lower()
    if token in _DISABLED:
        return "none"
    if token in {"native", "jsonl", "file"}:
        return "native"
    if token == "flowcept":
        return "flowcept"
    raise ValueError(
        f"unsupported provenance.agentic.store: {raw!r} (expected 'native' or 'flowcept')"
    )


def configured_dev_factory(*, emit_policy_violation: bool = True) -> str:
    """Return the dev-only Python trace factory callable path, or ``""`` if disabled/blocked.

    Refused unconditionally whenever a managed policy is active
    (``factory_blocked_by_policy``).
    """
    callable_path = conf.resolve(
        "provenance.dev_factory.callable",
        env="CLIO_PROVENANCE_DEV_FACTORY",
        default="",
        cast=conf.as_str,
    ).strip()
    if not callable_path:
        callable_path = conf.resolve(
            "trace.semantic_factory",
            env="CLIO_SEMANTIC_TRACE_FACTORY",
            default="",
            cast=conf.as_str,
        ).strip()
    if not callable_path:
        return ""
    if _is_managed_policy_active():
        if emit_policy_violation:
            logger.warning(
                "clio.policy.violation_blocked reason=factory_blocked_by_policy "
                "blocked_key=provenance.dev_factory.callable source=config_or_env"
            )
            _record_policy_violation(
                blocked_key="provenance.dev_factory.callable",
                reason="factory_blocked_by_policy",
                source="config_or_env",
            )
        return ""
    return callable_path


def _record_policy_violation(*, blocked_key: str, reason: str, source: str) -> None:
    """Forward a policy violation to the policy audit recorder when available."""
    try:
        from clio_agent.policy.loader import record_policy_violation  # noqa: PLC0415

        record_policy_violation(blocked_key=blocked_key, reason=reason, source=source)
    except Exception:  # noqa: BLE001 - loader may not be initialized during early bootstrap
        pass


def configured_provider_names() -> list[str]:
    """Resolve active agentic provider names from the exclusive store selector.

    Never returns both ``"jsonl"`` and ``"flowcept"``.
    """
    store = configured_agentic_store()
    names: list[str] = []
    if store == "native":
        names.append("jsonl")
    elif store == "flowcept":
        names.append("flowcept")

    if configured_dev_factory(emit_policy_violation=False):
        names.append("factory")
    return names


def _normalize_provider_names(names: list[str]) -> list[str]:
    aliases = {"file": "jsonl", "native": "jsonl"}
    result: list[str] = []
    for raw_name in names:
        name = aliases.get(raw_name.strip().lower(), raw_name.strip().lower())
        if name in _DISABLED or name in result:
            continue
        if name not in {"jsonl", "flowcept", "factory"}:
            raise ValueError(f"unsupported agentic provenance provider: {name}")
        result.append(name)
    return result


def kvnorm_join_enabled() -> bool:
    """Whether the vLLM response id is stamped onto ``lm.call`` provenance records.

    The id (``chatcmpl-*``) is the join key between clio's
    ``ai_model_invocation`` stream and vllm-kvnorm's ``kv_token_importance``
    stream in one Flowcept store. Requires BOTH the explicit
    ``provenance.kvnorm`` opt-in AND Flowcept among the configured providers --
    without Flowcept there is no fused store to join, so the stamp stays off.
    """

    if not conf.resolve(
        "provenance.kvnorm",
        env="CLIO_PROVENANCE_KVNORM",
        default=False,
        cast=conf.as_bool,
    ):
        return False
    return "flowcept" in configured_provider_names()


def attention_capture_enabled() -> bool:
    """Whether model calls declare attention ranges for the Flowcept connector."""
    value = conf.resolve(
        "provenance.attention",
        env="CLIO_PROVENANCE_ATTENTION",
        default=False,
    )
    # Preserve the established boolean while allowing enabled + files_dir in one
    # YAML namespace. A files-only mapping does not opt the user into capture.
    if isinstance(value, Mapping):
        value = value.get("enabled", False)
    return conf.as_bool(value) and "flowcept" in configured_provider_names()


def response_id_join_enabled() -> bool:
    """Whether model provenance retains the provider response join key."""
    return kvnorm_join_enabled() or attention_capture_enabled()
