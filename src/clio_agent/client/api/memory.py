"""``client.memory``: what CLIO remembers about its person and about each workspace.

Memory is a set of short documents, each a list of facts, named ``user/<category>/<slug>``
or ``project/<workspace id>/<category>/<slug>``. The app's Memory page shows the same ones.
"""

from __future__ import annotations

import builtins
from collections.abc import Sequence
from typing import Any, Literal
from urllib.parse import quote

from pydantic import Field

from clio_agent.client.api._base import Namespace, Row

Category = Literal["profile", "preferences", "topics", "areas", "people", "environments"]


class MemoryDocument(Row):
    """One document of memory."""

    name: str
    #: ``user``, or ``project/<workspace id>``.
    scope: str = ""
    category: str = ""
    description: str = ""
    #: Each fact's ``id``, ``text`` and whether it is ``live``.
    facts: list[dict[str, Any]] = Field(default_factory=list)
    #: The document as text.
    text: str = ""
    updated: str = ""
    #: Changes with every edit; the server refuses a change made from an older one.
    sha: str = ""


class MemoryHit(Row):
    """A document that matches a search, with the facts that do."""

    name: str
    category: str = ""
    description: str = ""
    score: float = 0.0
    facts: list[dict[str, str]] = Field(default_factory=list)


class Memory(Namespace):
    """The memory of the server."""

    def documents(self, *, workspace: str | None = None) -> list[MemoryDocument]:
        """Every document, or those about one workspace. ``workspace=""`` gives those
        about the person."""

        body = self._get("/v1/memory/documents", scope=_scope(workspace))
        return [MemoryDocument.model_validate(row) for row in body.get("documents") or []]

    def get(self, name: str) -> MemoryDocument:
        """One document, by its name."""

        return MemoryDocument.model_validate(self._get(_document(name)))

    def create(
        self,
        category: Category,
        facts: Sequence[str],
        *,
        slug: str | None = None,
        description: str = "",
        workspace: str | None = None,
    ) -> MemoryDocument:
        """Remember facts.

        ``profile`` and ``preferences`` are one document each, which the facts join. The
        other categories take a ``slug``, lowercase words joined by ``-``, that names a
        new document. ``workspace`` keeps them for that workspace alone.

        Raises:
            ConflictError: There is a document with this name.
        """

        if slug is None and category not in ("profile", "preferences"):
            raise TypeError(f"a {category} document needs slug=, such as 'streamflow-forecasts'")
        body = {
            "scope": f"project/{workspace}" if workspace else "user",
            "category": category,
            "slug": slug or category,
            "description": description,
            "facts": [facts] if isinstance(facts, str) else [*facts],
        }
        return MemoryDocument.model_validate(self._send("POST", "/v1/memory/documents", body))

    def delete(self, document: str | MemoryDocument) -> None:
        """Forget a document.

        Given as :meth:`get` returned it, a change made since then stops the deletion
        with a ``ConflictError``.
        """

        found = self.get(document) if isinstance(document, str) else document
        self._send("DELETE", _document(found.name), params={"expected_sha": found.sha})

    def search(self, text: str, *, workspace: str | None = None) -> builtins.list[MemoryHit]:
        """The documents that match, the best first, at most 20."""

        body = self._get("/v1/memory/search", q=text, scope=_scope(workspace))
        return [MemoryHit.model_validate(row) for row in body.get("hits") or []]

    # -- switches -------------------------------------------------------- #

    def uses_personal_memory(self, workspace_id: str) -> bool:
        """Whether a workspace's conversations are told what CLIO knows of the person."""

        return bool(self._get(_workspace(workspace_id))["use_account_memory"])

    def use_personal_memory(self, workspace_id: str, use: bool) -> None:
        """Set :meth:`uses_personal_memory`."""

        self._send("PUT", _workspace(workspace_id), {"use_account_memory": use})

    def turn_off(self, session_id: str) -> None:
        """Keep memory out of a conversation, for good.

        Raises:
            ConflictError: It has messages already (``memory_off_after_start``).
        """

        self._send("PUT", f"/v1/sessions/{quote(session_id, safe='')}/memory", {"off": True})


def _scope(workspace: str | None) -> str:
    if workspace is None:
        return "all"
    return f"project/{workspace}" if workspace else "user"


def _document(name: str) -> str:
    if not name.strip("/"):
        raise ValueError("a memory document's name is empty")
    return f"/v1/memory/documents/{quote(name)}"


def _workspace(workspace_id: str) -> str:
    return f"/v1/workspaces/{quote(workspace_id, safe='')}/memory"


__all__ = ["Memory", "MemoryDocument", "MemoryHit"]
