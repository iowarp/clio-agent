"""The sandbox of one run: more folders it may write, and the variables its commands see.

Two session settings (:mod:`clio_agent.gact.session_settings`), kept with the session tree:

``sandbox.write``
    Folders its shell commands, ``run_code`` scripts and file tools may write besides the
    workspace. They join the conversation's permitted folders, which the OS fence and the
    file tools both read (:mod:`clio_agent.tools.file_policy`). MCP servers are shared by
    every conversation of a workspace, so their territory stays the workspace's.
``sandbox.env``
    The environment variables its commands and scripts see, besides
    :data:`clio_agent.runtime.command_environment.BASELINE`.

Its network is :mod:`clio_agent.gact.run_network`. Whether there is a fence at all is
decided when the server starts (``sandbox.enabled``).

A folder an operator or the person keeps from agents is refused when the session is made:
CLIO's own folders, a path a Block read rule or a connected source protects, and one a
person's rule denies. A rule added later takes the folder away from then on.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from clio_agent.runtime import trace

WRITE_KEY = "sandbox.write"
ENV_KEY = "sandbox.env"
#: Typed reason: a rule made after the session denies one of its folders.
FOLDER_DENIED = "sandbox_write_denied_by_rule"


def _clio_folders() -> tuple[Path, ...]:
    """Where CLIO keeps its settings, credentials, records and servers."""

    from clio_agent import paths  # noqa: PLC0415

    roots = (paths.user_config_dir(), paths.user_data_dir(), paths.user_cache_dir())
    return tuple(root.resolve(strict=False) for root in roots)


def _writable(raw: Any) -> str:
    """One folder of ``sandbox.write``, resolved and created.

    Raises:
        ValueError: It is no folder on this machine, or one CLIO keeps from agents.
    """

    from clio_agent.platform_paths import path_is_within  # noqa: PLC0415
    from clio_agent.runtime.storage_access import check_storage_access  # noqa: PLC0415

    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"a folder is a path, not {raw!r}")
    try:
        path = Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{raw} names a home folder this machine does not have") from exc
    if not path.is_absolute():
        raise ValueError(f"{raw} is relative; give the folder's full path, or one from ~")
    folder = path.resolve(strict=False)
    for own in _clio_folders():
        if path_is_within(own, folder) or path_is_within(folder, own):
            raise ValueError(
                f"{raw} holds or is inside {own}, where CLIO keeps its own settings and "
                "credentials; name a folder of its own"
            )
    try:
        check_storage_access(folder, write=True)
    except PermissionError as exc:
        raise ValueError(f"{raw} is protected: {exc}") from exc
    if folder.exists() and not folder.is_dir():
        raise ValueError(f"{raw} is a file, not a folder")
    try:
        # A fence rules only on folders that exist when the command starts.
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ValueError(f"{raw} does not exist and cannot be created: {exc}") from exc
    return str(folder)


def _listed(value: Any, what: str) -> Sequence[Any]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ValueError(f"takes a list of {what}, not {value!r}")
    return value


def check_write(value: Any, _unattended: bool) -> list[str]:
    """``value`` as the folders to keep (:func:`_writable`)."""

    return list(dict.fromkeys(_writable(raw) for raw in _listed(value, "folders")))


def check_env(value: Any, _unattended: bool) -> list[str]:
    """``value`` as the variables' names to keep."""

    from clio_agent.runtime.command_environment import check_name  # noqa: PLC0415

    return list(dict.fromkeys(check_name(name) for name in _listed(value, "variable names")))


def denied_folder(
    app: Any, folders: Sequence[str], *, workspace_id: str, session_id: str = ""
) -> str:
    """The first of ``folders`` a person's rule denies agents, or ``""``."""

    from clio_agent.gact.runtime.grant_resolver import resolve  # noqa: PLC0415

    policies = getattr(app.state, "permission_policies", None) or []
    for folder in folders:
        action = resolve(
            "fs_root",
            folder,
            policies=policies,
            session_id=session_id,
            workspace_id=workspace_id,
            path=folder,
        )
        if action == "deny":
            return folder
    return ""


#: What the call running here was submitted with (:func:`snapshot`). A command and a script
#: run on a worker of their own, away from the application.
_SUBMITTED: ContextVar[Mapping[str, Any] | None] = ContextVar("clio_run_sandbox", default=None)


def snapshot(app: Any, session_id: str) -> dict[str, Any]:
    """What a command or script of ``session_id`` is submitted with: its folders and variables."""

    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415

    folders = _write_folders(app, session_id)
    listed = session_value(ENV_KEY, session_id=session_id, app=app)
    return {
        **({WRITE_KEY: [str(folder) for folder in folders]} if folders else {}),
        **({ENV_KEY: listed} if listed is not None else {}),
    }


@contextmanager
def submitted(confinement: Mapping[str, Any]) -> Iterator[None]:
    """Hold the block to what its call was submitted with."""

    token = _SUBMITTED.set(confinement)
    try:
        yield
    finally:
        _SUBMITTED.reset(token)


def _conversation() -> tuple[Any, str]:
    """The application and the session in context; ``(None, "")`` outside any."""

    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    session_id = context.active_session_id() or context.active_tool_session_id()
    return (app, session_id) if app is not None and session_id else (None, "")


def write_folders() -> tuple[Path, ...]:
    """The folders the conversation in context may write besides its workspace's."""

    if (held := _SUBMITTED.get()) is not None:
        return tuple(Path(folder) for folder in held.get(WRITE_KEY) or ())
    app, session_id = _conversation()
    return _write_folders(app, session_id) if app is not None else ()


def _write_folders(app: Any, session_id: str) -> tuple[Path, ...]:
    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415

    folders = session_value(WRITE_KEY, session_id=session_id, app=app)
    if not folders:
        return ()
    session = app.state.sessions.get(session_id)
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    kept = []
    for folder in folders:
        if denied_folder(app, [folder], workspace_id=workspace_id, session_id=session_id):
            trace.event("SANDBOX", "%s session=%s folder=%s", FOLDER_DENIED, session_id, folder)
        else:
            kept.append(Path(folder))
    return tuple(kept)


def environment_list() -> list[str] | None:
    """The variables the conversation in context lists; ``None`` when it lists none."""

    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415

    if (held := _SUBMITTED.get()) is not None:
        return held.get(ENV_KEY)
    app, session_id = _conversation()
    return None if app is None else session_value(ENV_KEY, session_id=session_id, app=app)


__all__ = [
    "ENV_KEY",
    "FOLDER_DENIED",
    "WRITE_KEY",
    "check_env",
    "check_write",
    "denied_folder",
    "environment_list",
    "snapshot",
    "submitted",
    "write_folders",
]
