"""How a fence on Linux keeps its child from what the read rules close.

Two fences, each with what it cannot do:

* **Codex** mounts something over a closed place. Over a folder that holds whatever is put in it.
  But nothing can be mounted where nothing is yet, a closed file that is replaced has a new one
  without the mount, and a folder inside a closed one can only be opened as writable, a single
  file there not at all.
* **Landlock** allows and never denies, so a closed place is left out of a list of everything
  beside it (:func:`.landlock_exec.readable_beside`). What appears later is not on the list: a
  key the person makes while the child runs is closed to it. It cannot leave out what lies in a
  folder the child writes, since a program reads what it has just made at the top of it.

So a child in Codex's fence runs behind Landlock too, and each closes what the other cannot
(:func:`codex_reads`). What a running child cannot read for it is anything new beside a closed
place, such as a folder the person makes at the top of their home folder; the next child can.
Where both fall short the returned spec's ``later`` says so, and its record
(:func:`.read_rules.fence_detail`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from pathlib import Path

from clio_agent.runtime import landlock_exec, read_rules, sandbox_landlock
from clio_agent.runtime.read_rules import FenceReadSpec


def _inside(path: Path, folders: Iterable[Path]) -> bool:
    around = {path, *path.parents}
    return any(folder in around for folder in folders)


def _real(roots: Sequence[Path] | Sequence[str]) -> list[Path]:
    return [Path(root).expanduser().resolve() for root in roots]


def _sign_in(path: Path) -> bool:
    from clio_agent.runtime.sign_ins import sign_in_at  # noqa: PLC0415 - import cycle

    return sign_in_at(path) is not None


def _allow_list(
    spec: FenceReadSpec, closed: Iterable[Path], writes: Sequence[Path], *, own: bool
) -> landlock_exec.Reads:
    """What the Landlock shim is told to let a child read: everything but ``closed``, or of a
    strict ``spec`` its roots but those."""
    shut = list(closed)
    roots = [
        root
        for root in (*spec.roots, *map(str, writes))
        if not _inside(Path(root).resolve(), shut)
        or _inside(Path(root).resolve(), map(Path, spec.reopened))
    ]
    return landlock_exec.Reads(
        denied=tuple(map(str, shut)),
        roots=tuple(dict.fromkeys((*roots, *spec.reopened))),
        strict=not spec.anywhere,
        names=not own and spec.anywhere,
    )


def landlock_reads(
    spec: FenceReadSpec, write_roots: Sequence[Path] | Sequence[str], *, own: bool
) -> tuple[landlock_exec.Reads, tuple[Path, ...], FenceReadSpec]:
    """What Landlock alone lets a child read, what of ``spec`` that leaves open, and ``spec``
    with the ``later`` places it cannot keep closed.

    A write territory that holds a closed folder would have to be allowed entry by entry, and
    what the child then creates at its top is not readable. A child with a profile of its own
    (``own``) takes that. An ordinary one keeps reading what it may write: those places stay
    open, and the person is asked (:func:`open_to_commands`). A socket is not read but
    connected to, which the network's side closes.
    """
    from clio_agent.runtime.storage_access import storage_access_roots  # noqa: PLC0415

    writes = _real(write_roots)
    closed = dict.fromkeys((*spec.denied, *spec.closes(storage_access_roots()[1])))
    denied = [path for path in closed if not path.is_socket()]
    left = () if own else tuple(path for path in denied if _inside(path, writes))
    missed = _not_split(spec.later, writes, own=own)
    shut = [path for path in (*denied, *spec.later) if path not in left and path not in missed]
    return _allow_list(spec, shut, writes, own=own), left, replace(spec, later=missed)


def keeps_stored_secrets(
    spec: FenceReadSpec, write_roots: Sequence[Path] | Sequence[str], *, own: bool
) -> bool:
    """Whether Landlock alone keeps this child from every stored secret and excluded source
    (:func:`.storage_access.require_storage_fence`)."""
    from clio_agent.runtime.storage_access import storage_access_roots  # noqa: PLC0415

    left = landlock_reads(spec, write_roots, own=own)[1]
    return not set(left).intersection(spec.closes(storage_access_roots()[1]))


def _not_split(paths: Iterable[Path], writes: Sequence[Path], *, own: bool) -> tuple[Path, ...]:
    """Those of ``paths`` whose folder cannot be allowed entry by entry for what it would cost:
    an ordinary child's whole territory, and for any child the top of the computer's temporary
    folder, where every program makes files."""
    from clio_agent.runtime.session_scratch import system_temp_roots  # noqa: PLC0415

    shared = [root.resolve() for root in system_temp_roots()]
    return tuple(p for p in paths if _inside(p, writes) and (not own or p.parent in shared))


def open_to_commands(workspace_root: str) -> tuple[Path, ...]:
    """What the person is asked about and the fence of this computer cannot keep from a command
    in this workspace, less what they allowed. Only Landlock alone leaves any: what lies in the
    folders the command writes, as where the workspace holds the home folder."""
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - import cycle

    state = sandbox.current_state()
    if state is None or not state.active or state.mechanism != sandbox.MECHANISM_LANDLOCK:
        return ()
    write_roots = sandbox.effective_write_roots(
        sandbox.PROFILE_SHELL, workspace_root=workspace_root
    )
    spec = read_rules.fence_read_spec(sandbox.PROFILE_SHELL, write_roots)
    left = landlock_reads(spec, write_roots, own=False)[1]
    return tuple(path for path in left if read_rules.read_decision(path).asked_for)


def _entry_by_entry(spec: FenceReadSpec, within: Sequence[Path] | None) -> FenceReadSpec:
    """``spec`` with each sign-in folder that has a readable file in it, such as
    ``~/.ssh/config``, closed entry by entry: all of them, or those ``within`` these folders.

    For Codex where Landlock cannot close the folder. Its ``later`` has the folder then: a key
    made there while a child runs is closed to the next one.
    """
    opened = [Path(path) for path in spec.reopened]
    files = [path for path in opened if not path.is_dir()]
    split = [
        folder
        for folder in spec.denied
        if any(file.is_relative_to(folder) for file in files)
        and (within is None or _inside(folder, within))
        and _sign_in(folder)
    ]
    entries = [entry for one in split for entry in read_rules.closed_entries(one, spec.reopened)]
    return replace(
        spec,
        denied=(*(path for path in spec.denied if path not in split), *entries),
        reopened=tuple(str(path) for path in opened if not _inside(path, split)),
        later=(*spec.later, *split),
    )


def codex_reads(
    spec: FenceReadSpec, write_roots: Sequence[Path] | Sequence[str], *, own: bool
) -> tuple[FenceReadSpec, list[str], bool]:
    """``(spec, prefix, enforced)`` of a Codex spawn on Linux.

    ``prefix`` runs the child behind Landlock in Codex's fence. It allows writing the child's own
    territory and nothing else, and reading all but the person's sign-ins, there already or not,
    and a folder in which a file is open. CLIO's other folders are Codex's alone to close, so
    that what CLIO puts beside them stays readable to a child that runs. A child with a
    :class:`ReadProfile` (``own``) gets its whole read list there.

    Where the writable territory holds such a folder with an opened file, it is closed entry by
    entry, and only that one. Without a Landlock that lets files move between folders, every
    folder with something open in it is. A file CLIO then replaces in a folder of its own is
    readable, so the spawn is not ``enforced``.

    The program Codex starts a child with is reopened too when the Codex home is closed
    (:func:`.sandbox_codex_probe.codex_helper_folders`). The home stays closed as a folder,
    not by the names of its secrets: Codex replaces ``auth.json`` and adds files.
    """
    from clio_agent.runtime.sandbox_codex_probe import codex_helper_folders  # noqa: PLC0415

    writes = _real(write_roots)
    # A program renews its sign-in by putting a new file in its place (a Kerberos ticket,
    # ``~/.claude.json``), which a child that was given it has to read: the folder it is in is
    # not allowed entry by entry for that child.
    whole = [*writes, *(path.parent for path in spec.handed if path.is_file() and _sign_in(path))]
    probe = sandbox_landlock.probe_landlock()
    behind = probe.available and (probe.refer_supported or own)
    helper = [str(folder) for folder in codex_helper_folders() if _inside(folder, spec.denied)]
    if not own:
        spec = _entry_by_entry(spec, whole if behind else None)
    spec = replace(spec, reopened=(*spec.reopened, *helper))
    if behind:
        return _behind_landlock(spec, writes, whole, own=own)
    if not spec.reopened:
        return spec, [], True
    opened = [Path(path) for path in spec.reopened]
    if own:
        # The caller is told; what it asked to keep readable stays so.
        asked = [path for path in opened if str(path) not in helper]
        denied = [d for d in spec.denied if not any(path.is_relative_to(d) for path in asked)]
        inside: Sequence[str] = helper
    else:
        denied, inside = list(spec.denied), spec.reopened
    entries = [entry for path in denied for entry in read_rules.closed_entries(path, inside)]
    # A Block rule closes its folder in Codex's profile too, where it would hide the opened one.
    split = [d for d in denied if any(Path(path).is_relative_to(d) for path in inside)]
    handed = (*spec.handed, *split)
    return replace(spec, denied=tuple(entries), reopened=(), handed=handed), [], False


def _behind_landlock(
    spec: FenceReadSpec, writes: Sequence[Path], whole: Sequence[Path], *, own: bool
) -> tuple[FenceReadSpec, list[str], bool]:
    """:func:`codex_reads` with Landlock inside. The folders ``whole`` are read as they are,
    whatever appears at their top."""
    opened = [Path(path) for path in spec.reopened]
    files = [path for path in opened if not path.is_dir()]
    holding = [d for d in spec.denied if any(file.is_relative_to(d) for file in files)]
    wanted = [d for d in spec.denied if (own or d in holding or _sign_in(d)) and not d.is_socket()]
    # What Landlock leaves to Codex, and of that what a new file opens: a place where nothing
    # is, and a file, which its program saves by putting a new one there.
    left = _not_split(wanted, whole, own=own)
    missed = _not_split(spec.later, whole, own=own)
    shut = [path for path in (*wanted, *spec.later) if path not in left and path not in missed]
    replaced = [path for path in left if _sign_in(path) and not path.is_dir()]
    reads = _allow_list(spec, shut, writes, own=own)
    prefix = sandbox_landlock.landlock_shim_prefix(writes, reads=reads)
    others = [d for d in spec.denied if d not in holding]
    stuck = [d for d in holding if d in left]
    spec = replace(spec, denied=tuple(others), later=tuple(dict.fromkeys((*missed, *replaced))))
    if not stuck:
        return spec, prefix, True
    entries = [e for d in stuck for e in read_rules.closed_entries(d, spec.reopened)]
    return (
        replace(
            spec,
            denied=tuple(dict.fromkeys((*others, *entries))),
            reopened=tuple(str(path) for path in opened if _inside(path, others)),
            handed=(*spec.handed, *stuck),
        ),
        prefix,
        False,
    )


__all__ = ["codex_reads", "landlock_reads", "open_to_commands"]
