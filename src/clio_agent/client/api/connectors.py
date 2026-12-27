"""``client.connectors``: outside services the server's agents can use.

CLIO comes with a catalog of connectors. One that needs an address or a key lists it in
``needs``; :meth:`Connectors.set` gives the values and :meth:`Connectors.enable` turns it
on, for every conversation whose agent carries its plugin.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, segment


class ConnectorNeed(Row):
    """A value a connector asks for."""

    key: str
    #: ``value``, ``secret``, ``sign_in``, ...
    kind: str = ""
    label: str = ""
    help: str = ""
    required: bool = False
    #: The value, never shown for a secret; ``has_value`` says whether there is one.
    value: Any = None
    has_value: bool = False


class Connector(Row):
    """An outside service."""

    id: str
    name: str = ""
    description: str = ""
    #: ``catalog``, or ``custom`` for one a person added.
    source: str = ""
    group: str = ""
    enabled: bool = False
    plugin_ref: str = ""
    #: Its ``status`` (``ready``, ``needs``, ``error``, ...), with the reason.
    state: dict[str, Any] = Field(default_factory=dict)
    needs: list[ConnectorNeed] = Field(default_factory=list)

    @property
    def status(self) -> str:
        """How it is now."""

        return str(self.state.get("status") or "")


class Connectors(Namespace):
    """The connectors of the server."""

    def list(self, *, refresh: bool = False) -> list[Connector]:
        """Every connector: the catalog's, and those a person added."""

        body = self._get("/v1/connectors", refresh=refresh or None)
        return [Connector.model_validate(row) for row in body.get("connectors") or []]

    def get(self, connector_id: str) -> Connector:
        """One connector."""

        return Connector.model_validate(self._get(_connector(connector_id)))

    def set(self, connector_id: str, **values: Any) -> Connector:
        """Give a connector its values, by the ``key`` of each need.

        A :class:`~clio_agent.client.secret.Secret` goes to the server's vault. ``None``
        clears a value. Values not named stay.

        Raises:
            ClioAPIError: A key is unknown, or a value does not fit it.
        """

        path = f"{_connector(connector_id)}/values"
        body = {"values": values}
        return Connector.model_validate(self._send("PUT", path, body, timeout=LONG_REQUEST_S))

    def enable(self, connector_id: str) -> Connector:
        """Turn it on. ``.status`` and ``.needs`` say what is missing, if anything."""

        path = f"{_connector(connector_id)}/enable"
        return Connector.model_validate(self._send("POST", path, timeout=LONG_REQUEST_S))

    def disable(self, connector_id: str) -> Connector:
        """Turn it off. Its values stay."""

        return Connector.model_validate(self._send("POST", f"{_connector(connector_id)}/disable"))


def _connector(connector_id: str) -> str:
    return f"/v1/connectors/{segment(connector_id)}"


__all__ = ["Connector", "ConnectorNeed", "Connectors"]
