"""``attended``: the script answers the agent's questions and permission requests through
functions it supplies (:class:`~clio_agent.client.attended.Attended`), instead of nobody
being asked. ``approval``: what an attended run asks about."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run, choice
from clio.settings import SettingValue

SETTINGS = {
    "attended": "the functions that answer the agent (Attended)",
    "approval": "what an attended run asks about: ask, auto-edits or ai-review",
}
#: What an attended session asks about when nobody says: every call that is not a read.
DEFAULT_APPROVAL = "ask"
_ATTENDANT = "attendant"


def check(name: str, value: Any) -> Any:
    from clio_agent.client.attended import Attended  # noqa: PLC0415 - the client's code

    if name == "approval":
        return choice(name, value, (DEFAULT_APPROVAL, "auto-edits", "ai-review"))
    if not isinstance(value, Attended):
        raise TypeError(
            "attended takes the functions that answer the agent: "
            f"Attended(question=..., permission=...); got {value!r}"
        )
    return value


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    return {"unattended": False} if given.get("attended") is not None else {}


def before_session(run: Run, given: dict[str, Any]) -> None:
    if given.get("approval") is not None and given.get("attended") is None:
        raise ValueError(
            f"approval={given['approval']!r} needs attended=Attended(question=..., "
            "permission=...): an unattended run has nobody to ask, so its permissions are "
            "granted. Give the functions that answer, or leave approval out."
        )


def on_session(run: Run, given: dict[str, Any]) -> None:
    from clio_agent.client.attended import Attendant  # noqa: PLC0415 - the client's code

    if given.get("attended") is None:
        return
    assert run.session is not None
    session = run.session.session
    if session.metadata.get("unattended"):
        raise ValueError(
            f"session {session.id} was made unattended, for good: its permissions are granted "
            "and nobody is asked. Leave attended out, or start a new session (without id=)."
        )
    approval = given.get("approval") or DEFAULT_APPROVAL
    if getattr(session, "approval_mode", None) != approval:
        run.session.session = run.client.sessions.update(session.id, approval_mode=approval)
    run.state[_ATTENDANT] = Attendant(run.session, given["attended"])


def after_result(run: Run, result: Any, given: dict[str, Any]) -> None:
    if _ATTENDANT in run.state:
        run.state[_ATTENDANT].complete(result)


def on_close(run: Run) -> None:
    if _ATTENDANT in run.state:
        run.state[_ATTENDANT].close()


def server_values(run: Run) -> dict[str, Any]:
    assert run.session is not None
    return {"approval": getattr(run.session.session, "approval_mode", None)}


def show(name: str, value: Any) -> str:
    return str(value)


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    attended = settings.get("attended")
    if attended is None or attended.value is None:
        return []
    approval = settings.get("approval")
    mode = approval.value if approval is not None else None
    return [("approval", f"{mode or DEFAULT_APPROVAL}, answered by this script", attended.source)]
