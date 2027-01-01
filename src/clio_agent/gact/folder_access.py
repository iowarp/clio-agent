"""Human-approved folder access on the existing permission ledger.

Built-in file tools run in process and shell children are confined per invocation.
An approved root therefore takes effect before dispatch, without closing a fleet
leased by the current turn. Persistent external servers retain drain-aware restart.
"""

from __future__ import annotations

import platform
import threading
import uuid
from collections.abc import Callable, Container, Mapping
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact import permission_timeout
from clio_agent.gact.call_ledger import answer_of
from clio_agent.gact.code_task_context import question_cancel_token
from clio_agent.gact.gate_decision import GateDecision
from clio_agent.gact.permission_comment import person_comment
from clio_agent.gact.permission_delivery import publish_permission_event, publish_waiting_call
from clio_agent.gact.permission_evidence import permission_identity
from clio_agent.gact.runtime.retention import enforce_dict_bound
from clio_agent.runtime import read_rules, sign_ins
from clio_agent.runtime.check_scope import checked
from clio_agent.tools.file_policy import FileAccessPolicy, FilePolicyError
from clio_agent.tools.tool_observation import call_identity_claimed, peek_call_identity

if TYPE_CHECKING:
    from fastapi import FastAPI

FOLDER_ACCESS_KIND = "folder_access"
FOLDER_RESOLUTION_LOCK = threading.RLock()


def bind_folder_gate(
    app: FastAPI, gate: Callable[..., GateDecision]
) -> Callable[..., GateDecision]:
    """Ground direct permission calls in their session's actual workspace."""

    def grounded(
        name: str,
        args: Mapping[str, Any],
        context: Mapping[str, Any] | None = None,
        *,
        changeable: bool = True,
    ) -> GateDecision:
        from clio_agent.gact.permission_gate import _resolve_tool_session
        from clio_agent.tools.execution import (
            get_active_tool_workspace_root,
            tool_workspace_context,
        )

        if get_active_tool_workspace_root():
            return gate(name, args, context, changeable=changeable)
        _, session = _resolve_tool_session(app)
        workspace = app.state.workspaces.get(getattr(session, "workspace_id", ""))
        with tool_workspace_context(getattr(workspace, "root_path", None)):
            return gate(name, args, context, changeable=changeable)

    return grounded


def requested_folders(name: str, args: Mapping[str, Any]) -> list[str]:
    """The folders this call needs the person's answer for (:func:`_requested`)."""
    return list(_requested(name, args))


def requested_reads(name: str, args: Mapping[str, Any]) -> list[str]:
    """Those of them that an Ask read rule names: exact paths, to read and not to write."""
    return [path for path, rule in _requested(name, args).items() if rule is not None]


@checked
def _requested(name: str, args: Mapping[str, Any]) -> dict[str, read_rules.ReadRule | None]:
    """Return denied folders for declared path arguments, without reading files.

    Each comes with the Ask read rule that names it (CLIO's own folders by default), or
    ``None`` for a folder outside the permitted ones.

    Built-in file tools and the shell name theirs here; any other tool's are the
    arguments its server declares as ``local`` paths (``ai.iowarp.clio/paths``), as they
    apply to this call: a path whose ``remote_when_set`` argument the call sets is on
    another machine and asks for no folder here.
    """
    paths: list[tuple[str, bool]] = []
    declared_reads: set[str] = set()
    if name == "fs_read_file":
        value = args.get("path")
        if isinstance(value, str) and value:
            paths.append((value, False))
            declared_reads.add(value)
    elif name in {"fs_write_file", "fs_edit_file"}:
        value = args.get("path")
        if isinstance(value, str) and value:
            paths.append((value, False))
    elif name in {"fs_list_directory", "fs_search_text", "fs_glob"}:
        value = args.get("path") or "."
        if isinstance(value, str) and value:
            paths.append((value, Path(value).expanduser().is_dir()))
            declared_reads.add(value)
    elif name == "shell_bash":
        cwd = args.get("cwd")
        if isinstance(cwd, str) and cwd:
            # Starting a command somewhere reads there; it grants no write (the fence
            # keeps the workspace's territory for a cwd outside the permitted folders).
            paths.append((cwd, True))
            declared_reads.add(cwd)
        declared = args.get("access_paths") or []
        if not isinstance(declared, list) or not all(isinstance(p, str) and p for p in declared):
            raise ValueError("access_paths must contain non-empty file or folder paths")
        paths.extend((p, Path(p).expanduser().is_dir()) for p in declared)
    else:
        from clio_agent.tools.tool_path_contract import (  # noqa: PLC0415
            ACCESS_READ,
            MACHINE_LOCAL,
            call_paths,
        )

        for _arg, spec, value in call_paths(name, args):
            if spec.machine == MACHINE_LOCAL and isinstance(value, str) and value:
                if "://" not in value:  # a URL is not a file on this computer
                    paths.append((value, Path(value).expanduser().is_dir()))
                    if spec.access == ACCESS_READ:
                        declared_reads.add(value)
        if not paths:
            return unclosed_reads(name, args)
    policy = FileAccessPolicy.from_env()
    folders: dict[str, read_rules.ReadRule | None] = unclosed_reads(name, args)
    if name == "shell_bash" and not args.get("outside_sandbox"):
        folders |= _named_reads(str(args.get("command") or ""), args.get("cwd"))
    for raw, directory in paths:
        path = Path(raw).expanduser()
        # Grounding normally happens at dispatch; keep direct gate callers consistent.
        if not path.is_absolute():
            from clio_agent.tools.execution import get_active_tool_workspace_root

            path = Path(get_active_tool_workspace_root() or Path.cwd()) / path
        # Reads follow the person's read rules (one rule with the shell's fence): a
        # blocked path is refused typed and never offered; a path no rule allows asks
        # for its folder. Writes ask for theirs, and a shell command's declared paths are
        # what it writes, moves or deletes.
        reads = raw in declared_reads
        shell_declared = name == "shell_bash" and not reads
        try:
            policy._check_connected_storage(
                path, field="path", write=not reads and not shell_declared
            )
        except FilePolicyError as exc:
            if exc.code == read_rules.REASON_READ_BLOCKED:
                continue  # never a folder to offer: the tool or the fence refuses it, typed
            raise
        from clio_agent.tools.file_policy import _has_symlink

        if not policy.allow_symlinks and _has_symlink(path):
            raise PermissionError("Use a real path; folder approval cannot override symlink policy")
        path = path.resolve(strict=False)
        if not reads and not shell_declared and _asked_by_itself(path, policy):
            continue
        if reads:
            permitted = (*policy.allowed_roots, *policy.write_roots)
            decision = read_rules.read_decision(path, permitted)
            if decision.asked_for:
                folders.setdefault(str(path), decision.rule)
                continue
            if decision.action != read_rules.ACTION_ASK or policy.allows_source_read(path):
                continue
            folder = path if directory or path.is_dir() else path.parent
            folders.setdefault(str(folder))
            continue
        if shell_declared:
            # What the person is asked about before a read, a command declares the same way
            # (its denied read names it). Reading is asked first; a write asks on its own.
            decision = read_rules.read_decision(path)
            if decision.asked_for:
                folders.setdefault(str(path), decision.rule)
                continue
            if read_rules.opened_by_answer(path):
                continue
            if policy.allows_source_read(path):
                continue  # a downloaded source the command only reads
            # Unapproved protected paths still cannot acquire a writable root grant.
            policy._check_connected_storage(path, field="path", write=True)
        folder = path if directory else path.parent
        try:
            policy._ensure_allowed(folder, field="path")
        except FilePolicyError as exc:
            if exc.code != "outside_allowed_roots":
                raise
            folders.setdefault(str(folder))
    return folders


#: The tools that run what the agent writes, in the sandbox.
_RUNS_CODE = frozenset({"shell_bash", "run_code", "run_python"})


def unclosed_reads(name: str, args: Mapping[str, Any]) -> dict[str, read_rules.ReadRule | None]:
    """What this call could read unseen, though the person is asked about it: what the sandbox
    of this computer cannot close to a command (:func:`.sandbox_linux_reads.open_to_commands`).

    So they are asked before the first one runs, and their yes is the rule that opens it.
    """
    from clio_agent.runtime.sandbox_linux_reads import open_to_commands  # noqa: PLC0415
    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415

    if name not in _RUNS_CODE or args.get("outside_sandbox"):
        return {}
    root = str(get_active_tool_workspace_root() or Path.cwd())
    return {str(path): read_rules.read_decision(path).rule for path in open_to_commands(root)}


def _asked_by_itself(path: Path, policy: FileAccessPolicy) -> bool:
    """Whether writing ``path`` is a question of its own, for one call and no folder
    (:mod:`clio_agent.gact.plugin_place_question`)."""
    from clio_agent.runtime.plugin_places import place_of  # noqa: PLC0415 - import cycle

    return place_of(path, (*policy.allowed_roots, *policy.write_roots)) is not None


def _named_reads(command: str, cwd: Any) -> dict[str, read_rules.ReadRule | None]:
    """The paths a command names that the person is asked about first.

    Asked before it runs: the sandbox hides them, so the command would only report a file
    that is there as missing. Where it names files, the question is about those and not the
    folders beside them (``ls -ld``): a yes to one file is not a yes to every conversation.
    """
    from clio_agent.runtime.command_paths import named_paths  # noqa: PLC0415
    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415

    base = cwd if isinstance(cwd, str) and cwd else get_active_tool_workspace_root()
    asked: dict[str, read_rules.ReadRule | None] = {}
    answered = False
    for named in named_paths(command, Path(base or Path.cwd()).expanduser()):
        path = named.resolve(strict=False)
        decision = read_rules.read_decision(path)
        if decision.asked_for:
            asked.setdefault(str(path), decision.rule)
        elif not path.is_dir() and read_rules.opened_by_answer(path):
            answered = True
    files = {path: rule for path, rule in asked.items() if not Path(path).is_dir()}
    if files or answered:
        return files
    return {
        path: rule
        for path, rule in asked.items()
        if not any(other != path and Path(path).is_relative_to(other) for other in asked)
    }


#: The answers to a question about reading: for this conversation, or from now on.
READ_ANSWERS = ("deny", "allow_session", "allow_workspace")


def read_question(paths: list[str]) -> str:
    """The title of a question about reading ``paths``."""
    return f"Allow reading {', '.join(_spoken(path) for path in paths)}?"


def _spoken(path: str) -> str:
    """A key or sign-in of the person's in plain words; a file by its name; a folder whole,
    since CLIO's folders share one name."""
    if said := sign_ins.spoken(path):
        return said
    if not Path(path).is_dir():
        return Path(path).name or path
    try:
        return str(Path("~") / Path(path).relative_to(Path.home()))
    except (RuntimeError, ValueError):
        return path


def read_reason(paths: list[str], unclosed: Container[str] = ()) -> str:
    """Why CLIO asks before ``paths`` are read, from the rule that says so; of those in
    ``unclosed``, that the sandbox cannot close them."""
    if any(path in unclosed for path in paths):
        return (
            "The sandbox on this computer cannot close a folder inside the ones a command may "
            "change, and this workspace holds these. So any command or script the agent runs here "
            "could read them, use your sign-ins as you and copy them. Without your yes none runs. "
            "Opening a workspace that does not hold them needs no such yes, nor does CLIO's full "
            "sandbox: `clio sandbox setup`."
        )
    rules = [read_rules.read_decision(path).rule for path in paths]
    shipped = (read_rules.CLIO_FOLDERS, read_rules.SIGN_INS)
    named = next((r for r in rules if r is not None and r.pattern not in shipped), None)
    if named is None and any(r is not None and r.pattern == read_rules.SIGN_INS for r in rules):
        return (
            "CLIO asks before the agent reads your keys and sign-ins. What it runs could then use "
            "them as you, and copy them."
        )
    if named is None:
        return "CLIO asks before the agent reads CLIO's own settings, conversations and logs."
    why = f" ({named.reason})" if named.reason else ""
    return f"Your read rule for {named.pattern} asks before this is read{why}."


def _folder_reason(name: str, args: Mapping[str, Any]) -> str:
    """CLIO's reason on the card: a read the read rules don't allow, or a write."""
    if name in {"fs_read_file", "fs_list_directory", "fs_search_text", "fs_glob"} or (
        name == "shell_bash" and not args.get("access_paths")
    ):
        if not read_rules.reads_anywhere():
            return (
                "Reading anywhere is turned off in your read rules, and this operation "
                "reads outside the workspace's permitted folders."
            )
    return "This operation needs a path outside the workspace's permitted folders."


def request_folder_access(
    app: FastAPI, sid: str, session: Any, name: str, args: Mapping[str, Any], folders: list[str]
) -> GateDecision:
    """Park the original operation until a human grants its exact folders or declines.

    Paths a read rule asks about are their own question, first: a yes there lets this
    conversation or this workspace read them, and gives no write access.
    """
    reads = [folder for folder in folders if folder in requested_reads(name, args)]
    rest = [folder for folder in folders if folder not in reads]
    if reads:
        answer = _ask(app, sid, session, name, args, reads, reading=True)
        if answer != "allow" or not rest:
            return answer
        written = _ask(app, sid, session, name, args, rest, reading=False)
        written.answers = (*answer.answers, *written.answers)
        return written
    return _ask(app, sid, session, name, args, rest, reading=False)


def _open_offer(app: FastAPI, sid: str, folders: list[str]) -> str:
    """The id of the question a stopped command left open about these paths, or ``""``.

    The call now asking takes that question over, so the person sees one card.
    """
    from clio_agent.gact.sandbox_folder_offer import ORIGIN_SANDBOX_BOUNDARY  # noqa: PLC0415

    for pid, row in list(app.state.permissions.items()):
        if (
            row.get("origin") == ORIGIN_SANDBOX_BOUNDARY
            and row.get("status") == "pending"
            and row.get("session_id") == sid
            and row["access"]["access"] == "read"
            and set(row["access"]["folders"]) <= set(folders)
        ):
            return str(pid)
    return ""


def _ask(
    app: FastAPI,
    sid: str,
    session: Any,
    name: str,
    args: Mapping[str, Any],
    folders: list[str],
    *,
    reading: bool,
) -> GateDecision:
    from clio_agent.gact.runtime.grant_resolver import resolve

    wid = str(getattr(session, "workspace_id", "") or "")
    if not sid or not wid or app.state.workspaces.get(wid) is None:
        return GateDecision.deny("Folder access needs an active workspace and user approval")
    cancelled = question_cancel_token(app, sid)
    for folder in folders:
        if (
            resolve(
                "fs_root",
                folder,
                policies=getattr(app.state, "permission_policies", []),
                session_id=sid,
                workspace_id=wid,
                path=folder,
            )
            == "deny"
        ):
            return GateDecision.deny(f"Folder access denied by policy: {folder}")
    pid = _open_offer(app, sid, folders) if reading else ""
    pid = pid or f"perm_{uuid.uuid4().hex[:12]}"
    event = threading.Event()
    # The held call's own identity: the waiting row it projects now is the row that
    # later runs, finishes or is denied (and links the permission to it).
    call_id = peek_call_identity()
    running = call_identity_claimed()
    row: dict[str, Any] = {
        "id": pid,
        "kind": FOLDER_ACCESS_KIND,
        "session_id": sid,
        **permission_identity(app, sid),
        "workspace_id": wid,
        "tool_call": {
            "tool_name": name,
            "input": dict(args),
            **({"call_id": call_id} if call_id else {}),
        },
        "summary": read_question(folders)
        if reading
        else "Allow access to another folder?"
        if len(folders) == 1
        else "Allow access to these folders?",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending",
        "actions": list(READ_ANSWERS if reading else ("deny", "allow_workspace")),
        "access": {
            "folders": folders,
            "computer": platform.node(),
            "workspace_id": wid,
            "operation": name,
            "command": str(args.get("command") or ""),
            "paths": [str(args["path"])]
            if "path" in args
            else list(args.get("access_paths") or []),
            "cwd": str(args.get("cwd") or getattr(session, "workspace_root", "") or ""),
            "reason": read_reason(folders, unclosed=set(unclosed_reads(name, args)))
            if reading
            else str(args.get("access_reason") or _folder_reason(name, args)),
            "access": "read" if reading else "read_write",
            "scope": "workspace",
        },
    }
    from clio_agent.gact.unattended import grant_folders, is_unattended  # noqa: PLC0415

    if reading and is_unattended(app, sid):
        if (alone := _read_alone(app, sid, row)) is not None:
            return alone
    elif grant_folders(app, sid, row):
        # A script's run: folders are granted like any permission (deny rules held above).
        return GateDecision.allow()
    # Human resolution may run immediately after the row becomes visible.
    app.state.permission_events[pid] = event
    app.state.permissions[pid] = row
    enforce_dict_bound(app, app.state.permissions, "permissions", session_id=sid)
    publish_permission_event(app, "permission.requested", owner_session_id=sid, payload=row)
    if call_id:
        publish_waiting_call(app, row)
    if decision := permission_timeout.wait_for_permission(
        app, pid, row, event, tool_name=name, cancelled=cancelled
    ):
        return decision
    answers = (answer_of(row),)
    comment = person_comment(row.get("comment"))
    if row.get("action") in ("allow_session", "allow_workspace"):
        # Recheck immediately before dispatch; a concurrent revoke is not an approval.
        still = requested_folders(name, args)
        if not any(folder in still for folder in folders):
            if running and call_id:  # a call already running reads as running again
                publish_waiting_call(app, row, resumed=True)
            return GateDecision.allow(
                note=f"The person allowed the folder access and commented: {comment}"
                if comment
                else "",
                answers=answers,
            )
        return GateDecision.deny(
            "Folder access was revoked before the operation could start", answers=answers
        )
    said = f" They said: {comment}" if comment else ""
    if reading:
        return GateDecision.deny(
            f"The person declined reading {', '.join(folders)}, so this did not run. "
            f"{row['access']['reason']} It exists: do not report it as missing. Do not try another "
            f"way to read it; continue without it or say what you need from it.{said}",
            answers=answers,
        )
    return GateDecision.deny(
        "The user declined folder access. Do not retry that path without a new user request; "
        f"continue with permitted files or explain the alternative.{said}",
        answers=answers,
    )


def _read_alone(app: FastAPI, sid: str, row: dict[str, Any]) -> GateDecision | None:
    """What a script's run does with a question about reading; ``None``: it waits for a person
    (:mod:`clio_agent.gact.unattended_trust`)."""
    from clio.settings import UnattendedTrust  # noqa: PLC0415
    from clio_agent.gact import unattended_trust  # noqa: PLC0415
    from clio_agent.gact.unattended import grant_folders  # noqa: PLC0415

    paths = ", ".join(row["access"]["folders"])
    about = unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.file, subject=paths, question=str(row["summary"])
    )
    alone = unattended_trust.answer_alone(app, sid, about)
    if alone is UnattendedTrust.ask:
        return None
    if alone is UnattendedTrust.refuse:
        return GateDecision.deny(
            unattended_trust.refused_message(f"reading {paths}"),
            reason=unattended_trust.REASON_REFUSED,
        )
    grant_folders(app, sid, row, noted=True)
    return GateDecision.allow()


def apply_folder_permission(
    app: FastAPI,
    row: dict[str, Any],
    action: str,
    grantor: str,
    *,
    grant: Callable[[str], dict[str, Any]] | None = None,
) -> None:
    """Apply actual workspace/sandbox grants before publishing approval or waking dispatch.

    ``grant`` applies one folder in place of the workspace's lasting grant (a script's run,
    whose grant ends with it).
    """
    if action not in row["actions"]:
        raise ValueError(f"This question takes one of: {', '.join(row['actions'])}")
    if action == "deny":
        return
    if grantor != "user":
        raise PermissionError("Only the user can add a permitted folder")
    from fastapi import HTTPException

    from clio_agent.gact.runtime.grant_resolver import resolve

    if app.state.workspaces.get(row["workspace_id"]) is None:
        raise HTTPException(status_code=409, detail="This workspace no longer exists")
    if _reissue_if_moved(app, row):
        raise HTTPException(
            status_code=409,
            detail="This folder resolves to a different place now. The request shows the "
            "folder it reaches; review it and answer again.",
        )
    for folder in row["access"]["folders"]:
        if (
            resolve(
                "fs_root",
                folder,
                policies=getattr(app.state, "permission_policies", []),
                session_id=row["session_id"],
                workspace_id=row["workspace_id"],
                path=folder,
            )
            == "deny"
        ):
            raise HTTPException(
                status_code=403, detail="Current policy denies access to this folder"
            )
    if row["access"]["access"] == "read":
        row["access_results"] = [
            _allow_reading(app, row, folder, action) for folder in row["access"]["folders"]
        ]
        return
    if grant is None:
        grant = partial(
            _grant_to_workspace, app, row["workspace_id"], grantor=grantor, permission=row["id"]
        )
    row["access_results"] = [grant(folder) for folder in row["access"]["folders"]]


def _allow_reading(app: FastAPI, row: dict[str, Any], path: str, action: str) -> dict[str, Any]:
    """Keep a yes to reading ``path`` as a read rule, for the conversation or the workspace.

    It is an ordinary rule in Settings > Permissions, which the person can remove.
    """
    from clio_agent.gact.runtime.default_read_rules import (  # noqa: PLC0415
        restart_fleets_on_read_change,
    )
    from clio_agent.gact.runtime.grant_resolver import KIND_READ  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
        _appended,
        _flush_permission_policies,
    )

    once = action == "allow_session"
    workspace = app.state.workspaces.get(row["workspace_id"])
    before = list(app.state.permission_policies)
    policy = _appended(
        app,
        {
            "kind": KIND_READ,
            "scope": "session" if once else "workspace",
            "scope_id": row["session_id"] if once else row["workspace_id"],
            "path_pattern": path,
            "action": "allow",
            "created_from_permission_id": row["id"],
            "metadata": {}
            if once
            else {read_rules.WORKSPACE_ROOT: str(getattr(workspace, "root_path", "") or "")},
        },
    )
    _flush_permission_policies(app)
    if not once:
        # A server's fence is composed when it starts; a conversation's answer is not its.
        restart_fleets_on_read_change(app, before, app.state.permission_policies)
    from clio_agent.gact.sandbox_folder_offer import settle_offers_for_grant  # noqa: PLC0415

    asked_here = row["session_id"] if once else ""
    row["status"] = "answered"  # this row is being resolved by its own answer
    settle_offers_for_grant(app, row["workspace_id"], path, reading_in=asked_here)
    return {"granted": True, "pattern": path, "scope": policy["scope"]}


def _grant_to_workspace(
    app: FastAPI, workspace_id: str, folder: str, *, grantor: str, permission: str
) -> dict[str, Any]:
    from clio_agent.gact.runtime.grants import apply_root_grant  # noqa: PLC0415

    return apply_root_grant(
        app, workspace_id, folder, grantor=grantor, created_from_permission_id=permission
    )


def _reissue_if_moved(app: FastAPI, row: dict[str, Any]) -> bool:
    """Re-ask the same request for the folders its paths reach now; whether it moved.

    A grant applies to the canonical folder, so a shown path that resolves elsewhere
    (a symlink, or a target swapped since the ask) is never granted on the old answer.
    The card stays open and answerable: it is published again under its own id with the
    folders it would grant, and a held call keeps waiting on the same request.
    """
    shown = list(row["access"]["folders"])
    reached = list(dict.fromkeys(str(Path(folder).resolve()) for folder in shown))
    if reached == shown:
        return False
    row["access"]["folders"] = reached
    row["access"]["requested_folders"] = shown
    row["summary"] = (
        read_question(reached)
        if row["access"]["access"] == "read"
        else "Allow access to another folder?"
        if len(reached) == 1
        else "Allow access to these folders?"
    )
    row["reissued_at"] = datetime.now(timezone.utc).isoformat()
    publish_permission_event(
        app, "permission.requested", owner_session_id=str(row["session_id"]), payload=row
    )
    return True
