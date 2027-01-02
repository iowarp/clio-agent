"""What a tool may read: the person's read rules, one answer for every reader (owner module).

Reads are governed by ordinary permission rules of kind ``fs_read`` in the same store
Settings > Permissions shows (``permission_policies.json``). CLIO seeds four of them, which
the person may edit or remove like any other rule:

* ``read-anywhere``: Allow, path ``*``. Tools read anywhere on the computer.
* ``read-stored-secrets``: Block, path :data:`STORED_SECRETS`. Sign-in tokens and API keys
  (CLIO's secret store ``storage-auth``, the Globus and Obsidian sign-ins, the person's own ``gh``) are never read.
* ``read-clio-folders``: Ask, path :data:`CLIO_FOLDERS`. The person is asked before a tool
  reads CLIO's own settings, trust records, conversations or logs (:mod:`.protected_folders`).
* ``read-sign-ins``: Ask, path :data:`SIGN_INS`. The person is asked before a tool reads a key or
  sign-in of their own: SSH, Git, ``.netrc``, cloud, packages, browsers (:mod:`.sign_ins`).

``sandbox.strict_reads`` (an organization locks it in a managed policy) turns reading
anywhere off whatever the rules say, so only what a caller is permitted is read.

A decision (:func:`read_decision`) is, in order:

1. a Block rule matches: refused with the typed :data:`REASON_READ_BLOCKED`, never a card;
2. an Ask rule matches, and neither an Allow rule that names the path nor a folder the
   person permitted inside it opens it: the person is asked for that path;
3. the path is in the caller's permitted folders (the workspace, its grants, what the
   command runs from): allowed;
4. an Allow rule matches: allowed, without asking;
5. otherwise the read asks for the folder (``outside_allowed_roots``).

A rule scoped to a conversation or a workspace (what the person's answer leaves) counts only
there (:func:`_applies`).

A Block rule whose path is ``*`` blocks nothing by itself; it turns reading anywhere off.

The file tools apply :func:`read_decision`. The OS fence applies the same rules
(:func:`fence_read_spec`): with reading anywhere on, the fenced child reads the whole
computer minus the blocked paths and those it must ask for; with it off, it reads its permitted folders plus what its
command needs to run (its interpreter, the folders on ``PATH`` and the OS's own minimum),
and a read elsewhere fails, is diagnosed (:mod:`.sandbox_diagnosis`) and offers the same
folder card. A Block rule the fence cannot express (a glob in the middle of a path) is
recorded on the spawn as :data:`REASON_READ_RULE_UNFENCED`; a spawn whose fence does not
apply the rules (the floor, and Landlock where a protected folder is inside the child's
writable territory) records :data:`REASON_READ_RULE_UNENFORCED`.

A child that must read less than an ordinary tool gets a :class:`ReadProfile`
(:func:`profile_read_spec`); :mod:`.read_profiles` has the ones CLIO uses.
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The permission-rule kind of a read rule.
KIND_FS_READ = "fs_read"
#: The read rule subject naming every stored secret (expanded by :func:`secret_roots`).
STORED_SECRETS = ":stored_secrets"
#: The read rule subject naming CLIO's own folders (:func:`.protected_folders.is_clio_private`).
CLIO_FOLDERS = ":clio_folders"
#: The read rule subject naming the person's own keys and sign-ins (:mod:`.sign_ins`).
SIGN_INS = ":sign_ins"
#: The subject of a row that is no read rule: the person let programs run in a workspace where a
#: fence cannot close what :data:`BESIDE_KEY` of its metadata names (:mod:`.workspace_limits`).
BESIDE_SIGN_INS = ":beside_sign_ins"
BESIDE_KEY = "beside"
#: Typed reason for a read a Block rule refuses (file tools, fence diagnosis).
REASON_READ_BLOCKED = "read_blocked"
#: A spawn whose fence does not apply the read rules records this, never silently.
REASON_READ_RULE_UNENFORCED = "read_rule_unenforced"
#: What a spawn records when its fence applies them.
READ_RULE_ENFORCED = "enforced"
#: Places a fence closes only if they are there when its child starts (:attr:`FenceReadSpec.later`).
REASON_READ_RULE_AT_START = "read_rule_at_start"
#: Block rule paths the fence cannot express; the file tools still apply them.
REASON_READ_RULE_UNFENCED = "read_rule_unfenced"
#: Where the policy file lives when the server's is elsewhere (set by the serving process).
POLICIES_ENV = "CLIO_PERMISSION_POLICIES"
#: The metadata key naming the folder of the workspace a rule was allowed for.
WORKSPACE_ROOT = "workspace_root"
#: The ids CLIO seeds; until seeded, :data:`DEFAULT_READ_RULES` apply as if they were.
READ_ANYWHERE_ID = "read-anywhere"
READ_SECRETS_ID = "read-stored-secrets"
READ_CLIO_FOLDERS_ID = "read-clio-folders"
READ_SIGN_INS_ID = "read-sign-ins"
SECRETS_REASON = "sign-in tokens and API keys"
CLIO_FOLDERS_REASON = "CLIO's own settings, conversations and logs"
SIGN_INS_REASON = "your keys and sign-ins: SSH, Git, cloud, packages, browsers"

ACTION_ALLOW = "allow"
ACTION_BLOCK = "block"
ACTION_ASK = "ask"

_WILDCARDS = frozenset("*?[")
_ALL = frozenset({"*", "**"})


@dataclass(frozen=True)
class ReadRule:
    """One read rule: ``allow``, ``block`` or ``ask``, its path pattern and why."""

    action: str
    pattern: str
    reason: str = ""
    rule_id: str = ""
    #: The conversation this rule is for; empty for every one.
    session: str = ""
    #: The folder of the workspace this rule is for; empty for every one.
    workspace: str = ""


@dataclass(frozen=True)
class ReadDecision:
    """The answer for one path: :data:`ACTION_ALLOW`, ``block`` or ``ask``, and the rule."""

    action: str
    rule: ReadRule | None = None

    @property
    def reason(self) -> str:
        return self.rule.reason if self.rule is not None else ""

    @property
    def asked_for(self) -> bool:
        """Whether an Ask rule names the path, so the question is about it and not its folder."""
        return self.action == ACTION_ASK and self.rule is not None


@dataclass(frozen=True)
class ReadProfile:
    """What one child may read, for a child that is trusted less than an ordinary tool.

    It reads everything but ``denied``, or with ``strict`` only ``roots`` and what a program
    needs to start. ``roots`` stay readable under a denied folder, and so does the territory
    the child writes. The person's Block rules apply on top. ``contained`` is a plugin's
    process, which Windows runs in a container of its own where it can
    (:mod:`.windows_containers`): there it reads ``roots`` alone, ``strict`` or not.
    """

    denied: tuple[Path, ...] = ()
    roots: tuple[Path, ...] = ()
    strict: bool = False
    contained: bool = False
    #: In a container: what it writes instead of the territory it has in a fence without one.
    writes: tuple[Path, ...] | None = None
    #: In a container: the command line to try there, where CLIO starts its own helper around it.
    line: tuple[str, ...] = ()


@dataclass(frozen=True)
class FenceReadSpec:
    """What a fenced child reads: everything (``anywhere``) or ``roots``, minus ``denied``.

    ``reopened`` are the paths that stay readable under a denied folder. ``handed`` are the
    denied folders this one child may read (:mod:`.clear_secrets`); ``denied`` leaves them out.
    ``later`` are closed places where nothing is yet: a key the person makes while the child
    runs. A fence that rules on what exists cannot name them (:mod:`.sandbox_linux_reads`).
    """

    anywhere: bool
    roots: tuple[str, ...] = ()
    denied: tuple[Path, ...] = ()
    unfenced: tuple[str, ...] = ()
    reopened: tuple[str, ...] = ()
    handed: tuple[Path, ...] = ()
    later: tuple[Path, ...] = ()

    def closes(self, paths: Iterable[Path]) -> tuple[Path, ...]:
        """``paths`` that others are denied, less the ones handed to this child."""
        return tuple(path for path in paths if path not in self.handed)


DEFAULT_READ_RULES: tuple[ReadRule, ...] = (
    ReadRule(ACTION_ALLOW, "*", "tools read anywhere on this computer", READ_ANYWHERE_ID),
    ReadRule(ACTION_BLOCK, STORED_SECRETS, SECRETS_REASON, READ_SECRETS_ID),
    ReadRule(ACTION_ASK, CLIO_FOLDERS, CLIO_FOLDERS_REASON, READ_CLIO_FOLDERS_ID),
    ReadRule(ACTION_ASK, SIGN_INS, SIGN_INS_REASON, READ_SIGN_INS_ID),
)


class ReadBlockedError(PermissionError):
    """A read a Block rule refuses (:data:`REASON_READ_BLOCKED`); no card can open it."""

    reason = REASON_READ_BLOCKED

    def __init__(self, path: Path, rule: ReadRule) -> None:
        why = rule.reason or "a Block rule"
        super().__init__(
            f"Reading this is blocked by the read rule {rule.pattern!r} ({why}): {path}"
        )
        self.path = path
        self.rule = rule


# --------------------------------------------------------------------------- #
# The rules, from the permission store.                                        #
# --------------------------------------------------------------------------- #

_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[tuple[int, int], tuple[ReadRule, ...]]] = {}


def policies_path() -> Path | None:
    """The permission-policy file the read rules come from."""
    override = os.environ.get(POLICIES_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    try:
        return paths.server_state_dir() / "permission_policies.json"
    except (paths.HomeDirectoryUnavailable, ValueError):
        return None


def rules_from_policies(
    policies: Iterable[Mapping[str, Any]], seeded: Mapping[str, Any] | None = None
) -> tuple[ReadRule, ...]:
    """The read rules a policy list holds; the defaults for a list CLIO never seeded them in."""
    from clio_agent.gact.runtime.newer_rules import why_not_applied  # noqa: PLC0415 - import cycle

    rules: list[ReadRule] = []
    for policy in policies:
        if str(policy.get("kind") or "") != KIND_FS_READ or why_not_applied(policy):
            continue
        pattern = str(policy.get("path_pattern") or "").strip()
        if not pattern or pattern == BESIDE_SIGN_INS:
            continue
        raw = str(policy.get("action") or "").strip().lower()
        action = ACTION_BLOCK if raw == "deny" else ACTION_ASK if raw == "ask" else ACTION_ALLOW
        metadata = policy.get("metadata") if isinstance(policy.get("metadata"), Mapping) else {}
        assert isinstance(metadata, Mapping)
        rules.append(
            ReadRule(
                action,
                pattern,
                str(metadata.get("reason") or ""),
                str(metadata.get("default_id") or ""),
                session=str(policy.get("scope_id") or "")
                if policy.get("scope") == "session"
                else "",
                workspace=str(metadata.get(WORKSPACE_ROOT) or ""),
            )
        )
    recorded = set(seeded or ())
    missing = [r for r in DEFAULT_READ_RULES if r.rule_id not in recorded]
    return (*rules, *missing)


def _applies(rule: ReadRule) -> bool:
    """Whether a scoped rule is for the conversation and workspace a tool now runs in."""
    if rule.session:
        from clio_agent.runtime.session_scratch import active_session  # noqa: PLC0415 - cycle

        if active_session() != rule.session:
            return False
    if rule.workspace:
        from clio_agent.tools.file_policy import _active_workspace_root  # noqa: PLC0415 - cycle

        active = _active_workspace_root()
        return active is not None and _key(active) == _key(_resolve(rule.workspace))
    return True


def current_rules() -> tuple[ReadRule, ...]:
    """The read rules in force now, for the conversation a tool runs in."""
    return tuple(rule for rule in _stored_rules() if _applies(rule))


def allowed_beside_sign_ins(workspace: str) -> set[str]:
    """What the person let programs of ``workspace`` (its real path) run beside."""
    path = policies_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path is not None else {}
    except (OSError, ValueError):
        return set()  # nothing says that they did
    rows = data.get("policies") if isinstance(data, Mapping) else None
    from clio_agent.gact.runtime.newer_rules import why_not_applied  # noqa: PLC0415 - import cycle

    return {
        str(subject)
        for row in rows or ()
        if isinstance(row, Mapping) and row.get("path_pattern") == BESIDE_SIGN_INS
        if not why_not_applied(row)
        for metadata in [row.get("metadata") or {}]
        if metadata.get(WORKSPACE_ROOT) == workspace and row.get("action") == "allow"
        for subject in metadata.get(BESIDE_KEY) or ()
    }


def _stored_rules() -> tuple[ReadRule, ...]:
    """Every read rule kept (the file is re-read when it changes)."""
    path = policies_path()
    if path is None:
        return DEFAULT_READ_RULES
    try:
        stat = path.stat()
    except OSError:
        return DEFAULT_READ_RULES
    key, signature = str(path), (stat.st_mtime_ns, stat.st_size)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # The server refuses to rewrite an unreadable file too; the shipped rules apply.
        return DEFAULT_READ_RULES
    policies = data.get("policies") if isinstance(data, Mapping) else None
    seeded = data.get("seeded_default_rules") if isinstance(data, Mapping) else None
    rules = rules_from_policies(
        [p for p in policies or () if isinstance(p, Mapping)],
        seeded if isinstance(seeded, Mapping) else None,
    )
    with _CACHE_LOCK:
        _CACHE[key] = (signature, rules)
    return rules


def strict_reads() -> bool:
    """Whether ``sandbox.strict_reads`` limits every child to what it is permitted.

    An organization locks it in a managed policy; a workspace's file cannot set it.
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    return conf.resolve(
        "sandbox.strict_reads",
        env="CLIO_SANDBOX_STRICT_READS",
        default=False,
        cast=conf.as_bool,
    )


def reads_anywhere(rules: Sequence[ReadRule] | None = None) -> bool:
    """Whether an Allow rule covers every path and nothing turns that off."""
    if strict_reads():
        return False
    rules = current_rules() if rules is None else rules
    if any(r.action == ACTION_BLOCK and r.pattern in _ALL for r in rules):
        return False
    return any(r.action == ACTION_ALLOW and r.pattern in _ALL for r in rules)


# --------------------------------------------------------------------------- #
# Matching.                                                                    #
# --------------------------------------------------------------------------- #


def _key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("\\/") + os.sep)


def _resolve(path: Path | str) -> Path:
    try:
        return Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(path).expanduser()


def secret_roots() -> tuple[Path, ...]:
    """Where stored secrets live: CLIO's vault, ``storage-auth``, the plain files other programs
    need (:mod:`.clear_secrets`), and sign-ins it relies on."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    roots: list[Path] = []
    try:
        roots.append(paths.secret_store_path())
        # This home's own folder too, when it uses another home's vault.
        roots.append(paths.user_config_dir() / "storage-auth")
        roots.append(paths.vault_path())
    except (paths.HomeDirectoryUnavailable, ValueError):
        pass
    try:
        roots.append(paths.site_vault_path())
        roots.append(Path.home() / ".config" / "clio" / "vault")
    except (RuntimeError, ValueError):
        pass
    env_vault = os.environ.get("CLIO_VAULT_DIR", "").strip()
    if env_vault:
        roots.append(Path(env_vault).expanduser())
    roots.append(
        Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "obsidian-headless"
        if sys.platform == "linux"
        else Path.home() / ".obsidian-headless"
    )
    from clio_agent.providers.argonne_auth import token_paths  # noqa: PLC0415
    from clio_agent.runtime.clear_secrets import outside_the_store  # noqa: PLC0415
    from clio_agent.runtime.github_cli_account import own_config_folder  # noqa: PLC0415

    roots.extend(Path(token).parent for token in token_paths())
    roots.extend(outside_the_store())
    with contextlib.suppress(RuntimeError):  # an account with no home folder
        roots.append(own_config_folder())  # CLIO adds it to what gh sends, outside
    return tuple(dict.fromkeys(_resolve(root) for root in roots))


def _pattern_matches(pattern: str, target: str) -> bool:
    if pattern in _ALL or _within(target, _key(pattern)):
        return True
    if pattern == STORED_SECRETS:
        return any(_within(target, _key(root)) for root in secret_roots())
    if pattern == CLIO_FOLDERS:
        from clio_agent.runtime.protected_folders import is_clio_private  # noqa: PLC0415

        return is_clio_private(target)
    if pattern == SIGN_INS:
        from clio_agent.runtime.sign_ins import sign_in_at  # noqa: PLC0415

        return sign_in_at(target) is not None
    if not any(ch in _WILDCARDS for ch in pattern):
        return _within(target, _key(_resolve(pattern)))
    return fnmatch.fnmatchcase(target, os.path.normcase(os.path.expanduser(pattern)))


def read_decision(
    path: Path | str,
    permitted: Sequence[Path | str] = (),
    rules: Sequence[ReadRule] | None = None,
) -> ReadDecision:
    """Decide one read of ``path`` for a caller whose permitted folders are ``permitted``."""
    rules = current_rules() if rules is None else rules
    target = _key(_resolve(path))
    for rule in rules:
        if rule.action == ACTION_BLOCK and rule.pattern not in _ALL:
            if _pattern_matches(rule.pattern, target):
                return ReadDecision(ACTION_BLOCK, rule)
    asked = _asked(target, rules)
    if asked is not None:
        return ReadDecision(ACTION_ASK, asked)
    keep = (*runtime_read_roots(), *permitted)
    if any(_within(target, _key(_resolve(root))) for root in keep if str(root)):
        return ReadDecision(ACTION_ALLOW)
    if reads_anywhere(rules):
        return ReadDecision(ACTION_ALLOW, next(r for r in rules if r.pattern in _ALL))
    for rule in rules:
        if rule.action == ACTION_ALLOW and _pattern_matches(rule.pattern, target):
            return ReadDecision(ACTION_ALLOW, rule)
    return ReadDecision(ACTION_ASK)


def _granted() -> tuple[Path, ...]:
    """The folders the person permitted for the workspace a tool now runs in."""
    from clio_agent.tools.file_policy import (  # noqa: PLC0415 - import cycle
        _active_workspace_root,
        _granted_roots_for,
    )

    active = _active_workspace_root()
    return _granted_roots_for(active) if active is not None else ()


def _names(rule: ReadRule, path: Path | str) -> bool:
    """Whether ``path`` is one the Ask rule is about: a grant for it answers the rule.

    A grant for a folder around it (the home folder) does not: nobody asked about this.
    """
    if rule.pattern == CLIO_FOLDERS:
        from clio_agent.runtime.protected_folders import in_clio_folder  # noqa: PLC0415

        return in_clio_folder(path)
    return _pattern_matches(rule.pattern, _key(_resolve(path)))


def _asked(target: str, rules: Sequence[ReadRule]) -> ReadRule | None:
    """The Ask rule that ``target`` must be asked for under, unless the person answered."""
    for rule in rules:
        if rule.action != ACTION_ASK or not _pattern_matches(rule.pattern, target):
            continue
        allowed = any(
            r.action == ACTION_ALLOW
            and r.pattern not in _ALL
            and _pattern_matches(r.pattern, target)
            for r in rules
        )
        if allowed or any(
            _within(target, _key(_resolve(root))) and _names(rule, root) for root in _granted()
        ):
            return None
        return rule
    return None


def opened_by_answer(path: Path | str) -> bool:
    """Whether an Ask rule names ``path`` and a rule the person allowed opened it."""
    target = _key(_resolve(path))
    rules = current_rules()
    asked = any(r.action == ACTION_ASK and _pattern_matches(r.pattern, target) for r in rules)
    return asked and _asked(target, rules) is None


def closed_paths(
    rules: Sequence[ReadRule] | None = None,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """``(closed, open)``: the paths a tool may not read now, and those open inside them.

    The Block rules' paths and what the Ask rules name, less what the person allowed.
    """
    closed, opened = _closed_places(current_rules() if rules is None else rules)
    return tuple(p for p in closed if p.exists()), tuple(p for p in opened if p.exists())


def _closed_places(rules: Sequence[ReadRule]) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """:func:`closed_paths`, with the places where nothing is."""
    shut = [r for r in rules if r.action != ACTION_ALLOW and r.pattern not in _ALL]
    closed, _ = _expand(r for r in shut if r.pattern not in (CLIO_FOLDERS, SIGN_INS))
    opened: list[Path] = []
    for subject in {r.pattern for r in shut} & {CLIO_FOLDERS, SIGN_INS}:
        own, readable = _named_folders(subject)
        closed += own
        opened += readable
    allowed, _ = _expand(r for r in rules if r.action == ACTION_ALLOW and r.pattern not in _ALL)
    asking = [r for r in shut if r.action == ACTION_ASK]
    opened += [
        path for path in (*allowed, *_granted()) if any(_names(rule, path) for rule in asking)
    ]
    return tuple(dict.fromkeys(closed)), tuple(dict.fromkeys(_resolve(o) for o in opened))


def _later(closed: Iterable[Path], opened: Sequence[Path] = ()) -> tuple[Path, ...]:
    """Those of ``closed`` where nothing is yet, for :attr:`FenceReadSpec.later`.

    CLIO's own folders are not among them: it makes the closed ones itself before it starts a
    child, and a fence that had to name each would also close what CLIO puts beside them.
    """
    from clio_agent.runtime.protected_folders import clio_folders  # noqa: PLC0415

    left_out = [_key(one) for one in (*clio_folders(), *opened)]
    return tuple(
        path
        for path in dict.fromkeys(closed)
        if not path.exists()
        and next(one for one in path.parents if one.exists()).is_dir()  # else nothing can come
        and not any(_within(_key(path), one) for one in left_out)
    )


def _named_folders(subject: str) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """``(closed, open)`` of :data:`CLIO_FOLDERS` or :data:`SIGN_INS`."""
    if subject == SIGN_INS:
        from clio_agent.runtime.sign_ins import sign_ins_closed  # noqa: PLC0415

        return sign_ins_closed()
    from clio_agent.runtime.protected_folders import clio_closed  # noqa: PLC0415

    return clio_closed()


def check_read(path: Path | str, permitted: Sequence[Path | str] = ()) -> ReadDecision:
    """:func:`read_decision`, raising :class:`ReadBlockedError` for a blocked read."""
    decision = read_decision(path, permitted)
    if decision.action == ACTION_BLOCK and decision.rule is not None:
        raise ReadBlockedError(_resolve(path), decision.rule)
    return decision


def blocked_roots(rules: Sequence[ReadRule] | None = None) -> tuple[Path, ...]:
    """The existing paths the Block rules name, as a fence denies them."""
    denied, _ = _expand(r for r in (current_rules() if rules is None else rules) if _blocks(r))
    return tuple(p for p in denied if p.exists())


def overlay_excluded_paths(rules: Sequence[ReadRule] | None = None) -> tuple[Path, ...]:
    """Every secret, Block-rule, connected-source, or sandbox-layer path an overlay must skip.

    Combines Block read rules (:func:`secret_roots` + policy Block patterns, whether or not
    already created on disk), :func:`~clio_agent.runtime.report_redaction.secret_locations`
    under ``paths.user_config_dir()``, connected-source denied roots from
    :func:`~clio_agent.runtime.storage_access.storage_access_roots`, and Codex's layer home
    (:func:`~clio_agent.runtime.sandbox_codex_probe.codex_home_dir`).
    """
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.runtime.report_redaction import secret_locations  # noqa: PLC0415
    from clio_agent.runtime.sandbox_codex_probe import codex_home_dir  # noqa: PLC0415
    from clio_agent.runtime.storage_access import storage_access_roots  # noqa: PLC0415

    active_rules = current_rules() if rules is None else rules
    denied, _ = _expand(r for r in active_rules if _blocks(r))
    roots: list[Path] = list(denied)
    try:
        roots.extend(secret_locations(paths.user_config_dir()))
    except (paths.HomeDirectoryUnavailable, ValueError):
        pass
    _, storage_denied = storage_access_roots()
    roots.extend(storage_denied)
    roots.append(codex_home_dir())
    return tuple(dict.fromkeys(_resolve(root) for root in roots))


def _blocks(rule: ReadRule) -> bool:
    return rule.action == ACTION_BLOCK and rule.pattern not in _ALL


def _expand(rules: Iterable[ReadRule]) -> tuple[list[Path], list[str]]:
    """Each rule's folder (``D:/x``, ``D:/x/*``, ``D:/x/**``); patterns no folder expresses."""
    roots: list[Path] = []
    unfenced: list[str] = []
    for rule in rules:
        if rule.pattern == STORED_SECRETS:
            roots.extend(secret_roots())
            continue
        if rule.pattern in (CLIO_FOLDERS, SIGN_INS):
            # As entries, none of which holds a readable one.
            closed, readable = _named_folders(rule.pattern)
            roots.extend(entry for top in closed for entry in closed_entries(top, readable))
            continue
        head, tail = _split_glob(rule.pattern)
        if tail and set(tail.replace("\\", "/").strip("/")) - {"*"}:
            unfenced.append(rule.pattern)
            continue
        if head:
            roots.append(_resolve(head))
    return roots, unfenced


#: A file CLIO writes beside its final name and renames or removes at once.
_IN_PASSING = re.compile(r"\.(?:tmp|partial)\b")
#: How old such a file is when nobody writes it any more: then it is closed like the rest.
_LEFT_BEHIND_S = 60.0


def closed_entries(folder: Path | str, opened: Iterable[Path | str]) -> list[Path]:
    """What closes ``folder`` when something in it stays open: its entries, one by one.

    A fence that is given these fails to start when one is gone by then, so none is named that
    another program's end removes: a spawn's own Codex profile, which is no secret, and a file
    that is just being replaced. Close a folder whole wherever nothing in it has to stay open.
    """
    from clio_agent.runtime.landlock_exec import readable_beside  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.sandbox_codex_profile import CODEX_LAYER_GLOB  # noqa: PLC0415

    def stays(path: Path) -> bool:
        if path.match(CODEX_LAYER_GLOB):
            return False
        try:
            age = time.time() - path.lstat().st_mtime
        except OSError:
            return False
        return age > _LEFT_BEHIND_S or not _IN_PASSING.search(path.name)

    inside = [str(path) for path in opened]
    return [path for path in map(Path, readable_beside(str(folder), inside)) if stays(path)]


def _split_glob(pattern: str) -> tuple[str, str]:
    """``pattern`` cut before the first path part holding a wildcard."""
    parts = Path(os.path.expanduser(pattern)).parts
    for index, part in enumerate(parts):
        if any(ch in _WILDCARDS for ch in part):
            head = str(Path(*parts[:index])) if index else ""
            return head, "/".join(parts[index:])
    return pattern, ""


# --------------------------------------------------------------------------- #
# What a tool runs from, and what a fenced command reads.                      #
# --------------------------------------------------------------------------- #


def runtime_read_roots() -> tuple[Path, ...]:
    """What every tool reads to run, whatever the rules: CLIO's interpreter, package and
    caches (MCP environments, the ParaView client, fleet venvs), the plugin store and
    connected-source copies."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    keep = [Path(sys.prefix), Path(sys.base_prefix), Path(__file__).resolve().parents[1]]
    try:
        from clio_agent.tools.prebuilt_plugin_envs import (  # noqa: PLC0415
            runtime_prebuilt_plugin_envs_dir,
        )

        prebuilt_envs = runtime_prebuilt_plugin_envs_dir()
        if prebuilt_envs is not None:
            keep.append(prebuilt_envs)
    except OSError:
        pass
    try:
        from clio_agent.gact.storage.cluster_resource_graph import (  # noqa: PLC0415
            resolve_storage_root,
        )

        default_sources = paths.user_data_dir() / "connected-sources"
        resolved_sources = resolve_storage_root(default_sources)
        keep += [
            paths.user_cache_dir(),
            paths.mcp_build_cache_dir(provision=False),
            paths.shared_uv_cache_dir(provision=False),
            paths.plugin_store_dir(provision=False),
            paths.kit_data_dir(),
            default_sources,
            *([] if resolved_sources == default_sources else [resolved_sources]),
        ]
    except (paths.HomeDirectoryUnavailable, ValueError):
        pass
    return tuple(keep)


def command_read_roots(
    command: str, args: Sequence[str] = (), *, path_folders: bool = True
) -> tuple[Path, ...]:
    """The folders a command needs to start: its program's and every program it names
    (a venv's base interpreter too), and with ``path_folders`` each folder on ``PATH``."""
    found: list[Path] = []
    for item in (command, *args):
        if not item or len(item) > 4096 or "\n" in item:
            continue
        candidate = Path(item)
        program = shutil.which(item) if not candidate.is_absolute() else item
        if program is None or not _is_file(Path(program)):
            continue
        # As it is spelled and where it leads: a venv's Python is a link to its base's.
        found.extend(_program_roots(Path(program)))
        found.extend(_program_roots(_resolve(program)))
    for entry in os.environ.get("PATH", "").split(os.pathsep) if path_folders else ():
        if entry.strip() and _is_dir(Path(entry)):
            found.append(_resolve(entry))
    return tuple(dict.fromkeys(found))


def _program_roots(program: Path) -> list[Path]:
    roots = [program.parent]
    venv = program.parent.parent
    config = venv / "pyvenv.cfg"
    if program.parent.name in ("Scripts", "bin") and _is_file(config):
        roots.append(venv)
        try:
            lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            key, sep, value = line.partition("=")
            if sep and key.strip().lower() == "home" and value.strip():
                for home in (Path(value.strip()), _resolve(value.strip())):
                    roots.append(home.parent if home.name == "bin" else home)
    return roots


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def caller_permitted(profile: str) -> tuple[Path, ...]:
    """The permitted folders of a fenced child of ``profile`` beyond its write roots.

    A per-call child (a shell command, a kernel, a document tool) has what the file tools
    have: the conversation's workspace, its state and cache, grants and scratch. A fleet
    server is shared by every conversation of its workspace, so it has its write roots only.
    """
    if profile == "fleet":
        return ()
    from clio_agent.tools.file_policy import FileAccessPolicy  # noqa: PLC0415 - cycle

    policy = FileAccessPolicy.from_env()
    return (*policy.allowed_roots, *policy.write_roots)


def _handed(rules: Sequence[ReadRule], handed: Sequence[Path | str]) -> tuple[Path, ...]:
    """The closed folders given to one child: ``handed`` and the sign-ins kept inside them, less
    what a rule of the person's blocks beside the stored secrets. A path that is in no stored
    secret, in no :func:`.clear_secrets.program_folders` and no sign-in of the person's opens
    nothing."""
    from clio_agent.runtime import clear_secrets  # noqa: PLC0415
    from clio_agent.runtime.sign_ins import sign_in_at  # noqa: PLC0415

    kept = secret_roots()
    own = [_resolve(path) for path in handed]
    inside = (path for path in kept if any(_within(_key(path), _key(root)) for root in own))
    given = dict.fromkeys((*own, *inside))
    secret = [_key(root) for root in (*kept, *map(_resolve, clear_secrets.program_folders()))]
    return tuple(
        path
        for path in given
        if (
            (path.is_dir() and any(_within(_key(path), root) for root in secret))
            or sign_in_at(path) is not None
        )
        and not any(
            _blocks(rule)
            and rule.pattern != STORED_SECRETS
            and _pattern_matches(rule.pattern, _key(path))
            for rule in rules
        )
    )


def fence_read_spec(
    profile: str,
    write_roots: Sequence[Path | str],
    command: str = "",
    args: Sequence[str] = (),
    *,
    handed: Sequence[Path | str] = (),
    of_plugin: bool = False,
) -> FenceReadSpec:
    """The read side of a fenced spawn, from the rules in force.

    ``handed`` are the closed folders this child may read and no other. A server reads no other
    plugin's data and no service's, whatever the rules say: they are about the agent. For the
    same reason a process ``of_plugin`` reads no sign-in of the person's but one handed to it.
    """
    from clio_agent.runtime import sign_ins  # noqa: PLC0415
    from clio_agent.runtime.clear_secrets import program_folders  # noqa: PLC0415

    programs = tuple(_resolve(path) for path in program_folders() if path.is_dir())
    rules = current_rules()
    if profile == "fleet":
        # A server is shared by every conversation of its workspace.
        rules = tuple(rule for rule in rules if not rule.session)
    _, unfenced = _expand(r for r in rules if _blocks(r))
    closed, readable_in = _closed_places(rules)
    later = _later(closed, readable_in)
    denied = tuple(path for path in closed if path.exists())
    opened = tuple(path for path in readable_in if path.exists())
    if profile == "fleet":
        denied = tuple(dict.fromkeys((*denied, *programs)))
        opened = tuple(
            path
            for path in opened
            if not any(_within(_key(path), _key(program)) for program in programs)
        )
    if of_plugin:
        listed, readable = sign_ins.sign_ins_closed()
        denied = tuple(dict.fromkeys((*denied, *(path for path in listed if path.exists()))))
        later = tuple(dict.fromkeys((*later, *_later(listed))))
        opened = tuple(path for path in opened if sign_ins.sign_in_at(path) is None)
        opened += tuple(path for path in readable if path.exists())
    given = _handed(rules, handed)
    agent, keys = sign_ins.ssh_agent(), sign_ins.ssh_keys()
    if agent is not None and agent.exists():
        # It signs in with the keys, so a command has it once it may read them, and a plugin's
        # server where its card says so. A server the person declared has it by their own word.
        asks = profile != "fleet" and _asked(_key(keys), rules) is not None
        if keys not in given if of_plugin else asks:
            denied += (agent,)
    denied = tuple(path for path in denied if path not in given)
    later = tuple(path for path in later if path not in given)
    opened += tuple(
        path for path in given if any(_within(_key(path), _key(shut)) for shut in denied)
    )
    if reads_anywhere(rules):
        return FenceReadSpec(
            True,
            handed=given,
            denied=denied,
            unfenced=tuple(unfenced),
            reopened=tuple(str(path) for path in opened),
            later=later,
        )
    allowed, unexpressed = _expand(
        r for r in rules if r.action == ACTION_ALLOW and r.pattern not in _ALL
    )
    roots = [
        *(_resolve(root) for root in write_roots),
        *(_resolve(root) for root in caller_permitted(profile)),
        *runtime_read_roots(),
        *sign_ins.certificate_places(),
        *command_read_roots(sys.executable, (command, *args)),
        *allowed,
        *given,
    ]
    existing = [str(root) for root in dict.fromkeys(roots) if root.exists()]
    return FenceReadSpec(
        False,
        handed=given,
        roots=tuple(existing),
        denied=denied,
        unfenced=(*unfenced, *unexpressed),
        reopened=tuple(
            root for root in existing if any(_within(_key(root), _key(o)) for o in opened)
        ),
        later=later,
    )


def profile_read_spec(
    profile: ReadProfile,
    write_roots: Sequence[Path | str],
    command: str = "",
) -> FenceReadSpec:
    """The read side of a fenced spawn that has a :class:`ReadProfile` of its own.

    The person's Block rules win over the profile's roots; the profile's roots, the write
    territory and the folder of the program ``command`` win over the profile's ``denied``.
    A file named in the arguments opens nothing: a profile lists what its child reads.
    """
    from clio_agent.runtime import landlock_exec  # noqa: PLC0415 - only on this path
    from clio_agent.runtime.clear_secrets import plugin_sign_in_folders  # noqa: PLC0415
    from clio_agent.runtime.sign_ins import certificate_places  # noqa: PLC0415

    blocked, unfenced = _expand(r for r in current_rules() if _blocks(r))
    # A plugin that keeps a sign-in in its own data still reads it.
    own = [_key(_resolve(root)) for root in profile.roots]
    kept_by_it = tuple(
        folder
        for folder in map(_resolve, plugin_sign_in_folders())
        if any(_within(_key(folder), root) for root in own)
    )
    blocked = [path for path in blocked if path not in kept_by_it]
    closed = [_resolve(path) for path in (*blocked, *profile.denied)]
    denied = [p for p in dict.fromkeys(closed) if p.exists() and p not in kept_by_it]
    roots = [
        *profile.roots,
        *write_roots,
        # What CLIO's own launch of the child runs from: its interpreter and its package.
        Path(sys.prefix),
        Path(sys.base_prefix),
        Path(landlock_exec.__file__).resolve().parents[1],
        *certificate_places(),
        *command_read_roots(sys.executable, (command,), path_folders=False),
    ]
    # Each root as it is spelled too: a fence that shows only what is listed must show the
    # link a program is started through, not just where it leads.
    spelled = [form for root in roots for form in (Path(root).expanduser(), _resolve(root))]
    kept = [
        str(root)
        for root in dict.fromkeys(spelled)
        if root.exists() and not any(_within(_key(_resolve(root)), _key(p)) for p in blocked)
    ]
    reopened = [
        root
        for root in dict.fromkeys(str(_resolve(root)) for root in kept)
        if any(_within(_key(root), _key(path)) for path in denied)
    ]
    return FenceReadSpec(
        not profile.strict,
        roots=tuple(kept) if profile.strict else (),
        denied=tuple(denied),
        unfenced=tuple(unfenced),
        reopened=tuple(reopened),
        handed=kept_by_it,
        later=_later(closed),
    )


def fence_detail(spec: FenceReadSpec, *, enforced: bool) -> dict[str, Any]:
    """The read rules' outcome on one spawn's record, typed where the fence falls short.

    ``spec.later`` is what the fence left of it: the places it closes only from the start.
    """
    return {
        "read_anywhere": spec.anywhere,
        "read_rule": READ_RULE_ENFORCED if enforced else REASON_READ_RULE_UNENFORCED,
        **({REASON_READ_RULE_UNFENCED: list(spec.unfenced)} if spec.unfenced else {}),
        **({REASON_READ_RULE_AT_START: [str(path) for path in spec.later]} if spec.later else {}),
    }


__all__ = [
    "ACTION_ALLOW",
    "ACTION_ASK",
    "ACTION_BLOCK",
    "BESIDE_KEY",
    "BESIDE_SIGN_INS",
    "CLIO_FOLDERS",
    "CLIO_FOLDERS_REASON",
    "DEFAULT_READ_RULES",
    "KIND_FS_READ",
    "POLICIES_ENV",
    "READ_ANYWHERE_ID",
    "READ_CLIO_FOLDERS_ID",
    "READ_RULE_ENFORCED",
    "READ_SECRETS_ID",
    "READ_SIGN_INS_ID",
    "REASON_READ_BLOCKED",
    "REASON_READ_RULE_AT_START",
    "REASON_READ_RULE_UNENFORCED",
    "REASON_READ_RULE_UNFENCED",
    "SECRETS_REASON",
    "SIGN_INS",
    "SIGN_INS_REASON",
    "STORED_SECRETS",
    "WORKSPACE_ROOT",
    "FenceReadSpec",
    "ReadBlockedError",
    "ReadDecision",
    "ReadProfile",
    "ReadRule",
    "allowed_beside_sign_ins",
    "blocked_roots",
    "closed_entries",
    "caller_permitted",
    "check_read",
    "closed_paths",
    "command_read_roots",
    "current_rules",
    "fence_detail",
    "fence_read_spec",
    "opened_by_answer",
    "overlay_excluded_paths",
    "policies_path",
    "profile_read_spec",
    "read_decision",
    "reads_anywhere",
    "rules_from_policies",
    "runtime_read_roots",
    "secret_roots",
    "strict_reads",
]
