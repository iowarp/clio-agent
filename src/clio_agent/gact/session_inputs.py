"""What a script gives one conversation of its agent: plugin inputs, variables, a model key.

A connector is on or off for the whole server, and its address and token are the person's.
A script gives them for its own run instead, in ``inputs`` of ``POST /v1/sessions``::

    {"inputs": {"plugins": {"home-assistant": {"url": "http://ha.local:8123", "token": "..."}},
                "environment": {"DOCS_TOKEN": "..."},
                "model_keys": {"anthropic": "..."}}}

* ``plugins`` are the inputs of the agent's plugins, by plugin id. A plugin that follows a
  connector takes the connector's needs. The connector then counts as on for this session
  tree (:func:`clio_agent.connectors.follow.carrying`), and only there. Every need it
  requires must have a value: given here, or saved by the person. Any other plugin takes
  the secrets and settings its own MCP servers read (``${NAME}`` in ``mcp.json``), which
  reach no other plugin.
* ``environment`` are variables for the ``${NAME}`` references of the MCP servers the
  script itself brings.
* ``model_keys`` are keys by provider id. One comes before a key saved in CLIO, for every
  model call of the tree on that provider.

Addresses and plain values join the conversation's own connector values
(:mod:`clio_agent.connectors.overlay`). A secret is held in memory for the session tree
(:mod:`clio_agent.run_secrets`), and the root session records only which ones it was given,
under :data:`KEY`. After a restart of the server they are gone: the connector is then off
in that conversation, and the trace says :data:`NOT_HELD`. ``PUT /v1/sessions/{sid}/inputs``
gives them again, as a script does when it continues a session.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from clio_agent import run_secrets
from clio_agent.connectors import overlay, state
from clio_agent.policy.model_providers import require_provider
from clio_agent.runtime import trace

logger = logging.getLogger(__name__)

#: The root session's metadata key. Only the server writes it
#: (``gact/unattended.py::RESERVED_METADATA_KEYS``).
KEY = "session_inputs"

PLUGIN_UNKNOWN = "session_input_plugin_unknown"
PLUGIN_NOT_CARRIED = "session_input_plugin_not_carried"
UNKNOWN = "session_input_unknown"
INVALID = "session_input_invalid"
MISSING = "session_inputs_missing"
#: Typed trace reason: a conversation was given secrets the server no longer has.
NOT_HELD = "session_inputs_not_held"


class InputsRefused(ValueError):
    """A session's ``inputs`` cannot be used; ``code`` says why. No value is ever in it."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class SessionInputs(BaseModel):
    """The ``inputs`` block. Every value is hidden: which are secret is the server's to say."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    plugins: dict[str, dict[str, SecretStr]] = Field(default_factory=dict)
    environment: dict[str, SecretStr] = Field(default_factory=dict)
    model_keys: dict[str, SecretStr] = Field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class Accepted:
    """A checked ``inputs`` block."""

    #: The connectors of the plugins given, whether or not they take a value.
    connectors: frozenset[str] = frozenset()
    #: The plugins given at least one input, by id.
    plugins: frozenset[str] = frozenset()
    #: Address and value needs, by connector.
    values: Mapping[str, Mapping[str, str]] = dataclasses.field(default_factory=dict, repr=False)
    #: Secret needs, by connector.
    secrets: Mapping[str, Mapping[str, str]] = dataclasses.field(default_factory=dict, repr=False)
    environment: Mapping[str, str] = dataclasses.field(default_factory=dict, repr=False)
    #: What the servers of a plugin that follows no connector read, by plugin.
    variables: Mapping[str, Mapping[str, str]] = dataclasses.field(default_factory=dict, repr=False)
    model_keys: Mapping[str, str] = dataclasses.field(default_factory=dict, repr=False)

    def names(self) -> dict[str, Any]:
        """What a session records of it: names, never a value."""

        given = {cid: sorted(self.secrets.get(cid, {})) for cid in sorted(self.connectors)}
        rows = {
            "connectors": given,
            "environment": sorted(self.environment),
            "plugins": {plugin: sorted(rows) for plugin, rows in sorted(self.variables.items())},
            "model_keys": sorted(self.model_keys),
        }
        return {key: value for key, value in rows.items() if value}


NOTHING = Accepted()


# --------------------------------------------------------------------------- #
# taking them
# --------------------------------------------------------------------------- #


def accept(app: Any, given: SessionInputs | None) -> Accepted:
    """``given``, checked against the plugins and providers this server has.

    Raises:
        InputsRefused: A plugin, an input or a provider is unknown, or a value cannot be
            one.
        ProviderNotAllowed: It gives a key of a provider the policy does not allow.
    """

    if given is None:
        return NOTHING
    if given.plugins:
        from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

        plugin_service(app).ready()  # a new server is still installing its marketplace
    entries = state.all_entries()
    connectors: set[str] = set()
    values: dict[str, dict[str, str]] = {}
    secret: dict[str, dict[str, str]] = {}
    own: dict[str, dict[str, str]] = {}
    for plugin_id, inputs in given.plugins.items():
        connector_id, variables = _takes(app, plugin_id)
        found = entries.get(connector_id) if connector_id else None
        if found is None:
            own[plugin_id] = _variables(plugin_id, _plain(inputs), variables)
            continue
        connectors.add(found.id)
        plain, hidden = _needs(plugin_id, found, _plain(inputs))
        values.setdefault(found.id, {}).update(plain)
        secret.setdefault(found.id, {}).update(hidden)
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    for provider_id in given.model_keys:
        if get_provider(provider_id) is None:
            raise InputsRefused(UNKNOWN, f"no provider is called {provider_id!r}", key=provider_id)
        require_provider(provider_id, at="session_inputs")
    accepted = Accepted(
        connectors=frozenset(connectors),
        plugins=frozenset(key for key, inputs in given.plugins.items() if inputs),
        values={cid: rows for cid, rows in values.items() if rows},
        secrets={cid: rows for cid, rows in secret.items() if rows},
        environment=_plain(given.environment),
        variables={plugin: rows for plugin, rows in own.items() if rows},
        model_keys=_plain(given.model_keys),
    )
    _refuse_missing(accepted, entries)
    return accepted


class PluginNames(BaseModel):
    """What a script gives one plugin, by name: no value is sent to ask what is missing."""

    model_config = ConfigDict(extra="forbid")

    given: list[str] = Field(default_factory=list)
    #: Inputs it names and cannot read now: one saved here stands in.
    unread: list[str] = Field(default_factory=list)


def missing_inputs(app: Any, plugins: Mapping[str, PluginNames]) -> list[dict[str, Any]]:
    """What a conversation of these plugins would lack, ``[{plugin, connector, key, kind,
    label, help}]``: each required input that is neither given nor saved, each secret of a
    plugin's servers, and each sign-in of a plugin's own code that is not there. ``setup`` can
    save one of kind ``needs_secret`` in CLIO.

    Raises:
        InputsRefused: A plugin or an input is unknown.
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    if plugins:
        plugin_service(app).ready()
    entries = state.all_entries()
    out: list[dict[str, Any]] = []
    for plugin_id, names in plugins.items():
        connector_id, variables = _takes(app, plugin_id)
        lacking = _sign_ins(app, plugin_id)
        out += lacking
        asked_for = {row["key"] for row in lacking}
        found = entries.get(connector_id) if connector_id else None
        asked = {*names.given, *names.unread}
        if found is None:
            if unknown := sorted(asked - variables.keys()):
                raise _unknown(plugin_id, unknown[0], sorted(variables))
            absent = {key for key, row in variables.items() if row["state"] == "empty"}
            out += [
                {"plugin": plugin_id, "connector": "", "key": key, **_how_given(variables[key])}
                for key in sorted(({*absent, *names.unread}) - {*names.given, *asked_for})
                if variables[key]["state"] != "set"
            ]
            continue
        choice = choice_with(state.choice(found.id), {}, names.given)
        for key in asked:
            if found.need(key) is None:
                raise _unknown(plugin_id, key, [need.key for need in found.needs])
        out += [
            {
                "plugin": plugin_id,
                "connector": found.id,
                "key": need.key,
                "kind": need.kind,
                "label": need.label,
                "help": need.help,
            }
            for need in found.needs
            if (need.required or need.key in names.unread)
            and need.key not in names.given
            and not service.has_value(found, choice, need)
        ]
    return out


def _how_given(row: Mapping[str, Any]) -> dict[str, str]:
    """How a name a plugin's servers read can be given: ``setup`` saves a secret of an
    installed plugin; anything else only the script gives."""

    from clio_agent.plugins.records import SCRIPT_MARKETPLACE  # noqa: PLC0415

    if not row["secret"] or row["marketplace"] == SCRIPT_MARKETPLACE:
        return {"kind": "variable"}
    marketplace, name = str(row["marketplace"]), str(row["name"])
    return {"kind": "needs_secret", "marketplace": marketplace, "label": name}


def _sign_ins(app: Any, plugin_id: str) -> list[dict[str, Any]]:
    """What the plugin's own sign-ins lack: its secret, or a connection of the person's."""

    from clio_agent.gact.authored_trust import find_record  # noqa: PLC0415
    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415
    from clio_agent.plugins.declaration import SignInPart  # noqa: PLC0415
    from clio_agent.plugins.sign_ins import SignInState, sign_in_rows  # noqa: PLC0415

    record = find_record(app, plugin_id)
    if record is None:
        return []
    declared = declaration_of(record)
    own = {part.name for part in declared.of(SignInPart)}
    return [
        {
            "plugin": plugin_id,
            "marketplace": record.marketplace,
            "connector": "",
            "key": row.name,
            "kind": row.state.value,
            "connection": row.connection.value if row.connection else "",
            "label": row.title or row.connection_title,
            "help": row.description,
        }
        for row in sign_in_rows(record.marketplace, declared)
        # What only its servers read is among its inputs.
        if row.name in own and row.state is not SignInState.ready
    ]


def _plain(values: Mapping[str, SecretStr]) -> dict[str, str]:
    return {key: value.get_secret_value() for key, value in values.items()}


def _takes(app: Any, plugin_id: str) -> tuple[str, dict[str, dict[str, Any]]]:
    """The connector ``plugin_id`` follows ("" for none), and what its servers read by name,
    each with its state here (:func:`~clio_agent.plugins.settings_report.plugin_settings`)."""

    from clio_agent.connectors.follow import CARRIER_PREFIX, connector_of  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.plugins.settings_report import plugin_settings  # noqa: PLC0415

    records = [r for r in plugin_service(app).catalog().records if r.id == plugin_id]
    if not records and not plugin_id.startswith(CARRIER_PREFIX):
        raise InputsRefused(
            PLUGIN_UNKNOWN, f"this server has no plugin {plugin_id!r}", plugin=plugin_id
        )
    connector_id = next((r.follows for r in records if r.follows), connector_of(plugin_id, records))
    variables = {
        str(row["name"]): {**row, "marketplace": record.marketplace}
        for record in records
        for row in plugin_settings(record)
    }
    return connector_id, variables


def _variables(plugin_id: str, given: dict[str, str], known: Collection[str]) -> dict[str, str]:
    if unknown := sorted(set(given) - set(known)):
        raise _unknown(plugin_id, unknown[0], sorted(known))
    return given


def _unknown(plugin_id: str, key: str, known: list[str]) -> InputsRefused:
    takes = f"Its inputs: {', '.join(known)}." if known else "It takes none."
    return InputsRefused(
        UNKNOWN, f"the plugin {plugin_id} has no input {key!r}. {takes}", plugin=plugin_id, key=key
    )


def _needs(
    plugin_id: str, found: Any, given: Mapping[str, str]
) -> tuple[dict[str, str], dict[str, str]]:
    """``given`` as ``(address and value needs, secret needs)`` of the connector ``found``."""

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415

    for key in given:
        if found.need(key) is None:
            raise _unknown(plugin_id, key, [need.key for need in found.needs])
    try:
        plain, hidden = service.check_values(found, given, by_agent=False)
    except service.ConnectorError as exc:  # its message names the need, never the value
        raise InputsRefused(INVALID, f"{plugin_id}: {exc}", plugin=plugin_id) from None
    return {k: v for k, v in plain.items() if v}, {k: v for k, v in hidden.items() if v}


def _refuse_missing(accepted: Accepted, entries: Mapping[str, Any]) -> None:
    """Refuse a connector that would be on without something it requires."""

    from clio_agent.connectors import desktop_availability  # noqa: PLC0415
    from clio_agent.gact import connectors_service as service  # noqa: PLC0415

    absent: list[dict[str, str]] = []
    for connector_id in sorted(accepted.connectors):
        found = entries[connector_id]
        if why := desktop_availability.unavailable(found):
            raise InputsRefused(why.reason, why.message, connector=connector_id)
        choice = choice_with(
            state.choice(connector_id),
            accepted.values.get(connector_id, {}),
            accepted.secrets.get(connector_id, {}),
        )
        absent += [
            {"connector": connector_id, "key": need.key, "kind": need.kind, "label": need.label}
            for need in service.missing(found, choice)
        ]
    if absent:
        named = ", ".join(f"{row['connector']} needs {row['key']!r}" for row in absent)
        raise InputsRefused(
            MISSING,
            f"{named}. Give it in inputs, or save it once with clio-agent setup",
            missing=absent,
        )


def choice_with(
    choice: state.Choice, values: Mapping[str, str], secret_keys: Any = ()
) -> state.Choice:
    """The person's ``choice`` with one conversation's own inputs over it: it is on there."""

    return dataclasses.replace(
        choice,
        enabled=True,
        values={**choice.values, **values},
        given=frozenset(secret_keys),
    )


def refuse_not_carried(accepted: Accepted, resolution: Any) -> None:
    """Refuse an input of a plugin the resolved agent does not have."""

    carried = {str(row["id"]) for row in resolution.plugins}
    if unused := sorted(accepted.plugins - carried):
        raise InputsRefused(
            PLUGIN_NOT_CARRIED,
            f"the agent does not carry {unused[0]}, so it cannot use its inputs",
            plugin=unused[0],
        )


def record(accepted: Accepted, metadata: dict[str, Any]) -> None:
    """Put the plain values and the names of the rest in a session's metadata (in place)."""

    if accepted.values:
        own = {cid: dict(rows) for cid, rows in (metadata.get(overlay.KEY) or {}).items()}
        for connector_id, rows in accepted.values.items():
            own[connector_id] = {**own.get(connector_id, {}), **rows}
        metadata[overlay.KEY] = own
    if not (names := accepted.names()):
        return
    before = dict(metadata.get(KEY) or {})
    merged: dict[str, Any] = {
        **{part: _joined(before.get(part), names.get(part)) for part in ("connectors", "plugins")},
        **{
            part: sorted({*(before.get(part) or ()), *(names.get(part) or ())})
            for part in ("environment", "model_keys")
        },
    }
    metadata[KEY] = {key: value for key, value in merged.items() if value}


def _joined(before: Any, now: Any) -> dict[str, list[str]]:
    owners = {**(before or {}), **(now or {})}
    return {
        owner: sorted({*((before or {}).get(owner) or ()), *((now or {}).get(owner) or ())})
        for owner in owners
    }


def hold(session_id: str, accepted: Accepted) -> None:
    """Keep the secrets of ``accepted`` for the tree of root session ``session_id``."""

    run_secrets.hold(
        session_id,
        connectors=accepted.secrets,
        environment=accepted.environment,
        plugins=accepted.variables,
        model_keys=accepted.model_keys,
    )


# --------------------------------------------------------------------------- #
# reading them
# --------------------------------------------------------------------------- #


def _root(app: Any, session_id: str) -> tuple[str, Mapping[str, Any]]:
    """The root of ``session_id``'s tree, and the names it was given."""

    from clio_agent.gact.unattended import run_root  # noqa: PLC0415

    root = run_root(app, session_id)
    if root is None:
        return "", {}
    return str(root.id), dict((root.metadata or {}).get(KEY) or {})


def given_secrets(app: Any, session_id: str) -> dict[str, frozenset[str]]:
    """Each connector ``session_id``'s tree brings the inputs of, with its secret needs.

    One whose secrets the server no longer has (it restarted) is left out, and traced.
    """

    root, names = _root(app, session_id)
    wanted = names.get("connectors") or {}
    if not wanted:
        return {}
    held = run_secrets.held(root)
    out: dict[str, frozenset[str]] = {}
    for connector_id, keys in wanted.items():
        has = set(held.connectors.get(connector_id, {})) if held is not None else set()
        if lost := sorted(set(keys) - has):
            _say_lost(root, f"connector={connector_id} keys={','.join(lost)}")
            continue
        out[str(connector_id)] = frozenset(keys)
    return out


@contextmanager
def connectors_on(app: Any, session_id: str) -> Iterator[None]:
    """Resolve as in ``session_id``: the connectors it brings the inputs of are on.

    Without a session (one that is being created), what the caller entered stays.
    """

    from clio_agent.connectors.follow import carrying  # noqa: PLC0415

    if not session_id:
        yield
        return
    with carrying(given_secrets(app, session_id)):
        yield


_SAID: set[tuple[str, str]] = set()


def _say_lost(root: str, what: str) -> None:
    """Trace a secret that is gone, once per session and secret."""

    if (root, what) in _SAID:
        return
    _SAID.add((root, what))
    trace.event("TOOLS", "%s session=%s %s", NOT_HELD, root, what)
    logger.warning(
        "session %s was given %s, which this server no longer holds reason=%s; continue it "
        "from its script, which gives them again",
        root,
        what,
        NOT_HELD,
    )


def without_lost(
    app: Any, session_id: str, servers: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    """``servers`` without those of a connector whose secrets are gone.

    A conversation keeps the servers its prompt names until the prompt changes; one started
    without the script's secret would run on nobody's, or on the person's own.
    """

    from clio_agent.connectors import follow  # noqa: PLC0415
    from clio_agent.connectors.server_gate import bound_connector  # noqa: PLC0415

    _root_id, names = _root(app, session_id)
    lost = set(names.get("connectors") or {}) - set(given_secrets(app, session_id))
    if not (lost := lost - follow.enabled_ids()):
        return dict(servers)
    entries = state.all_entries()
    return {
        name: row
        for name, row in servers.items()
        if bound_connector(row.get("spec") or {}, entries) not in lost
    }


def with_required(
    app: Any, session_id: str, servers: Mapping[str, Mapping[str, Any]]
) -> dict[str, Mapping[str, Any]]:
    """``servers``, each of a connector the script gave an input marked ``required``.

    The script says its run uses it, so the turn waits for its tools and fails without them
    (:mod:`clio_agent.gact.required_servers`), as for a server the script itself brings.
    """

    from clio_agent.connectors.server_gate import bound_connector  # noqa: PLC0415
    from clio_agent.gact.connector_values import session_overlay  # noqa: PLC0415

    given = given_secrets(app, session_id) if session_id else {}
    values = session_overlay(app, session_id) if given else {}
    wanted = {cid for cid, keys in given.items() if keys or values.get(cid)}
    if not wanted:
        return dict(servers)
    entries = state.all_entries()
    return {
        name: {**row, "required": True}
        if bound_connector(row.get("spec") or {}, entries) in wanted
        else row
        for name, row in servers.items()
    }


def server_token(app: Any, session_id: str) -> str:
    """The name of the secrets ``session_id``'s servers start with ("" when it has none)."""

    root, names = _root(app, session_id)
    if not names:
        return ""
    held = run_secrets.held(root)
    if held is None or not held.for_servers:
        owned = names.get("plugins") or {}
        of_plugins = [f"{owner}/{key}" for owner, keys in owned.items() for key in keys]
        if variables := [*(names.get("environment") or ()), *of_plugins]:
            _say_lost(root, f"variables={','.join(variables)}")
        return ""
    return held.token


def model_key(provider_id: str) -> str:
    """The key the conversation in context was given for ``provider_id``, else ``""``."""

    from clio_agent.gact import context  # noqa: PLC0415

    app, session_id = context.active_app(), context.active_session_id()
    if app is None or not session_id:
        return ""
    root, names = _root(app, session_id)
    if provider_id not in (names.get("model_keys") or ()):
        return ""
    held = run_secrets.held(root)
    key = held.model_keys.get(provider_id, "") if held is not None else ""
    if not key:
        _say_lost(root, f"model_key={provider_id}")
    return key


__all__ = [
    "INVALID",
    "KEY",
    "MISSING",
    "NOTHING",
    "NOT_HELD",
    "PLUGIN_NOT_CARRIED",
    "PLUGIN_UNKNOWN",
    "UNKNOWN",
    "Accepted",
    "PluginNames",
    "InputsRefused",
    "SessionInputs",
    "accept",
    "choice_with",
    "connectors_on",
    "given_secrets",
    "hold",
    "missing_inputs",
    "model_key",
    "record",
    "refuse_not_carried",
    "server_token",
    "with_required",
    "without_lost",
]
