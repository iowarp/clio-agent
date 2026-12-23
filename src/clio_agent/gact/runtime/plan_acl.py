"""Built-in plan-mode ACL data + messaging (owner module split from ``grant_resolver``).

The plan-mode read-only lock is a cohesive sub-feature of the permission model: the DEFAULT
:data:`KIND_PLAN_ACL` rows :func:`grant_resolver.resolve` consults for every plan-restricted
``kind="tool"`` call (P1.1 #1063 + P1.4 #1066 + F1 #1057 B5), the sole writable plan-file
directory, and the mode-aware deny message the gate raises. It is factored out here (⚑ no
accretion) so :mod:`grant_resolver` stays under its size ratchet; that module imports and
re-exports every public symbol below, so existing ``grant_resolver.plans_dir`` /
``grant_resolver.default_plan_acl_rows`` / ``grant_resolver.plan_mode_deny_message`` importers are
unaffected.

This module is a LEAF (it imports nothing from :mod:`grant_resolver`), so the priority BANDS it
ships are static FLOORS only — :func:`grant_resolver._plan_acl_priorities` raises them above any
matching user row at resolve time. The ``kind`` field is written as the literal ``"plan_acl"`` (the
value of :data:`grant_resolver.KIND_PLAN_ACL`, the vocabulary owner) to keep this a leaf.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

from clio_agent import paths

#: Priority FLOOR for the built-in plan-mode ACL (P1.1 #1063): engine-level DEFAULT plan_acl rows
#: :func:`grant_resolver.resolve` consults for every plan-restricted ``kind="tool"`` call. They are
#: NEVER persisted (a ``PUT /v1/policies`` cannot drop them) and replace the read-only lock formerly
#: copy-pasted into ``permission_gate``/``enrichment``/``proposal_effects``. Read-only tools never
#: reach here (:func:`grant_resolver.is_read_only` fast-allows first). This is a FLOOR, not a
#: ceiling: :func:`grant_resolver._plan_acl_priorities` raises the deny (and the carve-out above it)
#: past any matching user row's migrated priority, so a large unprioritized store can't outrank the
#: mode-lock.
PLAN_ACL_DENY_PRIORITY = 40
#: Priority FLOOR for the plan-mode tool allow-band (P1.4 #1066): one band above the @40 deny so the
#: non-write tools plan mode NEEDS survive the deny-everything rule. Like the deny/carve-out it is a
#: floor — :func:`grant_resolver._plan_acl_priorities` raises it above any matching user row so a
#: user ``deny plan_exit`` can never strand the model in plan mode. F1 (#1057 B5): this anti-lockout
#: override is NARROWED to ``plan_exit`` — for the other allow-band tools a user ``deny`` wins
#: (tighten-only, see :func:`grant_resolver._plan_acl_default_matches`); the band still RISES with
#: any user match so a frozen allow can never break a legitimately-matched user row.
PLAN_ACL_ALLOW_TOOL_PRIORITY = 50
PLAN_ACL_PLAN_FILE_PRIORITY = 70

#: The effectful-but-plan-safe tools plan mode ALLOWS despite the @40 deny-everything default (P1.4
#: #1066): ``plan_exit`` (the turn-ending approval yield), ``ask_user`` (clarify mid-plan), and
#: ``web_*``/``literature_*`` (read external context). Reads are already fast-allowed by
#: :func:`grant_resolver.is_read_only`. Only ``plan_exit`` gets the unconditional anti-lockout allow
#: (F1 #1057 B5); a user ``deny`` on ``ask_user``/``web_fetch`` is honoured.
_TASK_CONTROLS: tuple[str, ...] = (
    "observe_tasks",
    "send_agent_message",
    "spawn_agent_task",
    "spawn_agents_parallel",
    "spawn_skill_task",
    "pause_agent",
    "resume_agent",
    "restart_agent",
    "cancel_tasks",
)
#: ``run_code`` runs in plan mode only behind an enforced fence, in a kernel whose write roots
#: are the session's scratch folder and temp (TD47, :mod:`clio_agent.gact.code_mode.tool`); its
#: nested calls still meet this ACL one by one, so a script's writes are denied like direct ones.
#: Tools that read external context (the web and literature built-ins): they change nothing on
#: this computer, so both plan-restricted modes allow them; Deep research runs as Architect and
#: its researchers need them. Their own first-use approval still asks the person.
_EXTERNAL_CONTEXT: tuple[str, ...] = (
    "web_fetch",
    "web_search",
    "literature_search",
    "literature_lookup",
)
PLAN_ACL_PLAN_TOOLS: tuple[str, ...] = (
    "plan_exit",
    "ask_user",
    *_EXTERNAL_CONTEXT,
    "run_python",
    "run_code",
    *_TASK_CONTROLS,
)

#: The registered-publication tool Architect mode ALLOWS despite the @40 deny-everything default.
#: ``create_artifact`` remains subject to workspace containment, overwrite, custody, and registry
#: checks; this does not grant direct file/edit/shell tools. An explicit user deny still wins.
#: ``run_python`` runs here as in plan mode: only behind an enforced fence, read-only but for its
#: scratch, its nested calls meeting this ACL one by one (Deep research's researchers batch
#: their searches in scripts; live 2026-11-17 every researcher's script was denied).
PLAN_ACL_ARCHITECT_TOOLS: tuple[str, ...] = (
    "create_artifact",
    "ask_user",
    *_EXTERNAL_CONTEXT,
    "run_python",
    "run_code",
    *_TASK_CONTROLS,
)

#: The policy mode a read-only side session resolves under (``gact/side_sessions.py``): the
#: deny-everything default with NO carve-out, so only tools that DECLARE no side effects (fast-allowed
#: by :func:`grant_resolver.is_read_only` before any ACL) run. It is not a session ``mode`` a person
#: selects; the gate derives it from the session's server-owned approval profile.
READ_ONLY_POLICY_MODE = "read_only"

#: The policy mode an ephemeral study-report side session resolves under
#: (``gact/side_sessions.py`` / ``gact/science_log/report.py``): read-only tools are fast-allowed
#: as usual, and ONLY :data:`REPORT_WRITER_ALLOWED_TOOLS` (``write_study_report``) is allowed
#: above the deny-everything default. No file writes, shell execution, log writes, or spawns run.
REPORT_WRITER_POLICY_MODE = "study_report_side"

#: The sole non-read-only tool permitted inside a study-report side session.
REPORT_WRITER_ALLOWED_TOOLS: tuple[str, ...] = ("write_study_report",)

#: The modes the built-in plan ACL constrains. The DENY-everything default applies in all; the
#: plans-dir write carve-out and plan lifecycle tools are ``plan`` only. Architect can publish a
#: registered artifact, but direct file/edit/shell tools remain blocked and it has no ``plan_exit``.
#: ``read_only`` has no allow band at all; ``study_report_side`` allows only
#: ``write_study_report`` above the deny.
PLAN_ACL_MODES = frozenset({"plan", "architect", READ_ONLY_POLICY_MODE, REPORT_WRITER_POLICY_MODE})
#: Effectful tools a read-only session may still run when this host enforces the write
#: fence: its shell writes only its scratch and temp (``sandbox_roots.read_only_write_roots``),
#: so an explore child can grep, count and list (owner, 2026-11-04). Unfenced, it stays denied.
READ_ONLY_FENCED_TOOLS = frozenset({"shell_bash"})


def read_only_fenced_allows(tool_name: str) -> bool:
    """Whether a read-only session may run ``tool_name`` because the fence contains it."""
    if tool_name not in READ_ONLY_FENCED_TOOLS:
        return False
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - keep this data module light

    return sandbox.fence_enforced()


def plans_dir() -> Path:
    """Return the sole writable plan-artifact directory for plan mode (P1.1 #1063).

    Plans live in Agent state/workspaces/<workspace-hash>/plans. The active tool workspace
    selects the hash during a turn; otherwise the current working directory does.
    Returned resolved+absolute so the
    ``path_pattern`` glob it seeds matches the resolved target path the gate hands
    :func:`grant_resolver.resolve`. The actual plan artifact is minted in a later slice (P1.3);
    this helper only defines WHERE the single @70 write carve-out permits a ``*.md`` write.

    Returns:
        The resolved, absolute plans directory path.
    """

    try:
        # Lazy import avoids the execution -> permission gate -> grant resolver cycle. The
        # ContextVar is bound for the whole live turn, including reminder construction and tool
        # execution, so the recorded path and both policy checks see the same root.
        from clio_agent.tools.execution import (  # noqa: PLC0415
            get_active_tool_workspace_root,
        )

        active_root = str(get_active_tool_workspace_root() or "").strip()
        if active_root:
            return (paths.workspace_state_dir(active_root) / "plans").resolve()
    except (ImportError, OSError):
        pass
    try:
        cwd = Path.cwd()
    except OSError:
        return (paths.user_state_dir() / "plans").resolve()
    for base in (cwd, *cwd.parents):
        # A git worktree carries a ``.git`` FILE (not a dir); ``.exists()`` covers both.
        if (base / ".git").exists():
            return (paths.workspace_state_dir(base) / "plans").resolve()
    return (paths.user_state_dir() / "plans").resolve()


def default_plan_acl_rows() -> list[dict[str, Any]]:
    """Return the built-in plan-mode ACL rows (P1.1 #1063 + P1.4 #1066), scoped by the ``modes`` axis.

    Priority-banded on the P0.1 model (higher wins; same-band ties most-restrictive). Each row's
    ``band`` tag names its DYNAMIC priority slot (:func:`grant_resolver._plan_acl_priorities`); the
    static ``priority`` is the floor that slot starts from:

    * ``deny "*" @40 modes=[plan,architect]`` — deny every non-read-only tool (reads fast-allow
      first, so this is exactly the write/edit/shell surface the deleted hardcoded lock covered).
    * ``allow <plan tool> @50 modes=[plan]`` — one row per :data:`PLAN_ACL_PLAN_TOOLS` entry, the
      non-write tools plan mode needs, re-allowed one band above the deny (P1.4 #1066).
    * ``allow create_artifact @50 modes=[architect]`` — registered report publication only;
      arbitrary file/edit/shell tools remain denied.

    The plan itself is not a file-tool write: ``plan_update`` writes it, so no file-mutating
    tool is allowed anywhere in plan mode.

    Consulted directly by :func:`grant_resolver.resolve`; not stored in
    ``app.state.permission_policies``, so they never migrate, flush, or affect user-row priorities.

    Returns:
        A fresh list of plan-ACL policy-row dicts (``kind="plan_acl"``).
    """

    # The literal ``"plan_acl"`` == ``grant_resolver.KIND_PLAN_ACL`` (the vocabulary owner); kept a
    # literal so this data module stays a leaf (no import cycle back into grant_resolver).
    rows: list[dict[str, Any]] = [
        {
            "kind": "plan_acl",
            "action": "deny",
            "tool_name_pattern": "*",
            "modes": ["plan", "architect", READ_ONLY_POLICY_MODE, REPORT_WRITER_POLICY_MODE],
            "priority": PLAN_ACL_DENY_PRIORITY,
            "band": "deny",
        },
    ]
    rows.extend(
        {
            "kind": "plan_acl",
            "action": "allow",
            "tool_name_pattern": tool_name,
            "modes": ["plan"],
            "priority": PLAN_ACL_ALLOW_TOOL_PRIORITY,
            "band": "allow_tool",
        }
        for tool_name in PLAN_ACL_PLAN_TOOLS
    )
    rows.extend(
        {
            "kind": "plan_acl",
            "action": "allow",
            "tool_name_pattern": tool_name,
            "modes": ["architect"],
            "priority": PLAN_ACL_ALLOW_TOOL_PRIORITY,
            "band": "allow_tool",
        }
        for tool_name in PLAN_ACL_ARCHITECT_TOOLS
    )
    rows.extend(
        {
            "kind": "plan_acl",
            "action": "allow",
            "tool_name_pattern": tool_name,
            "modes": [READ_ONLY_POLICY_MODE],
            "priority": PLAN_ACL_ALLOW_TOOL_PRIORITY,
            "band": "allow_tool",
        }
        for tool_name in sorted(READ_ONLY_FENCED_TOOLS)
        if read_only_fenced_allows(tool_name)
    )
    rows.extend(
        {
            "kind": "plan_acl",
            "action": "allow",
            "tool_name_pattern": tool_name,
            "modes": [REPORT_WRITER_POLICY_MODE],
            "priority": PLAN_ACL_ALLOW_TOOL_PRIORITY,
            "band": "allow_tool",
        }
        for tool_name in REPORT_WRITER_ALLOWED_TOOLS
    )
    # The plan itself is written with plan_update (gact/session_plan.py), a CLIO tool that
    # owns the plans folder; no file-mutating tool reaches it in plan mode.
    return rows


#: Priority FLOOR for an ACTIVE operator-playbook step's narrowing deny (P1.6b #1068), used ONLY
#: outside a plan-restricted mode (execution phase). In plan mode the resolver bands the narrowing
#: at ``allow_tool + 1`` instead (see :func:`grant_resolver._plan_acl_priorities`), so it can deny a
#: plan-safe tool (``web_fetch``/``ask_user``) the @50 allow-band would otherwise grant, yet stays
#: BELOW the @70 plan-file carve-out. It is TIGHTEN-ONLY — only ``deny`` rows are ever emitted, so a
#: playbook can only remove reach, never grant it.
PLAYBOOK_STEP_DENY_PRIORITY = 41

#: Tools EXEMPT from operator-playbook narrowing (anti-lockout). ``plan_exit`` must ALWAYS remain
#: reachable — because the plan-mode narrowing band sits ABOVE the @50 plan-tool allow-band, a
#: playbook that omitted ``plan_exit`` would otherwise strand the model in plan mode. This mirrors
#: the F1 plan-ACL anti-lockout (#1057 B5), which is likewise ``plan_exit``-only: ``ask_user`` /
#: ``web_fetch`` ARE narrowable (a playbook step may legitimately forbid them).
PLAYBOOK_EXEMPT_TOOLS: tuple[str, ...] = ("plan_exit",)


def playbook_step_matches(
    pattern: str, allowed: tuple[str, ...], deny_priority: int
) -> list[tuple[int, str]]:
    """Return the narrowing ``(priority, "deny")`` for an active playbook step, or ``[]`` (P1.6b).

    When an operator playbook is active, its current step's ``tools_allowed`` is a CUGA-style
    per-step allowlist. This is the built-in consult :func:`grant_resolver.resolve` runs for a
    ``kind="tool"`` call when a step allowlist is passed (parallel to the plan-mode ACL): a tool
    whose name matches ANY allowlist glob imposes NO narrowing (``[]`` — mode + user policy decide
    it unchanged), while a tool OUTSIDE the allowlist yields a single ``deny`` so the step can only
    NARROW the surface. TIGHTEN-ONLY by construction — no ``allow`` is ever emitted, so a playbook
    can never grant a tool that mode/policy would otherwise deny.

    An EMPTY ``allowed`` (a step that declares no ``tools_allowed``) imposes no narrowing at all —
    ``tools_allowed`` is an optional per-step field. A tool in :data:`PLAYBOOK_EXEMPT_TOOLS`
    (``plan_exit``) is NEVER narrowed (anti-lockout). The caller supplies ``deny_priority`` already
    positioned for the resolve context — above the plan-tool allow-band but below the plan-file
    carve-out in plan mode, or above any matching user row otherwise — so the narrowing can neither
    be bypassed nor strand plan mode's essential paths.

    Args:
        pattern: The tool name being resolved.
        allowed: The active playbook step's ``tools_allowed`` globs (empty = no narrowing).
        deny_priority: The priority the resolver has computed for this narrowing in this context.

    Returns:
        ``[(deny_priority, "deny")]`` when the tool is outside a non-empty allowlist and not
        exempt, else ``[]``.
    """

    if not allowed:
        return []
    if pattern in PLAYBOOK_EXEMPT_TOOLS:
        return []
    if any(fnmatch.fnmatchcase(pattern, glob) for glob in allowed):
        return []
    return [(deny_priority, "deny")]


def plan_mode_deny_message(mode: str, tool_name: str = "") -> str:
    """Return the model-facing deny message for a plan-mode ACL block (P1.2 #1064).

    Replaces the generic ``"denied by permission gate"`` string the tool executor used to raise
    when a plan_acl deny wins. ``mode`` selects the surface-accurate wording, since ``plan`` and
    ``architect`` are read-only for DIFFERENT reasons and must not be conflated:

    * ``mode == "plan"``: names the restriction (Plan Mode is read-only) and says what IS
      allowed (write the plan with ``plan_update``, or hand it back with ``plan_exit``).
    * ``mode == "architect"`` (or any other plan-restricted mode): architect has NO direct-file
      carve-out — it may publish registered artifacts, but proposes source changes as diffs — so
      the message does not point at a plan-file path or tell the model to "exit plan mode".

    This is the HUMAN/MODEL-facing text only — the typed audit reason stays ``policy_deny`` — and
    it deliberately does NOT suggest any workaround that defeats the mode. ``tool_name`` is woven
    in when known so the model sees which call was blocked.

    Args:
        mode: The plan-restricted mode (``plan`` or ``architect``/other).
        tool_name: The blocked tool name, woven into the message when non-empty.

    Returns:
        The mode-accurate deny message string.
    """

    tool_ref = f" ({tool_name})" if tool_name else ""
    if mode == REPORT_WRITER_POLICY_MODE:
        return (
            "This session is a study-report writer: it may only read the study and call "
            "write_study_report to write studies/<study>/report.md. "
            f"This tool{tool_ref} is blocked; do not modify files, run code, or alter the "
            "science log."
        )
    if mode == READ_ONLY_POLICY_MODE:
        return (
            "This session is read-only (a side conversation or a read-only role): it may only "
            "use tools that declare no side effects. "
            f"This tool{tool_ref} does not declare itself read-only, so it is blocked. "
            "Answer from what you have read and from read-only tools."
        )
    if mode == "plan":
        return (
            "You are in Plan Mode: until the plan is approved, the project, the deliverables "
            f"and outside systems stay unchanged, so this tool{tool_ref} is blocked. Reading, "
            "the web and literature, run_code in its scratch folder, child agents and ask_user "
            "stay open to settle what the plan needs; plan_update writes the plan, and "
            "plan_exit hands it back for approval."
        )
    # ``architect`` is how the person's "Deep research" choice runs; the model and the
    # person read that name, never the internal mode value.
    return (
        "You are in Deep research mode: it searches and reads but does not change files, "
        "except publishing a registered report. "
        f"This tool{tool_ref} would modify the system, so it is blocked. "
        "Describe source changes as diffs for the user to apply."
    )


def normalized_plan_acl_path(path: str) -> str:
    """Return the traversal-collapsed absolute form of ``path`` (empty on failure/absence).

    The plan-file carve-out matches ONLY this normalized form — never the raw string — so a ``..``
    traversal is resolved away before the glob is applied (``fnmatch``'s ``*`` crosses path
    separators, which would otherwise let ``<plans>/../evil.md`` satisfy ``<plans>/*.md`` on the raw
    path). ``resolve(strict=False)`` collapses ``..`` without requiring the file to exist.

    Args:
        path: The raw target path (may be empty).

    Returns:
        The resolved absolute path, or ``""`` when absent or unresolvable.
    """

    if not path:
        return ""
    try:
        return str(Path(path).resolve(strict=False))
    except OSError:
        return ""
