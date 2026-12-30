"""Settings of one session tree: what ``POST /v1/sessions`` sends as ``settings``.

Most settings are one value per server process, because :func:`clio_agent.conf.resolve`
takes no session. A client may give some of them for one conversation instead::

    {"settings": {"tools.permissions": {"shell_bash": "deny"},
                  "fleet.fast": {"provider_id": "claude_code", "model_id": "claude-haiku-5"}}}

The block is checked (:func:`requested_settings`), kept on the ROOT session under
:data:`SESSION_SETTINGS_KEY` and applies to the whole tree. A reader of such a setting
asks :func:`resolve` (or :func:`session_value`, when it combines the session's value with
the server's itself). The order is: an operator's managed lock, the session tree, then the
server's own value.

:data:`ELIGIBLE` lists the keys a session may set. To add one, add a :class:`Setting` and
switch its reader to the lookup. A value is refused when it is sent, never dropped later.

``GET /v1/sessions/{sid}/settings`` reports every key's effective value and its source
(:mod:`clio_agent.gact.routes.session_settings`), and ``PATCH`` there changes them
(:mod:`clio_agent.gact.session_settings_change`).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent import conf
from clio_agent.gact import run_network, run_sandbox, unattended_trust
from clio_agent.hooks import _mode as hook_mode
from clio_agent.hooks import turn_start
from clio_agent.tools.tool_settings import (
    CALLERS,
    CALLERS_CODE,
    PERMISSIONS,
    RUN_CODE_TOOL,
    configured_callers,
    configured_permissions,
)

logger = logging.getLogger(__name__)

#: The root session's metadata key. Only the server writes it
#: (``gact/unattended.py::RESERVED_METADATA_KEYS``).
SESSION_SETTINGS_KEY = "session_settings"
#: In ``tools.permissions`` and ``tools.callers``: every tool the mapping does not name.
EVERY_OTHER_TOOL = "*"
#: In ``fleet.subagents``: the model the main agent runs on, whatever it is.
MAIN_MODEL = "main"

SETTING_UNKNOWN = "session_setting_unknown"
SETTING_INVALID = "session_setting_invalid"
SETTING_LOCKED = "session_setting_locked"
SETTING_NEEDS_PERSON = "session_setting_needs_person"
#: Typed reason: a reader ran with no session in context, so the server's value applied.
READ_WITHOUT_SESSION = "session_setting_read_without_session"

#: Every sampling value a session may set: its type, and the range it must be in.
_SAMPLING: dict[str, tuple[type, float | None, float | None]] = {
    "temperature": (float, 0, None),
    "top_p": (float, 0, 1),
    "top_k": (int, 0, None),
    "min_p": (float, 0, 1),
    "presence_penalty": (float, None, None),
    "frequency_penalty": (float, None, None),
    "repetition_penalty": (float, 0, None),
    "seed": (int, None, None),
    "max_tokens": (int, 1, None),
}


class SettingRefused(ValueError):
    """A session's ``settings`` block cannot be used; ``code`` says why."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


@dataclass(frozen=True)
class Setting:
    """One key a session may set.

    Attributes:
        key: Its dotted configuration key.
        check: ``(value, unattended)`` to the value to keep. Raises ``ValueError`` saying
            what the key takes, or a :class:`SettingRefused` with a reason of its own.
        server: ``(app, account)`` to the server's own value. ``account`` is the provider
            the conversation runs on (``""``: the server's active one).
        combine: ``(server's value, session's value)`` to the effective one, for a mapping
            whose entries apply one by one. Default: the session's value.
        lock_keys: The configuration keys a value sets, where they are not ``key`` alone:
            a managed lock on any of them refuses the value.
    """

    key: str
    check: Callable[[Any, bool], Any]
    server: Callable[[Any, str], Any]
    combine: Callable[[Any, Any], Any] = lambda _server, own: own
    lock_keys: Callable[[Any], tuple[str, ...]] | None = None

    def locked_by(self, value: Any) -> str:
        """The managed lock that forbids ``value``, or ``""``."""

        from clio_agent.policy.loader import locked_keys  # noqa: PLC0415

        locked = locked_keys()
        keys = (self.key, *(self.lock_keys(value) if self.lock_keys is not None else ()))
        return next((key for key in keys if key in locked), "")


# --------------------------------------------------------------------------- #
# what each key takes
# --------------------------------------------------------------------------- #


def _tool_mapping(value: Any, allowed: tuple[str, ...]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"takes an object of tool name to {', '.join(allowed)} or null")
    checked: dict[str, Any] = {}
    for name, entry in value.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("a tool name must be text")
        if entry is not None and entry not in allowed:
            raise ValueError(f"{name!r} takes {', '.join(allowed)} or null, not {entry!r}")
        checked[RUN_CODE_TOOL if name == "run_code" else name] = entry
    return checked


def _check_permissions(value: Any, unattended: bool) -> dict[str, Any]:
    checked = _tool_mapping(value, PERMISSIONS)
    asking = sorted(name for name, entry in checked.items() if entry == "ask")
    if unattended and asking:
        raise SettingRefused(
            SETTING_NEEDS_PERSON,
            f"tools.permissions asks a person about {', '.join(asking)}, and an unattended "
            "session has nobody to ask; use allow or deny",
            key="tools.permissions",
            tools=asking,
        )
    return checked


def _check_callers(value: Any, _unattended: bool) -> dict[str, Any]:
    checked = _tool_mapping(value, CALLERS)
    if checked.get(RUN_CODE_TOOL) == CALLERS_CODE:
        raise ValueError(f"{RUN_CODE_TOOL} runs the scripts, so only the model can call it")
    return checked


def _check_model(value: Any) -> dict[str, str]:
    fields = {"provider_id", "model_id"}
    if (
        not isinstance(value, Mapping)
        or set(value) != fields
        or not all(isinstance(value[name], str) and value[name].strip() for name in fields)
    ):
        raise ValueError('a model is {"provider_id": "...", "model_id": "..."}')
    from clio_agent.gact.fleet.entries import account_provider  # noqa: PLC0415

    if account_provider(value["provider_id"]) is None:
        raise ValueError(f"no provider or saved model server is called {value['provider_id']!r}")
    from clio_agent.policy.model_providers import require_provider  # noqa: PLC0415

    require_provider(value["provider_id"], at="session_settings")
    return {"provider_id": value["provider_id"], "model_id": value["model_id"]}


def _check_subagents(value: Any, _unattended: bool) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f'takes an object of subagent id to a model or "{MAIN_MODEL}"')
    checked: dict[str, Any] = {}
    for name, model in value.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("a subagent id must be text")
        checked[name] = MAIN_MODEL if model == MAIN_MODEL else _check_model(model)
    return checked


def _check_sampling(value: Any, _unattended: bool) -> dict[str, float | int]:
    if not isinstance(value, Mapping):
        raise ValueError(f"takes an object with any of {', '.join(_SAMPLING)}")
    checked: dict[str, float | int] = {}
    for name, given in value.items():
        if name not in _SAMPLING:
            raise ValueError(f"has no {name!r}; it takes {', '.join(_SAMPLING)}")
        if given is None:
            continue
        kind, low, high = _SAMPLING[name]
        whole = kind is int
        if isinstance(given, bool) or not isinstance(given, int if whole else int | float):
            raise ValueError(f"{name} is a {'whole ' if whole else ''}number, not {given!r}")
        # Written so that NaN, which compares false with everything, is refused too.
        if (low is not None and not given >= low) or (high is not None and not given <= high):
            span = f"from {low} to {high}" if high is not None else f"{low} or more"
            raise ValueError(f"{name} must be {span}, not {given!r}")
        checked[name] = given
    return checked


def _check_seconds(value: Any, _unattended: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not value >= 0:
        raise ValueError(f"takes seconds, or 0 for no limit, not {value!r}")
    return float(value)


# --------------------------------------------------------------------------- #
# the server's own values
# --------------------------------------------------------------------------- #


def _server_fast(app: Any, account: str) -> dict[str, str] | None:
    from clio_agent.gact.fleet.fast_model import server_fast_identity  # noqa: PLC0415

    try:
        found = server_fast_identity(app=app, account=account)
    except (ValueError, OSError) as exc:
        logger.warning("the server's fast model cannot be read: %s reason=fast_model_unread", exc)
        return None
    return {key: found[key] for key in ("provider_id", "model_id")} if found else None


def _server_sampling(app: Any, _account: str) -> dict[str, Any]:
    spec = getattr(getattr(app.state, "provider_profiles", None), "default", None)
    values = {name: getattr(spec, name, None) for name in _SAMPLING}
    return {name: value for name, value in values.items() if value is not None}


def _server_turn_timeout(app: Any, _account: str) -> float:
    from clio_agent.gact._params import _server_turn_timeout_s  # noqa: PLC0415

    return _server_turn_timeout_s(app)


def _over(server: Any, own: Any) -> dict[str, Any]:
    """The tools of the server's mapping as the session leaves them, and the session's own.

    ``*`` covers a tool only the server names; ``null`` leaves a tool to the server, and is
    shown only where ``*`` would cover it otherwise.
    """

    every = EVERY_OTHER_TOOL in own
    left = {name: entry for name, entry in server.items() if not every or name in own}
    named = {name: left.get(name) if entry is None else entry for name, entry in own.items()}
    return {name: v for name, v in {**left, **named}.items() if v is not None or every}


def _combine_permissions(server: Any, own: Any) -> dict[str, Any]:
    """:func:`_over`, where a tool the server denies stays denied."""

    denied = {name: entry for name, entry in server.items() if entry == "deny"}
    return {**_over(server, own), **denied}


#: Every key a session may set.
ELIGIBLE: dict[str, Setting] = {
    row.key: row
    for row in (
        Setting(
            "tools.permissions",
            _check_permissions,
            lambda _app, _account: configured_permissions(),
            _combine_permissions,
        ),
        Setting(
            "tools.callers",
            _check_callers,
            lambda _app, _account: configured_callers(),
            _over,
        ),
        Setting("fleet.fast", lambda value, _unattended: _check_model(value), _server_fast),
        Setting("fleet.subagents", _check_subagents, lambda _app, _account: {}),
        Setting(
            "sampling",
            _check_sampling,
            _server_sampling,
            lambda server, own: {**server, **own},
            lambda value: tuple(f"lm.{name}" for name in value),
        ),
        Setting("limits.turn_timeout_s", _check_seconds, _server_turn_timeout),
        Setting(
            run_sandbox.WRITE_KEY,
            run_sandbox.check_write,
            lambda _app, _account: [],
            # An operator who fixed which folders the file tools may use fixed these too.
            lock_keys=lambda _value: ("tools.file_policy.allowed_roots",),
        ),
        # ``None``: every variable but the credentials (runtime/command_environment.py).
        Setting(run_sandbox.ENV_KEY, run_sandbox.check_env, lambda _app, _account: None),
        # ``None``: the workspace's own network rules.
        Setting(run_network.NETWORK_KEY, run_network.check_network, lambda _app, _account: None),
        Setting(
            hook_mode.MODE_KEY,
            hook_mode.check_setting,
            lambda _app, _account: hook_mode.server_modes().to_json(),
            hook_mode.combined,
        ),
        Setting(
            turn_start.APPLY_KEY,
            turn_start.check_apply,
            lambda _app, _account: turn_start.server_apply(),
        ),
        Setting(
            unattended_trust.TRUST_KEY,
            unattended_trust.check_setting,
            lambda _app, _account: unattended_trust.server_setting().value,
        ),
    )
}


# --------------------------------------------------------------------------- #
# storing and reading
# --------------------------------------------------------------------------- #


def requested_settings(block: Mapping[str, Any] | None, *, unattended: bool) -> dict[str, Any]:
    """The ``settings`` block of a new session, checked; a ``null`` value sets nothing.

    Raises:
        SettingRefused: A key no session may set, a value the key does not take, a
            question in a session nobody watches, or a key an operator locked.
        ProviderNotAllowed: It names a model whose provider the policy does not allow.
    """

    checked: dict[str, Any] = {}
    if unknown := sorted(set(block or {}) - set(ELIGIBLE)):
        raise SettingRefused(
            SETTING_UNKNOWN,
            f"a session cannot set {', '.join(unknown)}; it can set {', '.join(ELIGIBLE)}",
            keys=unknown,
            eligible=list(ELIGIBLE),
        )
    for key, value in (block or {}).items():
        if value is None:
            continue
        setting = ELIGIBLE[key]
        try:
            checked[key] = setting.check(value, unattended)
        except SettingRefused:
            raise
        except ValueError as exc:
            raise SettingRefused(SETTING_INVALID, f"{key}: {exc}", key=key) from exc
        if locked := setting.locked_by(checked[key]):
            from clio_agent.policy.loader import lock_reason  # noqa: PLC0415

            raise SettingRefused(
                SETTING_LOCKED,
                f"a session cannot set {key}: {lock_reason(locked)}",
                key=key,
                locked_key=locked,
                lock_reason=lock_reason(locked),
            )
    return checked


_noted: set[str] = set()


def session_value(key: str, *, session_id: str = "", app: Any = None) -> Any | None:
    """What the session's tree sets for ``key``, or ``None`` when the server's value applies.

    Args:
        key: A key of :data:`ELIGIBLE`.
        session_id: The session to answer for. Default: the one in context. Read with
            neither, the server's value applies, and that is logged once for each key as
            ``session_setting_read_without_session``.
        app: The running application. Default: the one in context.
    """

    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.unattended import run_root  # noqa: PLC0415

    setting = ELIGIBLE[key]
    app = app if app is not None else context.active_app()
    session_id = session_id or context.active_session_id() or context.active_tool_session_id()
    if app is None or not session_id:
        if key not in _noted:
            _noted.add(key)
            logger.warning(
                "%s was read with no session: the server's value applies reason=%s",
                key,
                READ_WITHOUT_SESSION,
            )
        return None
    root = run_root(app, session_id)
    stored = ((root.metadata or {}) if root is not None else {}).get(SESSION_SETTINGS_KEY)
    value = stored.get(key) if isinstance(stored, Mapping) else None
    # A lock an operator set after the session was made wins from then on.
    return None if value is None or setting.locked_by(value) else value


def resolve[T](
    key: str,
    *,
    env: str,
    default: T,
    cast: Callable[[Any], T] | None = None,
    session_id: str = "",
    app: Any = None,
) -> T:
    """:func:`clio_agent.conf.resolve`, answered from the session's tree first."""

    own = session_value(key, session_id=session_id, app=app)
    if own is not None:
        return own
    return conf.resolve(key, env=env, default=default, cast=cast)


def tool_entry(key: str, name: str, *, session_id: str = "", app: Any = None) -> str:
    """What the session sets for tool ``name`` in ``key``, a mapping of tool names.

    ``""`` means the session leaves the tool to the server and its plugin: it does not
    name it and has no ``*``, or it names it with ``null``. ``*`` never covers
    ``submit``, which ends a turn with a typed answer, and never says who calls
    ``run_code``: a script cannot start itself.
    """

    own = session_value(key, session_id=session_id, app=app)
    if not own:
        return ""
    if name in own:
        return str(own[name] or "")
    if name == "submit" or (key == "tools.callers" and name in {RUN_CODE_TOOL, "run_code"}):
        return ""
    return str(own.get(EVERY_OTHER_TOOL) or "")


def covers_every_tool(*, session_id: str = "", app: Any = None) -> bool:
    """Whether the session says who may call every tool (``*``), not only some."""

    return any(
        EVERY_OTHER_TOOL in (session_value(key, session_id=session_id, app=app) or {})
        for key in ("tools.permissions", "tools.callers")
    )


def server_values(app: Any, *, account: str = "") -> dict[str, dict[str, Any]]:
    """``{key: {value, source}}``: what a session gets for the keys it does not set."""

    from clio_agent.policy.loader import lock_reason, locked_keys  # noqa: PLC0415

    rows: dict[str, dict[str, Any]] = {}
    for key, setting in ELIGIBLE.items():
        rows[key] = {"value": setting.server(app, account), "source": "server"}
        if key in locked_keys():
            rows[key] |= {"source": "managed", "reason": lock_reason(key)}
    return rows


def effective_settings(app: Any, session_id: str) -> dict[str, dict[str, Any]]:
    """``{key: {value, source}}`` for ``session_id``: ``session``, ``server`` or ``managed``."""

    session = app.state.sessions.get(session_id)
    account = str((getattr(session, "model", None) or {}).get("provider_id") or "")
    rows = server_values(app, account=account)
    for key, setting in ELIGIBLE.items():
        own = session_value(key, session_id=session_id, app=app)
        if own is not None:
            value = setting.combine(rows[key]["value"], own)
            rows[key] = {"value": value, "source": "session"}
    return rows


__all__ = [
    "ELIGIBLE",
    "EVERY_OTHER_TOOL",
    "MAIN_MODEL",
    "READ_WITHOUT_SESSION",
    "SESSION_SETTINGS_KEY",
    "SETTING_INVALID",
    "SETTING_LOCKED",
    "SETTING_NEEDS_PERSON",
    "SETTING_UNKNOWN",
    "Setting",
    "SettingRefused",
    "covers_every_tool",
    "effective_settings",
    "requested_settings",
    "resolve",
    "server_values",
    "session_value",
    "tool_entry",
]
