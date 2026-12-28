"""``client.peers``: the external agents of a server, and the work of their conversations.

A peer is an agent of its own that CLIO talks to, such as the coder. Each works in a
conversation; the coder's has a git worktree with a branch::

    ready = client.peers.availability("clio-coder")
    work = client.peers.diff(session_id)
    client.peers.land(session_id, strategy=LandStrategy.squash, message="Fix the parser")

An agent class that delegates to one lists it in ``peers``; ``ClioCoder.run(...)`` runs one
by itself.
"""

from __future__ import annotations

import builtins
import itertools
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Self

from pydantic import Field, model_validator

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, given, segment
from clio_agent.client.errors import NotFoundError
from clio_agent.client.names import named
from clio_agent.client.types import ErrorInfo, Session

_PAGE = 100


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


class Peer(Row):
    """An external agent the server has."""

    #: What the other methods take, such as ``clio-coder``.
    id: str
    title: str = ""
    description: str = ""
    #: ``acp`` or ``a2a``.
    protocol: str = ""
    #: The plugin that declares it.
    plugin_ref: str = ""
    #: ``worktree`` for one that works in a git worktree of its own.
    workspace_mode: str = ""
    #: The address of an ``a2a`` peer, as the operator set it.
    endpoint: str = ""
    #: What it says of itself (``a2a``), else ``None``.
    agent_card: dict[str, Any] | None = None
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
    ``session_id`` is a conversation of a peer: ``chat.id`` of ``ClioCoder(...).session()``,
    or a subagent's session.
    """

    def list(self) -> list[Peer]:
        """Every peer the installed plugins declare, each with its availability."""

        body = self._client._request("GET", "/v1/external-agents", timeout=LONG_REQUEST_S).json()
        return [Peer.model_validate(row) for row in body["agents"]]

    def get(self, peer: Any) -> Peer:
        """One peer.

        Raises:
            NotFoundError: No installed plugin declares it (``external_agent_not_found``).
        """

        rows = {row.id: row for row in self.list()}
        if (found := rows.get(_id(peer))) is not None:
            return found
        raise NotFoundError(
            404,
            ErrorInfo(
                error="external_agent_not_found",
                message=f"no installed plugin declares the peer {_id(peer)!r}. The server has: "
                f"{', '.join(rows) or 'none'}",
            ),
        )

    def availability(self, peer: Any) -> PeerAvailability:
        """Whether it can be started now. True or false itself, with the reason and a fix.

        Raises:
            NotFoundError: No installed plugin declares it.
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
    return str(getattr(peer, "id", peer))


def _of(session_id: str, what: str) -> str:
    return f"/v1/sessions/{segment(session_id)}/external-agent/{what}"


__all__ = [
    "LandOutcome",
    "LandStrategy",
    "Landing",
    "Peer",
    "PeerAvailability",
    "PeerCancel",
    "PeerCommit",
    "PeerDiff",
    "PeerFile",
    "PeerOption",
    "PeerSetting",
    "PeerSettings",
    "Peers",
]
