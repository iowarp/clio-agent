"""Single-source ``memory.changed`` lifecycle events for memory store mutations."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.arc.memory_document import Fact, MemoryDocument

if TYPE_CHECKING:
    from clio_agent.gact.memory.proposals import Proposal
    from clio_agent.gact.memory.scope import RecordName
    from clio_agent.gact.memory.service import Author

MEMORY_CHANGED_EVENT = "memory.changed"
NON_SESSION_SENTINELS = frozenset({"", "memory_page"})

MemoryChangeAction = Literal[
    "created",
    "updated",
    "refined",
    "merged",
    "forgotten",
    "proposed",
]
MemoryChangeOrigin = Literal[
    "tool_call",
    "post_turn",
    "curator",
    "user_edit",
    "restore",
    "import",
]


@dataclass(frozen=True)
class MemoryChange:
    """Normalized record of one committed memory store or proposal mutation."""

    event_id: str
    action: MemoryChangeAction
    name: str
    origin: MemoryChangeOrigin
    session_id: str = ""
    description: str = ""
    fact_id: str = ""
    fact_text: str = ""
    proposal_id: str = ""
    document_removed: bool = False

    def to_payload(self) -> dict[str, Any]:
        """Wire payload for ``memory.changed`` in the GACT v3 event envelope."""
        payload: dict[str, Any] = {
            "event_id": self.event_id,
            "action": self.action,
            "origin": self.origin,
        }
        if self.session_id:
            payload["session_id"] = self.session_id
        if self.name or self.action != "proposed":
            payload["name"] = self.name
        if self.description:
            payload["description"] = self.description
        if self.fact_id:
            payload["fact_id"] = self.fact_id
        if self.fact_text:
            payload["fact_text"] = self.fact_text
        if self.proposal_id:
            payload["proposal_id"] = self.proposal_id
        if self.document_removed:
            payload["document_removed"] = True
        return payload


MemoryChangeSink = Callable[[MemoryChange], None]


def new_memory_event_id() -> str:
    """Return a unique opaque identifier for one ``memory.changed`` event."""
    return f"mev_{uuid.uuid4().hex[:16]}"


def _session_from_proposal_origin(raw_origin: str) -> str:
    if raw_origin.startswith("session:"):
        sid = raw_origin.removeprefix("session:").strip()
        if sid not in NON_SESSION_SENTINELS:
            return sid
    return ""


def _session_from_author(author: Author, origin: MemoryChangeOrigin) -> str:
    if origin not in ("tool_call", "post_turn", "curator"):
        return ""
    raw = author.session.strip()
    if origin == "curator":
        return _session_from_proposal_origin(raw)
    return "" if raw in NON_SESSION_SENTINELS else raw


def resolve_origin_and_session(
    author: Author,
    *,
    proposal: Proposal | None = None,
    decided_by: str = "",
    origin_override: MemoryChangeOrigin | None = None,
) -> tuple[MemoryChangeOrigin, str]:
    """Classify the wire ``origin`` and causing ``session_id`` (empty if non-session)."""
    if origin_override is not None:
        return origin_override, _session_from_author(author, origin_override)
    if proposal is not None:
        if decided_by and decided_by != "auto_accept":
            return "user_edit", ""
        if proposal.origin.startswith("import:"):
            return "import", ""
        return "curator", _session_from_proposal_origin(proposal.origin)
    if author.kind == "proposal":
        if author.session.startswith("import:"):
            return "import", ""
        return "curator", _session_from_proposal_origin(author.session)
    origin: MemoryChangeOrigin = author.kind
    return origin, _session_from_author(author, origin)


def _changed_fact(prior_live: tuple[Fact, ...], next_live: tuple[Fact, ...]) -> Fact | None:
    prior_by_id = {fact.id: fact for fact in prior_live}
    next_by_id = {fact.id: fact for fact in next_live}
    for fact in next_live:
        if fact.id not in prior_by_id:
            return fact
    for fact in next_live:
        previous = prior_by_id.get(fact.id)
        if previous is not None and previous.text != fact.text:
            return fact
    for fact in prior_live:
        if fact.id not in next_by_id:
            return fact
    return None


def build_write_change(
    address: RecordName,
    prior_doc: MemoryDocument | None,
    next_doc: MemoryDocument,
    *,
    author: Author,
    proposal: Proposal | None = None,
    decided_by: str = "",
    action_override: MemoryChangeAction | None = None,
    origin_override: MemoryChangeOrigin | None = None,
    fact_override: Fact | None = None,
) -> MemoryChange | None:
    """Build the ``MemoryChange`` for a committed document write, or ``None`` if a no-op."""
    prior_live = prior_doc.live_facts if prior_doc is not None else ()
    next_live = next_doc.live_facts
    if action_override is None:
        if not prior_live and not next_live:
            return None
        same_facts = [(f.id, f.text) for f in prior_live] == [(f.id, f.text) for f in next_live]
        if (
            same_facts
            and prior_doc is not None
            and prior_doc.description == next_doc.description
            and prior_doc.pinned == next_doc.pinned
        ):
            return None

    origin, session_id = resolve_origin_and_session(
        author,
        proposal=proposal,
        decided_by=decided_by,
        origin_override=origin_override,
    )
    if action_override is not None:
        action = action_override
    elif proposal is not None:
        if proposal.change == "merge":
            action = "merged"
        elif proposal.change == "supersede":
            action = "refined"
        elif not prior_live:
            action = "created"
        else:
            action = "refined"
    elif not prior_live:
        action = "created"
    else:
        action = "updated"

    fact = fact_override or _changed_fact(prior_live, next_live)
    return MemoryChange(
        event_id=new_memory_event_id(),
        action=action,
        name=str(address),
        origin=origin,
        session_id=session_id,
        description=next_doc.description,
        fact_id=fact.id if fact is not None else "",
        fact_text=fact.text if fact is not None else "",
        proposal_id=proposal.id if proposal is not None else "",
        document_removed=False,
    )


def build_remove_change(
    address: RecordName,
    prior_doc: MemoryDocument,
    *,
    author: Author,
    proposal: Proposal | None = None,
    decided_by: str = "",
    fact_override: Fact | None = None,
) -> MemoryChange:
    """Build the ``MemoryChange`` for a deleted memory document."""
    origin, session_id = resolve_origin_and_session(
        author,
        proposal=proposal,
        decided_by=decided_by,
    )
    prior_live = prior_doc.live_facts
    fact = fact_override or (prior_live[0] if len(prior_live) == 1 else None)
    return MemoryChange(
        event_id=new_memory_event_id(),
        action="forgotten",
        name=str(address),
        origin=origin,
        session_id=session_id,
        description=prior_doc.description,
        fact_id=fact.id if fact is not None else "",
        fact_text=fact.text if fact is not None else "",
        proposal_id=proposal.id if proposal is not None else "",
        document_removed=True,
    )


def build_proposed_change(
    proposal: Proposal,
    *,
    existing_description: str = "",
) -> MemoryChange:
    """Build the ``MemoryChange`` when a new proposal awaits review in the inbox."""
    origin: MemoryChangeOrigin = "import" if proposal.origin.startswith("import:") else "curator"
    session_id = _session_from_proposal_origin(proposal.origin)
    return MemoryChange(
        event_id=new_memory_event_id(),
        action="proposed",
        name=proposal.target,
        origin=origin,
        session_id=session_id,
        description=proposal.description or existing_description,
        fact_text=proposal.facts[0] if proposal.facts else "",
        proposal_id=proposal.id,
        document_removed=False,
    )
