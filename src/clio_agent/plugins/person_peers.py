"""The peers a person adds in the app, and the address of any A2A peer the server knows.

Both are under ``peers`` in the user's ``config.yaml``. A person's own peer is there by its id,
and a plugin's by its id with the plugin it is of (:func:`setting_name`)::

    peers:
      station@weather@lab-market:     # of a plugin: where it is, and nothing else
        card: https://weather.example.org/.well-known/agent-card.json
        auth: {bearer_env: CLIO_PEER_STATION}
      publisher:                      # the person's own: it says what it is, by protocol
        protocol: acp
        title: Notebook publisher
        command: notebook-agent
        args: [acp]
        workspace_mode: cwd

A person's own A2A peer also keeps what its agent's card said when it was added
(``agent_card``: name, description, version, provider, skills). That names and describes the
peer wherever the person gave no ``title`` or ``description``, and changes only when the
person asks, so the text an agent decides by is the one that was shown.

``auth`` names a variable of the server's environment, which an operator writes by hand, or
``{bearer_vault: true}``: the token is in CLIO's vault, where the app puts it. No token is
ever in the file, and none is given back.

A peer a person added is offered like any other. CLIO builds a plugin with nothing but that
peer for it (:func:`records`, as it does for a connector), of the marketplace
:data:`PEER_MARKETPLACE` and with the peer's id, so a conversation adds it from the plugin
list, and a script names it by its id.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import yaml

from clio.external import PeerProtocol, PeerWorkspace, card_problem
from clio.versions import valid_plugin_id
from clio_agent import conf
from clio_agent.plugins import peer_names
from clio_agent.plugins.records import SCRIPT_MARKETPLACE, PluginRecord
from clio_agent.runtime.command_environment import check_name
from clio_agent.user_config_document import (
    USER_CONFIG_LOCK,
    read_document,
    user_config_path,
    write_document,
)

if TYPE_CHECKING:
    from clio_agent.plugins.store import PluginStore

logger = logging.getLogger(__name__)

#: The marketplace name of the plugins CLIO builds.
PEER_MARKETPLACE = "clio-peers"
#: Typed ``removed`` reason of a peer a conversation has and the person removed.
PEER_REMOVED = "peer_removed"

_KEY = "peers"
#: The vault entry's server key: not a URL, so it never collides with a sign-in.
_VAULT_KEY = "clio-peer-secrets"
_IN_VAULT = {"bearer_vault": True}
_LOCKING = frozenset({"managed", "managed_default", "launch", "environment"})
_BOTH = ("title", "description")
#: What may be said of a person's own peer, by protocol; ``token`` is write-only.
FIELDS: dict[str, tuple[str, ...]] = {
    PeerProtocol.a2a: (*_BOTH, "card", "token", "required_skills"),
    PeerProtocol.acp: (*_BOTH, "command", "args", "env", "workspace_mode"),
}
#: What a person's peer keeps of its agent's card, and asks to be read again with.
_CARD, _REFRESH = "agent_card", "refresh_card"
#: Reads the card of a person's peer: its id, the address, and the token when one is given with
#: the request (``None``: the one saved). It raises :class:`PeerRefused` when it cannot.
CardReader = Callable[[str, str, str | None], dict[str, Any]]
#: The most an agent that may delegate to a peer is told of it.
_DELEGATION_TEXT = 8_000
#: What may be said of an A2A peer a plugin declares.
PLUGIN_FIELDS = ("card", "token")


class PeerRefused(ValueError):
    """A peer cannot be added, changed or removed as asked; ``code`` says why."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


# --------------------------------------------------------------------------- #
# reading
# --------------------------------------------------------------------------- #


def entries() -> dict[str, Any]:
    """``peers`` of the configuration, by :func:`setting_name`. A workspace's file has no say."""

    return conf.resolve("peers", env="CLIO_PEERS", default={}, cast=conf.as_mapping, user_only=True)


def is_persons(entry: Any) -> bool:
    """Whether an entry defines a peer, and does not only say where a plugin's is."""

    return isinstance(entry, Mapping) and entry.get("protocol") in FIELDS


def setting_name(record: PluginRecord, peer_id: str, by_id: frozenset[str]) -> str:
    """The name of the entry that says what the person set for a peer of ``record``.

    Args:
        record: The plugin it is of.
        peer_id: The peer.
        by_id: The peers of ``record`` that an entry with their id alone is about
            (:func:`.peer_names.by_id`). Such an entry holds until there is one that names
            the plugin too.
    """

    if record.marketplace == PEER_MARKETPLACE:
        return peer_id
    full = peer_names.key(peer_id, record.id, record.marketplace)
    if peer_id not in by_id:
        return full
    saved = entries()
    alone = full not in saved and peer_id in saved and not is_persons(saved[peer_id])
    return peer_id if alone else full


def stored_card(entry: Mapping[str, Any]) -> dict[str, Any]:
    """What a person's peer keeps of its agent's card; empty when it was never read."""

    card = entry.get(_CARD)
    return dict(card) if isinstance(card, Mapping) else {}


def card_text(card: Mapping[str, Any]) -> str:
    """What an agent that may hand work to a peer is told of it, from the peer's own card:
    what it does, and its skills."""

    def line(text: Any) -> str:
        return " ".join(str(text or "").split())

    said = line(card.get("description"))
    skills = [
        ": ".join(filter(None, (line(row.get("name")), line(row.get("description")))))
        for row in card.get("skills") or ()
        if isinstance(row, Mapping)
    ]
    if not skills:
        return said
    text = f"{said} Skills: ".lstrip()
    for position, skill in enumerate(skills):
        if position and len(text) + len(skill) > _DELEGATION_TEXT:
            return f"{text.rstrip('; ')}; and {len(skills) - position} more"
        text += f"{skill}; "
    return text.removesuffix("; ")


def _record(peer_id: str, entry: Mapping[str, Any]) -> PluginRecord:
    card = stored_card(entry)
    title = str(entry.get("title") or card.get("name") or peer_id)
    description = str(entry.get("description") or "") or card_text(card)
    peer: dict[str, Any] = {
        "id": peer_id,
        "protocol": str(entry["protocol"]),
        "title": title,
        "description": description,
        "profile": "generic",
        "model_proxy": False,
        "mcp_bridge": False,
        "workspace_mode": str(entry.get("workspace_mode") or PeerWorkspace.cwd),
        "surfaces": [],
        "client_capabilities": {},
        "subagent": {"id": peer_id, "description": description},
    }
    if entry["protocol"] == PeerProtocol.a2a:
        peer["skills"] = [str(skill) for skill in entry.get("required_skills") or ()]
    else:
        peer["command"] = str(entry.get("command") or "")
        peer["args"] = [str(arg) for arg in entry.get("args") or ()]
        if names := entry.get("env"):
            peer["env"] = [str(name) for name in names]
    blob = json.dumps(peer, sort_keys=True).encode("utf-8")
    return PluginRecord(
        id=peer_id,
        version="1.0.0",
        description=description or title,
        kind="plugin",
        format="agent-plugins",
        root="",
        marketplace=PEER_MARKETPLACE,
        peers=(peer,),
        host={"title": title},
        executable_digest=hashlib.sha256(blob).hexdigest(),
    )


def taken_by(peer_id: str, installed: Iterable[PluginRecord]) -> str:
    """The installed plugin with ``peer_id`` as its id, which the plugin CLIO builds for a
    person's peer would have too; or ``""``."""

    return next(
        (
            f"{record.marketplace}/{record.id}"
            for record in installed
            if record.marketplace != SCRIPT_MARKETPLACE and record.id == peer_id
        ),
        "",
    )


def records(installed: Iterable[PluginRecord]) -> list[PluginRecord]:
    """A plugin for each peer the person added, by id.

    One whose id an installed plugin has taken since is left out, and said so: a reference
    to it could mean either.
    """

    rows = list(installed)
    out: list[PluginRecord] = []
    for peer_id, entry in sorted(entries().items()):
        if not is_persons(entry) or not valid_plugin_id(str(peer_id)):
            continue
        if owner := taken_by(peer_id, rows):
            logger.warning(
                "person_peer_unused reason=peer_id_taken peer=%s plugin=%s", peer_id, owner
            )
            continue
        out.append(_record(peer_id, entry))
    return out


def revision() -> tuple[int, int, int]:
    """What changes whenever the file the peers are in is written, by any process.

    For a reader that looks often (:mod:`clio_agent.gact.plugin_update_follow`): it costs a
    look at the file, not a read of it.
    """

    try:
        stat = user_config_path().stat()
    except OSError:
        return (0, 0, 0)
    return (stat.st_ino, stat.st_size, stat.st_mtime_ns)


def changed(resolution: Any, installed: Iterable[PluginRecord]) -> list[str]:
    """The person's peers that are not in a conversation the way they are configured now.

    One it was pinned with that the person has changed or removed since, and one it lost
    because the person removed it (:data:`PEER_REMOVED`) that is there again. The
    configuration is read only for a conversation that has, or lost, such a peer.
    """

    pinned = [row for row in resolution.plugins if row.get("marketplace") == PEER_MARKETPLACE]
    lost = [row["id"] for row in resolution.removed if row.get("reason") == PEER_REMOVED]
    if not pinned and not lost:
        return []
    now = {record.id: record.executable_digest for record in records(installed)}
    return [
        *(row["id"] for row in pinned if now.get(row["id"]) != row.get("executable_digest")),
        *(peer_id for peer_id in lost if peer_id in now),
    ]


def with_marketplace(delta: Any, resolution: Any) -> Any:
    """``delta`` with each person's peer it added named with its marketplace.

    A peer may be added by its id alone. Once the person has removed it, that id says nothing
    of what it was, so the conversation keeps the full reference.
    """

    from clio_agent.plugins.named_gone import peers_in_full  # noqa: PLC0415 - import cycle
    from clio_agent.plugins.resolve import Delta  # noqa: PLC0415 - import cycle

    full = peers_in_full(delta.add, resolution)
    if not full:
        return delta
    return Delta(tuple(full.get(ref, ref) for ref in delta.add), delta.remove)


# --------------------------------------------------------------------------- #
# tokens
# --------------------------------------------------------------------------- #


def _vault(setting: str) -> Any:
    from clio_agent.tools.mcp_durable_oauth import VaultTokenStorage  # noqa: PLC0415 - heavy

    return VaultTokenStorage(_VAULT_KEY, connection_id=setting)


def token(setting: str) -> str:
    """The token saved in the vault for the entry ``setting``, or ``""``.

    A vault that cannot be read (locked, or refused by a policy) is logged and gives ``""``:
    that peer is then unavailable for want of its token, and the others are not affected.
    """

    try:
        return str(_vault(setting).secret_values().get("token") or "")
    except (OSError, RuntimeError) as exc:
        logger.warning("peer_token_unread reason=vault_unavailable peer=%s: %s", setting, exc)
        return ""


def _save_token(setting: str, value: str | None) -> None:
    try:
        _vault(setting).set_secret_values({"token": value})
    except (OSError, RuntimeError) as exc:
        raise PeerRefused(
            "peer_token_unsaved", f"CLIO's vault did not take the token: {exc}", field="token"
        ) from exc


# --------------------------------------------------------------------------- #
# changing
# --------------------------------------------------------------------------- #


def locked_by() -> str:
    """What sets this server's peers so that a person cannot change them, or ``""``:
    ``managed`` or ``managed_default`` (a policy), ``launch`` or ``environment``."""

    source = conf.store().source(_KEY, env="CLIO_PEERS")
    return source if source in _LOCKING else ""


def _write(setting: str, entry: Mapping[str, Any] | None, *, saves: str | None) -> None:
    """Store ``entry`` under the name ``setting`` (``None``: remove it). ``saves`` is a token for the vault, or ``""``
    to forget the one there; ``None`` leaves it."""

    if source := locked_by():
        raise PeerRefused(
            "peers_locked",
            f"this server's peers are set by its {source.replace('_', ' ')} configuration, "
            "so they cannot be changed here",
            source=source,
        )
    with USER_CONFIG_LOCK:
        path = user_config_path()
        try:
            document = read_document(path)
            section = dict(document.get(_KEY) or {})
            if entry is None:
                section.pop(setting, None)
            else:
                section[setting] = dict(entry)
            if section:
                document[_KEY] = section
            else:
                document.pop(_KEY, None)
            if saves:  # first, so that a file that names it always has one to read
                _save_token(setting, saves)
            write_document(path, document)
        except PeerRefused:
            raise
        except (OSError, yaml.YAMLError, ValueError) as exc:
            raise PeerRefused(
                "peers_unwritable", f"the user configuration could not be changed: {exc}"
            ) from exc
        if saves == "":
            _save_token(setting, None)
    # No conf.reload(): entries() reads the file each time, and a reload opens the vault
    # anew, which empties one kept in memory.


def _text(given: Mapping[str, Any], key: str) -> str:
    value = given.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PeerRefused("invalid_request", f"{key} must be text", field=key)
    return value.strip()


def _texts(given: Mapping[str, Any], key: str) -> list[str]:
    value = given.get(key)
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise PeerRefused("invalid_request", f"{key} must be a list of text", field=key)
    return value


def _refuse_unknown(given: Mapping[str, Any], known: Iterable[str], what: str) -> None:
    names = sorted(known)
    if unknown := sorted(set(given) - set(names)):
        raise PeerRefused(
            "peer_field_not_editable",
            f"{unknown[0]} cannot be set for {what}. It takes: {', '.join(names) or 'nothing'}",
            field=unknown[0],
            editable=names,
        )


def _with_address(
    entry: dict[str, Any], given: Mapping[str, Any], *, needed: bool
) -> tuple[dict[str, Any], str | None]:
    """``entry`` with the card and token of ``given``, and what the vault is to save.

    A saved token stays with its host: moving the peer to another needs the token again, or
    a request that names an address could read out a token nobody can see.
    """

    before = str(entry.get("card") or "")
    if "card" in given:
        entry["card"] = _text(given, "card")
    card = str(entry.get("card") or "")
    if not card and not needed:
        return {}, ""  # a plugin's peer is unset as a whole
    if problem := card_problem(card):
        raise PeerRefused("peer_card_invalid", f"card {problem}", field="card")
    saves: str | None = None
    if "token" in given:
        saves = _text(given, "token")
        if not (saves.isprintable() and saves.isascii()):
            raise PeerRefused("peer_token_invalid", "the token is not plain text", field="token")
        entry.pop("auth", None)
        if saves:
            entry["auth"] = dict(_IN_VAULT)
    elif "auth" in entry and before and _origin(before) != _origin(card):
        raise PeerRefused(
            "peer_token_needed",
            "the address is on another server, and the saved token is not sent there. Give the "
            "token again, or remove it with token null",
            field="token",
        )
    if "auth" in entry and (problem := card_problem(card, with_token=True)):
        raise PeerRefused("peer_auth_requires_https", f"card {problem}", field="card")
    return entry, saves


def _origin(card: str) -> tuple[str, str]:
    parsed = urlsplit(card)
    return parsed.scheme, parsed.netloc.casefold()


def _own(entry: dict[str, Any], given: Mapping[str, Any]) -> tuple[dict[str, Any], str | None]:
    """A person's own entry with ``given`` over it."""

    protocol = str(entry["protocol"])
    _refuse_unknown(given, FIELDS[protocol], f"an {protocol} peer")
    for key in _BOTH:
        if key in given:
            entry[key] = _text(given, key)
    if protocol == PeerProtocol.a2a:
        if "required_skills" in given:
            entry["required_skills"] = _texts(given, "required_skills")
        entry, saves = _with_address(entry, given, needed=True)
        return {key: value for key, value in entry.items() if value}, saves
    if "command" in given:
        entry["command"] = _text(given, "command")
    if not entry.get("command"):
        raise PeerRefused("invalid_request", "command must name a program", field="command")
    if "args" in given:
        entry["args"] = _texts(given, "args")
    if "env" in given:
        entry["env"] = _texts(given, "env")
        try:
            [check_name(name) for name in entry["env"]]
        except ValueError as exc:
            raise PeerRefused("invalid_request", str(exc), field="env") from exc
    if "workspace_mode" in given:
        mode = _text(given, "workspace_mode") or PeerWorkspace.cwd.value
        if mode not in PeerWorkspace._value2member_map_:
            raise PeerRefused(
                "invalid_request",
                f"workspace_mode must be one of: {', '.join(PeerWorkspace)}",
                field="workspace_mode",
            )
        entry["workspace_mode"] = mode
    return {key: value for key, value in entry.items() if value}, None


def _with_card(
    peer_id: str,
    entry: dict[str, Any],
    given: Mapping[str, Any],
    read: CardReader,
    *,
    moved: bool,
    refresh: bool = False,
) -> dict[str, Any]:
    """``entry`` with what its agent's card says now, when it has none of this address yet, or
    the person asks for it.

    A card that cannot be read is no obstacle for a peer with a title, unless the person
    asked for the card.
    """

    if moved:
        entry.pop(_CARD, None)
    if _CARD in entry and not refresh:
        return entry
    needed = refresh or (not entry.get("title") and (moved or "title" in given))
    token = _text(given, "token") if "token" in given else None
    try:
        entry[_CARD] = read(peer_id, str(entry["card"]), token)
    except PeerRefused as exc:
        if needed:
            raise
        logger.warning("person_peer_card_unread reason=%s: %s", exc.code, exc)
    return entry


def add(given: Mapping[str, Any], read: CardReader, store: PluginStore) -> str:
    """Add a peer of the person's own; its :func:`.peer_names.key`.

    Args:
        given: ``id``, ``protocol`` and the :data:`FIELDS` of that protocol.
        read: Reads the card of an A2A peer.
        store: The installed plugins, whose ids are taken.

    Raises:
        PeerRefused: It cannot be added; nothing is stored.
    """

    peer_id, protocol = _text(given, "id"), _text(given, "protocol")
    if protocol not in FIELDS:
        raise PeerRefused("invalid_request", "protocol must be a2a or acp", field="protocol")
    if not valid_plugin_id(peer_id) or peer_id == "self":
        raise PeerRefused(
            "invalid_request",
            f"{peer_id!r} is not an id: use lowercase letters and digits, joined by hyphens",
            field="id",
        )
    owner = "your own peers" if peer_id in entries() else taken_by(peer_id, store.records())
    if owner:
        raise PeerRefused("peer_id_taken", f"{peer_id!r} is taken by {owner}", id=peer_id)
    rest = {key: value for key, value in given.items() if key not in ("id", "protocol")}
    entry, saves = _own({"protocol": protocol}, rest)
    if protocol == PeerProtocol.a2a:
        entry = _with_card(peer_id, entry, rest, read, moved=True)
    _write(peer_id, entry, saves=saves)
    return _key_of_own(peer_id)


def _key_of_own(peer_id: str) -> str:
    return peer_names.key(peer_id, peer_id, PEER_MARKETPLACE)


def change(name: str, given: Mapping[str, Any], read: CardReader, store: PluginStore) -> str:
    """Change what ``given`` names of a peer: all of a person's own, the address and token of
    an A2A peer a plugin declares. ``refresh_card`` takes what the agent's card says now.

    Returns:
        Its :func:`.peer_names.key`.

    Raises:
        PeerRefused: There is no such peer, several have this name, or it cannot be changed
            so; nothing is stored.
    """

    declared, peer = _named(name, store)
    if declared is None:
        peer_id = str(peer["id"])
        entry = dict(peer["entry"])
        before = entry.get("card")
        said = {key: value for key, value in given.items() if key != _REFRESH}
        a2a = entry["protocol"] == PeerProtocol.a2a
        entry, saves = _own(entry, said if a2a else given)
        if a2a:
            moved, refresh = entry["card"] != before, given.get(_REFRESH) is True
            entry = _with_card(peer_id, entry, said, read, moved=moved, refresh=refresh)
        _write(peer_id, entry, saves=saves)
        return _key_of_own(peer_id)
    setting = setting_name(declared, peer["id"], store.peers_by_id(declared))
    entry = dict(entries().get(setting) or {})
    fields = PLUGIN_FIELDS if peer["protocol"] == PeerProtocol.a2a else ()
    _refuse_unknown(given, fields, f"a peer the plugin {declared.id} declares")
    if given.get("token") and "card" not in given and "card" not in entry and peer.get("card"):
        entry["card"] = peer["card"]  # a token for where the plugin says the peer is
    bound, saves = _with_address(entry, given, needed="token" in given and bool(given["token"]))
    _write(setting, bound or None, saves=saves)
    return peer_names.key(peer["id"], declared.id, declared.marketplace)


def remove(name: str, store: PluginStore) -> None:
    """Remove a person's own peer and its token.

    Raises:
        PeerRefused: There is no such peer, several have this name, or a plugin declares it.
    """

    declared, peer = _named(name, store)
    peer_id = str(peer["id"])
    if declared is not None:
        raise PeerRefused(
            "peer_not_removable",
            f"the plugin {declared.id} declares {peer_id!r}: uninstall the plugin to remove it",
            plugin_ref=f"{declared.marketplace}/{declared.id}",
        )
    _write(peer_id, None, saves="")


def _named(name: str, store: PluginStore) -> tuple[PluginRecord | None, Mapping[str, Any]]:
    """The one peer called ``name``: a person's own (``None``, its ``id`` and ``entry``), or the
    installed plugin that declares it with what the plugin says of it."""

    found: dict[str, tuple[PluginRecord | None, Mapping[str, Any]]] = {
        _key_of_own(peer_id): (None, {"id": peer_id, "entry": entry})
        for peer_id, entry in entries().items()
        if is_persons(entry) and name in peer_names.names(peer_id, peer_id, PEER_MARKETPLACE)
    }
    for record in store.records():
        for peer in record.peers:
            *_, key = called = peer_names.names(peer["id"], record.id, record.marketplace)
            if name in called:
                found[key] = (record, peer)
    if len(found) > 1:
        raise PeerRefused("peer_ambiguous", peer_names.ambiguous(name, found), peers=list(found))
    if not found:
        raise PeerRefused("external_agent_not_found", f"no peer is called {name!r}", id=name)
    return next(iter(found.values()))


def shown(setting: str) -> dict[str, Any]:
    """What the list of peers says of the entry ``setting``; never a token."""

    entry = entries().get(setting)
    found: Mapping[str, Any] = entry if isinstance(entry, Mapping) else {}
    return {
        "card": str(found.get("card") or ""),
        "token_set": "auth" in found,
        "agent_card": stored_card(found) or None,
        "title_source": _source(found, "title"),
        "description_source": _source(found, "description"),
    }


def _source(entry: Mapping[str, Any], key: str) -> str | None:
    """Who says ``key`` of a person's peer: the ``person``, its ``card``, or nobody."""

    return "person" if entry.get(key) else "card" if stored_card(entry) else None


__all__ = [
    "FIELDS",
    "PEER_MARKETPLACE",
    "PEER_REMOVED",
    "PLUGIN_FIELDS",
    "CardReader",
    "PeerRefused",
    "add",
    "card_text",
    "change",
    "changed",
    "entries",
    "is_persons",
    "locked_by",
    "records",
    "remove",
    "revision",
    "setting_name",
    "shown",
    "stored_card",
    "taken_by",
    "token",
    "with_marketplace",
]
