"""``client.peers``: the external agents of a server, and the work of their conversations.

A peer is an agent of its own that CLIO talks to, such as the coder. Each works in a
conversation; the coder's has a git worktree with a branch::

    ready = client.peers.availability("clio-coder")
    work = client.peers.diff(session_id)
    client.peers.land(session_id, strategy=LandStrategy.squash, message="Fix the parser")

An agent class that delegates to one lists it in ``peers``; ``ClioCoder.run(...)`` runs one
by itself. A script needs nothing here to use a peer of its own: it defines a class. To add
one for everybody who uses the server, as the app's settings do::

    card = client.peers.check("https://weather.example.org", token=Secret.env("STATION_TOKEN"))
    print(card.name, card.description, [skill.name for skill in card.skills], card.usable)
    client.peers.add("station", card="https://weather.example.org",
                     token=Secret.env("STATION_TOKEN"), required_skills=["forecast"])
"""

from __future__ import annotations

import builtins
import itertools
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Self

from pydantic import ConfigDict, Field, model_validator

from clio_agent.client.api._base import (
    LONG_REQUEST_S,
    Namespace,
    Row,
    given,
    segment,
)
from clio_agent.client.errors import ConflictError, NotFoundError
from clio_agent.client.names import ServerWord, named
from clio_agent.client.secret import Secret
from clio_agent.client.types import ErrorInfo, Session

if TYPE_CHECKING:
    from clio.external import PeerWorkspace

_PAGE = 100


class PeerSource(ServerWord):
    """Where a peer comes from."""

    #: An installed plugin declares it.
    plugin = "plugin"
    #: A person added it, in the app or with :meth:`Peers.add`.
    person = "person"
    #: A script defines it, for its own runs.
    script = "script"


class PeerTextSource(ServerWord):
    """Who says the title or description of a peer that a person added."""

    #: The person who added it.
    person = "person"
    #: The agent's own card.
    card = "card"


class LandStrategy(StrEnum):
    """How a peer's branch is put on another one."""

    #: One new commit with the whole change.
    squash = "squash"
    #: Move the target to the branch's last commit; nothing when it has other commits.
    ff_only = "ff_only"
    #: Move the target where that is possible, else make a merge commit.
    auto = "auto"


class LandOutcome(StrEnum):
    """What landing a branch did."""

    squashed = "squashed"
    fast_forward = "fast_forward"
    merged = "merged"
    #: Nothing: the target has every commit of the branch.
    up_to_date = "up_to_date"
    #: Nothing: the two changed the same lines.
    conflicts = "conflicts"
    #: Nothing: the target has commits the branch lacks.
    not_fast_forward = "not_fast_forward"

    @classmethod
    def _missing_(cls, value: object) -> LandOutcome:
        # A newer server may know an outcome this client does not: it is kept as it came.
        member = str.__new__(cls, str(value))
        member._name_ = str(value)
        member._value_ = str(value)
        return member


class PeerAvailability(Row):
    """Whether the server can start a peer now, and what to do when it can not."""

    available: bool = False
    #: Why not, as a code, such as ``fx_binary_missing``.
    reason: str = ""
    message: str = ""
    fix: str = ""
    #: Where it runs, such as ``local``.
    route: str = ""
    details: dict[str, Any] = Field(default_factory=dict)

    def __bool__(self) -> bool:
        return self.available


class _CardRow(Row):
    """A row of an agent card. It is what the agent said when it was read, so it is frozen."""

    model_config = ConfigDict(frozen=True)


class PeerProvider(_CardRow):
    """Who runs an agent, as its card says."""

    organization: str = ""
    url: str = ""


class PeerSkill(_CardRow):
    """A skill an agent's card lists."""

    #: What ``required_skills`` takes.
    id: str
    name: str = ""
    description: str = ""
    tags: list[str] = Field(default_factory=list)
    #: Requests it is good for, in the agent's words.
    examples: list[str] = Field(default_factory=list)
    input_modes: list[str] = Field(default_factory=list)
    output_modes: list[str] = Field(default_factory=list)


class PeerInterface(_CardRow):
    """An address an agent answers at."""

    #: ``JSONRPC``, ``HTTP+JSON`` or ``GRPC``.
    binding: str = ""
    #: The version of the A2A protocol spoken there.
    version: str = ""
    url: str = ""
    #: Whether CLIO can call it.
    usable: bool = True


class PeerCapabilities(_CardRow):
    """What an agent can do of the protocol's optional parts."""

    streaming: bool = False
    push_notifications: bool = False
    extended_card: bool = False


class PeerAuth(_CardRow):
    """What an agent needs to be called."""

    required: bool = False
    #: Such as ``bearer``, ``basic``, ``api_key``, ``oauth2``, ``openid`` or ``mtls``.
    schemes: list[str] = Field(default_factory=list)
    #: Whether CLIO can give what is required.
    supported: bool = True
    token_given: bool = False


class PeerProblem(_CardRow):
    """Why CLIO cannot call an agent, and what to do about it."""

    #: Such as ``a2a_token_required`` or ``a2a_binding_unsupported``.
    code: str
    message: str = ""


class StoredPeerCard(_CardRow):
    """What an agent said of itself when a peer was added, or last refreshed."""

    name: str = ""
    description: str = ""
    version: str = ""
    provider: PeerProvider | None = None
    skills: list[PeerSkill] = Field(default_factory=list)
    #: When it was read, in ISO 8601; empty for a card that is not stored.
    fetched_at: str = ""


class PeerCard(StoredPeerCard):
    """An agent's card, read now (:meth:`Peers.check`), and whether CLIO can call the agent.

    True or false itself, as ``usable`` is. Its texts are the agent's, not CLIO's.
    """

    #: Where it was found.
    card_url: str = ""
    documentation_url: str = ""
    icon_url: str = ""
    #: What CLIO would call; ``None`` when it can call nothing the card offers.
    protocol: PeerInterface | None = None
    interfaces: list[PeerInterface] = Field(default_factory=list)
    capabilities: PeerCapabilities = Field(default_factory=PeerCapabilities)
    input_modes: list[str] = Field(default_factory=list)
    output_modes: list[str] = Field(default_factory=list)
    auth: PeerAuth = Field(default_factory=PeerAuth)
    #: Whether the card carries signatures. CLIO does not verify them.
    signed: bool = False
    usable: bool = False
    #: Why it is not usable.
    problems: list[PeerProblem] = Field(default_factory=list)

    def __bool__(self) -> bool:
        return self.usable


class Peer(Row):
    """An external agent the server has."""

    #: What the other methods take, such as ``clio-coder``, while no other peer has it.
    id: str
    #: Its id with the plugin it is of, such as ``clio-coder@coding@clio``. No other peer has it.
    key: str = ""
    title: str = ""
    description: str = ""
    #: ``acp`` or ``a2a``.
    protocol: str = ""
    #: The plugin that declares it.
    plugin_ref: str = ""
    source: PeerSource = PeerSource.plugin
    #: The agent whose script defines it, such as ``script/desk``; else empty.
    agent: str = ""
    #: What :meth:`Peers.change` takes for it.
    editable: list[str] = Field(default_factory=list)
    #: Whether :meth:`Peers.remove` takes it.
    removable: bool = False
    #: Whether a token is saved for it. No answer has the token.
    token_set: bool = False
    #: The skills an ``a2a`` peer's card must list.
    required_skills: list[str] = Field(default_factory=list)
    #: The program of an ``acp`` peer that a person or a script defines.
    command: str = ""
    args: list[str] = Field(default_factory=list)
    #: The names of the variables of CLIO's environment that program is given.
    env: list[str] = Field(default_factory=list)
    #: ``worktree`` for one that works in a git worktree of its own.
    workspace_mode: str = ""
    #: The address of an ``a2a`` peer.
    endpoint: str = ""
    #: What its card said when it was added (one a person added), or says now (a plugin's
    #: that answers); else ``None``.
    agent_card: StoredPeerCard | None = None
    #: Who says ``title`` and ``description`` of an ``a2a`` peer a person added.
    title_source: PeerTextSource | None = None
    description_source: PeerTextSource | None = None
    #: Its card says something else by now. ``change(peer, refresh_card=True)`` takes that.
    card_changed: bool = False
    #: The ``id`` an agent delegates to it by, with a description; ``None`` for none.
    subagent: dict[str, Any] | None = None
    availability: PeerAvailability = Field(default_factory=PeerAvailability)


class PeerOption(Row):
    """One value a setting takes."""

    value: str
    name: str = ""
    description: str = ""
    #: The heading it is listed under, if any.
    group: str = ""


class PeerSetting(Row):
    """A setting the peer itself has, such as its thinking level."""

    id: str
    name: str = ""
    description: str = ""
    #: ``select`` or ``boolean``.
    type: str = ""
    current_value: str | bool = ""
    #: What a ``select`` takes.
    options: list[PeerOption] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _one_list_of_options(cls, data: Any) -> Any:
        if not (isinstance(data, Mapping) and data.get("grouped")):
            return data
        rows = [
            {**option, "group": group.get("name") or group.get("group") or ""}
            for group in data.get("groups") or []
            for option in group.get("options") or []
        ]
        return {**data, "options": rows}


class PeerSettings(Row):
    """The settings of the peer in one conversation."""

    agent_id: str = ""
    session_id: str = ""
    protocol: str = ""
    settings: list[PeerSetting] = Field(default_factory=list)
    #: Whether :meth:`Peers.set` can change them now.
    editable: bool = False

    def __getitem__(self, setting_id: str) -> PeerSetting:
        for setting in self.settings:
            if setting.id == setting_id:
                return setting
        has = ", ".join(setting.id for setting in self.settings) or "none"
        raise KeyError(f"the peer has no setting {setting_id!r}; it has: {has}")


class PeerFile(Row):
    """A file the peer changed."""

    path: str
    #: git's letter for what happened: ``A``, ``M``, ``D``, ``R``, or ``??`` for a new file
    #: git does not know yet.
    status: str = ""
    insertions: int = 0
    deletions: int = 0


class PeerDiff(Row):
    """What the peer changed since its conversation began."""

    branch: str = ""
    #: The branch it began from, where :meth:`Peers.land` puts the change.
    base_branch: str = ""
    head_commit: str = ""
    #: The worktree, a path on the server.
    worktree_path: str = ""
    #: Some of the change is not committed. :meth:`Peers.land` refuses until it is.
    dirty: bool = False
    #: The change as a unified diff, and whether it was cut short.
    patch: str = ""
    truncated: bool = False
    files: list[PeerFile] = Field(default_factory=list)


class PeerCommit(Row):
    """A commit of the branch."""

    sha: str
    subject: str = ""


class Landing(Row):
    """What :meth:`Peers.land` did. Nothing changed unless ``landed`` is true."""

    landed: bool = False
    outcome: LandOutcome = LandOutcome.up_to_date
    source_branch: str = ""
    target_branch: str = ""
    #: The commit the target was at, and is at now.
    base_before: str = ""
    base_after: str = ""
    commits: list[PeerCommit] = Field(default_factory=list)
    #: The files both changed, when ``outcome`` is ``conflicts``, and what git said.
    conflicts: list[str] = Field(default_factory=list)
    messages: list[str] = Field(default_factory=list)
    #: The checkout of the target that has the change now, a path on the server.
    updated_checkout: str = ""


class PeerCancel(Row):
    """Whether the peer was stopped."""

    cancelled: bool = False
    #: Why not, as a code, such as ``no_active_turn``.
    reason: str = ""
    message: str = ""
    #: Tasks of an ``a2a`` peer whose end is not known; ``cancel(..., task=...)`` stops one.
    task_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _say_why(self) -> Self:
        if not self.cancelled and not self.message:
            self.message = f"nothing was cancelled: {self.reason or 'no reason given'}"
        return self


class Peers(Namespace):
    """The external agents of the server.

    ``peer`` is an id (``"clio-coder"``), a :class:`Peer`, or a peer class (``ClioCoder``).
    Two plugins may have a peer with one id. That id alone is then refused
    (``peer_ambiguous``): give the :class:`Peer`, or its ``key``.
    ``session_id`` is a conversation of a peer: ``chat.id`` of ``ClioCoder(...).session()``,
    or a subagent's session.
    """

    def list(self) -> list[Peer]:
        """Every peer, each with its availability: what installed plugins declare, what a
        person added, and what the scripts that ran here define."""

        body = self._client._request("GET", "/v1/external-agents", timeout=LONG_REQUEST_S).json()
        return [Peer.model_validate(row) for row in body["agents"]]

    def get(self, peer: Any) -> Peer:
        """One peer. For a class that a script defines, the script's.

        Raises:
            NotFoundError: The server has none (``external_agent_not_found``).
            ConflictError: Several plugins have a peer with this id (``peer_ambiguous``).
        """

        from clio.external import defined_by_script  # noqa: PLC0415 - it imports this package

        own = isinstance(peer, type) and defined_by_script(peer)
        rows = self.list()
        name = _id(peer)
        named_so = [row for row in rows if row.key == name] or [
            row for row in rows if name in (row.id, row.key.rpartition("@")[0])
        ]
        if found := [row for row in named_so if (row.source == PeerSource.script) is own]:
            if len(found) > 1 and not own:
                keys = ", ".join(row.key for row in found)
                raise ConflictError(
                    409,
                    ErrorInfo(
                        error="peer_ambiguous",
                        message=f"several peers are called {name!r}. Name one with its plugin: "
                        f"{keys}",
                    ),
                )
            return found[0]
        if named_so and not own:
            return named_so[0]
        raise NotFoundError(
            404,
            ErrorInfo(
                error="external_agent_not_found",
                message=f"the server has no peer {_id(peer)!r}. It has: "
                f"{', '.join(dict.fromkeys(row.id for row in rows)) or 'none'}",
            ),
        )

    def check(self, peer: Any, *, token: Secret | None = None) -> PeerCard:
        """Read the card of an agent at an address (A2A), without adding it.

        Args:
            peer: The address of its card, or of the server that has one. Or a peer of the
                server's (its id, its :class:`Peer` or its class), read with its saved token; or a
                script's own class, read with its ``auth``.
            token: The bearer token it takes, with an address.

        Raises:
            ClioAPIError: No card could be read, and ``.error`` says why: ``peer_invalid``,
                ``a2a_card_unavailable``, ``a2a_card_invalid`` or ``a2a_token_refused``. A card
                of an agent CLIO cannot call is an answer, with its ``problems``.
        """

        from clio.external import A2aExternalAgent, defined_by_script  # noqa: PLC0415 - cycle

        body: dict[str, Any]
        if isinstance(peer, str) and "://" in peer:
            body = {"card": peer}
        elif isinstance(peer, type) and defined_by_script(peer):
            if not issubclass(peer, A2aExternalAgent):
                raise TypeError(f"{peer.__name__} is a program: only an A2A peer has a card")
            body, token = {"card": peer.card}, token or peer.auth
        else:
            body = {"id": _id(peer)}
            if token is not None:
                raise TypeError("a peer the server has is read with its saved token")
        if token is not None and not isinstance(token, Secret):
            raise TypeError("token takes a Secret, such as Secret.env('STATION_TOKEN')")
        sent = self._send(
            "POST", "/v1/external-agents/card", given(**body, token=token), timeout=LONG_REQUEST_S
        )
        return PeerCard.model_validate(sent)

    def add(
        self,
        id: str,
        *,
        card: str | None = None,
        token: Secret | None = None,
        required_skills: Sequence[str] = (),
        command: str | None = None,
        args: Sequence[str] = (),
        env: Sequence[str] = (),
        workspace_mode: PeerWorkspace | None = None,
        title: str = "",
        description: str = "",
    ) -> Peer:
        """Add a peer to the server, for every conversation on it.

        Give ``card`` for an agent at an address (A2A), or ``command`` for a program on the
        machine CLIO runs on (ACP), which CLIO starts inside its write fence.

        Args:
            id: Its id, and the name agents delegate to it by.
            card: The address of its agent card, or of the server that has one.
            token: The bearer token it takes. The server keeps it in its vault.
            required_skills: Skills its agent card must list.
            command: The program.
            args: The program's arguments.
            env: The names of variables of CLIO's environment it is given. It gets the basic
                ones (``PATH``, your folders, language, temp, proxy) and no other.
            workspace_mode: Where the program works. Default: ``PeerWorkspace.cwd``.
            title: What people see. Default: the name on its card, or for a program the id.
            description: What it does. An agent decides by this whether to use it. Default:
                what its card says, with its skills.

        Raises:
            ClioAPIError: Its card could not be read and no ``title`` was given
                (``a2a_card_unavailable`` and the others of :meth:`check`).
            TypeError: Neither or both of ``card`` and ``command``, or a field of the other.
            ConflictError: The id is taken (``peer_id_taken``).
            InvalidRequestError: A value cannot be used, such as an address (``error`` says
                which).
        """

        if (card is None) is (command is None):
            raise TypeError(
                "peers.add takes card= for an agent at an address, or command= for a program"
            )
        a2a = card is not None
        stray = (args or env or workspace_mode is not None) if a2a else (token or required_skills)
        if stray:
            raise TypeError(
                "args, env and workspace_mode are for a program (command=), and token and "
                "required_skills for an agent at an address (card=)"
            )
        body = {
            "id": id,
            "protocol": "a2a" if a2a else "acp",
            **_fields(
                card=card,
                token=token,
                required_skills=list(required_skills) or None,
                command=command,
                args=list(args) or None,
                env=list(env) or None,
                workspace_mode=workspace_mode,
                title=title or None,
                description=description or None,
            ),
        }
        sent = self._send("POST", "/v1/external-agents", body, timeout=LONG_REQUEST_S)
        return Peer.model_validate(sent["agent"])

    def change(
        self,
        peer: Any,
        *,
        card: str | None = None,
        token: Secret | None = None,
        remove_token: bool = False,
        required_skills: Sequence[str] | None = None,
        command: str | None = None,
        args: Sequence[str] | None = None,
        env: Sequence[str] | None = None,
        workspace_mode: PeerWorkspace | None = None,
        title: str | None = None,
        description: str | None = None,
        refresh_card: bool = False,
    ) -> Peer:
        """Change what is given of a peer, and leave the rest.

        All of a peer a person added can change. Of one a plugin declares, only the ``card``
        and ``token`` of an ``a2a`` peer can: where it is, and how CLIO signs in to it.

        Args:
            peer: The peer.
            card: See :meth:`add`. On another server than before, a saved token must be given
                again. ``""`` unsets the address of a plugin's peer, and its token.
            token: See :meth:`add`.
            remove_token: Forget the saved token.
            required_skills: See :meth:`add`.
            command: See :meth:`add`.
            args: See :meth:`add`.
            env: See :meth:`add`.
            workspace_mode: See :meth:`add`.
            title: See :meth:`add`. ``""`` goes back to the default.
            description: See :meth:`add`. ``""`` goes back to the default.
            refresh_card: Take what its card says now. Until then the peer keeps what the card
                said when it was added.

        Raises:
            NotFoundError: The server has none.
            InvalidRequestError: It cannot be changed so (``peer_field_not_editable``), or a
                value cannot be used.
        """

        if token is not None and remove_token:
            raise TypeError("peers.change takes token= or remove_token=True, not both")
        body = _fields(
            card=card,
            token=token,
            required_skills=None if required_skills is None else list(required_skills),
            command=command,
            args=None if args is None else list(args),
            env=None if env is None else list(env),
            workspace_mode=workspace_mode,
            title=title,
            description=description,
        )
        if remove_token:
            body["token"] = None
        if refresh_card:
            body["refresh_card"] = True
        path = f"/v1/external-agents/{segment(_id(peer))}"
        sent = self._send("PATCH", path, body, timeout=LONG_REQUEST_S)
        return Peer.model_validate(sent["agent"])

    def remove(self, peer: Any) -> None:
        """Remove a peer a person added, with its token. Its conversations stay.

        Raises:
            NotFoundError: The server has none.
            ConflictError: A plugin declares it (``peer_not_removable``).
        """

        self._send("DELETE", f"/v1/external-agents/{segment(_id(peer))}")

    def availability(self, peer: Any) -> PeerAvailability:
        """Whether it can be started now. True or false itself, with the reason and a fix.

        Raises:
            NotFoundError: The server has none.
        """

        path = f"/v1/external-agents/{segment(_id(peer))}/availability"
        body = self._client._request("GET", path, timeout=LONG_REQUEST_S).json()
        return PeerAvailability.model_validate(body["availability"])

    def sessions(
        self, peer: Any, *, workspace: str | None = None, limit: int | None = None
    ) -> builtins.list[Session]:
        """Its conversations, the latest first.

        Args:
            peer: The peer.
            workspace: Only this workspace's, by id.
            limit: At most this many.
        """

        rows = self._pages(
            f"/v1/external-agents/{segment(_id(peer))}/sessions",
            "sessions",
            answer="next_cursor",
            ask="cursor",
            workspace_id=workspace,
            limit=_PAGE if limit is None else max(1, min(limit, _PAGE)),
        )
        return [Session.model_validate(row) for row in itertools.islice(rows, limit)]

    def settings(self, session_id: str) -> PeerSettings:
        """The peer's own settings in a conversation.

        They are the peer's to say: none before its first run there, unless :meth:`set`
        started it. One that had some and stopped is started again to be asked.
        """

        response = self._client._request("GET", _of(session_id, "settings"), timeout=LONG_REQUEST_S)
        return PeerSettings.model_validate(response.json())

    def set(self, session_id: str, setting: str, value: str | bool) -> PeerSettings:
        """Change one of the peer's own settings, and return them all.

        Args:
            session_id: The conversation.
            setting: The setting's ``id``.
            value: The ``value`` of one of its options, or a boolean.

        Raises:
            InvalidRequestError: It has no such setting, or it does not take this value.
        """

        body = {"setting_id": setting, "value": value}
        path = _of(session_id, "settings")
        return PeerSettings.model_validate(self._send("POST", path, body, timeout=LONG_REQUEST_S))

    def diff(self, session_id: str) -> PeerDiff:
        """What the peer changed in its worktree: the files and the patch.

        Raises:
            UnsupportedError: The peer has no worktree (``workspace_ops_unsupported``).
        """

        response = self._client._request("GET", _of(session_id, "diff"), timeout=LONG_REQUEST_S)
        return PeerDiff.model_validate(response.json())

    def land(
        self,
        session_id: str,
        *,
        strategy: LandStrategy = LandStrategy.squash,
        message: str | None = None,
        target: str | None = None,
    ) -> Landing:
        """Put the committed work of the peer's branch on another branch.

        The answer's ``landed`` says whether it did: a conflict, or nothing to land, is an
        ``outcome`` and leaves the target as it was.

        Args:
            session_id: The conversation whose branch it is.
            strategy: How (:class:`LandStrategy`).
            message: The message of the commit ``squash`` or a merge makes; without it, the
                conversation's title.
            target: The branch to put it on; without it, the one the conversation began from.

        Raises:
            ClioAPIError: The server refuses, and ``.error`` says why: ``session_busy`` while
                the peer works, ``uncommitted_changes`` in its worktree,
                ``base_checkout_dirty`` when the target's own checkout has some,
                ``unknown_base_branch``.
        """

        body = given(
            strategy=named("strategy", strategy, LandStrategy), message=message, base_branch=target
        )
        path = _of(session_id, "land")
        return Landing.model_validate(self._send("POST", path, body, timeout=LONG_REQUEST_S))

    def cancel(self, session_id: str, *, task: str | None = None) -> PeerCancel:
        """Stop what the peer is doing now.

        Nothing to stop is an answer with ``cancelled`` false and a ``reason``, no error.

        Args:
            session_id: The conversation.
            task: One task of an ``a2a`` peer whose end is not known, from ``.task_ids``.
        """

        return PeerCancel.model_validate(
            self._send(
                "POST",
                _of(session_id, "cancel"),
                params=given(uncertain_task_id=task),
                timeout=LONG_REQUEST_S,
            )
        )


def _id(peer: Any) -> str:
    """The name the server is asked by: of a listed peer, the one no other has."""

    if isinstance(peer, type):
        from clio.peer import name_of  # noqa: PLC0415 - it imports this package

        return name_of(peer)
    return str(getattr(peer, "key", "") or getattr(peer, "id", peer))


def _fields(**values: Any) -> dict[str, Any]:
    """The fields of a peer that are given, checked."""

    from clio.external import PeerWorkspace  # noqa: PLC0415 - it imports this package

    if (token := values["token"]) is not None and not isinstance(token, Secret):
        raise TypeError("token takes a Secret, such as Secret.env('STATION_TOKEN')")
    if (mode := values["workspace_mode"]) is not None:
        named("workspace_mode", mode, PeerWorkspace)
    return given(**values)


def _of(session_id: str, what: str) -> str:
    return f"/v1/sessions/{segment(session_id)}/external-agent/{what}"


__all__ = [
    "LandOutcome",
    "LandStrategy",
    "Landing",
    "Peer",
    "PeerAuth",
    "PeerAvailability",
    "PeerCancel",
    "PeerCapabilities",
    "PeerCard",
    "PeerCommit",
    "PeerDiff",
    "PeerFile",
    "PeerInterface",
    "PeerOption",
    "PeerProblem",
    "PeerProvider",
    "PeerSetting",
    "PeerSettings",
    "PeerSkill",
    "PeerSource",
    "PeerTextSource",
    "Peers",
    "StoredPeerCard",
]
