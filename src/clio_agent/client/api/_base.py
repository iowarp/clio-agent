"""What every namespace shares: one place that builds paths, sends, and reads answers."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from pydantic import model_validator

from clio_agent.client.errors import ClioSDKError
from clio_agent.client.secret import Secret
from clio_agent.client.types import _WireModel

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient

#: For a request that downloads, installs or reaches another service: it may outlast the
#: client's ordinary timeout.
LONG_REQUEST_S = 600.0


class CannotChange(ClioSDKError):
    """A method was asked for something its arguments, or the server's state, rule out."""


def segment(value: str) -> str:
    """``value`` as one segment of a path."""

    if not value:
        raise ValueError("an id is empty: the request would reach another route")
    return quote(str(value), safe=":@")


def given(**fields: Any) -> dict[str, Any]:
    """The fields that have a value."""

    return {key: value for key, value in fields.items() if value is not None}


def plain(value: Any) -> Any:
    """``value`` with every :class:`Secret` in it replaced by its text, to be sent."""

    if isinstance(value, Secret):
        return value.reveal()
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


class Row(_WireModel):
    """A row of the server's: fields it adds are kept, and one it sends as ``null`` has its
    default, so a script need not tell an absent value from an empty one."""

    @model_validator(mode="before")
    @classmethod
    def _without_nulls(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        return {k: v for k, v in data.items() if v is not None or k not in cls.model_fields}


class Namespace:
    """One area of the server, reached through a client."""

    def __init__(self, client: ClioClient) -> None:
        self._client = client

    def _get(self, path: str, **params: Any) -> Any:
        return self._client._request("GET", path, params=_query(params) or None).json()

    def _send(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        params: Mapping[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """Send ``body`` and return the answer, ``None`` for one without a body."""

        response = self._client._request(
            method,
            path,
            json=None if body is None else plain(body),
            params=_query(params or {}) or None,
            timeout=timeout,
        )
        return response.json() if response.content else None

    def _pages(self, path: str, key: str, *, answer: str, ask: str, **params: Any) -> Iterator[Any]:
        """Every row of a paged listing whose next cursor is ``answer``, sent back as ``ask``."""

        cursor: Any = None
        while True:
            body = self._get(path, **{**params, **({ask: cursor} if cursor is not None else {})})
            yield from body.get(key) or []
            following = body.get(answer)
            if following is None or following == "" or following == cursor:
                return
            cursor = following


def _query(params: Mapping[str, Any]) -> dict[str, Any]:
    """Query parameters: unset ones left out, booleans as the server reads them."""

    return {
        key: ("true" if value else "false") if isinstance(value, bool) else value
        for key, value in params.items()
        if value is not None
    }


__all__ = ["LONG_REQUEST_S", "CannotChange", "Namespace", "Row", "given", "plain", "segment"]
