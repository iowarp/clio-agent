"""The fence around a Code thread's git writes and the object store it writes into.

A fenced engine must not rewrite history that other branches need. Landlock grants whole
directories, and a git object write (temporary file, link, unlink) needs the same create,
write and remove rights that would let it delete or overwrite an existing object. So the
engine never writes the shared ``objects``: it writes a store of its own inside the
worktree's git dir and reads the shared store as an alternate. CLIO, outside the fence,
absorbs that store into the shared one with :func:`absorb_thread_objects`, which re-hashes
every object it copies, before anything the shared repository keeps can depend on it.
"""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from clio_agent.gact.code_git.diff import _git_checked
from clio_agent.gact.code_git.worktrees import (
    CodeGitError,
    _decode,
    _git_env,
    _run_git,
    git_command,
    thread_object_store,
)

logger = logging.getLogger(__name__)

_SNAPSHOT_CONFIG = (
    "user.name=CLIO checkpoint",
    "user.email=checkpoint@localhost",
    "core.fsmonitor=false",
    "core.autocrlf=false",
    "core.safecrlf=true",
    f"core.hooksPath={os.devnull}",
)


def snapshot_git(root: Path, *args: str, index: str = "", data: bytes | None = None) -> str:
    config = [arg for option in _SNAPSHOT_CONFIG for arg in ("-c", option)]
    out, _ = _git_checked(
        root,
        [*config, *args],
        "checkpoint_git_failed",
        f"Git {args[0]} failed",
        env_overlay={"GIT_INDEX_FILE": index} if index else None,
        input_bytes=data,
    )
    return os.fsdecode(out).rstrip("\n")


def _check_snapshot_attrs(git: partial) -> None:
    paths = os.fsencode(git("ls-files", "-co", "--exclude-standard", "-z"))
    attrs = ("filter", "working-tree-encoding", "ident", "eol")
    for source in ((), ("--cached",)):
        values = git("check-attr", *source, "--stdin", "-z", *attrs, data=paths)
        if any(v not in ("unspecified", "unset") for v in values.split("\0")[2::3]):
            raise CodeGitError(
                "checkpoint_filter", "Filtered files cannot be restored byte for byte"
            )


def capture(root: Path, sid: str) -> str:
    """Keep working tree -> staged tree -> original HEAD behind one private ref."""
    absorb_thread_objects(root)
    git = partial(snapshot_git, root)
    staged = git("write-tree")
    base = git("commit-tree", staged, "-p", "HEAD", "-m", "Staged files")
    with TemporaryDirectory() as tmp:
        work = partial(git, index=str(Path(tmp) / "index"))
        work("read-tree", staged)
        _check_snapshot_attrs(work)
        work("add", "-A", "--", ".")
        if any(r.startswith("160000 ") for r in work("ls-files", "--stage", "-z").split("\0")):
            raise CodeGitError(
                "checkpoint_submodule", "Nested repositories need their own checkpoint"
            )
        tip = git("commit-tree", work("write-tree"), "-p", base, "-m", "Working files")
    ref = f"refs/clio/checkpoints/{sid}/{uuid4().hex}"
    git("update-ref", ref, tip, "")
    return ref


def restore(root: Path, current: str, target: str) -> None:
    """Restore both Git trees without overwriting paths outside either snapshot."""
    git = partial(snapshot_git, root)
    with TemporaryDirectory() as tmp:
        work = partial(git, index=str(Path(tmp) / "index"))
        work("read-tree", target)
        _check_snapshot_attrs(work)
        work("read-tree", current)
        outside = {Path(p) for p in work("ls-files", "-o", "--directory", "-z").split("\0") if p}
        target_names = git("ls-tree", "-rz", "--name-only", target)
        added = {Path(p) for p in target_names.split("\0") if p}
        if any(outside.intersection((p, *p.parents)) for p in added) or any(
            added.intersection(p.parents) for p in outside
        ):
            raise CodeGitError(
                "checkpoint_file_collision", "A file outside the checkpoint would be overwritten"
            )
        work("update-index", "--refresh")
        work("read-tree", "-m", "-u", current, target)
    git("read-tree", f"{target}^")
    git("update-ref", "HEAD", git("rev-parse", f"{target}^^"), git("rev-parse", f"{current}^^"))


_ABSORB_TIMEOUT_S = 300.0
_HEX = frozenset("0123456789abcdef")
_PACK_SUFFIXES = (".idx", ".pack", ".rev", ".bitmap", ".mtimes", ".keep", ".promisor")


@dataclass(frozen=True)
class CommitFence:
    """What a fenced engine may write to commit in a worktree, and the git env it runs with."""

    roots: list[Path] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


def commit_fence(worktree: Path) -> CommitFence:
    """The writes a commit on the branch checked out in the linked worktree ``worktree`` needs.

    They are the worktree's own git dir, which holds the thread's object store, and the
    directory of the branch's ref and of its reflog: git writes ``<ref>.lock`` beside the
    ref and renames it over the ref, and appends to ``logs/<ref>``. A plain commit never
    rewrites ``packed-refs``. A directory grant covers every ref in it, so the ref directory
    is granted only while it holds this branch alone (``new_thread_branch`` names each
    thread's branch in a directory of its own); a branch that shares its directory, as
    ``main`` and every other top-level branch do, gets no ref grant and its commit stops at
    the fence. The shared ``objects``, ``refs``, ``logs``, ``hooks`` and ``config`` stay
    read-only. A main checkout (its git dir is inside it) or a path git cannot read needs
    nothing.
    """
    rc, out, _ = _run_git(
        worktree, ["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"]
    )
    lines = _decode(out).splitlines() if rc == 0 else []
    if len(lines) != 2 or Path(lines[0]).is_relative_to(worktree):
        return CommitFence()
    git_dir, common = Path(lines[0]), Path(lines[1])
    store = git_dir / "objects"
    store.mkdir(exist_ok=True)
    fence = CommitFence(
        roots=[git_dir],
        env={
            "GIT_OBJECT_DIRECTORY": str(store),
            "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(common / "objects"),
        },
    )
    rc, out, _ = _run_git(worktree, ["symbolic-ref", "-q", "HEAD"])
    ref = Path(_decode(out)) if rc == 0 else None
    if ref is None:
        return fence
    rc, out, _ = _run_git(worktree, ["for-each-ref", "--format=%(refname)", f"{ref.parent}/"])
    neighbours = set(_decode(out).splitlines()) - {str(ref)} if rc == 0 else {"?"}
    if neighbours or ".." in ref.parts:
        logger.warning(
            "commit_ref_not_grantable worktree=%s ref=%s shares its directory with %d "
            "other refs: commits here stop at the fence",
            worktree,
            ref,
            len(neighbours),
        )
        return fence
    for base in (common, common / "logs"):
        directory = base / ref.parent
        # The fence grants existing paths; git would create these on the first update.
        directory.mkdir(parents=True, exist_ok=True)
        fence.roots.append(directory)
    return fence


def _snapshot(store: Path) -> tuple[list[Path], list[Path], list[str]]:
    loose = [
        entry
        for directory in store.iterdir()
        if len(directory.name) == 2 and set(directory.name) <= _HEX and directory.is_dir()
        for entry in directory.iterdir()
        if len(entry.name) == 38 and set(entry.name) <= _HEX
    ]
    pack_dir = store / "pack"
    indexes = sorted(pack_dir.glob("pack-*.idx")) if pack_dir.is_dir() else []
    packs = [idx for idx in indexes if idx.with_suffix(".pack").is_file()]
    oids = [entry.parent.name + entry.name for entry in loose]
    show_index, env = git_command(["show-index"], _git_env())
    for idx in packs:
        with idx.open("rb") as index:
            listed = subprocess.run(
                show_index,
                env=env,
                stdin=index,
                capture_output=True,
                timeout=_ABSORB_TIMEOUT_S,
                check=False,
            )
        if listed.returncode != 0:
            raise CodeGitError(
                "thread_objects_unreadable",
                f"git cannot read the thread's pack index {idx.name}",
                {"index": str(idx), "stderr": _decode(listed.stderr)},
            )
        oids.extend(line.split()[1] for line in _decode(listed.stdout).splitlines() if line)
    return loose, packs, oids


def absorb_thread_objects(worktree: Path) -> int:
    """Copy the objects the engine wrote in ``worktree`` into the shared store; return how many.

    ``pack-objects`` reads them from the thread's store and ``unpack-objects`` writes them
    to the shared one under the name their content hashes to, so an object the engine
    forged cannot pose as one the shared history already has. The copied files then leave
    the thread's store; the engine still reads them through its alternate. Objects the
    engine writes meanwhile stay for the next absorb.
    """
    store = thread_object_store(worktree)
    if store is None:
        return 0
    loose, packs, oids = _snapshot(store)
    if not oids:
        return 0
    read_env = {**_git_env(), "GIT_OBJECT_DIRECTORY": str(store)}
    read_env.pop("GIT_ALTERNATE_OBJECT_DIRECTORIES", None)
    write_env = _git_env()
    for name in ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        write_env.pop(name, None)
    pack, read_env = git_command(["pack-objects", "--stdout", "-q"], read_env)
    unpack, write_env = git_command(["unpack-objects", "-q"], write_env)
    packer = subprocess.Popen(
        pack,
        cwd=worktree,
        env=read_env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    with packer:
        # pack-objects reads the whole list before it writes, so this cannot deadlock.
        packer.stdin.write("".join(f"{oid}\n" for oid in oids).encode())  # type: ignore[union-attr]
        packer.stdin.close()  # type: ignore[union-attr]
        unpacker = subprocess.run(
            unpack,
            cwd=worktree,
            env=write_env,
            stdin=packer.stdout,
            capture_output=True,
            timeout=_ABSORB_TIMEOUT_S,
            check=False,
        )
        packer_err = packer.stderr.read()  # type: ignore[union-attr]
        packed = packer.wait(timeout=_ABSORB_TIMEOUT_S)
    if packed != 0 or unpacker.returncode != 0:
        raise CodeGitError(
            "thread_objects_not_absorbed",
            "CLIO could not copy the objects the engine wrote into the repository",
            {
                "worktree": str(worktree),
                "objects": len(oids),
                "stderr": _decode(packer_err + unpacker.stderr),
            },
        )
    for entry in loose:
        entry.unlink(missing_ok=True)
    for idx in packs:
        for suffix in _PACK_SUFFIXES:
            idx.with_suffix(suffix).unlink(missing_ok=True)
    return len(oids)


def absorb_or_report(worktree: Path) -> None:
    """Absorb at a turn's end, logging a typed reason when it fails.

    Every CLIO operation that lets the shared repository depend on the thread's objects
    (commit, land, removing the worktree) absorbs again and refuses on failure.
    """
    try:
        count = absorb_thread_objects(worktree)
    except (CodeGitError, OSError, subprocess.SubprocessError) as exc:
        logger.warning("thread_objects_not_absorbed worktree=%s error=%s", worktree, exc)
        return
    if count:
        logger.info("thread_objects_absorbed worktree=%s objects=%d", worktree, count)
