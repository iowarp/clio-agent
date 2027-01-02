"""A modern copy of an old, an OpenDocument or an ``.rtf`` file, to go on with in today's formats.

The documents helper makes it (``action: modernize``) and says what of the old file is not in it. The
copy goes beside the old file, under its name with the modern extension, and never over a file that
is there. The old file is only read. The copy is registered as an artifact version whose record names
the old file, so its history says what it was made from, for the agent's call and for a person's
button alike.
"""

from __future__ import annotations

import logging
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from clio_agent.gact.artifacts.records import ArtifactVersion, Mechanism
from clio_agent.platform_paths import win_extended_path
from clio_agent.runtime import document_helper, old_formats
from clio_agent.runtime.document_helper_contract import DocumentHelperError, Lost
from clio_agent.runtime.document_stack.process import (
    DocumentError,
    inherit_parent_access,
    scratch_root,
)
from clio_agent.tools.file_policy import FilePolicyError

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = [
    "DESIGNATION",
    "ModernCopy",
    "ModernCopyError",
    "copy_facts",
    "copy_for_agent",
    "copy_for_person",
]

logger = logging.getLogger(__name__)

#: The producer ``designation`` of the version a copy is registered as.
DESIGNATION = "modern-copy"
#: The one the old file gets: the ``used-`` prefix tells every reader it was read, not made.
READ_FOR_COPY = "used-for-modern-copy"
#: The activity of a copy a person made.
ACTIVITY = "Make a modern copy"


class ModernCopyError(RuntimeError):
    """There is no copy. ``reason`` is typed: one of the documents helper's, or this module's."""

    def __init__(self, reason: str, message: str) -> None:
        """Keep the reason beside the sentence for a person."""
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class ModernCopy:
    """A modern copy of an old file.

    Attributes:
        source: The old file.
        path: The new one.
        converter: What made it.
        not_carried_over: What of the old file is not in it; empty when nothing is missing.
        version: The artifact version it is registered as.
        unrecorded: Why it has no version, when it has none.
    """

    source: Path
    path: Path
    converter: str
    not_carried_over: tuple[Lost, ...]
    version: ArtifactVersion | None = None
    unrecorded: str = ""

    def to_json(self) -> dict[str, Any]:
        """The copy as a tool's result and the app have it."""
        return {
            "source": str(self.source),
            "path": str(self.path),
            "converter": self.converter,
            "not_carried_over": [entry.to_json() for entry in self.not_carried_over],
            **({"unrecorded": self.unrecorded} if self.unrecorded else {}),
        }


def copy_for_agent(app: FastAPI | None, session_id: str, source: Path, root: Path) -> ModernCopy:
    """The copy the agent asked for, as an output of its running call.

    Args:
        app: The app; nothing outside a server, where no version is kept.
        session_id: The agent's conversation.
        source: The old file. One outside the workspace, such as an attachment, has its copy in
            the workspace's folder.
        root: The workspace.

    Raises:
        ModernCopyError: There is no copy.
    """
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.artifacts.observer_bridge import (  # noqa: PLC0415
        note_call_output,
        observer_call_id,
    )

    session = app.state.sessions.get(session_id) if app is not None and session_id else None
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    made = _make(
        app, source, root, session_id, workspace_id, mode=str(getattr(session, "mode", "") or "")
    )
    if app is None or not session_id:
        return made
    facts = {"call_id": observer_call_id(), "turn_id": context.active_turn_id()}
    kept = _registered(app, made, root, session_id, workspace_id, facts)
    note_call_output(kept.version)  # the call's own record then names what it read and made
    return kept


def copy_for_person(app: FastAPI, workspace_id: str, path: str, session_id: str = "") -> ModernCopy:
    """The copy a person asked for, in a conversation or outside any.

    Args:
        app: The app.
        workspace_id: The workspace, or the worktree of a conversation (``session:<id>``).
        path: The old file, in the workspace's folder.
        session_id: The conversation it is open in; empty for none.

    Raises:
        ModernCopyError: There is no copy.
        CommentTargetError: There is no such file in the workspace.
    """
    from clio_agent.gact.artifacts.transform_types import (  # noqa: PLC0415
        EdgeEvidence,
        EdgeRole,
        ProvEdge,
    )
    from clio_agent.gact.artifacts.transforms import record_transform  # noqa: PLC0415
    from clio_agent.gact.documents.comment_targets import (  # noqa: PLC0415
        CommentTargetError,
        register_target,
        resolve_workspace_file,
    )
    from clio_agent.gact.routes.workspace_file_scope import (  # noqa: PLC0415
        extract_scoped_session_id,
    )
    from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415

    root, source = resolve_workspace_file(app, workspace_id, path)
    session_id = session_id or extract_scoped_session_id(workspace_id) or ""
    with tool_workspace_context(str(root)):
        made = _make(app, source, root, session_id, workspace_id)
    try:  # the history leads to the old file, which may be in none so far
        register_target(app, session_id, workspace_id, str(source), designation=READ_FOR_COPY)
    except (CommentTargetError, OSError) as exc:
        logger.warning("reason=old_file_unrecorded path=%s error=%s", source, exc)
    call_id = f"modern_copy_{uuid.uuid4().hex[:12]}"
    kept = _registered(app, made, root, session_id, workspace_id, {"call_id": call_id})
    if kept.version is None:
        return kept
    origin = kept.version.producer["made_from"]
    record_transform(
        app,
        session_id,
        tool_name=ACTIVITY,
        args={"path": str(source)},
        call_id=call_id,
        ok=True,
        result=None,
        minted=[kept.version],
        workspace_id=workspace_id,
        used_edges=[
            ProvEdge(
                role=EdgeRole.USED,
                evidence=EdgeEvidence.HASH_PAIR,
                artifact_id=origin["artifact_id"],
                sha256=origin["sha256"],
                name=origin["name"],
                path=origin["path"],
            )
        ],
    )
    return kept


def copy_facts(app: FastAPI | None, workspace_id: str, version: ArtifactVersion) -> dict[str, Any]:
    """What a viewer of ``version`` says of modern copies: where the file is that one can be
    made of, or what a copy was made from and lacks. Empty for any other version."""
    from clio_agent.gact.artifacts.minting import _workspace_root  # noqa: PLC0415

    producer = version.producer
    if producer.get("designation") == DESIGNATION:
        return {
            "made_from": producer["made_from"]["name"],
            "not_carried_over": producer["not_carried_over"],
        }
    if app is None or not version.path or not old_formats.has_modern_copy(version.path):
        return {}
    root, path = _workspace_root(app, workspace_id), Path(version.path)
    if root is None or not path.is_relative_to(root) or not path.is_file():
        return {}
    return {"copy_source": path.relative_to(root).as_posix()}


def _make(
    app: FastAPI | None,
    source: Path,
    root: Path,
    session_id: str,
    workspace_id: str,
    *,
    mode: str = "",
) -> ModernCopy:
    if not old_formats.has_modern_copy(source):
        raise ModernCopyError(
            "no_modern_copy",
            f"{source.name} is a modern file already, or of a format no copy is made of.",
        )
    folder = source.parent if source.is_relative_to(root) else root
    with tempfile.TemporaryDirectory(prefix="modern-", dir=scratch_root(root)) as raw:
        # On Windows the helper runs as another user, whom a private folder shuts out.
        inherit_parent_access(Path(raw))
        try:
            result = document_helper.modernize(source, Path(raw) / "output").result
        except DocumentHelperError as exc:
            raise ModernCopyError(exc.reason.value, str(exc)) from exc
        except (DocumentError, OSError) as exc:
            raise ModernCopyError("conversion_failed", str(exc)) from exc
        wanted = folder / f"{source.stem}{result.output.suffix}"
        if app is not None:
            _refuse_if_denied(app, wanted, session_id, workspace_id, mode)
        path = _placed(result.output, wanted)
    return ModernCopy(source, path, result.converter, result.not_carried_over)


def _refuse_if_denied(
    app: FastAPI, path: Path, session_id: str, workspace_id: str, mode: str
) -> None:
    """Keep to a rule that closes the place to writing, and to a mode that writes nothing. A new
    file beside the old one is otherwise made without a question: it changes nothing there is."""
    from clio_agent.gact.permission_gate import _policy_detail_for_tool  # noqa: PLC0415

    action, message = _policy_detail_for_tool(
        app,
        session_id=session_id,
        session=app.state.sessions.get(session_id) or SimpleNamespace(workspace_id=workspace_id),
        tool_name="fs_write_file",
        args={"path": str(path)},
        mode=mode,
    )
    if action == "deny":
        raise ModernCopyError(
            "policy_denied", message or f"A permission rule closes {path.parent} to writing."
        )


def _placed(made: Path, wanted: Path) -> Path:
    """Put the new file under its name, or under a free one: nothing is ever replaced."""
    from clio_agent.gact.views.save import free_name  # noqa: PLC0415
    from clio_agent.tools.fs_replace import Replacement, replace_files  # noqa: PLC0415

    target = wanted
    while True:
        if target.exists():
            target = free_name(wanted)
        try:
            replace_files([Replacement(target, made, creates=True)], unchanged=lambda: True)
        except FileExistsError:  # it has come since it was looked for
            continue
        except FilePolicyError as exc:
            raise ModernCopyError(exc.code, exc.message) from exc
        except OSError as exc:
            raise ModernCopyError("write_failed", f"The copy could not be saved: {exc}") from exc
        return target


def _registered(
    app: FastAPI,
    made: ModernCopy,
    root: Path,
    session_id: str,
    workspace_id: str,
    facts: dict[str, str],
) -> ModernCopy:
    """``made`` with the artifact version it is registered as, or with why it has none."""
    from clio_agent.gact.artifacts.cas import sha256_file  # noqa: PLC0415
    from clio_agent.gact.artifacts.designation import kind_for_path  # noqa: PLC0415
    from clio_agent.gact.artifacts.minting import mint_artifact_outcome  # noqa: PLC0415
    from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415
    from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415
    from clio_agent.gact.documents.comment_targets import artifact_name  # noqa: PLC0415

    found = get_registry(app).find_version_by_path(workspace_id, str(made.source))
    sha256 = sha256_file(Path(win_extended_path(made.source)))
    same = found is not None and found[1].sha256 == sha256
    try:
        ingested = ingest_artifact_identity(app, made.path, workspace_root=root)
        outcome = mint_artifact_outcome(
            app,
            session_id,
            name=artifact_name(app, workspace_id, root, made.path),
            workspace_id=workspace_id,
            evidence=ingested.evidence,
            kind=kind_for_path(made.path),
            mechanism=Mechanism.HARNESS,
            producer={
                "designation": DESIGNATION,
                "session_id": session_id,
                "converter": made.converter,
                "not_carried_over": [entry.to_json() for entry in made.not_carried_over],
                "made_from": {
                    "name": made.source.name,
                    "path": str(made.source),
                    "sha256": sha256,
                    "artifact_id": found[1].artifact_id if found is not None and same else "",
                },
                **facts,
            },
            custody=ingested.custody,
            path=str(made.path),
            annotation=f"Made from {made.source.name}",
            turn_id=facts.get("turn_id", ""),
            attach=False,
            ingested=ingested,
            not_ingested_size=ingested.not_ingested_size,
        )
    except Exception as exc:  # noqa: BLE001 - the file is there; the caller says what is not
        logger.warning("reason=modern_copy_unrecorded path=%s", made.path, exc_info=True)
        unrecorded = f"{type(exc).__name__}: {exc}"
    else:
        unrecorded = "" if outcome is not None else "the version was not kept"
    return ModernCopy(
        made.source,
        made.path,
        made.converter,
        made.not_carried_over,
        version=None if unrecorded else outcome.version if outcome else None,
        unrecorded=unrecorded,
    )
