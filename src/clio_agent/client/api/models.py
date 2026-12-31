"""``client.models``: the accounts a server can use, their models, and the helper models.

A model is named ``<account>/<model>``, such as ``anthropic/claude-sonnet-5-5``. Beside the
model a conversation runs on, CLIO uses models for small jobs: the *fast model*, and a
*helper role* for each job that can have a model of its own.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, segment
from clio_agent.client.errors import ConflictError

#: A job that can run on a model of its own.
HelperRole = Literal[
    "goals",
    "variants",
    "permissions",
    "memory_extract",
    "memory_consolidate",
    "explore",
    "guide",
    "optimize",
    "search",
    "spotter",
]
#: These are settings of their own on the server, beside its list of judges.
_OWN_FIELD = ("search", "spotter")
_SAVE_TRIES = 3


class ModelInfo(Row):
    """A model an account serves. ``None`` means the provider does not say."""

    #: The model's own name, without the account.
    id: str
    #: ``<account>/<model>``, as every ``model=`` takes it.
    ref: str = ""
    context_tokens: int | None = None
    output_tokens: int | None = None
    tool_calling: bool | None = None
    vision: bool | None = None
    effort_levels: list[str] = Field(default_factory=list)
    price: dict[str, Any] = Field(default_factory=dict)
    available: bool = True
    unavailable_reason: str = ""


class ModelAccount(Row):
    """An account with a model provider."""

    id: str
    label: str = ""
    #: The server can use it: it is signed in and, for a server of models, running.
    connected: bool = True
    #: The credential it needs is in place, or it needs none.
    signed_in: bool = True
    #: How it is paid for: ``subscription``, ``metered``, ``free``, ...
    billing: str = ""
    #: ``ready`` when it answered.
    health: str = ""
    failure: str = ""
    models: list[ModelInfo] = Field(default_factory=list)

    @property
    def provider(self) -> str:
        """The provider, as model names begin with it."""

        return self.id


class ProviderModels(Row):
    """The models one provider offers."""

    models: list[dict[str, Any]] = Field(default_factory=list)
    #: Where the list came from; ``unavailable`` with an ``error`` when there is none.
    source: str = ""
    error: str = ""


class HelperModels(Row):
    """The models of CLIO's small jobs, as ``<account>/<model>``.

    ``None`` means none was chosen: a role then runs on the fast model, and the fast
    model is the small model of the account the conversation runs on.
    """

    fast: str | None = None
    roles: dict[str, str | None] = Field(default_factory=dict)


class Models(Namespace):
    """The models of the server."""

    def list(self, *, refresh: bool = False, unconnected: bool = False) -> list[ModelAccount]:
        """The accounts that are connected, each with its models.

        Args:
            refresh: Ask the providers again, instead of using what is known.
            unconnected: Add the providers CLIO supports that are not connected, without
                models.
        """

        params = {"refresh": "true"} if refresh else None
        body = self._client._request(
            "GET", "/v1/fleet", params=params, timeout=LONG_REQUEST_S
        ).json()
        accounts = {
            str(row["id"]): ModelAccount.model_validate(row) for row in body.get("accounts") or []
        }
        for row in body.get("entries") or []:
            account = accounts.get(str(row.get("account")))
            if account is not None:
                account.models.append(ModelInfo.model_validate({**row, "id": row["model"]}))
        found = [*accounts.values()]
        if unconnected:
            found += [
                ModelAccount(
                    id=str(row["id"]),
                    label=str(row.get("name") or ""),
                    connected=False,
                    signed_in=bool(row.get("is_authenticated")),
                )
                for row in self._get("/v1/providers").get("providers") or []
                if row["id"] not in accounts
            ]
        return found

    def of(self, provider: str) -> ProviderModels:
        """The models of one provider, asked now where that needs no sign-in window."""

        response = self._client._request(
            "GET", f"/v1/providers/{segment(provider)}/models", timeout=LONG_REQUEST_S
        )
        return ProviderModels.model_validate(response.json())

    def allow_delegation(self, account: str, allowed: bool = True) -> None:
        """Whether subagents may use an account without the person being asked."""

        self._send(
            "PATCH", f"/v1/fleet/accounts/{segment(account)}", {"delegation_allowed": allowed}
        )

    # -- helper models --------------------------------------------------- #

    def helpers(self) -> HelperModels:
        """The fast model and every helper role's."""

        return _helpers(self._get("/v1/settings/fleet"))

    def set_fast(self, model: str | None) -> HelperModels:
        """Choose the fast model for every conversation; ``None`` goes back to CLIO's
        choice. An agent's own ``fast_model`` still wins for its runs."""

        return self._save("fast", model)

    def set_role(self, role: HelperRole, model: str | None) -> HelperModels:
        """Give one job a model of its own; ``None`` puts it back on the fast model.

        Raises:
            InvalidRequestError: The role or the account is unknown.
        """

        return self._save(role, model)

    def _save(self, field: str, model: str | None) -> HelperModels:
        choice = None if model is None else model_choice(model)
        change: dict[str, Any] = (
            {"judges": {}, field: choice}
            if field in ("fast", *_OWN_FIELD)
            else {"judges": {field: choice}}
        )
        for tries_left in reversed(range(_SAVE_TRIES)):
            # The server refuses a change made from settings that are no longer current.
            revision = self._get("/v1/settings/fleet")["revision"]
            try:
                body = {**change, "revision": revision}
                return _helpers(self._send("PATCH", "/v1/settings/fleet", body))
            except ConflictError:
                if not tries_left:
                    raise
        raise AssertionError("unreachable: the last try returns or raises")


def _helpers(body: dict[str, Any]) -> HelperModels:
    roles = {**(body.get("judges") or {}), **{name: body.get(name) for name in _OWN_FIELD}}
    return HelperModels(
        fast=model_name(body.get("fast")),
        roles={name: model_name(choice) for name, choice in roles.items()},
    )


def model_choice(model: str) -> dict[str, str]:
    """``<account>/<model>`` as the server takes it.

    Raises:
        ValueError: It is not of that form.
    """

    account, _, model_id = model.partition("/")
    if not account or not model_id:
        raise ValueError(f"name a model as <account>/<model>, not {model!r}")
    return {"provider_id": account, "model_id": model_id}


def model_name(choice: dict[str, Any] | None) -> str | None:
    """The ``<account>/<model>`` of a choice the server gave."""

    return f"{choice['provider_id']}/{choice['model_id']}" if choice else None


__all__ = ["HelperModels", "HelperRole", "ModelAccount", "ModelInfo", "Models", "ProviderModels"]
