"""What a run brings to its own conversation: its plugins' inputs, secrets and model key.

A class names a plugin with its inputs (``home_assistant(url=..., token=...)``), an
instance or a run may give others (``configure=[...]``), and an ``McpServer`` or a peer of
the script takes secrets. They travel with the session (``inputs`` of ``POST /v1/sessions``,
:mod:`clio_agent.gact.session_inputs`) and never with the agent's definition: the server
uses them for that session tree alone, and holds the secrets in memory.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from clio.script_secrets import server_secrets
from clio.secret import Secret
from clio.versions import PluginRef

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.marketplace.objects import MarketplacePlugin
    from clio_agent.client.client import ClioClient
    from clio_agent.client.model_check import ModelUse

logger = logging.getLogger("clio_agent.client")

#: Plugin id -> input -> value.
PluginInputs = dict[str, dict[str, Any]]


def merged(plugins: Sequence[MarketplacePlugin]) -> PluginInputs:
    """The inputs given to ``plugins``, by calling each."""

    inputs: PluginInputs = {}
    for plugin in plugins:
        inputs[plugin.id] = {**inputs.get(plugin.id, {}), **dict(plugin.given)}
    return inputs


def plugin_inputs(cls: type[Agent], configure: PluginInputs | None = None) -> PluginInputs:
    """Each plugin the script's classes name themselves, with the inputs it is given.

    A plugin a shipped agent brings is not here unless the script gives it an input: its
    connector is on when the person turned it on.

    Raises:
        ValueError: ``configure`` names a plugin the agent does not carry.
    """

    kept = {row.ref.id for row in cls.spec().plugins} if cls.id else set()
    inputs: PluginInputs = {}
    for klass in cls._chain():
        if "__shipped__" in klass.__dict__ or klass.__module__ == "clio.agent":
            continue
        for entry in klass.__dict__.get("plugins") or ():
            if isinstance(entry, type):
                continue  # a plugin class of the script, which takes no inputs
            plugin_id = PluginRef.parse(entry if isinstance(entry, str) else entry.ref).id
            if plugin_id in kept:
                given = dict(getattr(entry, "given", ()))
                inputs[plugin_id] = {**inputs.get(plugin_id, {}), **given}
    unknown = sorted(set(configure or {}) - kept)
    shipped = cls.__dict__.get("__shipped__")
    # What an agent of another marketplace is made of is known only to the server.
    if unknown and (shipped is None or isinstance(shipped, str)):
        raise ValueError(
            f"configure names {unknown[0]}, which {cls.__name__} does not carry. Add it to the "
            "class's plugins."
        )
    for plugin_id, values in (configure or {}).items():
        inputs[plugin_id] = {**inputs.get(plugin_id, {}), **values}
    return inputs


def wire(
    cls: type[Agent], configure: PluginInputs | None = None, model: ModelUse | None = None
) -> dict[str, Any]:
    """The ``inputs`` a session is made with; ``{}`` for none.

    A secret that cannot be read is left out, said so: the value saved on the server is
    used (:mod:`clio.setup_check` stopped the run when there is none).
    """

    plugins: dict[str, dict[str, str]] = {}
    for plugin_id, values in plugin_inputs(cls, configure).items():
        plugins[plugin_id] = {}
        for key, value in values.items():
            if isinstance(value, Secret) and not value.available:
                logger.warning(
                    "%s of %s cannot be read; the value saved in CLIO is used "
                    "reason=saved_input_used_script_secret_unavailable",
                    value,
                    plugin_id,
                )
                continue
            plugins[plugin_id][key] = value.reveal() if isinstance(value, Secret) else str(value)
    environment = {
        variable: secret.reveal() for variable, secret in server_secrets(cls) if secret.available
    }
    body: dict[str, Any] = {"plugins": plugins, "environment": environment}
    body |= key_of(model) if model is not None else {}
    return {key: value for key, value in body.items() if value}


def key_of(model: ModelUse) -> dict[str, Any]:
    """The ``inputs`` of the key a run brings for ``model``; ``{}`` when it uses the server's."""

    return {"model_keys": {model.provider_id: model.key.reveal()}} if model.key else {}


def give(client: ClioClient, session_id: str, inputs: Mapping[str, Any]) -> None:
    """Give an existing session ``inputs`` (:func:`wire`): one that is continued, or whose
    model changed to one with a key of its own."""

    if inputs:
        client._request("PUT", f"/v1/sessions/{session_id}/inputs", json=dict(inputs))


def shown(inputs: PluginInputs) -> dict[str, dict[str, str]]:
    """``inputs`` as a person reads them: a secret by where it is, never its value."""

    return {
        plugin: {
            key: str(os.fspath(v) if isinstance(v, os.PathLike) else v) for key, v in rows.items()
        }
        for plugin, rows in inputs.items()
    }


__all__ = ["PluginInputs", "give", "key_of", "merged", "plugin_inputs", "shown", "wire"]
