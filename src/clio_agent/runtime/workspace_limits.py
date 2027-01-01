"""What the fence of this computer cannot keep from a program that works in a workspace.

A fence on Linux closes the person's sign-ins to every program the agent starts
(:mod:`.sandbox_linux_reads`). In some workspaces it cannot, and which ones depends on the
computer. Then the person is asked once for that workspace, before the first command, script,
server, hook or plugin there starts (:mod:`clio_agent.gact.workspace_limits_question`), and
:func:`check` keeps each of them from starting until they said yes. :class:`Limits` has the
cases, each with what to do instead (:meth:`Limits.told`).

What CLIO itself keeps is no question. Where the fence cannot close stored secrets that a program
of this user could read, or the access token of CLIO's own server, no program starts
(:func:`require_stored_secrets_closed`).

A yes is a row among the permission rules (:data:`~.read_rules.BESIDE_SIGN_INS`), for the
workspace and for what it was asked about: another sign-in there is another question.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.runtime import read_rules, sandbox_landlock

if TYPE_CHECKING:
    from clio_agent.runtime.sandbox import SandboxResult

#: Why no program starts: stored secrets would be open to it.
REASON_SECRETS_OPEN = "stored_secrets_unprotected"
#: Why a program waits: the person was not asked yet, or said no.
REASON_NOT_ANSWERED = "workspace_not_answered"

#: What a yes covers beside the paths that are open: a renewed ticket, a key made later.
TICKET_RENEWED = "ticket_renewed"
MADE_LATER = "made_later"

_LOCK = threading.Lock()
#: What was allowed with nobody there, until CLIO ends: ``(workspace, what)``.
_FOR_NOW: set[tuple[str, str]] = set()


@dataclass(frozen=True)
class Limits:
    """What a program in one workspace could read that the person is otherwise asked about."""

    #: Sign-ins and CLIO's own folders that are open to it: Landlock alone cannot close a folder
    #: inside one a program writes.
    open_now: tuple[Path, ...] = ()
    #: Kerberos tickets in a file, in a folder every program writes. ``tickets_open``: to read
    #: now; else the one that a renewal puts there while the program runs.
    tickets: tuple[Path, ...] = ()
    tickets_open: bool = False
    #: A key the person makes, or saves again, while the program runs, since the workspace holds
    #: their home folder, or since the kernel is too old to close a place where nothing is yet.
    made_later: bool = False
    old_kernel: bool = False
    #: What gives this computer the stronger fence, where it has only the weaker.
    stronger: str = ""

    @property
    def subjects(self) -> tuple[str, ...]:
        """What a yes has to cover."""
        return (
            *map(str, self.open_now),
            *((TICKET_RENEWED,) if self.tickets else ()),
            *((MADE_LATER,) if self.made_later else ()),
        )

    def told(self) -> list[str]:
        """Each limit in plain words, with what the person can do instead."""
        from clio_agent.runtime.sign_ins import spoken  # noqa: PLC0415 - import cycle

        lines: list[str] = []
        elsewhere = "a conversation whose workspace is a folder inside your home folder"
        if self.open_now:
            named = ", ".join(spoken(path) or str(path) for path in self.open_now)
            lines.append(
                f"They could read and copy {named}: the sandbox of this computer cannot close a "
                f"folder inside the workspace. To keep these closed, start {elsewhere}"
                + (f", or {self.stronger}." if self.stronger else ".")
            )
        if self.tickets:
            named = ", ".join(map(str, self.tickets))
            lines.append(
                f"{_could(self.tickets_open)} your Kerberos ticket, a file in a folder every "
                f"program may write ({named}). To keep it closed, keep your tickets elsewhere: "
                f"{_ticket_elsewhere()}"
            )
        if self.made_later and self.old_kernel:
            lines.append(
                "A key or sign-in you make, or save again, while one of them runs can be read by "
                "it until it ends: this Linux kernel is older than 5.19. A newer one closes that."
            )
        elif self.made_later:
            lines.append(
                "A key or sign-in you make, or save again, while one of them runs can be read by "
                "it, since this workspace holds your home folder. To avoid that, start "
                f"{elsewhere}."
            )
        return lines


def _could(now: bool) -> str:
    return (
        "They could read and use" if now else "One that runs while you renew it could read and use"
    )


def _ticket_elsewhere() -> str:
    """Where a ticket is closed to every program, on this computer."""
    runtime = Path(f"/run/user/{os.getuid()}")
    own = (
        f"run `export KRB5CCNAME=DIR:{runtime}/krb5cc` before `kinit`, "
        if os.access(runtime, os.W_OK)
        else "set KRB5CCNAME to DIR: and a folder of yours that no workspace holds before `kinit`, "
    )
    return (
        own + "or have your administrator set the KCM or KEYRING cache in krb5.conf. Then remove "
        "the old file with `kdestroy` and restart CLIO with that setting."
    )


class WorkspaceNotAnsweredError(PermissionError):
    """A program did not start: the person was not asked about its workspace yet, or said no."""

    reason = REASON_NOT_ANSWERED


class StoredSecretsOpenError(PermissionError):
    """A program did not start: nothing here would keep CLIO's stored secrets from it."""

    reason = REASON_SECRETS_OPEN


def _inside(path: Path, folders: Iterable[Path]) -> bool:
    around = {path, *path.parents}
    return any(folder in around for folder in folders)


def _state() -> SandboxResult | None:
    """The fence of this computer where it has such limits: on Linux alone. macOS' rules on
    paths, and Windows says what it shares on a plugin's card."""
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - import cycle

    state = sandbox.current_state()
    if state is None or not state.active or not sys.platform.startswith("linux"):
        return None
    return state


def limits(workspace: Path | str) -> Limits:
    """What the fence cannot close to the programs of ``workspace``."""
    from clio_agent.runtime.sandbox import MECHANISM_LANDLOCK  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.sign_ins import KERNEL_KEYS, sign_in_at, sign_ins  # noqa: PLC0415
    from clio_agent.tools.file_policy import workspace_allowed_roots  # noqa: PLC0415

    state = _state()
    if state is None:
        return Limits()
    alone = state.mechanism == MECHANISM_LANDLOCK
    # The kernel may be told about a file that is not there only where Landlock lets files move.
    old = not alone and not sandbox_landlock.probe_landlock().refer_supported
    writes = [root.resolve() for root in workspace_allowed_roots(str(workspace))]
    here = [one for one in sign_ins() if _inside(one.path, writes) and one.path != KERNEL_KEYS]
    tickets = tuple(
        one.path
        for one in here
        if one.group == "kerberos" and (one.path.is_file() or one.path in _named_ticket())
    )
    tickets = tuple(path for path in tickets if not read_rules.opened_by_answer(path))
    places = [one.path for one in here if one.group != "kerberos"]
    open_now: tuple[Path, ...] = ()
    if alone:
        open_now = tuple(
            path
            for path in read_rules.closed_paths()[0]
            if _inside(path, writes)
            and path not in tickets
            and not read_rules.opened_by_answer(path)
            and (sign_in_at(path) is not None or read_rules.read_decision(path).asked_for)
        )
    return Limits(
        open_now=open_now,
        tickets=tickets,
        tickets_open=alone,
        made_later=bool(places) or old,
        old_kernel=old and not places,
        stronger=_stronger(state.details) if alone else "",
    )


def _named_ticket() -> tuple[Path, ...]:
    from clio_agent.runtime.sign_ins import kerberos_tickets  # noqa: PLC0415 - import cycle

    value = os.environ.get("KRB5CCNAME", "").strip().upper()
    return () if value.startswith("DIR:") else kerberos_tickets()


def _stronger(details: Mapping[str, Any]) -> str:
    """What to do for Codex's fence, by why this computer has it not."""
    from clio_agent.runtime.sandbox_codex_probe import (  # noqa: PLC0415 - heavy
        REASON_CODEX_LINUX_FENCE_UNAVAILABLE,
    )

    if details.get("codex_skip_reason") == REASON_CODEX_LINUX_FENCE_UNAVAILABLE:
        return (
            "let programs make user namespaces on this computer, which CLIO's stronger sandbox "
            "needs (`sysctl kernel.unprivileged_userns_clone=1`, on Ubuntu 23.10 and newer "
            "`sysctl kernel.apparmor_restrict_unprivileged_userns=0`), and restart CLIO"
        )
    return (
        "install CLIO's stronger sandbox (`npm install -g @openai/codex`) and restart CLIO"
        if not (details.get("codex") or {}).get("installed")
        else ""
    )


# --------------------------------------------------------------------------- #
# The answer.                                                                  #
# --------------------------------------------------------------------------- #


def unanswered(workspace: Path | str) -> Limits | None:
    """The limits of ``workspace`` the person still has to answer for; ``None``: nothing."""
    found = limits(workspace)
    key = str(Path(workspace).expanduser().resolve())
    with _LOCK:
        allowed = {what for where, what in _FOR_NOW if where == key}
    allowed |= read_rules.allowed_beside_sign_ins(key)
    return found if set(found.subjects) - allowed else None


def allow_for_now(workspace: Path | str, subjects: Iterable[str]) -> None:
    """Allow ``subjects`` until CLIO ends, where a setting answered and no person saw a card."""
    key = str(Path(workspace).expanduser().resolve())
    with _LOCK:
        _FOR_NOW.update((key, subject) for subject in subjects)


def check(workspace: Path | str) -> None:
    """Let a program of ``workspace`` start, or say what it waits for.

    Raises:
        StoredSecretsOpenError: CLIO's own secrets would be open to it, which no yes changes.
        WorkspaceNotAnsweredError: The person has not allowed it there.
    """
    if why := refusal(workspace):
        raise StoredSecretsOpenError(why)
    if (found := unanswered(workspace)) is not None:
        raise WorkspaceNotAnsweredError(
            "No command, script, server, hook or plugin runs in this workspace until the person "
            "allows it. CLIO asks them with the next message there, and asks again in a new "
            f"conversation after a no. {' '.join(found.told())} reason={REASON_NOT_ANSWERED}"
        )


# --------------------------------------------------------------------------- #
# What CLIO keeps.                                                             #
# --------------------------------------------------------------------------- #

#: In a folder of stored secrets, what holds none: lists without values, and the encrypted vault.
_NO_SECRET = frozenset({"index.json", "store_preference.json", "vault.json", "vault.v2.enc"})


def refusal(workspace: Path | str) -> str:
    """Why no program may start in ``workspace`` whatever the person says; ``""``: one may."""
    from clio_agent.runtime.sandbox import MECHANISM_LANDLOCK  # noqa: PLC0415 - import cycle
    from clio_agent.tools.file_policy import workspace_allowed_roots  # noqa: PLC0415

    state = _state()
    if state is None or state.mechanism != MECHANISM_LANDLOCK:
        return ""
    writes = [root.resolve() for root in workspace_allowed_roots(str(workspace))]
    try:
        require_stored_secrets_closed(
            [path for path in read_rules.closed_paths()[0] if _inside(path, writes)]
        )
    except StoredSecretsOpenError as exc:
        return str(exc)
    return ""


def require_stored_secrets_closed(left: Sequence[Path]) -> None:
    """Refuse a program to which ``left`` of the closed places stay open, if CLIO's are in them.

    A yes never opens the vault, nor the access token of CLIO's own server.

    Raises:
        StoredSecretsOpenError: A program of this user could read one there.
    """
    from clio_agent.runtime.clear_secrets import server_records  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.sign_ins import sign_in_at  # noqa: PLC0415 - import cycle

    if not left:
        return
    secret = [path for path in read_rules.secret_roots() if sign_in_at(path) is None]
    mine = [path for path in secret if _inside(path, left) or path in left]
    records = {path.resolve() for path in server_records()}
    token = any(path in records and _holds_token(path) for path in mine)
    vaults = _vaults()
    vault = any(_keeps_files(path) for path in mine if path in vaults)
    other = any(_has_secret(path) for path in mine if path not in vaults and path not in records)
    if not (token or vault or other):
        return
    from clio_agent.runtime.sandbox import current_state  # noqa: PLC0415 - import cycle

    what = [
        *(["the secrets in CLIO's vault, which are in files here"] if vault else []),
        *(["the sign-ins CLIO keeps for plugins and services"] if other else []),
        *(["the access key of this CLIO server"] if token else []),
    ]
    state = current_state()
    remedies = ["open a folder inside your home folder as the workspace instead"]
    if stronger := _stronger(state.details if state is not None else {}):
        remedies.append(stronger)
    if vault and not (token or other):
        remedies.append("encrypt the vault (Settings, Accounts), or give CLIO a system keyring")
    raise StoredSecretsOpenError(
        "No command, script, server, hook or plugin runs in this workspace: it holds "
        f"{' and '.join(what)}, and the sandbox of this computer cannot close a folder inside the "
        f"workspace. To work here, {'; or '.join(remedies)}. reason={REASON_SECRETS_OPEN}"
    )


def _vaults() -> set[Path]:
    """Where a vault may be: this home's, its site's, and the two a setting or an older home names."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    named = os.environ.get("CLIO_VAULT_DIR", "").strip()
    found = [paths.secret_store_path(), paths.vault_path(), paths.site_vault_path()]
    found += [Path.home() / ".config" / "clio" / "vault", *([Path(named)] if named else [])]
    return {path.expanduser().resolve() for path in found}


def _keeps_files(vault: Path) -> bool:
    """Whether ``vault`` keeps, or would keep the next, secret in a file of its own."""
    import json  # noqa: PLC0415

    try:
        kept = json.loads((vault / "vault.json").read_text(encoding="utf-8"))
        if kept.get("store") == "owner_file":
            return True
    except (OSError, ValueError, AttributeError):
        pass  # no vault there, or one that says nothing: what is in it says it
    return _has_secret(vault)


def _has_secret(folder: Path) -> bool:
    """Whether ``folder`` has a file that is no list and no lock."""
    try:
        return folder.is_file() or any(
            file.is_file() and file.name not in _NO_SECRET and file.suffix != ".lock"
            for file in folder.rglob("*")
        )
    except OSError:
        return True  # it cannot be looked at: nothing says that it is empty


def _holds_token(records: Path) -> bool:
    """Whether a CLIO server that runs wrote its access token there."""
    import json  # noqa: PLC0415

    import psutil  # noqa: PLC0415

    for record in records.glob("*.json"):
        try:
            said = json.loads(record.read_text(encoding="utf-8"))
            if said.get("bearer_token") and psutil.pid_exists(int(said.get("pid") or 0)):
                return True
        except (OSError, ValueError, AttributeError):
            continue  # another server's that is just being written or removed
    return False


__all__ = [
    "MADE_LATER",
    "REASON_NOT_ANSWERED",
    "REASON_SECRETS_OPEN",
    "TICKET_RENEWED",
    "Limits",
    "StoredSecretsOpenError",
    "WorkspaceNotAnsweredError",
    "allow_for_now",
    "check",
    "limits",
    "refusal",
    "require_stored_secrets_closed",
    "unanswered",
]
