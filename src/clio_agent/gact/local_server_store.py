"""Saved local and self-hosted model servers, persisted in the user ``config.yaml``.

A *server entry* is a model server the person runs themselves: a local
runtime at a non-default address (LM Studio on another port, Ollama on another
host) or any OpenAI-compatible server on another machine or a cluster node.
Each entry names the catalog preset it is reached through (``lm_studio``,
``ollama``, ``llama_cpp``, ``vllm`` -- a custom server uses the generic
OpenAI-compatible ``vllm`` preset) and its address.

Entries live in the EXISTING user configuration file
(``<user config dir>/config.yaml``, the file :mod:`clio_agent.conf` reads as
its user layer), under ``providers.servers`` -- no new store (RULE 4). The
read/modify/write is one atomic transaction that preserves every other key,
and :func:`clio_agent.conf.reload` runs after each write so the resolver
sees the new document.

Only configuration is persisted (id, preset, label, address, and -- for a
CLIO-managed deployment protected by a key -- ``credential_ref``, the
secret-store id of that deployment's key; never the key). A reachability
check's result is runtime evidence, not configuration: callers keep it in
memory (see :mod:`clio_agent.gact.routes.local_servers`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import yaml

from clio_agent import conf, paths
from clio_agent.platform_paths import atomic_write_text
from clio_agent.user_config_document import USER_CONFIG_LOCK as _LOCK

if TYPE_CHECKING:
    from clio_agent.gact.lm_provider_types import LMProviderPreset

logger = logging.getLogger(__name__)
PresetT = TypeVar("PresetT", bound="LMProviderPreset")

__all__ = [
    "CUSTOM_SERVER_PRESET_ID",
    "LocalServerEntry",
    "LocalServerStoreError",
    "add_server",
    "catalog_servers",
    "get_server",
    "list_servers",
    "normalize_server_address",
    "remove_linked_servers",
    "remove_server",
    "saved_address_for_preset",
    "update_server",
    "user_config_path",
    "with_saved_address",
]

#: The OpenAI-compatible preset every custom (non-catalog) server is reached through.
CUSTOM_SERVER_PRESET_ID = "vllm"

_SECTION = ("providers", "servers")


class LocalServerStoreError(ValueError):
    """The saved-server configuration could not be read, validated or written."""


@dataclass(frozen=True)
class LocalServerEntry:
    """One saved server: its id, the preset it is reached through, a label and an address.

    ``id`` equals ``preset_id`` for a catalog local runtime whose address was
    changed (one entry per such preset); a custom server gets ``server-<slug>``.
    """

    id: str
    preset_id: str
    label: str
    address: str
    #: The vault reference of a managed deployment's key (``""`` for none):
    #: requests to this server resolve that key through ``clio_agent.vault``.
    credential_ref: str = ""

    @property
    def custom(self) -> bool:
        """Whether this is a server added by the person rather than a catalog runtime."""
        return self.id != self.preset_id

    def to_wire(self) -> dict[str, Any]:
        """The entry as the API returns it."""
        return {**asdict(self), "custom": self.custom}


def user_config_path() -> Path:
    """The active user's ``config.yaml`` (the resolver's user layer)."""
    return paths.user_config_dir() / "config.yaml"


def normalize_server_address(address: str, *, default_path: str = "/v1") -> str:
    """Return an HTTP(S) URL, using ``default_path`` for a server root.

    OpenAI-compatible servers default to ``/v1``; Ollama supplies an empty
    default because its native ``/api`` endpoints are relative to the host.

    Raises:
        LocalServerStoreError: When the address is empty or not an http(s) URL.
    """
    from urllib.parse import urlsplit, urlunsplit  # noqa: PLC0415

    text = str(address or "").strip()
    if not text:
        raise LocalServerStoreError("a server address is required")
    if not re.match(r"^[a-z][a-z0-9+.-]*://", text, flags=re.IGNORECASE):
        text = f"http://{text}"
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise LocalServerStoreError(f"not an http(s) server address: {address!r}")
    path = parts.path.rstrip("/") or default_path
    return urlunsplit((parts.scheme.lower(), parts.netloc, path, "", ""))


def _read_document(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise LocalServerStoreError(f"could not read {path}: {exc}") from exc
    if not isinstance(loaded, Mapping):
        raise LocalServerStoreError(f"{path} must contain a YAML mapping")
    return dict(loaded)


def _write_document(path: Path, document: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(
        dict(document), allow_unicode=True, default_flow_style=False, sort_keys=False
    )
    try:
        atomic_write_text(path, rendered)
    except OSError as exc:
        raise LocalServerStoreError(f"could not write {path}: {exc}") from exc
    conf.reload()


def _entries(document: Mapping[str, Any]) -> list[LocalServerEntry]:
    providers = document.get(_SECTION[0])
    raw = providers.get(_SECTION[1]) if isinstance(providers, Mapping) else None
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise LocalServerStoreError("providers.servers must be a list")
    entries: list[LocalServerEntry] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise LocalServerStoreError("each providers.servers entry must be a mapping")
        try:
            entries.append(
                LocalServerEntry(
                    id=str(item["id"]),
                    preset_id=str(item["preset_id"]),
                    label=str(item.get("label") or item["id"]),
                    address=str(item["address"]),
                    credential_ref=str(item.get("credential_ref") or ""),
                )
            )
        except KeyError as exc:
            raise LocalServerStoreError(f"providers.servers entry is missing {exc}") from exc
    return entries


def _store(document: dict[str, Any], entries: list[LocalServerEntry]) -> None:
    providers = document.get(_SECTION[0])
    section = dict(providers) if isinstance(providers, Mapping) else {}
    section[_SECTION[1]] = [
        {
            "id": e.id,
            "preset_id": e.preset_id,
            "label": e.label,
            "address": e.address,
            **({"credential_ref": e.credential_ref} if e.credential_ref else {}),
        }
        for e in entries
    ]
    document[_SECTION[0]] = section


def list_servers() -> list[LocalServerEntry]:
    """Every saved server, in the order they were added."""
    with _LOCK:
        return _entries(_read_document(user_config_path()))


def catalog_servers() -> tuple[LocalServerEntry, ...]:
    """Read one request's saved addresses and custom servers, falling back to presets."""
    try:
        return tuple(list_servers())
    except (LocalServerStoreError, paths.HomeDirectoryUnavailable) as exc:
        logger.warning("saved_servers_unreadable reason=%s -- catalog lists no saved servers", exc)
        return ()


def get_server(server_id: str) -> LocalServerEntry | None:
    """The saved server with ``server_id``, or ``None``."""
    return next((entry for entry in list_servers() if entry.id == server_id), None)


def saved_address_for_preset(
    preset_id: str, servers: tuple[LocalServerEntry, ...] | None = None
) -> str | None:
    """The saved address of a catalog runtime (its own entry), or ``None``.

    Never raises: a malformed config file is reported by the routes that edit
    it, and discovery then simply uses the preset's own address.
    """
    try:
        entry = (
            get_server(preset_id)
            if servers is None
            else next((item for item in servers if item.id == preset_id), None)
        )
    except (LocalServerStoreError, paths.HomeDirectoryUnavailable) as exc:
        # No readable config (or no user config directory at all, e.g. a
        # service user with no home): there is no saved address to honour.
        logger.warning(
            "saved_server_address_unreadable preset=%s reason=%s -- probing the preset's own address",
            preset_id,
            exc,
        )
        return None
    return entry.address if entry is not None and not entry.custom else None


def with_saved_address(
    preset: PresetT, servers: tuple[LocalServerEntry, ...] | None = None
) -> PresetT:
    """``preset`` at the address saved for it on Settings > Providers, if any.

    One helper for every reader (the provider list and discovery), so a
    runtime moved to another port or host is reported and probed THERE.
    """
    saved = saved_address_for_preset(preset.id, servers)
    return preset.model_copy(update={"api_base": saved}) if saved else preset


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "server"


def add_server(
    *,
    address: str,
    label: str = "",
    preset_id: str | None = None,
    credential_ref: str = "",
) -> LocalServerEntry:
    """Save a server and return it.

    With ``preset_id`` naming a catalog runtime, the entry IS that runtime's
    saved address (id == preset id; replaces any earlier one). Without it, a
    custom OpenAI-compatible server is added under a fresh ``server-<slug>`` id
    -- unless ``credential_ref`` names a CLIO-managed deployment that already
    has a custom entry (a named instance or the router redeployed on a new
    port and bound again): that entry is the deployment's, so it moves to the
    new address and keeps its id and label instead of a ``-2`` duplicate.
    ``credential_ref`` links a CLIO-managed deployment's key (see the module doc).
    """
    normalized = normalize_server_address(
        address, default_path="" if preset_id == "ollama" else "/v1"
    )
    with _LOCK:
        path = user_config_path()
        document = _read_document(path)
        entries = _entries(document)
        if preset_id:
            entry = LocalServerEntry(
                id=preset_id,
                preset_id=preset_id,
                label=label or preset_id,
                address=normalized,
                credential_ref=credential_ref,
            )
            entries = [e for e in entries if e.id != preset_id] + [entry]
        elif credential_ref and (
            bound := next(
                (e for e in entries if e.custom and e.credential_ref == credential_ref), None
            )
        ):
            entry = LocalServerEntry(
                id=bound.id,
                preset_id=bound.preset_id,
                label=bound.label,
                address=normalized,
                credential_ref=credential_ref,
            )
            entries = [entry if e.id == bound.id else e for e in entries]
        else:
            name = label.strip() or (_host_of(normalized) or "Server")
            base = f"server-{_slug(name)}"
            taken = {e.id for e in entries}
            server_id, n = base, 2
            while server_id in taken:
                server_id, n = f"{base}-{n}", n + 1
            entry = LocalServerEntry(
                id=server_id,
                preset_id=CUSTOM_SERVER_PRESET_ID,
                label=name,
                address=normalized,
                credential_ref=credential_ref,
            )
            entries.append(entry)
        _store(document, entries)
        _write_document(path, document)
        return entry


def update_server(
    server_id: str,
    *,
    address: str | None = None,
    label: str | None = None,
    credential_ref: str | None = None,
) -> LocalServerEntry:
    """Change a saved server's address and/or label.

    A new ``address`` must come with the ``credential_ref`` that fits it (``""``
    for none): a managed deployment's key is never sent to another server.

    Raises:
        KeyError: When no server has ``server_id``.
    """
    with _LOCK:
        path = user_config_path()
        document = _read_document(path)
        entries = _entries(document)
        current = next((e for e in entries if e.id == server_id), None)
        if current is None:
            raise KeyError(server_id)
        updated = LocalServerEntry(
            id=current.id,
            preset_id=current.preset_id,
            label=label.strip() if label and label.strip() else current.label,
            address=(
                normalize_server_address(
                    address, default_path="" if current.preset_id == "ollama" else "/v1"
                )
                if address is not None
                else current.address
            ),
            credential_ref=(
                credential_ref
                if credential_ref is not None
                else ("" if address is not None else current.credential_ref)
            ),
        )
        _store(document, [updated if e.id == server_id else e for e in entries])
        _write_document(path, document)
        return updated


def remove_server(server_id: str) -> None:
    """Forget a saved server (a catalog runtime goes back to its own address).

    Raises:
        KeyError: When no server has ``server_id``.
    """
    with _LOCK:
        path = user_config_path()
        document = _read_document(path)
        entries = _entries(document)
        if not any(e.id == server_id for e in entries):
            raise KeyError(server_id)
        _store(document, [e for e in entries if e.id != server_id])
        _write_document(path, document)


def remove_linked_servers(linked: Callable[[LocalServerEntry], bool]) -> list[LocalServerEntry]:
    """Forget every saved server ``linked`` selects; returns the removed entries.

    Used when CLIO uninstalls a managed deployment: the "Use in Models" entry
    it saved for that deployment goes with it (see
    :func:`clio_agent.gact.infrastructure.server_access.retire_saved_servers`).
    """
    with _LOCK:
        path = user_config_path()
        document = _read_document(path)
        entries = _entries(document)
        removed = [e for e in entries if linked(e)]
        if removed:
            _store(document, [e for e in entries if not linked(e)])
            _write_document(path, document)
        return removed


def _host_of(address: str) -> str:
    from urllib.parse import urlsplit  # noqa: PLC0415

    return urlsplit(address).hostname or ""
