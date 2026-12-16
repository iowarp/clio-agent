"""Bind a Code thread to a repository or folder, and retire its worktree when the thread ends."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import uuid4

from clio_agent.gact.code_git.landing import unlanded_work
from clio_agent.gact.code_git.object_store import (
    absorb_thread_objects,
    capture,
    restore,
    snapshot_git,
)
from clio_agent.gact.code_git.worktrees import (
    CodeGitError,
    _list_worktrees,
    _run_git,
    create_worktree,
    inspect_repo,
    remove_worktree,
    resolve_repo_root,
)
from clio_agent.gact.conversation_copy import copy_conversation
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.session_store import _delete_session_messages


@dataclass(frozen=True)
class ThreadRetirement:
    """What deleting a thread did to its worktree and branch, and why it left anything."""

    worktree_removed: bool
    branch_deleted: bool
    kept_reason: str = ""


POINTS, PENDING, ARCHIVES = "code_checkpoints", "code_rewind_pending", "code_archives"


def _ref(sid: str, ref: str) -> str:
    if not re.fullmatch(rf"refs/clio/checkpoints/{re.escape(sid)}/[a-f0-9]{{32}}", ref):
        raise CodeGitError("checkpoint_invalid_ref", "Invalid checkpoint reference")
    return ref


def _discard(app: Any, aid: str) -> None:
    _delete_session_messages(app, aid)
    app.state.sessions.delete(aid)


def retire_checkpoints(app: Any, session: Any) -> None:
    if not session.metadata.get(POINTS):
        return
    for aid in session.metadata.get(ARCHIVES, []):
        if (archive := app.state.sessions.get(aid)) and archive.parent_session_id == session.id:
            _discard(app, aid)
    repo = Path(session.metadata["code"]["repo_root"])
    if repo.is_dir():
        refs = snapshot_git(
            repo, "for-each-ref", "--format=%(refname)", f"refs/clio/checkpoints/{session.id}/"
        )
        for ref in refs.splitlines():
            snapshot_git(repo, "update-ref", "-d", _ref(session.id, ref))


@contextmanager
def rewind_prompt(store: Any, session: Any, blocks: list[dict]) -> Iterator[None]:
    """Prepend a summary restart's seed and consume it only after the engine answers."""
    if seed := session.metadata.get("code", {}).get("rewind_seed"):
        blocks.insert(0, {"type": "text", "text": seed})
    yield
    if seed:
        code = dict(session.metadata["code"])
        code.pop("rewind_seed", None)
        store.update(session.id, metadata_patch={"code": code})


async def recover_pending(app: Any, session: Any) -> None:
    """Run rollback off the event loop only when the thread has an interrupted swap."""
    if session.metadata.get(PENDING):
        await join_off_loop(recover, app, session)


def recover(app: Any, session: Any) -> None:
    """Undo an interrupted swap from its durable, read-only continuation."""
    intent = session.metadata.get(PENDING)
    if not intent:
        return
    store, sid = app.state.sessions, session.id
    archive = store.get(intent["archive"])
    if not archive or archive.parent_session_id != sid:
        raise CodeGitError("checkpoint_archive_missing", "The recovery archive is missing")
    saved = archive.metadata["code_continuation"]
    if intent["files"]:
        root = checkpoint_root(session.metadata["code"])
        before, actual = _ref(sid, saved["ref"]), capture(root, sid)
        try:
            restore(root, actual, before)
        finally:
            snapshot_git(root, "update-ref", "-d", actual)
    count = copy_conversation(app, archive.id, sid)
    # The native session pointer and summary seed change only in the final, atomic row update.
    store.update(sid, message_count=count, metadata_patch={PENDING: None})
    _discard(app, archive.id)
    if intent["files"]:
        snapshot_git(root, "update-ref", "-d", before)


def apply_rewind(app: Any, session: Any, kept: list | None, target: str | None, code: dict) -> str:
    """Archive the original, swap both projections, then publish their single commit record."""
    sid, meta, store = session.id, session.metadata, app.state.sessions
    with ExitStack() as abort:
        before = ""
        if target is not None:
            target = _ref(sid, target)
            root = checkpoint_root(meta["code"])
            before = capture(root, sid)
            abort.callback(snapshot_git, root, "update-ref", "-d", before)
        identity = uuid4().hex
        saved = {"source": sid, "ref": before, "acp_session_id": meta["code"].get("acp_session_id")}
        archive = store.create(
            workspace_id=session.workspace_id,
            parent_session_id=sid,
            title=f"{session.title} (archived continuation)",
            creation_id=identity,
            creation_digest=sha256(identity.encode()).hexdigest(),
            defer_initialization=True,
            metadata={"session_kind": "branch", "code_continuation": saved},
        )
        abort.callback(_discard, app, archive.id)
        count = copy_conversation(app, sid, archive.id)
        store.update(archive.id, message_count=count, archived=True)
        intent = {"archive": archive.id, "files": bool(before)}
        store.update(sid, metadata_patch={PENDING: intent})
        abort.pop_all()  # The persistent intent now owns rollback.
    try:
        if target is not None:
            restore(root, before, target)
        if kept is not None:
            app.state.gact_deps.replace_session_messages(app, sid, kept)
            count = len(kept)
        archives = [*meta.get(ARCHIVES, []), archive.id]
        store.update(
            sid,
            message_count=count,
            metadata_patch={"code": code, PENDING: None, ARCHIVES: archives},
        )
    except BaseException:
        recover(app, store.get(sid))
        raise
    return archive.id


def checkpoint_root(code: Mapping[str, Any]) -> Path:
    """Refuse shared, rebound or non-restorable checkouts before touching refs."""
    if not code.get("owns_worktree"):
        raise CodeGitError("checkpoint_not_owned", "This thread needs its own Git worktree")
    root, repo = (Path(code[k]).resolve() for k in ("worktree_path", "repo_root"))
    common = ("rev-parse", "--path-format=absolute", "--git-common-dir")
    if (
        root == repo
        or snapshot_git(root, *common) != snapshot_git(repo, *common)
        or not any(w.path == root and w.branch == code["branch"] for w in _list_worktrees(repo)[1:])
    ):
        raise CodeGitError("checkpoint_binding_changed", "The thread no longer owns this worktree")
    git_dir = Path(snapshot_git(root, "rev-parse", "--absolute-git-dir"))
    busy = "MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD rebase-apply rebase-merge sequencer"
    if any((git_dir / f).exists() for f in busy.split()):
        raise CodeGitError("checkpoint_git_busy", "Finish the current Git operation first")
    stage = ("diff", "--cached", "--name-only", "-z")
    if any(
        r and r[0] != "H" for r in snapshot_git(root, "ls-files", "-v", "-z").split("\0")
    ) or snapshot_git(root, *stage, "--ita-visible-in-index") != snapshot_git(
        root, *stage, "--ita-invisible-in-index"
    ):
        raise CodeGitError(
            "checkpoint_index_unsupported", "Unmerged, hidden or intent-to-add index entries"
        )
    return root


def _branch_exists(repo_dir: Path, branch: str) -> bool:
    rc, _, _ = _run_git(repo_dir, ["rev-parse", "-q", "--verify", f"refs/heads/{branch}"])
    return rc == 0


def bind_repository(
    repo_path: Path,
    worktree_root: Path,
    *,
    create: bool,
    branch_name: str,
    base_ref: str | None,
) -> dict[str, Any]:
    """The git fields of a thread on ``repo_path``, in a new worktree when ``create``.

    ``base_branch`` is the local branch the thread lands onto: the checkout's branch, or
    ``base_ref`` when that names a local branch. A tag or commit base leaves it empty.
    """
    info = inspect_repo(repo_path)
    if not create:
        root = str(info.repo_root)
        return {
            "repo_root": root,
            "worktree_path": root,
            "branch": info.branch,
            "base_commit": info.head_commit,
            "base_branch": "",
            "owns_worktree": False,
        }
    if base_ref is None:
        base_branch = info.branch
    else:
        base_branch = base_ref if _branch_exists(info.repo_root, base_ref) else ""
    wt = create_worktree(info.repo_root, worktree_root, branch_name=branch_name, base_ref=base_ref)
    return {
        "repo_root": str(wt.repo_root),
        "worktree_path": str(wt.worktree_path),
        "branch": wt.branch,
        "base_commit": wt.base_commit,
        "base_branch": base_branch,
        "owns_worktree": True,
    }


def bind_folder(folder: Path) -> dict[str, Any]:
    """The fields of a thread working directly in a folder that is not a git checkout."""
    return {
        "repo_root": "",
        "worktree_path": str(folder.resolve()),
        "branch": "",
        "base_commit": "",
        "base_branch": "",
        "owns_worktree": False,
    }


def bind_workspace_folder(
    folder: Path,
    worktree_root: Path,
    *,
    create: bool,
    branch_name: str,
    base_ref: str | None,
) -> dict[str, Any]:
    """A thread in a workspace folder: on the repository when the folder is its root, in
    the folder itself when no repository holds it.

    A folder inside a repository it is not the root of is refused with
    ``workspace_inside_repository``: binding it would put the thread on the enclosing
    repository, which the person did not choose. Naming that repository binds it.
    """
    try:
        root = resolve_repo_root(folder)
    except CodeGitError as exc:
        if exc.reason != "not_a_git_repo":
            raise
        return bind_folder(folder)
    if root.resolve() != folder.resolve():
        raise CodeGitError(
            "workspace_inside_repository",
            f"The workspace folder {folder} is inside the git repository {root} but is not "
            "its root. Name that repository to work on it.",
            {"folder": str(folder), "repo_root": str(root)},
        )
    return bind_repository(
        root, worktree_root, create=create, branch_name=branch_name, base_ref=base_ref
    )


def retire_thread(
    code: Mapping[str, Any],
    *,
    remove: bool = True,
    delete_branch: bool = True,
    discard: bool = False,
) -> ThreadRetirement:
    """Remove a thread's own worktree and branch, refusing to lose work unless ``discard``.

    Raises ``unlanded_work`` listing uncommitted files and commits found nowhere else
    (neither on the base nor on a remote) that the removal would destroy.
    """
    if not code.get("owns_worktree"):
        return ThreadRetirement(False, False, "not_owned")
    if not remove:
        return ThreadRetirement(False, False, "kept_by_request")
    repo_raw = str(code.get("repo_root") or "").strip()
    repo_root = Path(repo_raw)
    if not repo_raw or not repo_root.is_dir():
        return ThreadRetirement(False, False, "repo_missing")
    wt_raw = str(code.get("worktree_path") or "").strip()
    if not wt_raw:
        return ThreadRetirement(False, False, "no_worktree")
    wt_path = Path(wt_raw)
    branch = str(code.get("branch") or "").strip()
    delete_branch = delete_branch and bool(branch) and _branch_exists(repo_root, branch)
    if not discard:
        base = str(code.get("base_branch") or code.get("base_commit") or "")
        if wt_path.is_dir():
            work = unlanded_work(wt_path, base_ref=base)
        else:
            work = unlanded_work(
                repo_root, head_ref=f"refs/heads/{branch}", base_ref=base, uncommitted=False
            )
        commits = work.commits if delete_branch else []
        if work.uncommitted or commits:
            raise CodeGitError(
                "unlanded_work",
                "The thread has work that exists nowhere else",
                {
                    "uncommitted": work.uncommitted,
                    "commits": [asdict(item) for item in commits],
                    "branch": branch,
                },
            )
    if wt_path.is_dir() and not delete_branch:
        # The kept branch must not lose the objects that leave with the worktree's git dir.
        absorb_thread_objects(wt_path)
    remove_worktree(
        repo_root, wt_path, branch_name=branch or None, force=True, delete_branch=delete_branch
    )
    return ThreadRetirement(True, delete_branch)
