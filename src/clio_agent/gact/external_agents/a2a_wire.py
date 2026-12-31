"""The calls CLIO makes to an A2A agent, through the client of the protocol's own SDK.

:class:`Wire` calls the interface chosen from an agent's card, over JSON-RPC or HTTP+JSON,
in protocol 1.x, or 0.3 through the SDK's compatibility layer. What fails is raised as an
:class:`~.types.ExternalAgentError` with CLIO's own reasons.

Importing this module imports the SDK, so :mod:`.a2a` does it only for a conversation with
an A2A agent (:func:`.a2a.load`).
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

import httpx
from a2a.client import Client, ClientCallContext, ClientConfig, ClientFactory
from a2a.client.errors import A2AClientTimeoutError
from a2a.client.service_parameters import ServiceParametersFactory, with_a2a_extensions
from a2a.compat.v0_3.extension_headers import add_legacy_extension_header
from a2a.types.a2a_pb2 import (
    CancelTaskRequest,
    GetTaskRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    StreamResponse,
    Task,
)
from a2a.utils.constants import VERSION_HEADER, TransportProtocol
from a2a.utils.errors import JSON_RPC_ERROR_CODE_MAP, A2AError
from google.protobuf.json_format import ParseError

from clio_agent.gact.external_agents.a2a_card import BINDINGS, ReadCard
from clio_agent.gact.external_agents.types import (
    A2A_SETTINGS_EXTENSION_URI,
    ExternalAgentError,
    as_mapping,
)
from clio_agent.runtime.certificates import tls_context

_CALL_TIMEOUT_S = 30.0
#: How long an agent may work on one message.
WORK_TIMEOUT_S = 3600.0


@dataclass(frozen=True)
class Wire:
    """How CLIO reaches one agent."""

    card: ReadCard
    headers: Mapping[str, str] = field(repr=False)

    @property
    def streaming(self) -> bool:
        """Whether the agent answers piece by piece."""

        return self.card.card.capabilities.streaming

    @property
    def settings(self) -> bool:
        """Whether the settings extension can be used: its methods are JSON-RPC's."""

        interface = self.card.interface
        return (
            interface is not None
            and interface.protocol_binding == TransportProtocol.JSONRPC.value
            and self.card.supports(A2A_SETTINGS_EXTENSION_URI)
        )

    def _parameters(self) -> dict[str, str]:
        wanted = [A2A_SETTINGS_EXTENSION_URI] if self.settings else []
        return ServiceParametersFactory.create([with_a2a_extensions(wanted)])

    def _context(self, timeout: float) -> ClientCallContext:
        return ClientCallContext(timeout=timeout, service_parameters=self._parameters())

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[Client]:
        """The SDK's client, for one call."""

        async with httpx.AsyncClient(headers=self.headers, verify=tls_context()) as http:
            config = ClientConfig(httpx_client=http, supported_protocol_bindings=list(BINDINGS))
            yield ClientFactory(config).create(self.card.callable_card())

    async def send(
        self, text: str, *, message_id: str, context_id: str, task_id: str
    ) -> AsyncGenerator[StreamResponse]:
        """Send a message, and yield the agent's events; one, when it does not stream.

        Args:
            text: The message.
            message_id: Its id.
            context_id: The conversation it is of.
            task_id: The paused task it continues, or ``""``.
        """

        message = Message(
            message_id=message_id,
            context_id=context_id,
            task_id=task_id,
            role=Role.ROLE_USER,
            parts=[Part(text=text)],
        )
        method = "SendStreamingMessage" if self.streaming else "SendMessage"
        with _typed(method, streaming=self.streaming):
            async with (
                self._client() as client,
                aclosing(
                    client.send_message(  # type: ignore[type-var]
                        SendMessageRequest(message=message), context=self._context(WORK_TIMEOUT_S)
                    )
                ) as events,
            ):
                async for event in events:
                    if event.WhichOneof("payload") is not None:  # one CLIO's protocol knows
                        yield event

    async def get_task(self, task_id: str) -> Task:
        """A task as it is now."""

        with _typed("GetTask"):
            async with self._client() as client:
                return await client.get_task(
                    GetTaskRequest(id=task_id), context=self._context(_CALL_TIMEOUT_S)
                )

    async def cancel_task(self, task_id: str) -> Task:
        """Ask the agent to cancel a task; the task as it is then."""

        with _typed("CancelTask"):
            async with self._client() as client:
                return await client.cancel_task(
                    CancelTaskRequest(id=task_id), context=self._context(_CALL_TIMEOUT_S)
                )

    async def call_settings(self, method: str, params: dict[str, Any]) -> Mapping[str, Any]:
        """Call a method of the settings extension, for which the SDK's client has no call."""

        interface = self.card.interface
        assert interface is not None  # self.settings is false without one
        payload = {"jsonrpc": "2.0", "id": uuid4().hex, "method": method, "params": params}
        headers = {
            **self.headers,
            VERSION_HEADER: interface.protocol_version,
            **self._parameters(),
        }
        add_legacy_extension_header(headers)
        with _typed(method):
            async with httpx.AsyncClient(timeout=_CALL_TIMEOUT_S, verify=tls_context()) as http:
                response = await http.post(interface.url, json=payload, headers=headers)
            if not response.is_success:
                raise _http_status(response.status_code, method)
            data = response.json()
        if not isinstance(data, Mapping) or data.get("id") != payload["id"]:
            raise ExternalAgentError("Mismatched A2A response", reason="a2a_invalid_response")
        if data.get("error") is not None:
            error = as_mapping(data.get("error"))
            raise ExternalAgentError(
                str(error.get("message") or f"A2A error in {method}"),
                reason="a2a_rpc_error",
                code=error.get("code"),
                data=error.get("data"),
            )
        return as_mapping(data.get("result"))


@contextmanager
def _typed(method: str, *, streaming: bool = False) -> Iterator[None]:
    """Raise what the SDK raises as an :class:`ExternalAgentError` with CLIO's reasons."""

    try:
        yield
    except A2AError as exc:
        raise _typed_error(exc, method, streaming=streaming) from exc
    except httpx.HTTPError as exc:
        raise _unreachable(exc, method, streaming=streaming) from exc
    except (ValueError, TypeError, KeyError, AttributeError, ParseError) as exc:
        raise ExternalAgentError(
            f"The agent's answer to {method} is not one of the A2A protocol: {exc}",
            reason="a2a_invalid_response",
            method=method,
        ) from exc


def _unreachable(exc: Exception, method: str, *, streaming: bool) -> ExternalAgentError:
    return ExternalAgentError(
        f"A2A request {method} failed: {exc}",
        reason="a2a_stream_error" if streaming else "a2a_unreachable",
        method=method,
    )


def _typed_error(exc: A2AError, method: str, *, streaming: bool) -> ExternalAgentError:
    cause = exc.__cause__
    code = JSON_RPC_ERROR_CODE_MAP.get(type(exc))
    # The SDK has no class for an error code it does not know, and says it in the text.
    if code is not None or str(exc).startswith("JSON-RPC Error"):
        return ExternalAgentError(
            str(exc),
            reason="a2a_stream_rpc_error" if streaming else "a2a_rpc_error",
            code=code,
            data=exc.data,
            method=method,
        )
    if isinstance(exc, A2AClientTimeoutError) or isinstance(cause, httpx.RequestError):
        return _unreachable(exc, method, streaming=streaming)
    if isinstance(cause, httpx.HTTPStatusError):
        return _http_status(cause.response.status_code, method)
    return ExternalAgentError(
        str(exc),
        reason="a2a_invalid_json"
        if isinstance(cause, json.JSONDecodeError)
        else "a2a_invalid_response",
        method=method,
    )


def _http_status(status: int, method: str) -> ExternalAgentError:
    refused = status in (401, 403)
    return ExternalAgentError(
        f"The agent refused the token of {method}, or wants one (HTTP {status})"
        if refused
        else f"A2A endpoint answered HTTP {status} for {method}",
        reason="a2a_token_refused" if refused else "a2a_http_error",
        status_code=status,
        method=method,
    )


__all__ = ["WORK_TIMEOUT_S", "Wire"]
