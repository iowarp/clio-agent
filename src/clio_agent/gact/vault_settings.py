"""Load and persist user ``vault.*`` configuration in ``config.yaml`` and sync :class:`Vault`."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Literal, cast

from clio_schemas.secret_storage import SecretStoragePolicy
from clio_schemas.vault import AskMode

from clio_agent.policy.loader import active_secret_storage_policy
from clio_agent.user_config_document import (
    USER_CONFIG_LOCK,
    read_document,
    user_config_path,
    write_document,
)
from clio_agent.vault import Vault, VaultSettings, get_vault
from clio_agent.vault.catalog import ProviderOverride

logger = logging.getLogger(__name__)

_VALID_ASK_MODES: frozenset[str] = frozenset({"every_launch", "once_per_site", "never"})
_VALID_VAULT_STORES: frozenset[str] = frozenset({"auto", "files", "os"})


def _parse_ask_mode(raw: Any, default: AskMode = "once_per_site") -> AskMode:
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in _VALID_ASK_MODES:
            return cast(AskMode, cleaned)
    return default


def _parse_swarm_override(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in {"on", "true", "yes", "1"}:
            return True
        if cleaned in {"off", "false", "no", "0"}:
            return False
        if cleaned in {"auto", "default", ""}:
            return None
    return None


def _parse_vault_store(raw: Any) -> Literal["auto", "os", "files"]:
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in _VALID_VAULT_STORES:
            return cast(Literal["auto", "os", "files"], cleaned)
    return "auto"


def load_vault_settings_from_config(vault: Vault | None = None) -> VaultSettings:
    """Build :class:`VaultSettings` from managed policy, user ``config.yaml``, and vault approvals."""
    target = vault or get_vault()
    try:
        raw_policy, policy_locked = active_secret_storage_policy()
        policy = (
            raw_policy
            if isinstance(raw_policy, SecretStoragePolicy)
            else SecretStoragePolicy.model_validate(raw_policy)
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("vault_settings_policy_fallback error=%s", exc)
        policy = SecretStoragePolicy()
        policy_locked = False

    vault_doc: Mapping[str, Any] = {}
    with USER_CONFIG_LOCK:
        try:
            doc = read_document(user_config_path())
            raw_vault = doc.get("vault")
            if isinstance(raw_vault, Mapping):
                vault_doc = raw_vault
        except Exception as exc:  # noqa: BLE001
            logger.debug("vault_settings_config_read_failed error=%s", exc)

    ask_mode = _parse_ask_mode(vault_doc.get("ask"), default="once_per_site")
    vault_store = _parse_vault_store(vault_doc.get("store"))

    keeper_interval_s = 300.0
    raw_interval = vault_doc.get("keeper_interval")
    if isinstance(raw_interval, (int, float)) and not isinstance(raw_interval, bool):
        if raw_interval >= 10:
            keeper_interval_s = float(raw_interval)

    site_ask_modes: dict[str, AskMode] = {}
    raw_sites = vault_doc.get("sites")
    if isinstance(raw_sites, Mapping):
        for raw_site, cfg in raw_sites.items():
            sid = str(raw_site or "").strip()
            if not sid or not isinstance(cfg, Mapping):
                continue
            if "ask" in cfg:
                site_ask_modes[sid] = _parse_ask_mode(cfg.get("ask"), default=ask_mode)

    provider_overrides: dict[str, ProviderOverride] = {}
    raw_providers = vault_doc.get("providers")
    if isinstance(raw_providers, Mapping):
        for raw_pid, cfg in raw_providers.items():
            pid = str(raw_pid or "").strip()
            if not pid or not isinstance(cfg, Mapping):
                continue
            canon = target.catalog.canonical_id(pid)
            swarm_val = _parse_swarm_override(cfg.get("swarm"))
            raw_acct = cfg.get("default_account")
            default_acct = (
                str(raw_acct).strip() if isinstance(raw_acct, str) and raw_acct.strip() else None
            )
            if swarm_val is not None or default_acct is not None:
                provider_overrides[canon] = ProviderOverride(
                    swarm=swarm_val,
                    default_account=default_acct,
                )

    return VaultSettings(
        policy=policy,
        policy_locked=bool(policy_locked),
        ask_mode=ask_mode,
        site_ask_modes=site_ask_modes,
        approved_site_providers=target.approved_sites(),
        provider_overrides=provider_overrides,
        vault_store=vault_store,
        keeper_interval_s=keeper_interval_s,
    )


def sync_vault_settings(vault: Vault | None = None) -> VaultSettings:
    """Reload ``config.yaml`` + managed policy into ``vault.settings`` and return them."""
    target = vault or get_vault()
    settings = load_vault_settings_from_config(target)
    target.update_settings(settings)
    return settings


def persist_provider_swarm_setting(
    provider_id: str,
    mode: Literal["on", "off", "auto"],
    *,
    vault: Vault | None = None,
) -> VaultSettings:
    """Persist ``vault.providers.<provider>.swarm`` to user ``config.yaml`` and reload settings."""
    target = vault or get_vault()
    canon = target.catalog.canonical_id(provider_id)
    with USER_CONFIG_LOCK:
        cfg_path = user_config_path()
        doc = read_document(cfg_path)
        raw_vault = doc.get("vault")
        vault_section: dict[str, Any] = dict(raw_vault) if isinstance(raw_vault, Mapping) else {}
        raw_providers = vault_section.get("providers")
        providers_section: dict[str, Any] = (
            dict(raw_providers) if isinstance(raw_providers, Mapping) else {}
        )
        raw_entry = providers_section.get(canon)
        entry: dict[str, Any] = dict(raw_entry) if isinstance(raw_entry, Mapping) else {}
        if mode == "auto":
            entry.pop("swarm", None)
        else:
            entry["swarm"] = mode
        if entry:
            providers_section[canon] = entry
        else:
            providers_section.pop(canon, None)
        if providers_section:
            vault_section["providers"] = providers_section
        else:
            vault_section.pop("providers", None)
        if vault_section:
            doc["vault"] = vault_section
        else:
            doc.pop("vault", None)
        write_document(cfg_path, doc)
    return sync_vault_settings(target)


def _set_or_drop(section: dict[str, Any], key: str, value: Any) -> None:
    """Keep ``value`` under ``key``, or nothing when there is no value."""
    if value:
        section[key] = value
    else:
        section.pop(key, None)


def persist_vault_ask_mode(
    ask_mode: AskMode | None,
    *,
    site_id: str | None = None,
    vault: Vault | None = None,
) -> VaultSettings:
    """Persist ``vault.ask`` (or ``vault.sites.<site>.ask``) in user ``config.yaml`` and reload.

    ``None`` removes the saved answer, so the site follows ``vault.ask`` and that its default.
    """
    target = vault or get_vault()
    with USER_CONFIG_LOCK:
        cfg_path = user_config_path()
        doc = read_document(cfg_path)
        raw_vault = doc.get("vault")
        vault_section: dict[str, Any] = dict(raw_vault) if isinstance(raw_vault, Mapping) else {}
        if site_id and site_id.strip():
            sid = site_id.strip()
            raw_sites = vault_section.get("sites")
            sites_section: dict[str, Any] = (
                dict(raw_sites) if isinstance(raw_sites, Mapping) else {}
            )
            raw_site_entry = sites_section.get(sid)
            site_entry: dict[str, Any] = (
                dict(raw_site_entry) if isinstance(raw_site_entry, Mapping) else {}
            )
            _set_or_drop(site_entry, "ask", ask_mode)
            _set_or_drop(sites_section, sid, site_entry)
            _set_or_drop(vault_section, "sites", sites_section)
        else:
            _set_or_drop(vault_section, "ask", ask_mode)
        _set_or_drop(doc, "vault", vault_section)
        write_document(cfg_path, doc)
    return sync_vault_settings(target)


__all__ = [
    "load_vault_settings_from_config",
    "persist_provider_swarm_setting",
    "persist_vault_ask_mode",
    "sync_vault_settings",
]
