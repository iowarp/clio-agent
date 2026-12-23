"""What the settings kept by the server for one session tree share.

Such a setting is sent once, in the ``settings`` block of the session's create request
(:func:`block`), so it is ``FIXED``. The server answers for the ones nobody gave
(:func:`effective`, :func:`for_new_session`).
"""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run
from clio_agent.client.model_check import check_model
from clio_agent.client.provider import Provider


def block(settings: dict[str, Any]) -> dict[str, Any]:
    """The create request's field for ``settings``, by the server's own keys."""

    return {"settings": settings} if settings else {}


def effective(run: Run, key: str) -> Any:
    """The value ``key`` has in the run's session. Read once for all settings."""

    if "session_settings" not in run.state:
        assert run.session is not None
        answer = run.client._request("GET", f"/v1/sessions/{run.session.id}/settings")
        run.state["session_settings"] = answer.json()["settings"]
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
