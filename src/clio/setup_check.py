"""What a script needs on this machine before it can run: keys, sign-ins, inputs, data.

A run never stops to ask a person. Before its session is made, :func:`check` collects
everything that is missing and the run fails with :class:`SetupRequired`, which lists all of
it. A person then gives it once, in a terminal::

    clio-agent setup triage.py

A program with an interface of its own calls the same steps: :func:`check` returns the list
and :func:`setup` asks for each item, in the terminal or through ``on_prompt``. Keys and
secrets are saved in the vault of the CLIO server the script runs on.
"""

from __future__ import annotations

import getpass
import os
import re
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from clio import run_inputs
from clio.data import SIGN_INS, DataSource
from clio.external import AcpExternalAgent, ExternalAgent, is_clio_coder
from clio.script_secrets import secret_uses
from clio.secret import Secret
from clio_agent.client.connection import MissingModel, ServerSetupError
from clio_agent.client.errors import ClioAPIError
from clio_agent.client.model_check import ModelUse, NotSignedIn, check_model
from clio_agent.client.provider import Provider

if TYPE_CHECKING:
    from clio.agent import Agent
    from clio.settings import SettingValue
    from clio_agent.client.api.auth import SignIn
    from clio_agent.client.client import ClioClient

#: Seconds between two looks at a sign-in a person finishes on another device.
_POLL_S = 3.0
#: Seconds a sign-in may take before setup goes on without it.
_SIGN_IN_S = 900.0


class MissingKind(StrEnum):
    """What a script lacks something for."""

    model = "model"
    plugin = "plugin"
    #: An ``McpServer`` of the script.
    server = "server"
    #: A peer the script defines.
    peer = "peer"
    data = "data"


@dataclass(frozen=True)
class Missing:
    """One thing a script lacks.

    Attributes:
        kind: What it belongs to.
        name: Which one.
        lacks: What it lacks.
        fix: How to give it, where ``clio-agent setup`` cannot ask for it.
        secret: What is asked for is hidden while it is typed.
        variable: The environment variable that can give it.
    """

    kind: MissingKind
    name: str
    lacks: str
    fix: str = ""
    secret: bool = True
    variable: str = ""
    #: What :func:`setup` calls with the client and the answer to save it.
    _save: Callable[[ClioClient, str], str] | None = field(default=None, repr=False, compare=False)
    #: The subject of a sign-in, where a person signs in.
    _subject: str = field(default="", repr=False, compare=False)

    def __str__(self) -> str:
        noun = {MissingKind.server: "MCP server", MissingKind.data: "data source"}.get(
            self.kind, self.kind
        )
        return f"{noun} {self.name}: {self.lacks}" + (f". {self.fix}" if self.fix else "")


@dataclass(frozen=True)
class Question:
    """What :func:`setup` asks ``on_prompt`` for.

    Attributes:
        item: What it is for.
        text: What to say to the person.
        secret: Hide what they type.
        url: The page to open, for a sign-in.
        code: The code to type there, for a sign-in on another device. The answer is then
            not used: the sign-in is watched.
    """

    item: Missing
    text: str
    secret: bool = True
    url: str = ""
    code: str = ""


class SetupRequired(ServerSetupError):
    """The script cannot run on this machine yet. ``missing`` is everything it lacks."""

    def __init__(self, missing: Iterable[Missing], *, name: str = "") -> None:
        self.missing = list(missing)
        script = _script()
        fix = f"clio-agent setup {script or '<your script>'}"
        lines = "\n".join(f"  - {item}" for item in self.missing)
        super().__init__(
            f"{script or name or 'This script'} cannot run on this machine yet:\n{lines}\n"
            f"Run: {fix}     (or give what is missing in the script)"
        )


class MissingSetting(SetupRequired):
    """Only inputs of the agent's plugins are missing."""


def _script() -> str:
    path = sys.argv[0] if sys.argv else ""
    return Path(path).name if path.endswith(".py") else ""


# --------------------------------------------------------------------------- #
# looking
# --------------------------------------------------------------------------- #


def require(
    client: ClioClient,
    cls: type[Agent],
    settings: Mapping[str, SettingValue],
    model: ModelUse | None = None,
) -> ModelUse:
    """The model of a run of ``cls``, once everything the run needs is there.

    ``model`` is the one an earlier session has, when the script names no other.

    Raises:
        SetupRequired: With all that is missing (:class:`MissingSetting` when that is only
            plugin inputs).
        MissingModel: Nobody names a model.
        ModelNotReachable: The model cannot be used for another reason.
    """

    model, missing = look(client, cls, settings, model)
    if missing:
        only_inputs = all(item.kind is MissingKind.plugin and not item._subject for item in missing)
        raise (MissingSetting if only_inputs else SetupRequired)(missing, name=cls.__name__)
    assert model is not None
    return model


def look(
    client: ClioClient,
    cls: type[Agent],
    settings: Mapping[str, SettingValue],
    model: ModelUse | None = None,
) -> tuple[ModelUse | None, list[Missing]]:
    """The model a run would use (``None`` when it cannot), and everything it lacks."""

    def value(name: str) -> Any:
        return settings[name].value if name in settings else None

    missing = [
        *_plugins(client, run_inputs.plugin_inputs(cls, value("configure"))),
        *_servers(cls),
        *_sources(client, value("data") or []),
    ]
    if model is not None:
        return model, missing
    named: Provider | None = value("model")

    if named is None and issubclass(cls, ExternalAgent) and not cls.model_proxy:
        direct = (
            issubclass(cls, AcpExternalAgent)
            and cls.protocol == "acp"
            and is_clio_coder(
                id=cls.id,
                profile=cls.profile,
                command=cls.command,
                args=cls.args,
                launcher=cls.launcher,
                workspace_mode=cls.workspace_mode,
            )
        )
        if not direct:
            return ModelUse("", "", "server"), missing
    try:
        return check_model(client, named, agent_name=cls.__name__, sends_key=True), missing
    except NotSignedIn as exc:
        return None, [_model(client, exc), *missing]
    except MissingModel:
        if not missing:
            raise
        return None, [
            Missing(
                MissingKind.model,
                cls.__name__,
                "no model is named, and the server has none",
                _NO_MODEL,
            ),
            *missing,
        ]


_NO_MODEL = 'Name one on the class: model = ClaudeCode("claude-sonnet-5-5")'


def _model(client: ClioClient, absent: NotSignedIn) -> Missing:
    provider = absent.provider
    name = f"{provider.id}/{provider.model}"
    subject = _subject(client, "model", provider.id)
    if not absent.needs_key:
        return Missing(MissingKind.model, name, absent.lacks, secret=False, _subject=subject)

    def save(client: ClioClient, answer: str) -> str:
        done = client.auth.complete(subject, api_key=Secret(answer))
        return "" if done.is_authenticated else done.error_message or f"it is {done.state}"

    given = provider.api_key
    variable = (given.variable if isinstance(given, Secret) else "") or provider.key_env
    return Missing(
        MissingKind.model, name, absent.lacks, variable=variable, _save=save if subject else None
    )


def _subject(client: ClioClient, domain: Literal["model", "storage"], provider_id: str) -> str:
    rows = client.auth.list(domain)
    return next((row.subject_id for row in rows if row.provider_id == provider_id), "")


def _plugins(client: ClioClient, inputs: run_inputs.PluginInputs) -> list[Missing]:
    if not inputs:
        return []
    names: dict[str, dict[str, list[str]]] = {}
    variables: dict[tuple[str, str], str] = {}
    for plugin, values in inputs.items():
        unread = [k for k, v in values.items() if isinstance(v, Secret) and not v.available]
        names[plugin] = {"given": [k for k in values if k not in unread], "unread": unread}
        variables |= {(plugin, key): values[key].variable for key in unread}
    try:
        answer = client._request("POST", "/v1/session-inputs/missing", json={"plugins": names})
    except ClioAPIError as exc:
        if str(exc.error).startswith("session_input"):
            raise ServerSetupError(exc.info.message) from exc
        raise
    return [
        _input(
            row,
            variables.get((row["plugin"], row["key"]), ""),
            _connection_subject(client, row.get("connection") or ""),
        )
        for row in answer.json()["missing"]
    ]


def _connection_subject(client: ClioClient, connection: str) -> str:
    if not connection:
        return ""
    return _subject(client, "storage", connection) or _subject(client, "model", connection)


def _input(row: Mapping[str, str], variable: str, subject: str = "") -> Missing:
    plugin, key, kind, connector = row["plugin"], row["key"], row["kind"], row["connector"]
    call = plugin.replace("-", "_").replace(".", "_")
    if kind == "needs_secret":

        def keep(client: ClioClient, answer: str) -> str:
            path = f"/v1/plugins/{row['marketplace']}/{plugin}/sign-ins/{key}"
            client._request("PUT", path, json={"secret": answer})
            return ""

        variable = re.sub(r"\W", "_", f"{plugin}_{key}").upper()
        return Missing(
            MissingKind.plugin, plugin, f"needs its {row['label']}", variable=variable, _save=keep
        )
    if kind.startswith("needs_sign_in"):
        again = " again" if kind == "needs_sign_in_again" else ""
        return Missing(
            MissingKind.plugin,
            plugin,
            f"needs a {row['label']} sign-in{again}",
            secret=False,
            _subject=subject,
        )
    if kind == "sign-in":
        fix = f"Turn {connector} on and sign in to it once in CLIO, under Extensions"
        return Missing(
            MissingKind.plugin,
            plugin,
            "needs a sign-in",
            fix,
            secret=False,
            _subject=f"mcp:{connector}",
        )
    secret = kind == "secret"
    what = "a secret" if secret else {"address": "an address"}.get(kind, "a value")
    lacks = f"needs {key!r} ({what})" + (f"; {variable} is not set" if variable else "")
    if kind == "variable":
        return Missing(
            MissingKind.plugin, plugin, lacks, f'Give it: {call}({key}=Secret.env("..."))'
        )

    def save(client: ClioClient, answer: str) -> str:
        client.connectors.set(connector, **{key: Secret(answer) if secret else answer})
        return ""

    default = re.sub(r"\W", "_", f"{plugin}_{key}").upper()
    return Missing(
        MissingKind.plugin, plugin, lacks, secret=secret, variable=variable or default, _save=save
    )


def _unread(kind: MissingKind, name: str, what: str, secret: Secret) -> Missing:
    """An item for a secret of the script itself that cannot be read."""

    if secret.saved_as:

        def save(_client: ClioClient, answer: str) -> str:
            secret.save(answer)
            return ""

        lacks = f"needs {what}: no secret is saved as {secret.saved_as!r}"
        variable = re.sub(r"\W", "_", secret.saved_as).upper()
        return Missing(kind, name, lacks, variable=variable, _save=save)
    where = f"Set {secret.variable}" if secret.variable else f"{secret!r} must be a file with it"
    return Missing(
        kind,
        name,
        f"needs {what}, which {secret!r} does not have",
        f"{where}, or save it once with Secret.vault(...)",
        variable=secret.variable,
    )


def _servers(cls: type[Agent]) -> list[Missing]:

    return [
        _unread(
            MissingKind.peer if use.kind == "peer" else MissingKind.server,
            use.name,
            use.key,
            use.secret,
        )
        for use in secret_uses(cls)
        if not use.secret.available
    ]


def _sources(client: ClioClient, sources: Iterable[DataSource]) -> list[Missing]:

    missing: list[Missing] = []
    accounts: dict[str, SignIn] | None = None
    for source in sources:
        for key, secret in source.credentials.items():
            if not secret.available:
                missing.append(_unread(MissingKind.data, str(source), key, secret))
        if source.provider not in SIGN_INS:
            continue
        if accounts is None:
            accounts = {row.provider_id: row for row in client.auth.list("storage")}
        account = accounts.get(source.provider)
        if account is None or not account.is_authenticated:
            where = source.configuration.get("collection_id") or source.root
            missing.append(
                Missing(
                    MissingKind.data,
                    f"{source.provider} {where}",
                    f"needs a {SIGN_INS[source.provider]} sign-in",
                    secret=False,
                    _subject=account.subject_id if account is not None else "",
                )
            )
    return missing


# --------------------------------------------------------------------------- #
# importing a script to see what it needs
# --------------------------------------------------------------------------- #


class ScriptRan(BaseException):
    """A script being imported for its agents started a run, which stops the import.

    Not an ``Exception``, so that the script's own handlers do not go on past it.
    """

    def __init__(self, agent: Agent, settings: dict[str, Any]) -> None:
        super().__init__(type(agent).__name__)
        self.agent, self.settings = agent, settings


_collecting = False


@contextmanager
def collecting() -> Iterator[None]:
    """Stop at the first run instead of making it (:class:`ScriptRan`)."""

    global _collecting  # noqa: PLW0603 - for this process, which only looks at a script
    before, _collecting = _collecting, True
    try:
        yield
    finally:
        _collecting = before


def stop_when_collecting(agent: Agent, settings: dict[str, Any]) -> None:
    """What every run does first."""

    if _collecting:
        raise ScriptRan(agent, settings)


# --------------------------------------------------------------------------- #
# what a script or a host program calls
# --------------------------------------------------------------------------- #


def check(agent: type[Agent] | Agent, **settings: Any) -> list[Missing]:
    """What ``agent`` lacks to run on this machine; empty when it can.

    Connects to the server the agent runs on, and starts it when it is a local one. No
    session is made and no model is called.

    Args:
        agent: An agent class or instance.
        **settings: As for ``run``.

    Raises:
        ServerSetupError: The agent cannot run for a reason setup does not fix.
    """

    return _looked(agent, settings)[1]


def _looked(
    agent: type[Agent] | Agent, settings: dict[str, Any]
) -> tuple[ClioClient, list[Missing]]:
    from clio import running  # noqa: PLC0415 - it imports this module

    client, cls, chosen = running.connected(agent, settings)
    return client, look(client, cls, chosen)[1]


def setup(
    agent: type[Agent] | Agent,
    *,
    on_prompt: Callable[[Question], str | Secret | None] | None = None,
    **settings: Any,
) -> list[Missing]:
    """Ask for everything ``agent`` lacks, save it, and return what is still missing.

    Args:
        agent: An agent class or instance.
        on_prompt: Called with each :class:`Question`; returns the answer, or ``None`` to
            skip it. Without it the questions are asked in the terminal.
        **settings: As for ``run``.

    Raises:
        SetupRequired: There is no terminal to ask in, and no ``on_prompt``.
    """

    client, missing = _looked(agent, settings)
    if not missing:
        return []
    ask = on_prompt
    if ask is None:
        if not (sys.stdin is not None and sys.stdin.isatty()):
            cls = agent if isinstance(agent, type) else type(agent)
            raise SetupRequired(missing, name=cls.__name__)
        ask = ask_in_terminal
    for item in missing:
        give(client, item, ask, say=_say)
    return check(agent, **settings)


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def ask_in_terminal(question: Question) -> str | None:
    """Ask a person at this terminal; ``None`` when they enter nothing."""

    if question.url:
        _say(f"  Open {question.url}")
    if question.code:
        _say(f"  and enter the code {question.code}")
        return ""
    if question.secret:
        return getpass.getpass(f"{question.text} (hidden): ").strip() or None
    print(f"{question.text}: ", end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip() or None


def from_environment(question: Question) -> str | None:
    """The answer from the environment variable that names it, for a machine nobody is at."""

    return os.environ.get(question.item.variable, "") or None if question.item.variable else None


def give(
    client: ClioClient,
    item: Missing,
    ask: Callable[[Question], str | Secret | None],
    *,
    say: Callable[[str], None],
) -> bool:
    """Ask for ``item`` and save the answer on ``client``'s server; whether that worked."""

    label = f"{item.name}: {item.lacks.partition(';')[0]}"
    try:
        if item._subject and item._save is None:
            problem = _sign_in(client, item, ask)
        elif item._save is None:
            problem = item.fix or "it cannot be given here"
        else:
            answer = ask(Question(item, label, secret=item.secret))
            if isinstance(answer, Secret):
                answer = answer.reveal()
            problem = item._save(client, answer) if answer else "nothing was given"
    except ClioAPIError as exc:
        problem = exc.info.message
    say(f"  {item.kind} {item.name}: " + (f"not set up. {problem}" if problem else "saved"))
    return not problem


def _sign_in(
    client: ClioClient, item: Missing, ask: Callable[[Question], str | Secret | None]
) -> str:
    """Take a person through a sign-in; why it did not work, or ``""``."""

    try:
        row = client.auth.start(item._subject)
    except ClioAPIError as exc:
        return f"{exc.info.message.rstrip('.')}. {item.fix}".strip()
    flow = row.pending_flow
    if row.is_authenticated:
        return ""
    if flow is None or not (flow.authorization_url or flow.verification_url or flow.user_code):
        what = row.error_message or (flow.instructions if flow is not None else "")
        return what or item.fix or f"{row.display_name} has no sign-in that works from a terminal"
    if flow.user_code:
        url = flow.verification_url or flow.authorization_url
        ask(Question(item, f"Sign in to {row.display_name}", False, url, flow.user_code))
        return _watch(client, item._subject)
    text = "Paste the code it shows, or the address the browser ends at"
    answer = ask(Question(item, text, False, flow.authorization_url))
    if not answer:
        return "it was not finished. A browser has to open the page once; run setup again"
    pasted = answer.reveal() if isinstance(answer, Secret) else answer
    done = client.auth.complete(item._subject, flow_id=flow.flow_id, paste=pasted)
    return "" if done.is_authenticated else done.error_message or f"it is {done.state}"


def _watch(client: ClioClient, subject: str) -> str:
    deadline = time.monotonic() + _SIGN_IN_S
    while time.monotonic() < deadline:
        row = client.auth.get(subject)
        if row.is_authenticated:
            return ""
        if row.state in ("failed", "signed_out", "expired"):
            return row.error_message or f"it is {row.state}"
        time.sleep(_POLL_S)
    return "nobody finished it in time"


__all__ = [
    "Missing",
    "MissingSetting",
    "Question",
    "ScriptRan",
    "SetupRequired",
    "ask_in_terminal",
    "check",
    "collecting",
    "from_environment",
    "give",
    "look",
    "require",
    "setup",
    "stop_when_collecting",
]
