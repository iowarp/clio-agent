"""Run an agent: what ``Triage.run(...)`` and its siblings do.

Every function takes the agent instance first; :class:`clio.agent.Agent` forwards to them,
so a script writes ``Triage.run("...")``, ``Triage(max_turns=40).session()`` and so on. A
run goes through the same steps each time: resolve and check the settings, connect to the
server, send the agent, check the model, create the session, run, and complete the result.

This module holds that flow and the settings it is made of (``model``, ``workspace``,
``timeout``, ``on``, ``banner``). Every other setting is a module of
:mod:`clio.run_settings`, called at the steps it takes part in.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import os
import threading
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from clio import run_inputs, run_settings, setup_check, workspaces
from clio.banner import print_run, print_server
from clio.run_settings import Run
from clio.script_plugin import secrets_with_session, server_env
from clio.settings import SettingValue, check_settings, known_settings, resolve
from clio_agent.client.aio import AsyncRunSession, AsyncRunStream, _finish
from clio_agent.client.connection import ServerSetupError, SettingRefused
from clio_agent.client.deploy import Local, Remote, default_target, shared_client
from clio_agent.client.errors import NotFoundError
from clio_agent.client.launch import require
from clio_agent.client.model_check import ModelUse, check_model
from clio_agent.client.provider import Provider
from clio_agent.client.run_api import RunSession

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio_agent.client.client import ClioClient
    from clio_agent.client.control import RunHandle, RunStream
    from clio_agent.client.results import RunResult
    from clio_agent.client.types import Session
    from clio_agent.client.uploads import FileArg

logger = logging.getLogger("clio_agent.client")

#: The session's record of its settings and their sources (its metadata).
SETTINGS_RECORD = "script_settings"
#: What a session's ``run`` takes besides the settings that travel with each message.
_PER_RUN = frozenset({"model", "timeout"})


class SessionAttended(ServerSetupError):
    """The session was started in the app: a run in it would wait there for a person."""


# --------------------------------------------------------------------------- #
# what a script calls
# --------------------------------------------------------------------------- #


def run(
    agent: Agent,
    prompt: str,
    *,
    files: Sequence[FileArg] | None = None,
    images: Sequence[FileArg] | None = None,
    **settings: Any,
) -> RunResult:
    """Run ``agent`` on ``prompt`` in a new session, and wait for it to finish.

    Args:
        agent: The agent instance.
        prompt: What to do.
        files: Files the agent should have. One in the workspace is referenced; any other
            file on this machine is uploaded.
        images: Image files (or URLs) the model should see.
        **settings: Settings for this run (:data:`clio.settings.SETTINGS`).

    Returns:
        The result. A run that failed or was cancelled is one too: read its ``status``.

    Raises:
        TypeError: A setting is unknown, or its value is of the wrong kind.
        ValueError: A setting's value cannot be used.
        ServerSetupError: No server, no model, or an agent the server cannot run.
    """

    return stream(agent, prompt, files=files, images=images, **settings).finish()


def stream(
    agent: Agent,
    prompt: str,
    *,
    files: Sequence[FileArg] | None = None,
    images: Sequence[FileArg] | None = None,
    **settings: Any,
) -> RunStream:
    """:func:`run`, as an iterator of the run's typed events that ends with the result."""

    opened = _open(agent, settings, title=prompt)
    events = opened.stream(prompt, files=files, images=images)
    complete = events.on_result

    def last(result: RunResult) -> None:
        if complete is not None:
            complete(result)
        opened._end()  # the session was made for this one run

    events.on_result = last
    return events


def session(agent: Agent, *, id: str | None = None, **settings: Any) -> AgentSession:  # noqa: A002
    """A conversation across several runs of ``agent``.

    Args:
        agent: The agent instance.
        id: Continue this earlier session of a script. It keeps its agent, workspace,
            memory setting and limits.
        **settings: Settings for the session (:data:`clio.settings.SETTINGS`).

    Raises:
        ValueError: ``id`` with a setting an existing session cannot change.
        SessionAttended: ``id`` names a conversation started in the app.
    """

    return _open(agent, settings, session_id=id)


def close(agent: Agent) -> None:
    """Release what ``agent`` holds: its sessions, cancelling a run still in flight, and
    its scratch folder. The connection is shared, and closes when the script exits."""

    state = _state(agent)
    for opened in list(state.sessions):
        opened.close()
    state.scratch.close()


async def arun(agent: Agent, prompt: str, **kwargs: Any) -> RunResult:
    """:func:`run` for async code. Cancelling it cancels the run."""

    return await _finish(
        await asyncio.to_thread(functools.partial(stream, agent, prompt, **kwargs))
    )


def astream(agent: Agent, prompt: str, **kwargs: Any) -> AsyncRunStream:
    """:func:`stream` for async code: ``async for event in Triage.astream("...")``."""

    return AsyncRunStream(functools.partial(stream, agent, prompt, **kwargs))


async def asession(agent: Agent, **kwargs: Any) -> AsyncRunSession:
    """:func:`session` for async code: ``async with await Triage().asession() as chat``."""

    return AsyncRunSession(await asyncio.to_thread(functools.partial(session, agent, **kwargs)))


class AgentSession(RunSession):
    """One conversation of an agent, with the agent's settings.

    What the session was made with applies to each of its runs, so ``chat.run("...")``
    repeats nothing. ``settings`` holds every setting's value and source.
    """

    def __init__(
        self, setup: Run, session: Session, *, announces: bool, open_sessions: set[AgentSession]
    ) -> None:
        super().__init__(setup.client, session, setup.workspace_root, announces=announces)
        self._setup = setup
        self._server: dict[str, Any] = {}
        self._announces = announces
        #: The agent instance's sessions that have not ended; closing it closes them.
        self._open_sessions = open_sessions
        open_sessions.add(self)
        setup.session = self

    def _begin(self) -> AgentSession:
        """What the settings do once the session exists, and what the server gave it."""

        for module, act in run_settings.defining("on_session"):
            act(self._setup, run_settings.given(module, self._setup.settings))
        for _module, read in run_settings.defining("server_values"):
            self._server |= read(self._setup)
        return self

    @property
    def settings(self) -> dict[str, SettingValue]:
        """Every setting's value, and who gave it."""

        return self._shown(self._setup.settings)

    def run(
        self,
        prompt: str,
        *,
        files: Sequence[FileArg] | None = None,
        images: Sequence[FileArg] | None = None,
        **settings: Any,
    ) -> RunResult:
        """Run ``prompt`` in this session and return its result.

        ``settings`` may give this run its own ``model`` (the session's from then on),
        ``timeout`` and ``effort``; the others belong to the whole session.
        """

        return self.stream(prompt, files=files, images=images, **settings).finish()

    def stream(
        self,
        prompt: str,
        *,
        files: Sequence[FileArg] | None = None,
        images: Sequence[FileArg] | None = None,
        **settings: Any,
    ) -> RunStream:
        """:meth:`run`, as an iterator of the run's typed events that ends with the result."""

        chosen = self._for_run(settings)
        message: dict[str, Any] = {"fields": run_settings.fields("message_fields", chosen)}
        if settings.get("model") is not None:
            use = check_model(
                self.client,
                chosen["model"].value,
                agent_name=self._setup.agent.__name__,
                sends_key=True,
            )
            run_inputs.give(self.client, self.id, run_inputs.key_of(use))
            message["model"] = use.ref
            self._setup.model = use
            self._setup.settings["model"] = chosen["model"]
        timeout = chosen["timeout"].value if "timeout" in chosen else None
        return self._completing(chosen, self._stream(prompt, files, images, timeout, message))

    def start(
        self,
        prompt: str,
        *,
        files: Sequence[FileArg] | None = None,
        images: Sequence[FileArg] | None = None,
        **settings: Any,
    ) -> RunHandle:
        """Start ``prompt`` and return at once; ``result()`` on what it returns waits."""

        return self._start(self.stream(prompt, files=files, images=images, **settings))

    def retrying(self, *, timeout: float | None = None) -> RunStream:
        """:meth:`retry` as a stream of the turn's events, ending with its result."""

        chosen = self._for_run({} if timeout is None else {"timeout": timeout})
        limit = chosen["timeout"].value if "timeout" in chosen else None
        return self._completing(chosen, super().retrying(timeout=limit))

    def fork(self, title: str | None = None) -> AgentSession:
        """A new session that continues from here on its own, with the same settings."""

        branch = self.client.sessions.fork(self.id, title=title)
        settings = dict(self._setup.settings)
        settings["title"] = SettingValue(branch.title, "run" if title else "server")
        setup = dataclasses.replace(self._setup, settings=settings, session=None, state={})
        forked = AgentSession(
            setup, branch, announces=self._announces, open_sessions=self._open_sessions
        )
        return forked._begin()

    def close(self) -> None:
        """Let go of the session, cancelling a run that is still in flight."""

        try:
            super().close()
        finally:
            self._end()

    # -- pieces ---------------------------------------------------------------- #

    def _end(self) -> None:
        if self in self._open_sessions:
            self._open_sessions.discard(self)
            for _module, act in run_settings.defining("on_close"):
                act(self._setup)

    def _for_run(self, settings: Mapping[str, Any]) -> dict[str, SettingValue]:
        """The settings of one run: the session's, with those the call gives."""

        name = self._setup.agent.__name__
        check_settings(name, settings, call="run")
        per_run = _PER_RUN | run_settings.names("message_fields")
        for given in settings:
            if given not in per_run:
                raise TypeError(
                    f"{given} belongs to the whole session: give it to {name}.session({given}=...)"
                    f". A run in a session takes {', '.join(sorted(per_run))}."
                )
        own = {
            key: SettingValue(_check(key, value), "run")
            for key, value in settings.items()
            if value is not None or key != "model"
        }
        return {**self._setup.settings, **own}

    def _completing(self, chosen: dict[str, SettingValue], events: RunStream) -> RunStream:
        def complete(result: RunResult) -> None:
            result.settings = self._shown(chosen)
            for module, act in run_settings.defining("after_result"):
                act(self._setup, result, run_settings.given(module, chosen))

        events.on_result = complete
        return events

    def _shown(self, chosen: Mapping[str, SettingValue]) -> dict[str, SettingValue]:
        """``chosen`` as a person reads it, completed with what the server supplied."""

        rows = _readable(self._setup, chosen)
        for name, value in self._server.items():
            if name not in rows or (rows[name].value is None and value is not None):
                rows[name] = SettingValue(value, "server")
        return {name: rows[name] for name in known_settings() if name in rows}


# --------------------------------------------------------------------------- #
# the steps
# --------------------------------------------------------------------------- #


class _State:
    """What an agent instance holds between its runs."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.announced = False
        self.sessions: set[AgentSession] = set()
        self.scratch = workspaces.ScratchFolders()

    def first(self) -> bool:
        """Whether this is the instance's first run, which prints the banner."""

        with self.lock:
            first, self.announced = not self.announced, True
            return first


def _state(agent: Agent) -> _State:
    state = vars(agent).setdefault("_running_state", _State())
    assert isinstance(state, _State)
    return state


def _open(
    agent: Agent, settings: dict[str, Any], *, session_id: str | None = None, title: str = ""
) -> AgentSession:
    """The session of a run or conversation: every step up to the first message."""

    setup_check.stop_when_collecting(agent, settings)
    cls, state = type(agent), _state(agent)
    chosen = _checked(agent, settings)
    if session_id is not None:
        _refuse_fixed(session_id, [name for name in settings if settings[name] is not None])
    if title and "title" not in chosen:
        chosen["title"] = SettingValue(_check("title", title), "default")

    named = chosen["model"].value if "model" in chosen else None
    client = _connect_for(cls, chosen)
    banner = chosen["banner"].value if "banner" in chosen else True
    printing = banner and state.first()
    if printing:
        print_server(client)

    if session_id is not None:
        setup, opened, agent_ref = _continued(client, cls, session_id, chosen, named)
    else:
        agent_ref = _send(client, cls)
        model = setup_check.require(client, cls, chosen)
        with state.lock:  # one scratch folder, however many threads run at once
            workspace_id, folder = workspaces.place(chosen.get("workspace"), client, state.scratch)
        chosen["workspace"] = folder
        setup, opened = Run(cls, client, chosen, model, workspace_id, str(folder.value)), None
    for module, act in run_settings.defining("launched"):
        act(setup, run_settings.given(module, setup.settings))
    if printing:
        shown = _readable(setup, setup.settings)
        print_run(setup, agent_ref, shown["model"], shown["workspace"], earlier=opened)

    for module, act in run_settings.defining("before_session"):
        act(setup, run_settings.given(module, setup.settings))
    fields = run_settings.fields("session_fields", setup.settings)
    run_settings.merge(fields, {"metadata": {SETTINGS_RECORD: _record(setup)}}, "the script SDK")
    ref = setup.model.ref if named is not None else None
    configured = setup.settings["configure"].value if "configure" in setup.settings else None
    inputs = run_inputs.wire(cls, configured, setup.model)  # secrets: never in the record
    if opened is None:
        fields |= {"inputs": inputs} if inputs else {}
        opened = client._create_session(
            agent_ref, workspace_id=setup.workspace_id, model=ref, fields=fields
        )
    else:
        run_inputs.give(client, opened.id, inputs)
        opened = client.sessions.update(opened.id, model=ref, fields=fields)
    result = AgentSession(setup, opened, announces=banner, open_sessions=state.sessions)._begin()
    if session_id is not None:
        _say_what_stays(result, chosen)
    return result


def _checked(agent: Agent | type[Agent], settings: dict[str, Any]) -> dict[str, SettingValue]:
    """Every setting somebody gave, checked."""

    return {
        name: SettingValue(_check(name, row.value), row.source)
        for name, row in resolve(agent, settings).items()
    }


def connected(
    agent: Agent | type[Agent], settings: dict[str, Any]
) -> tuple[ClioClient, type[Agent], dict[str, SettingValue]]:
    """The server a run of ``agent`` would use, which has the agent, and the run's settings:
    every step before the check of what is missing (:mod:`clio.setup_check`)."""

    cls = agent if isinstance(agent, type) else type(agent)
    chosen = _checked(agent, settings)
    client = _connect_for(cls, chosen)
    _send(client, cls)
    return client, cls, chosen


def _connect_for(cls: type[Agent], chosen: Mapping[str, SettingValue]) -> ClioClient:
    named = chosen["model"].value if "model" in chosen else None
    env = {**(named.server_env() if named is not None else {}), **server_env(cls)}
    return _connect(cls.__name__, chosen, server_env=env)


def _send(client: ClioClient, cls: type[Agent]) -> str:
    """Send the agent; its reference on the server. Its secrets go with each session."""

    with secrets_with_session():
        return client._agent_ref(cls) or ""


def _connect(
    name: str, chosen: Mapping[str, SettingValue], *, server_env: Mapping[str, str] | None
) -> ClioClient:
    """The client for a run's server: one started with what the settings ask of it, or one
    that runs already and has it.

    Raises:
        SettingRefused: The server cannot be started with them, and has other values.
    """

    wanted: dict[str, Any] = {}
    asks: dict[str, str] = {}
    for module, launch in run_settings.defining("launch_settings"):
        values = run_settings.given(module, chosen)
        needs = launch(values)
        run_settings.merge(wanted, needs, module.__name__)
        asks |= dict.fromkeys(needs, ", ".join(f"{key}={v!r}" for key, v in values.items()))
    on = chosen["on"].value if "on" in chosen else default_target()
    if wanted and isinstance(on, Local):
        settings = dict(on.settings)
        run_settings.merge(settings, wanted, "on=Local(settings=...)")
        on = dataclasses.replace(on, settings=settings)
    try:
        client = shared_client(on, banner=False, server_env=server_env)  # printed by the caller
        if wanted and client.connection is not None and not isinstance(on, Local):
            require(client.connection, client._http, wanted)
    except SettingRefused as refused:
        raise refused.asked_by(name, asks) from None
    return client


def _continued(
    client: ClioClient,
    cls: type[Agent],
    session_id: str,
    chosen: dict[str, SettingValue],
    named: Provider | None,
) -> tuple[Run, Session, str]:
    """An earlier session, set up with those of ``chosen`` it can still take on."""

    existing = client.sessions.get(session_id)
    answering = chosen.get("attended")
    if answering is None or answering.value is None:  # nobody here answers the agent
        _refuse_attended(client, existing)
    own = None
    if named is None and existing.model.provider_id and existing.model.model_id:
        own = ModelUse(existing.model.provider_id, existing.model.model_id, "server")
    model = setup_check.require(client, cls, chosen, own)
    folder = client.workspaces.get(existing.workspace_id).root_path
    kept = run_settings.fixed()
    settings = {name: row for name, row in chosen.items() if name not in kept}
    settings["workspace"] = SettingValue(folder, "server")
    # The server's wire row names the agent it runs by its reference.
    agent_ref = str(getattr(existing.agent, "ref", "") or existing.agent.id)
    setup = Run(cls, client, settings, model, existing.workspace_id, folder)
    return setup, existing, agent_ref


def _say_what_stays(opened: AgentSession, chosen: Mapping[str, SettingValue]) -> None:
    """Warn of what the agent asks for and an earlier session cannot take on."""

    now = opened.settings
    wanted = _readable(opened._setup, chosen)
    differs = [
        name
        for name in sorted(run_settings.fixed())
        if name in chosen and name in now and now[name].value != wanted[name].value
    ]
    asked = chosen["workspace"].value if "workspace" in chosen else None
    if isinstance(asked, str | os.PathLike):
        same = os.path.abspath(os.path.expanduser(asked)) == os.path.abspath(
            str(now["workspace"].value)
        )
        differs += [] if same else ["workspace"]
    if differs:
        logger.warning(
            "session %s keeps its own %s, fixed when it was made, in place of what %s sets "
            "reason=session_settings_fixed",
            opened.id,
            " and ".join(differs),
            opened._setup.agent.__name__,
        )


def _refuse_attended(client: ClioClient, session: Session) -> None:
    """Refuse to continue a conversation in which the server asks a person.

    A script that answers the agent itself (``attended=``) is not sent here: see
    :func:`_continued`.

    A fork is what the conversation it came from is, so the root's flag decides, as on the
    server (``gact/unattended.py::is_unattended``). That is also why the message does not
    offer a fork: one of an attended conversation is attended too.
    """

    root, seen = session, {session.id}
    while root.parent_session_id and root.parent_session_id not in seen:
        seen.add(root.parent_session_id)
        try:
            root = client.sessions.get(root.parent_session_id)
        except NotFoundError:  # deleted: the server stops here too
            break
    if root.metadata.get("unattended"):
        return
    raise SessionAttended(
        f"Session {session.id} was started in the app, so a permission or a question in it "
        "waits for a person there, and a script's run would wait with it. Continue it in the "
        "app, or start a new session (without id=) and give it what it needs from this one."
    )


def _refuse_fixed(session_id: str, given: list[str]) -> None:
    fixed = [name for name in given if name in run_settings.fixed() or name == "workspace"]
    if fixed:
        raise ValueError(
            f"{', '.join(fixed)} can only be set when a session is made, and {session_id} "
            "exists. Leave it out, or start a new session (without id=)."
        )


def _check(name: str, value: Any) -> Any:
    """``value`` as the setting ``name`` uses it; ``None`` is passed through."""

    if value is None:
        return None
    if name == "model" and not isinstance(value, Provider):
        raise TypeError(
            f'model takes a provider class such as ClaudeCode("claude-sonnet-5-5"); got {value!r}.'
            ' From text, use Provider.parse("claude_code/claude-sonnet-5-5").'
        )
    if name == "on" and not isinstance(value, Local | Remote):
        raise TypeError(f"on takes Local(...) or Remote(...); got {value!r}")
    if name == "banner" and not isinstance(value, bool):
        raise TypeError(f"banner is True or False; got {value!r}")
    if name == "timeout":
        return run_settings.positive(name, value)
    if name == "workspace":
        return workspaces.check(value)
    for module, check in run_settings.defining("check"):
        if name in module.SETTINGS:
            return check(name, value)
    return value


def _readable(setup: Run, chosen: Mapping[str, SettingValue]) -> dict[str, SettingValue]:
    """The settings given, as shown to a person: names and paths in place of objects."""

    show = {
        name: function
        for module, function in run_settings.defining("show")
        for name in module.SETTINGS
    }
    rows = {"timeout": SettingValue(None, "default"), "banner": SettingValue(True, "default")}
    for name, row in chosen.items():
        value = show[name](name, row.value) if name in show and row.value is not None else row.value
        rows[name] = SettingValue(value, row.source)
    rows["model"] = SettingValue(
        setup.model.ref, chosen["model"].source if "model" in chosen else "server"
    )
    connection = setup.client.connection
    here = connection is None or connection.in_process
    rows["on"] = SettingValue(
        "in this process" if here else setup.client.options.base_url,
        chosen["on"].source if "on" in chosen else "default",
    )
    return rows


def _record(setup: Run) -> dict[str, Any]:
    """The settings as the session keeps them; its title and metadata are there already."""

    rows = _readable(setup, setup.settings)
    kept = {name: row for name, row in rows.items() if name not in ("title", "metadata")}
    plain = {name: {"value": row.value, "source": row.source} for name, row in kept.items()}
    return dict(json.loads(json.dumps(plain, default=str)))


__all__ = [
    "SETTINGS_RECORD",
    "AgentSession",
    "SessionAttended",
    "arun",
    "asession",
    "astream",
    "close",
    "run",
    "session",
    "stream",
]
