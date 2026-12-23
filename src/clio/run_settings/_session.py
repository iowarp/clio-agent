"""What the settings kept by the server for one session tree share.

Such a setting is sent in the ``settings`` block of the session's create request
(:func:`block`), and its module names the server's keys for it in ``SESSION_KEYS``, so an
existing session can change it (:func:`changes`, :func:`change`). The server answers for
the ones nobody gave (:func:`effective`, :func:`for_new_session`), and a person can change
them in the app while the script goes on, so what the session itself sets is read again
after each run (:func:`refresh`).
"""

from __future__ import annotations

from collections.abc import Mapping
from types import ModuleType
from typing import TYPE_CHECKING, Any

from clio.run_settings import Run, given, modules
from clio.settings import SettingValue
from clio_agent.client.model_check import check_model
from clio_agent.client.provider import Provider

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient


def block(settings: dict[str, Any]) -> dict[str, Any]:
    """The create request's field for ``settings``, by the server's own keys."""

    return {"settings": settings} if settings else {}


def kept_by_session() -> list[tuple[ModuleType, tuple[str, ...]]]:
    """Every module whose settings an existing session can change, with its server keys."""

    found = [(module, getattr(module, "SESSION_KEYS", ())) for module in modules()]
    return [(module, keys) for module, keys in found if keys]


def changes(settings: Mapping[str, SettingValue]) -> dict[str, Any]:
    """The body that gives a session exactly ``settings``.

    A setting given as ``None`` is cleared, and so is a key its new value no longer sets.
    """

    body: dict[str, Any] = {}
    for module, keys in kept_by_session():
        if values := given(module, settings):
            body |= dict.fromkeys(keys)
            body |= module.session_fields(values).get("settings", {})
    return body


def change(client: ClioClient, session_id: str, body: Mapping[str, Any]) -> None:
    """Send :func:`changes` to a session that exists.

    Raises:
        ConflictError: A turn is running, and one of the settings is read when a turn starts.
        InvalidRequestError: The server cannot use a value, or an operator locked it.
    """

    if body:
        client._request("PATCH", f"/v1/sessions/{session_id}/settings", json=dict(body))


def refresh(run: Run) -> dict[str, Any]:
    """Read the session's settings again; what the session itself sets, by server key."""

    assert run.session is not None
    answer = run.client._request("GET", f"/v1/sessions/{run.session.id}/settings").json()
    run.state["session_settings"] = answer["settings"]
    return dict(answer["own"])


def effective(run: Run, key: str) -> Any:
    """The value ``key`` had in the run's session at the last :func:`refresh`."""

    if "session_settings" not in run.state:
        refresh(run)
    return run.state["session_settings"][key]["value"]


def for_new_session(run: Run, key: str) -> Any:
    """The value ``key`` has in a session that does not set it. Read once for all settings."""

    if "new_session_settings" not in run.state:
        answer = run.client._request(
            "GET", "/v1/session-settings", params={"provider_id": run.model.provider_id}
        )
        run.state["new_session_settings"] = answer.json()["settings"]
    return run.state["new_session_settings"][key]["value"]


def helper_model(name: str, value: Any) -> Provider:
    """``value`` as a model for helper work: an account the server already has.

    Raises:
        TypeError: It is not a provider class.
        ValueError: It carries a key or an address, which only ``model`` can give a server.
    """

    if not isinstance(value, Provider):
        raise TypeError(
            f'{name} takes a provider class such as ClaudeCode("claude-haiku-5"); got {value!r}'
        )
    if value.api_key is not None or value.api_base is not None:
        raise ValueError(
            f"{name} cannot carry an api_key or api_base: they reach a server only with the "
            f"agent's model. Set {value.key_env} in the environment, or save the account in CLIO"
        )
    return value


def model_ref(model: Provider) -> str:
    """``provider/model``, as :class:`~clio_agent.client.model_check.ModelUse` writes it."""

    return f"{model.id}/{model.model}"


def model_wire(model: Provider) -> dict[str, str]:
    """``model`` as the server names one."""

    return {"provider_id": model.id, "model_id": model.model}


def shown(model: Any) -> str | None:
    """A model the server answered with, as :func:`model_ref` writes it."""

    return f"{model['provider_id']}/{model['model_id']}" if isinstance(model, dict) else model


def check_reachable(run: Run, model: Provider, setting: str) -> None:
    """Stop before the session when the server cannot reach ``model``.

    Raises:
        ModelNotReachable: As for the agent's own model.
    """

    if run.model.key is not None and run.model.provider_id == model.id:
        return  # on the key this run brings
    check_model(run.client, model, agent_name=f"{run.agent.__name__}'s {setting}")
