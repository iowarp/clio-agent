"""``client.telemetry`` and ``client.health``: how the server has been, and how it is."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from clio_agent.client.api._base import Namespace, Row
from clio_agent.client.types import Capabilities, Health


class TelemetrySummary(Row):
    """What the server did in a stretch of time."""

    window_start: str = ""
    window_end: str = ""
    total_turns: int = 0
    successful_turns: int = 0
    failed_turns: int = 0
    cancelled_turns: int = 0
    active_sessions: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    turn_latency_p50_ms: float = 0.0
    turn_latency_p95_ms: float = 0.0


class AttachedClients(Row):
    """The scripts attached to the server."""

    attached: int = 0
    clients: list[dict[str, Any]] = Field(default_factory=list)
    #: A script started this server, and it stops when the last one leaves.
    stop_with_last_client: bool = False
    stopping: bool = False


class Telemetry(Namespace):
    """Figures the server keeps on its own machine, about its own turns.

    ``window`` is a stretch of time until now, such as ``"24h"`` or ``"7d"``; ``start`` and
    ``end`` name another one.
    """

    def summary(
        self,
        window: str = "7d",
        *,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
        model: str | None = None,
    ) -> TelemetrySummary:
        """Turns, tokens, cost and speed, in all or for one ``<account>/<model>``."""

        account, _, model_id = (model or "").partition("/")
        body = self._get(
            "/v1/telemetry/summary",
            **_window(window, start, end),
            provider_id=account or None,
            model_id=model_id or None,
        )
        return TelemetrySummary.model_validate(body)

    def timeseries(
        self,
        window: str = "7d",
        *,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """The same figures over time."""

        return list(self._get("/v1/telemetry/timeseries", **_window(window, start, end))["points"])

    def models(
        self,
        window: str = "7d",
        *,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """The same figures for each model."""

        return list(self._get("/v1/telemetry/models", **_window(window, start, end))["rows"])

    def failures(
        self,
        window: str = "7d",
        *,
        start: datetime | str | None = None,
        end: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """What went wrong, and how often."""

        return list(self._get("/v1/telemetry/failures", **_window(window, start, end))["rows"])

    def status(self) -> dict[str, Any]:
        """Where figures are kept and sent, and whether sending works."""

        return dict(self._get("/v1/telemetry/status"))


class ServerHealth(Namespace):
    """How the server is. ``client.health()`` is the short form of :meth:`check`."""

    def __call__(self) -> Health:
        """Whether the server and each of its parts work."""

        return self.check()

    def check(self) -> Health:
        """Whether the server and each of its parts work.

        A server that does not work well still answers, with ``healthy`` false.
        """

        response = self._client._request("GET", "/v1/health", ok_statuses=(503,))
        return Health.model_validate(response.json())

    def capabilities(self) -> Capabilities:
        """What the server can do, and its version."""

        return self._client.capabilities(refresh=True)

    def clients(self) -> AttachedClients:
        """The scripts attached to it."""

        return AttachedClients.model_validate(self._get("/v1/server/clients"))


def _window(
    window: str, start: datetime | str | None, end: datetime | str | None
) -> dict[str, str | None]:
    def stamp(when: datetime | str | None) -> str | None:
        return when.isoformat() if isinstance(when, datetime) else when

    return {"window": window, "start": stamp(start), "end": stamp(end)}


__all__ = ["AttachedClients", "ServerHealth", "Telemetry", "TelemetrySummary"]
