"""Which LM provider the user actually selected -- the boot-time provider decision.

``lm.provider`` has a committed base-layer default (``lm_studio``, from
``config.defaults.yaml``) so that code which *needs* a provider config always gets
a valid one. That default is not a user selection, though: treating it as one made
every server boot try to build an agent against LM Studio, probing
``127.0.0.1:1234`` ten times -- on a headless remote host that has no LM Studio at
all (ares, 2026-09-25). The provider is **unconfigured** until the user picks one
(``PUT /v1/providers/lm``, the config file, or ``CLIO_LM_PROVIDER``).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from clio_agent import conf
from clio_agent.gact.local_server_store import LocalServerEntry, catalog_servers
from clio_agent.gact.off_loop import run_off_loop

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

#: Typed reason on the ``lm_provider`` health row while no provider is selected.
LM_PROVIDER_UNCONFIGURED = "lm_provider_unconfigured"

#: CLI providers whose verified catalog rows expose usable candidate aliases.
_CANDIDATE_USABLE_KINDS = frozenset({"codex", "claude_code"})


@dataclass(frozen=True)
class ConfiguredStartupChoice:
    """A validated, currently-available provider/model choice from config under ``--no-agent``."""

    provider_id: str
    provider: str
    model: str
    api_base: str


def explicit_lm_provider() -> str:
    """Return the explicitly selected LM provider, or ``""`` when none was chosen.

    Reads the config-file layer and ``CLIO_LM_PROVIDER`` only -- never the committed
    default layer -- so an untouched install reports no selection.

    Returns:
        The provider name from ``lm.provider`` in the user/workspace config file, else
        from ``CLIO_LM_PROVIDER``, else ``""``.
    """
    file_value = conf.store().file_value("lm.provider")
    if file_value is not conf.UNSET and str(file_value).strip():
        return str(file_value).strip()
    return os.environ.get("CLIO_LM_PROVIDER", "").strip()


def explicit_lm_model() -> str:
    """Return the explicitly configured LM model, or ``""`` when none was set.

    Reads the config-file layer and ``CLIO_LM_MODEL`` only -- never a preset fallback --
    so an incomplete provider stanza never fabricates a model choice.
    """
    file_value = conf.store().file_value("lm.model")
    if file_value is not conf.UNSET and str(file_value).strip():
        return str(file_value).strip()
    return os.environ.get("CLIO_LM_MODEL", "").strip()


def _model_available_in_row(row: dict[str, Any], model_id: str) -> bool:
    """Whether ``row`` evidences ``model_id`` (or one of its aliases) as chat-usable now."""
    from clio_agent.gact.provider_catalog_snapshot import is_stale  # noqa: PLC0415

    if row.get("refused") or row.get("health") != "ready" or is_stale(row):
        return False
    kind = str(row.get("kind") or "")
    for item in row.get("models") or ():
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("model_id") or "")
        aliases = item.get("aliases") or ()
        if item_id != model_id and model_id not in aliases:
            continue
        if item.get("chat_selectable") is False:
            return False
        availability = str(item.get("availability") or "")
        if availability == "available":
            return True
        if kind in _CANDIDATE_USABLE_KINDS and availability == "candidate":
            return True
    return False


def has_live_lm_binding(app: "FastAPI") -> bool:
    """Whether ``app`` already has a bound agent, active startup build, or live LM binding.

    ``_effective_lm_config`` always stamps native capability flags even when unbound,
    so callers must check its provider identity fields rather than dict truthiness.
    """
    from clio_agent.gact.providers.config import _effective_lm_config  # noqa: PLC0415

    if getattr(app.state, "agent", None) is not None or getattr(app.state, "want_agent", False):
        return True
    cfg = _effective_lm_config(app)
    return bool(cfg.get("provider_id") or cfg.get("provider"))


async def resolve_configured_startup_choice(
    app: "FastAPI", *, servers: tuple[LocalServerEntry, ...] | None = None
) -> ConfiguredStartupChoice | None:
    """Resolve an unbound configured provider/model choice when currently valid and available.

    Applies only under ``--no-agent`` (no bound agent, no ``want_agent``, no live
    ``lm_config``) so ``GET /v1/providers/lm`` can surface a valid configured choice for
    selection without eagerly constructing ``ClioAgent``, claiming ``configured=True``,
    overriding explicit session defaults, or reviving a cleared/unavailable/refused provider.
    """
    from clio_agent.gact.provider_catalog_snapshot import (  # noqa: PLC0415
        cached_provider_row,
        discover,
        is_stale,
        resolve_presets,
    )
    from clio_agent.policy.model_providers import provider_refusal  # noqa: PLC0415

    if has_live_lm_binding(app):
        return None
    provider_id = explicit_lm_provider()
    model_id = explicit_lm_model()
    if not provider_id or not model_id:
        return None
    defaults_store = getattr(app.state, "session_defaults", None)
    if defaults_store is not None and defaults_store.is_config_choice_suppressed(
        provider_id, model_id
    ):
        return None
    if provider_refusal(provider_id) is not None:
        return None
    if servers is None:
        servers = await run_off_loop(catalog_servers)
    view = resolve_presets(app, servers)
    preset = view.by_id.get(provider_id)
    if preset is None:
        return None
    row = cached_provider_row(app, provider_id, view=view)
    if row is None or is_stale(row):
        try:
            records = await discover(app, [provider_id], refresh=row is not None, view=view)
        except Exception as exc:  # noqa: BLE001 - fail closed with structured reason
            logger.warning(
                "reason=configured_startup_choice_probe_failed provider_id=%s error=%s",
                provider_id,
                exc,
            )
            return None
        row = records[0] if records else None
    if not isinstance(row, dict) or not _model_available_in_row(row, model_id):
        return None
    return ConfiguredStartupChoice(
        provider_id=preset.id,
        provider=preset.provider,
        model=model_id,
        api_base=str(row.get("endpoint") or preset.api_base),
    )
