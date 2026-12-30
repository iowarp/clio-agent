"""Unified grant resolver + read-only predicate for the GACT permission model (#1032).

This module is the single matcher behind the permission boundary. The former
``_policy_action_for_tool`` (tool glob + optional path glob) and ``_host_action_for`` (workspace
``host_pattern`` + session-scope leak guard) both delegate to :func:`resolve`, a single
``kind``-discriminated matcher over the SAME row shape — the store already carries every subject
encoding (``tool_name_pattern`` / ``path_pattern`` / ``host_pattern`` + ``scope`` / ``scope_id`` /
``action``), so ``kind`` is a discriminator over existing fields, not a data migration.

Load-bearing invariants preserved verbatim (blast-radius flags 2 & 3):

* :func:`resolve` returns the **RAW action vocabulary**
  (``allow``/``allow_session``/``allow_workspace``/``deny``/``ask``/``""``) — never collapsed,
  because ``_append_permission_policy_from_resolution`` + artifact proposal effects need it.
* **Per-kind scope divergence.** ``kind="domain"`` honours ONLY a WORKSPACE-scoped host row with
  an EXPLICIT matching ``scope_id`` (the fleet-egress leak guard); ``kind="tool"``/``"fs_root"``
  honour session AND workspace scope, treating an empty ``scope_id`` as a scope wildcard.
* **Per-kind admission (B4 #1057).** :func:`_kind_admitted` gates each row FIRST: a domain host
  row can no longer bleed into a ``kind="tool"`` resolve via a stray ``tool_name_pattern: "*"``.

:func:`is_read_only` is the structural first-branch predicate of the tool gate: a purely POSITIVE,
data-driven allowlist (MCP ``readOnlyHint`` annotation OR a static catalog ``read`` tag), with NO
tool-name substring matching — that heuristic is exactly what #1032 deletes.

**Axis scoping (P0.2 #1060).** A row may carry OPTIONAL ``modes``/``on`` (``list[str]``) axes: a
NON-EMPTY axis narrows to matching :func:`resolve` ``mode``/``event``, absent/empty matches any
(pre-P0.2 compatible). Two ``kind`` discriminators ride the tool row shape — :data:`KIND_PLAN_ACL`
(``modes=[plan]``) and :data:`KIND_HOOK` (``on=[PreToolUse]``); P0.2 authors NO plan/hook rules
(P1.1/P2 do). :class:`GrantRecord` round-trips both axes (``tuple[str, ...]``, empty default), so a
grant built via ``to_policy_row()`` keeps its scoping instead of silently widening on persist.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# The full raw action vocabulary a policy row may carry (never collapsed).
from clio_agent.gact.runtime.permission_actions import POLICY_ACTIONS as _VALID_ACTIONS
from clio_agent.gact.runtime.permission_actions import host_pattern_matches
from clio_agent.gact.runtime.plan_acl import (
    PLAN_ACL_ALLOW_TOOL_PRIORITY,
    PLAN_ACL_ARCHITECT_TOOLS,
    PLAN_ACL_DENY_PRIORITY,
    PLAN_ACL_MODES,
    PLAN_ACL_PLAN_FILE_PRIORITY,
    PLAN_ACL_PLAN_TOOLS,
    PLAYBOOK_STEP_DENY_PRIORITY,
    default_plan_acl_rows,
    normalized_plan_acl_path,
    plan_mode_deny_message,
    plans_dir,
    playbook_step_matches,
)
from clio_agent.runtime.relay_sites import RELAY_SITES
from clio_agent.tools.catalog import (
    annotations_are_read_only,
    classification_tags,
    get_tool_entry,
)
from clio_agent.tools.shell_read_only import SHELL_TOOL_NAMES, shell_call_is_read_only

#: Re-exported plan-ACL owner-module symbols (⚑ no accretion — the data/messaging live in
#: :mod:`clio_agent.gact.runtime.plan_acl`) so existing ``grant_resolver.plans_dir`` /
#: ``default_plan_acl_rows`` / ``plan_mode_deny_message`` / ``PLAN_ACL_*`` importers are unchanged.
_PLAN_ACL_MODES = PLAN_ACL_MODES
_normalized_plan_acl_path = normalized_plan_acl_path

#: Grant ``kind`` discriminators over the existing policy-row fields.
KIND_TOOL = "tool"
KIND_DOMAIN = "domain"
KIND_ROOT = "fs_root"
KIND_READ = "fs_read"  # a read rule: a path subject, resolved by runtime.read_rules
#: Axis-scoped kinds (P0.2 #1060): a plan-mode ACL row (typically ``modes=[plan]``) and a hook
#: policy row (typically ``on=[PreToolUse]``). Both ride the SAME row shape as ``kind="tool"``
#: (subject in ``tool_name_pattern``) and are matched by the shared axis step below.
KIND_PLAN_ACL = "plan_acl"
KIND_HOOK = "hook"
#: A site the agent's browser may load (browser plan BR8): a host row like ``domain``, but a
#: different grant (browsing with the person's sign-ins, not a process reaching a host), so it
#: honours session and workspace scope and never answers a ``domain`` resolve.
KIND_BROWSER_HOST = "browser_host"
#: A certificate Chromium does not trust, trusted by the person for one host (browser
#: addendum B): a host row that also names the certificate's SHA-256 SPKI ``fingerprint``, so
#: a device presenting another certificate later is asked about again.
KIND_BROWSER_CERTIFICATE = "browser_certificate"
#: The kinds whose subject is ``host_pattern``.
HOST_KINDS = frozenset({KIND_DOMAIN, KIND_BROWSER_HOST, KIND_BROWSER_CERTIFICATE})
#: A workspace rule's ``scope_id`` that names every workspace. Explicit, because an EMPTY
#: domain ``scope_id`` is what an answer from a workspace-less session leaves, never "all".
ANY_WORKSPACE = "*"
#: The band CLIO's shipped rules sit in: below every rule the person adds or answers, so their
#: own allow or deny for the same host always wins (next_append_priority skips this band).
SHIPPED_RULE_PRIORITY = -1_000_000


def host_pattern_port(host_pattern: str) -> tuple[str, int | None]:
    """Split a domain rule's ``host[:port]`` subject (``github.com:22``, ``[::1]:22``).

    No port (a bare host or IPv6 literal) matches every port. A suffix that is not ASCII digits
    is not a port; validation rejects it on a domain row.
    """

    head, sep, tail = host_pattern.rpartition(":")
    if not sep or not (tail.isascii() and tail.isdigit()):
        return host_pattern, None
    if head.startswith("[") and head.endswith("]"):
        return head[1:-1], int(tail)
    return (host_pattern, None) if ":" in head else (head, int(tail))


#: The full set of explicit ``kind`` discriminators a stored row may declare.
_VALID_KINDS = frozenset(
    {
        KIND_TOOL,
        KIND_DOMAIN,
        KIND_ROOT,
        KIND_READ,
        KIND_PLAN_ACL,
        KIND_HOOK,
        KIND_BROWSER_HOST,
        KIND_BROWSER_CERTIFICATE,
    }
)

#: The tool-axis kinds: all carry their subject in ``tool_name_pattern``, so :func:`_kind_admitted`
#: treats them as interchangeable — a ``plan_acl``/``hook`` row is admissible to a ``kind="tool"``
#: resolve (its ``modes``/``on`` axis narrows). ``domain``/``fs_root`` are kept out (B4 #1057).
_TOOL_AXIS_KINDS = frozenset({KIND_TOOL, KIND_PLAN_ACL, KIND_HOOK})

#: Restrictiveness rank for the same-priority tie-break: higher rank WINS a tie (most
#: restrictive survives). Order (P0.1 #1059): deny > defer > ask > allow_workspace >
#: allow_session > allow. ``defer`` is absent from :data:`_VALID_ACTIONS` today (a row
#: carrying it is skipped as an invalid action) but is ranked here for forward-compat so the
#: tie-break needs no change when the vocabulary grows.
_RESTRICTIVENESS: dict[str, int] = {
    "deny": 6,
    "defer": 5,
    "ask": 4,
    "allow_workspace": 3,
    "allow_session": 2,
    "allow": 1,
}

#: The gate ``context`` kind used for an external MCP tool call. Single-sourced here so the
#: permission gate + routes import one constant and :func:`is_read_only` needs no back-import.
EXTERNAL_MCP_CONTEXT_KIND = "external_mcp"


def _plan_acl_priorities(user_matches: list[tuple[int, str]]) -> dict[str, int]:
    """Return the ``{band: priority}`` map for THIS ``resolve()`` call (P1.1 #1063 + P1.4 #1066).

    The static floor is ``(PLAN_ACL_DENY_PRIORITY, PLAN_ACL_PLAN_FILE_PRIORITY)`` = ``(40, 70)`` --
    the values :func:`default_plan_acl_rows` ships, and what a normal-sized policy store still gets.
    But a persisted store migrates unprioritized legacy USER rows to ``total - index``
    (:func:`_migrated_priority`, P0.1 #1059): past ~60 legacy rows an early row's migrated priority
    EXCEEDS the @40 floor and would outrank the plan-mode deny, letting a stale ``allow`` punch
    through plan/architect (P1.1 adversarial-review finding #1, #1063). Raising the deny to
    ``max(matching user priority) + 1`` -- carve-out one band above THAT -- makes the mode-lock
    structurally unbypassable. ``user_matches`` is the ``(priority, action)`` pairs already collected
    from PERSISTED rows for this call, so an empty list leaves the static floor untouched.
    """

    deny_priority = PLAN_ACL_DENY_PRIORITY
    if user_matches:
        deny_priority = max(deny_priority, max(priority for priority, _ in user_matches) + 1)
    # The allow-band and the plan-file carve-out both sit ABOVE the (possibly-raised) deny, so no
    # user/built-in deny can strand a plan-safe tool or the plan file; the carve-out stays highest.
    allow_tool_priority = max(PLAN_ACL_ALLOW_TOOL_PRIORITY, deny_priority + 1)
    # P1.6b #1068: the operator-playbook narrowing band sits ONE above the plan-tool allow-band, so
    # it can deny a plan-safe tool (web_fetch/ask_user) the allow-band would grant — yet BELOW the
    # plan-file carve-out (now allow_tool+2) so the sole plan-file write always survives. plan_exit
    # is exempt in playbook_step_matches, so raising this band never strands plan mode (anti-lockout).
    playbook_priority = allow_tool_priority + 1
    file_priority = max(PLAN_ACL_PLAN_FILE_PRIORITY, playbook_priority + 1)
    return {
        "deny": deny_priority,
        "allow_tool": allow_tool_priority,
        "playbook": playbook_priority,
        "plan_file": file_priority,
    }


def _plan_acl_default_matches(
    pattern: str, path: str, mode: str, event: str, user_matches: list[tuple[int, str]]
) -> list[tuple[int, str]]:
    """Collect ``(priority, action)`` matches from the built-in plan ACL for a tool call.

    Evaluated only for ``kind="tool"`` resolves whose ``mode`` is plan-restricted (the caller
    gates on :data:`_PLAN_ACL_MODES`). Path-bearing rows match against the NORMALIZED target path
    (:func:`_normalized_plan_acl_path`) to block traversal; tool-only rows match by the tool glob.
    The row's own static ``priority`` field is IGNORED here in favor of the dynamic per-``band``
    priority from :func:`_plan_acl_priorities` (keyed by each row's ``band`` tag) -- computed from
    ``user_matches``, the matching user rows already collected for this same call -- so the
    built-in mode-lock always outranks every user row, never just the static @40/@50/@70 floors.

    F1 narrowing (#1057 B5): ``allow_tool`` is TIGHTEN-ONLY except for ``plan_exit``. A user
    ``deny`` suppresses the allow band for every other Plan/Architect tool, so the deny wins.
    ``plan_exit`` always keeps its allow, preventing the model from being stranded in Plan mode.
    """

    priorities = _plan_acl_priorities(user_matches)
    # F1 (#1057 B5): the allow-band re-allows the plan-safe tools ABOVE the deny so plan mode
    # isn't stranded, but only ``plan_exit`` MUST stay reachable (anti-lockout). For the other
    # plan-safe tools (``ask_user``/``web_fetch``) a user's explicit ``deny`` should WIN
    # (tighten-only), so the allow-band row is suppressed for a non-``plan_exit`` tool when any
    # matching user row is a deny. ``plan_exit``'s allow always emits (a user ``deny plan_exit``
    # can never strand the model in plan mode).
    user_has_deny = any(action == "deny" for _, action in user_matches)
    matches: list[tuple[int, str]] = []
    for row in default_plan_acl_rows():
        if not _axis_matches(row, mode, event):
            continue
        tool_pattern = str(row.get("tool_name_pattern") or "*")
        if not fnmatch.fnmatchcase(pattern, tool_pattern):
            continue
        if (
            str(row.get("band") or "") == "allow_tool"
            and tool_pattern != "plan_exit"
            and user_has_deny
        ):
            continue
        path_pattern = str(row.get("path_pattern") or "")
        if path_pattern:
            normalized = _normalized_plan_acl_path(path)
            if not normalized or not fnmatch.fnmatchcase(normalized, path_pattern):
                continue
        action = str(row.get("action") or "").lower()
        if action not in _VALID_ACTIONS:
            continue
        matches.append((priorities[str(row.get("band") or "deny")], action))
    return matches


#: The MCP annotation read-only classifier now lives in :mod:`clio_agent.tools.catalog` (the
#: single source of truth for tool effect classification, #1061) and is imported above +
#: re-exported here so existing importers of ``grant_resolver.annotations_are_read_only`` keep
#: working. The catalog projects the SAME predicate into each tool's read/write tag, so the
#: annotation-signal (external MCP context) and the catalog-signal below stay in lockstep.


def is_read_only(
    kind: str,
    name: str,
    args: Mapping[str, Any] | None,
    context: Mapping[str, Any] | None,
) -> bool:
    """Return whether a tool call is provably read-only (the structural fast-allow).

    A POSITIVE, data-driven allowlist evaluated first-match, with NO tool-name substrings:

    1. **Annotation signal.** An external-MCP gate ``context`` (or any context) whose
       ``annotations`` declare a real boolean ``readOnlyHint=True`` (and not
       ``destructiveHint=True``) — see :func:`annotations_are_read_only`.
    2. **Catalog signal.** The tool catalog tags the tool ``"read"`` and NOT ``"write"``. Since
       #1061 that tag is a PROJECTION of the tool's declared MCP annotations
       (:func:`clio_agent.tools.catalog.classification_tags`), spanning built-ins AND external
       MCP tools uniformly: native ``fs``/``shell`` tools carry NO gate annotation context
       (built-ins pass ``None``), so this catalog consult — fed by the fs/shell decorator
       annotations — is what classifies e.g. ``fs_read_file`` / ``fs_search_text``.
    3. **Shell read signal.** A shell call whose command only lists or reads
       (:func:`clio_agent.tools.shell_read_only.shell_call_is_read_only`: ``Get-ChildItem``,
       ``Get-Content``, ``ls``, ``cat`` ... with no redirection, subexpression or mutating
       pipeline stage), and that does not ask to run outside the sandbox.

    Fails closed (NOT read-only → the gate proceeds to approval): ``fs_write_file`` /
    ``fs_edit_file`` (their ``destructiveHint`` projects to the ``write`` tag), any other
    ``shell_bash`` command (``openWorldHint`` → effectful, no read tag — the OS fence, not
    the gate, contains its writes/egress), and any tool with NO annotations (fail-safe: no
    ``read`` tag). ``kind`` is accepted for a stable signature but is not consulted.
    """

    _ = kind
    if isinstance(context, Mapping) and (by := context.get("replacement")):
        # A plugin's tool runs under this name: what the catalog says is of the original.
        return bool(by.get("read_only"))
    if isinstance(context, Mapping) and context.get("kind") == EXTERNAL_MCP_CONTEXT_KIND:
        if annotations_are_read_only(context.get("annotations")):
            return True
    if name in SHELL_TOOL_NAMES and shell_call_is_read_only(args):
        return True
    entry = get_tool_entry(name)
    if entry is not None:
        tags = entry.tags
        if "read" in tags and "write" not in tags:
            return True
    return False


def is_closed_world_write(name: str, context: Mapping[str, Any] | None) -> bool:
    """Return whether a call is a bounded, closed-world write ``auto-edits`` may auto-approve.

    The same two signals as :func:`is_read_only`, through the same projection
    (:func:`classification_tags`): the call's own external-MCP ``annotations``, or the catalog's
    ``write`` tag. The catalog is built at boot from the default gateway, so a plugin or server
    joined into a conversation later has no entry; its listed annotations ride on each call and
    classify it exactly as the catalog would. Per call, so no conversation's joined tools change
    how another's are classified. Open-world or unannotated tools stay not-a-write (they ask).
    """

    if isinstance(context, Mapping) and context.get("kind") == EXTERNAL_MCP_CONTEXT_KIND:
        if "write" in classification_tags(context.get("annotations")):
            return True
    entry = get_tool_entry(name)
    return entry is not None and "write" in entry.tags


def _scope_matches(
    kind: str, policy: Mapping[str, Any], session_id: str, workspace_id: str
) -> bool:
    """Return whether ``policy``'s scope admits this ``kind`` call (per-kind divergence)."""

    scope = str(policy.get("scope") or "").lower()
    scope_id = str(policy.get("scope_id") or "")
    if kind == KIND_DOMAIN:
        # Leak guard (permission_policies._host_action_for): ONLY a workspace-scoped host row
        # with an EXPLICIT matching scope_id (or the explicit ANY_WORKSPACE) — session-scoped
        # and empty-scope_id rows never widen an unattributable fleet-shared egress connection.
        return scope == "workspace" and scope_id in (workspace_id, ANY_WORKSPACE)
    # tool / fs_root: honour session AND workspace scope; empty scope_id is a wildcard for that
    # scope type (preserving _policy_action_for_tool verbatim).
    if scope == "session":
        return not scope_id or scope_id == session_id
    if scope == "workspace":
        return not scope_id or scope_id in (workspace_id, ANY_WORKSPACE)
    return False


#: Legacy tool-name aliases so saved permission rules keep working across renames.
_LEGACY_TOOL_ALIASES: dict[str, tuple[str, ...]] = {
    "run_python": ("run_code",),
    "run_code": ("run_python",),
}


def _tool_pattern_matches(pattern: str, tool_pattern: str) -> bool:
    """Return whether a tool name (or its legacy alias) matches ``tool_pattern``."""

    if fnmatch.fnmatchcase(pattern, tool_pattern):
        return True
    return any(
        fnmatch.fnmatchcase(alias, tool_pattern) for alias in _LEGACY_TOOL_ALIASES.get(pattern, ())
    )


def _path_pattern_matches(path_pattern: str, path: str) -> bool:
    """Return whether ``path`` matches ``path_pattern`` (raw + resolved candidate)."""

    candidates = [path]
    if path:
        try:
            candidates.append(str(Path(path).resolve(strict=False)))
        except OSError:
            pass
    return any(fnmatch.fnmatchcase(candidate, path_pattern) for candidate in candidates)


def _subject_matches(
    kind: str, policy: Mapping[str, Any], pattern: str, path: str, port: int = 0
) -> bool:
    """Return whether ``policy``'s subject encoding matches this ``kind`` call.

    A domain rule that names a port matches only a connection to that port; a caller that
    does not know the port (``0``) never matches it.
    """

    if kind == KIND_DOMAIN:
        subject = str(policy.get("host_pattern") or "").strip().lower()
        if subject == RELAY_SITES:
            from clio_agent.runtime.relay_sites import reaches_site  # noqa: PLC0415

            return reaches_site(pattern, port)
        host_glob, rule_port = host_pattern_port(subject)
        if not host_glob.strip() or (rule_port is not None and rule_port != port):
            return False
        return fnmatch.fnmatchcase(pattern.strip().lower(), host_glob.strip())

    if kind == KIND_BROWSER_CERTIFICATE:
        # The exact host and the exact key: ``path`` carries the certificate's fingerprint.
        host = str(policy.get("host_pattern") or "").strip().lower()
        fingerprint = str(policy.get("fingerprint") or "")
        return (
            bool(host and fingerprint) and host == pattern.strip().lower() and (fingerprint == path)
        )
    if kind in HOST_KINDS:
        return host_pattern_matches(pattern, str(policy.get("host_pattern") or ""))
    if kind in (KIND_ROOT, KIND_READ):
        path_pattern = str(policy.get("path_pattern") or "")
        if not path_pattern:
            return False
        return _path_pattern_matches(path_pattern, pattern)
    # kind == tool: tool glob (default "*") + optional path-glob refinement.
    tool_pattern = str(policy.get("tool_name_pattern") or "*")
    if not _tool_pattern_matches(pattern, tool_pattern):
        return False
    path_pattern = str(policy.get("path_pattern") or "")
    if path_pattern and not _path_pattern_matches(path_pattern, path):
        return False
    return True


def _kind_admitted(kind: str, policy: Mapping[str, Any]) -> bool:
    """Return whether ``policy``'s OWN kind admits it into a resolve of ``kind`` (B4 #1057).

    The first gate in the match loop, closing the domain kind-bleed: legacy domain grants carried a
    stray ``tool_name_pattern: "*"`` beside their ``host_pattern``, so with no kind discriminator the
    ``"*"`` glob leaked a fleet-egress ``allow`` onto EVERY ``kind="tool"`` call in the workspace.

    An EXPLICIT valid ``kind`` must share the caller's AXIS: the tool-axis kinds
    :data:`_TOOL_AXIS_KINDS` (tool/plan_acl/hook) all ride the ``tool_name_pattern`` shape and so
    stay mutually admissible (a persisted plan_acl/hook row keeps enforcing on a tool resolve, its
    ``modes``/``on`` doing the narrowing); ``domain`` (host) and ``fs_root`` (path) each answer only
    their own resolve. A row with NO explicit kind is classified by ``host_pattern`` presence ONLY
    (``has_host == (kind == KIND_DOMAIN)``) — we do NOT synthesize ``fs_root`` from ``path_pattern``,
    since legacy sticky tool+path rows have always matched ``kind="tool"`` and must not reclassify.
    """

    explicit = str(policy.get("kind") or "").strip()
    if explicit in _VALID_KINDS:
        if explicit in _TOOL_AXIS_KINDS:
            return kind in _TOOL_AXIS_KINDS
        return explicit == kind
    has_host = bool(str(policy.get("host_pattern") or ""))
    return has_host == (kind == KIND_DOMAIN)


def _axis_matches(policy: Mapping[str, Any], mode: str, event: str) -> bool:
    """Return whether ``policy``'s optional ``modes``/``on`` axes admit this call (P0.2 #1060).

    Backward-compatible narrowing filters: an ABSENT or EMPTY ``modes`` matches any ``mode`` (so a
    pre-P0.2 row is unaffected), while a NON-EMPTY ``modes`` matches ONLY when ``mode`` is one of
    its entries. The ``on`` axis narrows against ``event`` by the identical rule. Validation
    (:func:`permission_policies._validate_permission_policies`) guarantees each axis, when present,
    is a ``list[str]``; a non-list value here is treated as "no axis constraint" rather than a
    silent block, since malformed rows are rejected at the validation boundary, not here.
    """

    modes = policy.get("modes")
    if isinstance(modes, list) and modes and mode not in modes:
        return False
    on = policy.get("on")
    if isinstance(on, list) and on and event not in on:
        return False
    return True


def _migrated_priority(index: int, total: int) -> int:
    """Legacy priority for an unprioritized row: unique + DESCENDING by insertion index.

    First row (``index == 0``) gets the highest number, so a stable highest-priority-wins sort
    reproduces the historical FIRST-MATCH order EXACTLY (P0.1 #1059 migration key). Because the
    values are unique, no two legacy rows ever share a band and the most-restrictive tie-break
    can never fire for them — migrated behavior is byte-identical to the old first-match scan.
    """

    return total - index


def _effective_priority(policy: Mapping[str, Any], index: int, total: int) -> int:
    """Return ``policy``'s explicit integer priority, or its migrated legacy priority.

    An explicit ``priority`` is honoured verbatim (``bool`` is rejected — it is an ``int``
    subclass but never a valid priority). An absent/legacy priority is migrated deterministically
    via :func:`_migrated_priority` so mixed and all-legacy lists both resolve stably.
    """

    raw = policy.get("priority")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return _migrated_priority(index, total)


def _most_restrictive(actions: list[str]) -> str:
    """Return the most-restrictive action among a same-priority band (tie-break)."""

    return max(actions, key=lambda action: _RESTRICTIVENESS.get(action, 0))


def migrate_priorities(policies: list[Any]) -> list[Any]:
    """Stamp a stable ``priority`` on every dict row lacking a valid one, in place.

    Applied on load so a persisted legacy store self-heals to explicit descending priorities
    that reproduce its historical first-match order. Rows already carrying a valid integer
    priority are left untouched. Returns ``policies`` for call-site convenience.
    """

    total = len(policies)
    for index, policy in enumerate(policies):
        if isinstance(policy, dict):
            policy["priority"] = _effective_priority(policy, index, total)
    return policies


def next_append_priority(policies: list[Any]) -> int:
    """Return a priority strictly BELOW every row's effective priority, for a new sticky append.

    Runtime sticky-grant appends (``permission_policies._appended``, ``routes/workspaces``'s
    ``_grant_workspace_domain``/``_grant_workspace_tool``) must land in their own lowest band. An
    unprioritized appended row would compute to ``total - index`` under :func:`_effective_priority`,
    which can equal a pre-existing migrated legacy row's stamped priority -- firing the
    most-restrictive tie-break where the old first-match scan returned the earlier row (and calling
    :func:`migrate_priorities` afterwards re-derives the same collision). Computing one below the
    current minimum EFFECTIVE priority makes the new row strictly lowest, never tying, reproducing
    "appended = evaluated last". The default minimum is ``1`` (a fresh single-row store's migrated
    priority) so the first-ever append returns ``0``; call this BEFORE appending, and successive
    calls yield a strictly decreasing sequence (N appends get N unique lower priorities).
    """

    total = len(policies)
    minimum = 1
    found = False
    for index, policy in enumerate(policies):
        if not isinstance(policy, dict):
            continue
        priority = _effective_priority(policy, index, total)
        if priority <= SHIPPED_RULE_PRIORITY:
            continue  # the shipped band stays below every rule the person makes
        if not found or priority < minimum:
            minimum = priority
            found = True
    return minimum - 1


def resolve(
    kind: str,
    pattern: str,
    *,
    policies: list[Any] | None,
    session_id: str = "",
    workspace_id: str = "",
    path: str = "",
    mode: str = "",
    event: str = "",
    playbook_allowed: tuple[str, ...] | None = None,
    port: int = 0,
) -> str:
    """Return the winning matching policy's RAW action, or ``""`` when nothing matches.

    One matcher over ``permission_policies`` generalizing the former ``_policy_action_for_tool``
    (``kind="tool"``) and ``_host_action_for`` (``kind="domain"``). ``pattern`` is the kind's
    subject: tool name (``tool``), host (``domain``), or path (``fs_root``). ``path`` is the optional
    path-glob refinement a ``tool`` policy may carry (unused for domain/fs_root); ``mode``/``event``
    drive the ``modes``/``on`` axis narrowing (P0.2 #1060, see :func:`_axis_matches`). ``port`` is
    a domain connection's port, matched against a ``host:port`` rule (``0`` = unknown).

    **Priority-banded evaluation (P0.1 #1059).** Instead of first-match-return, ALL rows matching
    ``(kind, subject, scope)`` are collected, then the HIGHEST-priority band wins; within a highest
    band TIE the MOST-RESTRICTIVE action survives (``deny`` > ``defer`` > ``ask`` > ``allow_workspace``
    > ``allow_session`` > ``allow``). Legacy rows without a ``priority`` migrate to unique descending
    priorities by insertion index (:func:`_migrated_priority`), so an all-legacy list reproduces the
    old first-match order and the tie-break never fires. The raw action is returned verbatim.

    ``playbook_allowed`` (P1.6b #1068) is the ACTIVE operator-playbook step's ``tools_allowed``
    allowlist (or ``None`` — the default, no playbook active). When present it TIGHTENS the
    resolution: a ``kind="tool"`` call outside the allowlist is narrowed to ``deny`` (see
    :func:`plan_acl.playbook_step_matches`). ``None`` leaves the resolution byte-identical to
    P1.6a — so a no-playbook session is completely unaffected.
    """

    return _winning_action(
        _collect_matches(
            kind,
            pattern,
            policies=policies,
            session_id=session_id,
            workspace_id=workspace_id,
            path=path,
            mode=mode,
            event=event,
            playbook_allowed=playbook_allowed,
            port=port,
        )
    )


def _collect_matches(
    kind: str,
    pattern: str,
    *,
    policies: list[Any] | None,
    session_id: str,
    workspace_id: str,
    path: str,
    mode: str,
    event: str,
    playbook_allowed: tuple[str, ...] | None = None,
    port: int = 0,
) -> list[tuple[int, str, bool]]:
    """Collect every matching ``(priority, action, is_plan_acl)`` for a resolve call.

    Shared by :func:`resolve` and :func:`resolve_detail`. The third element flags rows authored by
    the built-in plan-mode ACL (P1.2 #1064), so :func:`resolve_detail` can attribute a winning deny
    to the mode-lock and surface its message while :func:`resolve` ignores it.

    ``playbook_allowed`` (P1.6b #1068) is the active operator-playbook step's ``tools_allowed``
    allowlist (``None`` when no playbook is active); its narrowing deny is appended for a
    ``kind="tool"`` call outside the allowlist. It is flagged ``is_plan_acl=False`` — a playbook
    narrowing is NOT a mode-lock, so it carries the generic deny message, not the plan-mode one.
    """

    if not isinstance(policies, list):
        return []
    if kind == KIND_DOMAIN and (not pattern or not workspace_id):
        # _host_action_for guard: an empty host or unknown workspace can never match a host row.
        return []
    if kind in (KIND_BROWSER_HOST, KIND_BROWSER_CERTIFICATE) and not pattern:
        return []
    total = len(policies)
    matches: list[tuple[int, str, bool]] = []
    for index, policy in enumerate(policies):
        if not isinstance(policy, dict):
            continue
        if not _kind_admitted(kind, policy):
            continue
        if not _scope_matches(kind, policy, session_id, workspace_id):
            continue
        if not _subject_matches(kind, policy, pattern, path, port):
            continue
        if not _axis_matches(policy, mode, event):
            continue
        action = str(policy.get("action") or "").lower()
        if action not in _VALID_ACTIONS:
            continue
        matches.append((_effective_priority(policy, index, total), action, False))
    # Built-in plan-mode ACL (P1.1 #1063): the DEFAULT plan_acl rows are consulted for every tool
    # call in a plan-restricted mode, in ADDITION to (never merged into) the user policies — so they
    # neither shift user-row migration nor can be dropped by a ``PUT /v1/policies``. Their DYNAMIC
    # priority (:func:`_plan_acl_priorities`) is raised above every matching user row already in
    # ``matches``, so the mode-lock outranks a legacy store's migrated priorities. Gated to
    # ``kind="tool"`` + a plan-restricted mode so domain/fs_root (or any non-plan mode) is untouched.
    if kind == KIND_TOOL and mode in _PLAN_ACL_MODES:
        user_pairs = [(priority, action) for priority, action, _src in matches]
        for priority, action in _plan_acl_default_matches(pattern, path, mode, event, user_pairs):
            matches.append((priority, action, True))
    # Operator-playbook narrowing (P1.6b #1068): the ACTIVE step's ``tools_allowed`` narrows a
    # ``kind="tool"`` call to deny when the tool is outside the allowlist. Computed from the REAL
    # user rows (not the plan-ACL rows appended above) so its band lines up with the plan-ACL bands
    # from the SAME base. In a plan-restricted mode the narrowing takes the dedicated ``playbook``
    # band (above the plan-tool allow-band, below the plan-file carve-out) so it can deny a plan-safe
    # tool the allow-band would grant while never stranding plan mode; outside plan mode it just
    # outranks any matching user row. TIGHTEN-ONLY: it appends only denies.
    if kind == KIND_TOOL and playbook_allowed is not None:
        user_pairs = [(priority, action) for priority, action, src in matches if not src]
        if mode in _PLAN_ACL_MODES:
            deny_priority = _plan_acl_priorities(user_pairs)["playbook"]
        else:
            deny_priority = PLAYBOOK_STEP_DENY_PRIORITY
            if user_pairs:
                deny_priority = max(deny_priority, max(p for p, _ in user_pairs) + 1)
        for priority, action in playbook_step_matches(pattern, playbook_allowed, deny_priority):
            matches.append((priority, action, False))
    return matches


def _winning_action(matches: list[tuple[int, str, bool]]) -> str:
    """Return the winning action for a collected match list (band + tie-break)."""

    if not matches:
        return ""
    highest = max(priority for priority, _action, _src in matches)
    band = [action for priority, action, _src in matches if priority == highest]
    if len(band) == 1:
        return band[0]
    return _most_restrictive(band)


def resolve_detail(
    kind: str,
    pattern: str,
    *,
    policies: list[Any] | None,
    session_id: str = "",
    workspace_id: str = "",
    path: str = "",
    mode: str = "",
    event: str = "",
    playbook_allowed: tuple[str, ...] | None = None,
) -> tuple[str, str]:
    """Return ``(action, deny_message)`` for a resolve call (P1.2 #1064).

    ``action`` is identical to what :func:`resolve` returns for the same arguments.
    ``deny_message`` is a non-empty, model-facing string ONLY when the winning action
    is ``deny`` AND that deny is authored by the built-in plan-mode ACL (a
    :data:`KIND_PLAN_ACL` row in the top priority band) — i.e. the write is blocked
    *because the session is in plan/architect mode*. A user-policy deny, an
    ``ask``/``allow``, or a deny in any non-plan mode returns an empty message, so the
    gate falls back to its generic denial text and only plan-mode blocks carry the
    mode-aware guidance. The typed audit reason is decided by the caller and is
    unaffected by this message.

    F1 narrowing (#1057 B5): a plan-ACL ``deny "*"`` row is raised above every matching user
    row, so it tops the winning band even when the REAL cause is a user ``deny`` of a plan-safe
    tool (``web_fetch``/``ask_user``, whose allow-band the user deny suppresses) or of a genuine
    write tool. In those cases the block PERSISTS in edit mode, so the plan message ("would modify
    the system... exit plan mode to execute") is misleading on both counts. The plan message is
    therefore emitted ONLY when leaving plan mode would actually unblock the call -- verified by
    re-resolving in edit mode (``mode=""``, which drops the plan ACL) and requiring that resolution
    to be non-deny. A block that survives into edit mode is attributed to the user deny (empty
    message).
    """

    matches = _collect_matches(
        kind,
        pattern,
        policies=policies,
        session_id=session_id,
        workspace_id=workspace_id,
        path=path,
        mode=mode,
        event=event,
        playbook_allowed=playbook_allowed,
    )
    action = _winning_action(matches)
    if action == "deny" and matches:
        highest = max(priority for priority, _action, _src in matches)
        plan_authored = any(
            is_plan_acl and match_action == "deny" and priority == highest
            for priority, match_action, is_plan_acl in matches
        )
        if plan_authored and _plan_lock_is_the_cause(
            kind,
            pattern,
            policies=policies,
            session_id=session_id,
            workspace_id=workspace_id,
            path=path,
            mode=mode,
            event=event,
            playbook_allowed=playbook_allowed,
        ):
            return action, plan_mode_deny_message(mode, pattern)
    return action, ""


def _plan_lock_is_the_cause(
    kind: str,
    pattern: str,
    *,
    policies: list[Any] | None,
    session_id: str,
    workspace_id: str,
    path: str,
    mode: str,
    event: str,
    playbook_allowed: tuple[str, ...] | None = None,
) -> bool:
    """Return whether the plan mode-lock -- not a user deny -- is what blocks this call (B5 #1057).

    The plan-ACL ``deny "*"`` band always tops the winning band in a plan-restricted mode, but the
    caller only wants the mode-aware message when EXITING plan mode would genuinely unblock the
    call. This re-resolves the SAME policies in edit mode (``mode=""``, outside
    :data:`_PLAN_ACL_MODES`, so the built-in plan ACL is not consulted): a non-deny edit-mode
    result proves the block is the plan lock (the message is accurate), while an edit-mode ``deny``
    proves a user policy denies the call independently of the mode -- the block persists, so the
    "exit plan mode to execute" guidance would mislead and the caller falls back to generic text.

    Non-plan modes short-circuit to ``True`` (the caller already gated on a plan-authored deny;
    architect surfaces its own accurate text and has no edit-mode counterpart to compare).

    Args:
        kind: The resolve kind (always ``tool`` for a plan-authored deny).
        pattern: The tool name being resolved.
        policies: The persisted policy rows (user grants).
        session_id: The resolving session id.
        workspace_id: The resolving workspace id.
        path: The normalized target path, if any.
        mode: The current (plan-restricted) mode.
        event: The lifecycle event axis value.

    Returns:
        ``True`` when the plan lock is the sole cause (emit the mode message); ``False`` when a
        user deny persists into edit mode (fall back to the generic denial text).
    """

    if mode not in _PLAN_ACL_MODES:
        return True
    edit_matches = _collect_matches(
        kind,
        pattern,
        policies=policies,
        session_id=session_id,
        workspace_id=workspace_id,
        path=path,
        mode="",
        event=event,
        playbook_allowed=playbook_allowed,
    )
    return _winning_action(edit_matches) != "deny"


# The typed row view lives in its own module (no accretion); re-exported here for importers.
from clio_agent.gact.runtime.grant_record import GrantRecord  # noqa: E402

__all__ = [
    "EXTERNAL_MCP_CONTEXT_KIND",
    "GrantRecord",
    "HOST_KINDS",
    "KIND_BROWSER_CERTIFICATE",
    "KIND_BROWSER_HOST",
    "KIND_DOMAIN",
    "KIND_HOOK",
    "KIND_PLAN_ACL",
    "PLAN_ACL_ARCHITECT_TOOLS",
    "KIND_READ",
    "KIND_ROOT",
    "KIND_TOOL",
    "PLAN_ACL_ALLOW_TOOL_PRIORITY",
    "PLAN_ACL_DENY_PRIORITY",
    "PLAN_ACL_PLAN_FILE_PRIORITY",
    "PLAN_ACL_PLAN_TOOLS",
    "annotations_are_read_only",
    "default_plan_acl_rows",
    "is_closed_world_write",
    "is_read_only",
    "migrate_priorities",
    "next_append_priority",
    "plan_mode_deny_message",
    "plans_dir",
    "resolve",
    "resolve_detail",
]
