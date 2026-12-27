"""Check, before a run, that the server can reach the model the run will use.

:func:`check_model` answers for one model on one server: is the provider signed in, or
is its key present? It reads ``GET /v1/providers/{id}``, which the server computes from
its own credentials on every read. A provider with a sign-in reports it only once its
account has been checked, so a "no" from one of those is asked again, live
(``POST /v1/providers/models/refresh``, which checks the sign-in and reads the account's
model list). ``GET /v1/fleet`` is not used: it lists connected accounts but not why one is
missing, and reads every provider first. ``GET /v1/auth/subjects/model:{id}`` is not
either: it keeps the state of its first read, which can be before the start-up check of
the account.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Self

import httpx

from clio_agent.client.connection import (
    POLL_S,
    PROVIDER_READ_TIMEOUT_S,
    PROVIDER_SETTLE_S,
    Connection,
    MissingModel,
    ModelNotReachable,
)
from clio_agent.client.errors import ClioConnectionError, NotFoundError, error_from_response
from clio_agent.client.provider import Provider
from clio_agent.client.secret import Secret, reveal

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient

logger = logging.getLogger("clio_agent.client")


#: Start-up steps that can end with the server choosing its own model
#: (``gact/server_boot.py::start_provider_catalog``).
_CHOOSING_STEPS = frozenset(
    {"copilot_runtime_early", "provider_catalog_startup", "auto_default_lm"}
)


@dataclass(frozen=True)
class ModelUse:
    """The model a run will use, and who named it.

    Attributes:
        provider_id: CLIO's provider id, such as ``anthropic``.
        model_id: The provider's model id.
        source: ``"script"``, or ``"server"`` for the server's own default.
        key: The key the run brings; ``None`` when it uses the server's.
    """

    provider_id: str
    model_id: str
    source: Literal["script", "server"]
    #: The key the script brings for it, to be sent with the session.
    key: Secret | None = field(default=None, repr=False, compare=False)

    @property
    def ref(self) -> str:
        """``provider/model``, as a session names it."""

        return f"{self.provider_id}/{self.model_id}" if self.provider_id else ""


class NotSignedIn(ModelNotReachable):
    """The server has no key for the model's provider, or no confirmed sign-in to it.

    Attributes:
        provider: The model.
        lacks: What is missing, in a few words.
        needs_key: It takes a key, and not a sign-in.
    """

    def __init__(self, text: str, *, provider: Provider, lacks: str, needs_key: bool) -> None:
        super().__init__(text)
        self.provider, self.lacks, self.needs_key = provider, lacks, needs_key


class ProviderNotAllowed(ModelNotReachable):
    """The organization's policy, or the server's own configuration, does not allow the
    model's provider. The server decides it; signing in or giving a key does not help.

    Attributes:
        provider_id: The refused provider.
        allowed: The provider ids that are allowed.
    """

    code = "provider_not_allowed"

    def __init__(self, text: str, *, provider_id: str, allowed: tuple[str, ...]) -> None:
        super().__init__(text)
        self.provider_id, self.allowed = provider_id, allowed

    @classmethod
    def from_refusal(cls, subject: str, refused: Mapping[str, Any], message: str) -> Self:
        """The error for what the server says under ``refused``, or in an error's details."""

        return cls(
            f"{subject}: {message}",
            provider_id=str(refused.get("provider_id") or ""),
            allowed=tuple(str(item) for item in refused.get("allowed_providers") or ()),
        )


def _raise_if_refused(subject: str, row: Mapping[str, Any]) -> None:
    refused = row.get("refused")
    if isinstance(refused, dict):
        raise ProviderNotAllowed.from_refusal(subject, refused, str(refused.get("message") or ""))


def check_model(
    client: ClioClient, model: Provider | None, *, agent_name: str, sends_key: bool = False
) -> ModelUse:
    """The model a run of ``agent_name`` will use, confirmed before it starts.

    Args:
        client: The client of the server the run goes to.
        model: The model the script names, or ``None`` for the server's own: its default
            for new sessions, then its active model.
        agent_name: What to call the agent in an error.
        sends_key: The run sends the model's key with its session. A key the script names
            is then never refused, and comes before one saved in CLIO; without one, the
            provider's variable in the script's environment stands in where the server has
            none.

    Raises:
        MissingModel: The script names no model and the server has none.
        NotSignedIn: The server is not signed in to the model's provider, or has no key.
        ProviderNotAllowed: The server's policy does not allow the model's provider.
        ModelNotReachable: It cannot be given the key or endpoint the script names.
    """

    if model is None:
        return _server_model(client, agent_name)
    key = _check_reachable(client, model, agent_name, sends_key)
    return ModelUse(model.id, model.model, "script", Secret(key) if key else None)


def _place(client: ClioClient) -> str:
    connection = client.connection
    if connection is None or connection.in_process:
        return "the CLIO server in this process"
    return f"the CLIO server at {connection.base_url}"


def _server_model(client: ClioClient, agent_name: str) -> ModelUse:
    """The server's default for new sessions, else its active model."""

    defaults = client._request("GET", "/v1/session-defaults").json()
    provider_id, model_id = defaults.get("provider_id"), defaults.get("model_id")
    if provider_id and model_id:
        _raise_if_refused(
            f"{agent_name} runs on the default model of {_place(client)}",
            _provider_row(client, str(provider_id)),
        )
        return ModelUse(str(provider_id), str(model_id), "server")
    lm = _settled_lm(client)
    _raise_if_refused(f"{agent_name} runs on the model of {_place(client)}", lm)
    provider_id, model_id = lm.get("provider_id") or lm.get("provider"), lm.get("model")
    if lm.get("configured") and provider_id and model_id:
        return ModelUse(str(provider_id), str(model_id), "server")
    problem = str(lm.get("error") or "")
    raise MissingModel(
        f"{agent_name} has no model, and {_place(client)} has no default model"
        + (f" ({problem})" if problem else "")
        + ". Set one of:\n"
        '  - on the class:   model = ClaudeCode("claude-sonnet-5-5")\n'
        f'  - for this run:   {agent_name}.run(..., model=Anthropic("claude-sonnet-5-5"))\n'
        "  - on the server:  choose a model in CLIO, or set CLIO_LM_PROVIDER and CLIO_LM_MODEL"
    )


def _settled_lm(client: ClioClient) -> dict[str, Any]:
    """The server's active model, once a new server has looked for one.

    A server nobody chose a model for picks the first account it finds signed in, in the
    background after it starts. ``GET /v1/health`` names the start-up steps still running.
    """

    deadline = time.monotonic() + PROVIDER_SETTLE_S
    while True:
        boot = client._request("GET", "/v1/health", ok_statuses=(503,)).json().get("boot") or {}
        choosing = {step.get("name") for step in boot.get("running") or []} & _CHOOSING_STEPS
        lm = _send(client, "GET", "/v1/providers/lm")
        if (lm.get("configured") and lm.get("model")) or lm.get("refused") or not choosing:
            return lm
        if time.monotonic() > deadline:
            logger.warning(
                "the server is still looking for a model reason=server_model_unsettled waited_s=%g",
                PROVIDER_SETTLE_S,
            )
            return lm
        time.sleep(POLL_S)


def _provider_row(client: ClioClient, provider_id: str) -> dict[str, Any]:
    """``provider_id`` as the server lists it; empty for one it does not (a saved server)."""

    try:
        return _send(client, "GET", f"/v1/providers/{provider_id}")
    except NotFoundError:
        return {}


def _send(client: ClioClient, method: str, path: str, **request: Any) -> dict[str, Any]:
    """A provider request, which can take as long as asking the provider does."""

    client.open()
    try:
        response = client._http.request(method, path, timeout=PROVIDER_READ_TIMEOUT_S, **request)
    except httpx.TransportError as exc:
        raise ClioConnectionError(f"{method} {path} failed: {exc}") from exc
    if not response.is_success:
        raise error_from_response(response)
    return dict(response.json())


def _check_reachable(
    client: ClioClient, model: Provider, agent_name: str, sends_key: bool
) -> str | None:
    """Raise when ``model`` cannot be reached; the key the session has to bring, if any."""

    connection = client.connection
    owned = connection is None or connection.started
    subject = f"{agent_name} runs on {model.id}/{model.model}, and {_place(client)} cannot"

    row = _send(client, "GET", f"/v1/providers/{model.id}")
    _raise_if_refused(subject.removesuffix(" cannot"), row)
    given = model.api_key
    # One the script cannot read now: the saved key stands in, when there is one.
    unread = isinstance(given, Secret) and sends_key and not given.available
    key = None if unread else reveal(given)
    if key and not sends_key and not _has(connection, model.key_env, key):
        raise ModelNotReachable(
            f"{subject} be given the key this script names: "
            + (
                "it was started without it. Name the same key in every agent that uses "
                f"this server, or set {model.key_env} in this script's environment."
                if owned
                else "this script did not start that server, and a key is never sent to one "
                "that already runs. Save the key once in that CLIO's provider settings and "
                "leave api_key= out, or run on a server this script starts: "
                "Local(isolated=True)."
            )
        )
    if model.api_base and not _uses_base(connection, model, row):
        raise ModelNotReachable(
            f"{subject} be pointed at {model.api_base}: it reaches {model.id} at "
            f"{row.get('api_base') or 'its own address'}. "
            + (
                "Name the same api_base in every agent that uses this server."
                if owned
                else f"Set the address of {model.id} in that CLIO's provider settings, or run "
                "on a server this script starts: Local(isolated=True)."
            )
        )
    if key and sends_key:
        return key
    if row.get("is_authenticated"):
        if unread:
            logger.warning(
                "%s cannot be read; the key of %s saved in CLIO is used "
                "reason=saved_key_used_script_key_unavailable",
                given,
                model.id,
            )
        _warn_if_saved_key_wins(model, key, row)
        return None
    if (row.get("metadata") or {}).get("requires_api_key"):
        if sends_key and not unread and (own := os.environ.get(model.key_env, "")):
            return own
        raise NotSignedIn(
            f"{subject} reach it: no API key. {_key_fix(model, owned or sends_key)}",
            provider=model,
            lacks=f"no API key ({model.api_key!r} is not there)" if unread else "no API key",
            needs_key=True,
        )
    _check_sign_in(client, model, subject)
    return None


def _has(connection: Connection | None, name: str, value: str) -> bool:
    """Whether the server's environment holds ``value`` as ``name``, as far as this client
    put it there: given at the start, or inherited from this process."""

    if connection is None or not connection.started:
        return False
    given = connection.server_env.get(name)
    return (given if given is not None else os.environ.get(name)) == value


def _uses_base(connection: Connection | None, model: Provider, row: dict[str, Any]) -> bool:
    from clio_agent.providers.api_base import normalize  # noqa: PLC0415 - lazy, light

    if model.api_base and _has(connection, "CLIO_LM_API_BASE", model.api_base):
        return True
    return normalize(str(row.get("api_base") or "")) == normalize(model.api_base or "")


def _warn_if_saved_key_wins(model: Provider, key: str | None, row: dict[str, Any]) -> None:
    """Say so when the server uses a key saved in CLIO instead of the script's."""

    location = row.get("credential_location")
    backend = str(location.get("backend") or "") if isinstance(location, dict) else ""
    if key and backend and backend != "environment":
        logger.warning(
            "%s has a key saved in CLIO, which is used instead of the one this script names "
            "reason=saved_key_used_over_script_key; use Local(isolated=True, own_vault=True) "
            "to run without saved keys",
            model.id,
        )


def _key_fix(model: Provider, owned: bool) -> str:
    from clio_agent.client.providers import PROVIDER_CLASSES  # noqa: PLC0415 - its subclasses

    named = PROVIDER_CLASSES[model.id].__name__
    call = f'{named}("{model.model}", api_key=Secret.env("MY_KEY"))'
    if owned:
        return (
            f"Set {model.key_env} in this script's environment, pass {call}, or save the key "
            "in CLIO's provider settings."
        )
    return (
        "This script did not start that server, so a key in the script does not reach it. "
        "Save the key once in that CLIO's provider settings, or run on a server this script "
        "starts: Local(isolated=True)."
    )


def _check_sign_in(client: ClioClient, model: Provider, subject: str) -> None:
    """Have the server ask the provider: it had not confirmed its account yet.

    Reads the account and its model list; no model is called.
    """

    body = {"providers": [model.id]}
    answer = _send(client, "POST", "/v1/providers/models/refresh", json=body)
    rows: list[dict[str, Any]] = answer.get("results") or []
    row = next((r for r in rows if r.get("provider") == model.id), {})
    failure = str(row.get("failed_reason") or "") if row else "the server gave no answer"
    if not failure:
        return
    raise NotSignedIn(
        f"{subject} reach it: its sign-in is not confirmed ({failure.rstrip('.')}). Sign in to "
        f"{model.id} in CLIO's provider settings, on the machine the server runs on.",
        provider=model,
        lacks=f"its sign-in is not confirmed ({failure.rstrip('.')})",
        needs_key=False,
    )


__all__ = [
    "MissingModel",
    "ModelNotReachable",
    "ModelUse",
    "NotSignedIn",
    "ProviderNotAllowed",
    "check_model",
]
