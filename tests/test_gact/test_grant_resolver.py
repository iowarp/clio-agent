"""Unit coverage for the unified grant resolver + read-only predicate (#1032).

Asserts the load-bearing invariants of ``grant_resolver.resolve`` / ``is_read_only``:

* one policy row resolves IDENTICALLY through the tool-gate shim
  (``_policy_action_for_tool``) and the egress-gate shim (``_host_action_for``) and via
  ``resolve`` directly — the two former matchers are now one;
* ``is_read_only`` early-returns "allow" at the gate BEFORE the plan/architect lock, in
  every mode (no mode can gate a read — the structural invariant);
* legacy policy rows without a ``kind`` normalize (kind synthesized from the set pattern
  field) and round-trip;
* the session-scoped host leak guard is preserved verbatim by ``kind="domain"``;
* the RAW action vocabulary (``allow_session``/``allow_workspace``) is never collapsed.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from clio_agent.gact.app import (
    _make_permission_gate,
    _tool_session_context,
    build_app,
)
from clio_agent.gact.permission_gate import _policy_action_for_tool
from clio_agent.gact.runtime.grant_resolver import (
    _VALID_KINDS,
    KIND_DOMAIN,
    KIND_HOOK,
    KIND_PLAN_ACL,
    KIND_ROOT,
    KIND_TOOL,
    PLAN_ACL_ALLOW_TOOL_PRIORITY,
    PLAN_ACL_ARCHITECT_TOOLS,
    PLAN_ACL_DENY_PRIORITY,
    PLAN_ACL_PLAN_TOOLS,
    GrantRecord,
    default_plan_acl_rows,
    is_read_only,
    migrate_priorities,
    plan_mode_deny_message,
    plans_dir,
    resolve,
    resolve_detail,
)
from clio_agent.gact.runtime.permission_policies import (
    _host_action_for,
    _validate_permission_policies,
)

pytestmark = pytest.mark.usefixtures("host_agent_executor")


def test_tool_gate_shim_matches_resolve_directly(tmp_path: Path) -> None:
    """``_policy_action_for_tool`` is a thin shim over ``resolve(kind="tool")``."""
    app = build_app(sessions_path=tmp_path / "s.json")
    policies = [
        {
            "scope": "session",
            "scope_id": "sess_a",
            "tool_name_pattern": "shell.*",
            "action": "deny",
        }
    ]
    app.state.permission_policies = policies
    from types import SimpleNamespace

    session = SimpleNamespace(id="sess_a", workspace_id="ws_a")
    shim = _policy_action_for_tool(
        app, session_id="sess_a", session=session, tool_name="shell.exec", args={}
    )
    direct = resolve(
        "tool", "shell.exec", policies=policies, session_id="sess_a", workspace_id="ws_a"
    )
    assert shim == direct == "deny"


def test_egress_gate_shim_matches_resolve_directly(tmp_path: Path) -> None:
    """``_host_action_for`` is a thin shim over ``resolve(kind="domain")`` — same row, same decision."""
    app = build_app(sessions_path=tmp_path / "s.json")
    policies = [
        {"scope": "workspace", "scope_id": "ws_a", "action": "allow", "host_pattern": "ok.test"}
    ]
    app.state.permission_policies = policies
    shim = _host_action_for(app, workspace_id="ws_a", host="ok.test")
    direct = resolve("domain", "ok.test", policies=policies, workspace_id="ws_a")
    assert shim == direct == "allow"


def test_resolve_returns_raw_action_vocabulary() -> None:
    """The raw ``allow_session``/``allow_workspace`` distinction is preserved (never collapsed)."""
    policies = [
        {"scope": "session", "tool_name_pattern": "a", "action": "allow_session"},
    ]
    assert resolve("tool", "a", policies=policies, session_id="s") == "allow_session"
    policies = [
        {"scope": "workspace", "tool_name_pattern": "b", "action": "allow_workspace"},
    ]
    assert resolve("tool", "b", policies=policies, workspace_id="w") == "allow_workspace"


def test_resolve_tool_honors_optional_path_glob() -> None:
    """A tool policy with a ``path_pattern`` matches only when the call's path matches."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.*",
            "path_pattern": "/tmp/*",
            "action": "allow",
        }
    ]
    assert (
        resolve("tool", "shell.exec", policies=policies, session_id="s", path="/tmp/x") == "allow"
    )
    assert resolve("tool", "shell.exec", policies=policies, session_id="s", path="/etc/x") == ""


@pytest.mark.parametrize("mode", ["plan", "architect", "edit"])
def test_read_only_fast_allows_before_mode_lock(tmp_path: Path, mode: str) -> None:
    """is_read_only is the gate's FIRST branch: a read fast-allows in EVERY mode.

    In plan/architect a destructive tool is hard-denied — but a provably read-only call
    must never reach that lock. Ordering test: no mode gates a read.
    """
    app = build_app(sessions_path=tmp_path / "s.json")
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        sid = c.post("/v1/sessions", json={"title": "t", "mode": mode}).json()["id"]
        gate = _make_permission_gate(app)
        with _tool_session_context(sid):
            assert gate("fs_read_file", {"path": "x"}) == "allow"
            assert gate("fs_list_directory", {"path": "x"}) == "allow"
            assert gate("fs_search_text", {"path": "x", "query": "callback"}) == "allow"
        # And no permission row was recorded for the read (it never reached the lock/prompt).
        assert app.state.permissions == {}


def test_is_read_only_signals() -> None:
    """The positive allowlist: catalog ``read`` tag OR a real ``readOnlyHint`` annotation."""
    assert is_read_only("tool", "fs_read_file", {}, None) is True
    assert is_read_only("tool", "fs_search_text", {}, None) is True  # tagged read
    assert is_read_only("tool", "fs_write_file", {}, None) is False  # tagged write
    assert is_read_only("tool", "fs_edit_file", {}, None) is False  # tagged write
    assert is_read_only("tool", "shell_bash", {"command": "date"}, None) is False
    assert is_read_only("tool", "not_in_catalog", {}, None) is False
    ctx = {"kind": "external_mcp", "annotations": {"readOnlyHint": True, "destructiveHint": False}}
    assert is_read_only("tool", "remote.lookup", {}, ctx) is True
    bad = {"kind": "external_mcp", "annotations": {"readOnlyHint": True, "destructiveHint": True}}
    assert is_read_only("tool", "remote.lookup", {}, bad) is False


def test_catalog_readwrite_tags_are_annotation_projections() -> None:
    """#1061: the built-in read/write tags are PROJECTIONS of the declared MCP annotations.

    The declared annotations are the single source of truth; the catalog tag is derived from
    them via ``classification_tags``, not hand-authored — and the 4 known tools keep their
    pre-#1061 read/write classification (backward compatible).
    """
    from clio_agent.tools.catalog import (
        _BUILTIN_ANNOTATIONS,
        classification_tags,
        get_tool_entry,
    )

    for name, tag in (
        ("fs_read_file", "read"),
        ("fs_search_text", "read"),
        ("fs_write_file", "write"),
        ("fs_edit_file", "write"),
    ):
        assert classification_tags(_BUILTIN_ANNOTATIONS[name]) == frozenset({tag})
        assert tag in get_tool_entry(name).tags
    # shell_bash is open-world effectful: NEITHER read nor write (its writes/egress live behind
    # the OS fence, not a catalog write tag).
    assert classification_tags(_BUILTIN_ANNOTATIONS["shell_bash"]) == frozenset()
    shell_tags = get_tool_entry("shell_bash").tags
    assert "read" not in shell_tags
    assert "write" not in shell_tags


def test_unannotated_tool_fails_safe_to_not_read_only() -> None:
    """#1061 fail-safe: a tool with NO annotations is NOT read-only and projects effectful.

    ``classification_tags(None)`` yields no ``read`` tag (most-restrictive default), so
    ``is_read_only`` returns False for an unannotated/unknown tool — whether via the catalog
    signal (built-in path) or an external-MCP context carrying no valid ``readOnlyHint``.
    """
    from clio_agent.tools.catalog import classification_tags

    assert classification_tags(None) == frozenset()
    assert classification_tags({"readOnlyHint": "true"}) == frozenset()  # malformed -> fail closed
    assert is_read_only("tool", "totally_unknown_tool", {}, None) is False
    absent_ctx = {"kind": "external_mcp", "annotations": None}
    assert is_read_only("tool", "totally_unknown_tool", {}, absent_ctx) is False


def test_partial_annotations_missing_open_world_hint_are_not_write() -> None:
    """#1061 fail-safe: a mutating tool that OMITS ``openWorldHint`` is NOT catalog ``write``.

    Per the MCP spec ``openWorldHint`` defaults to ``True`` (open-world) when absent, so a
    bounded ``write`` (auto-approvable under ``auto-edits``) must POSITIVELY declare
    ``openWorldHint=False``. A present-but-partial block that declares an effect but omits
    ``openWorldHint`` must fall through to ``frozenset()`` — never auto-approve as bounded.
    """
    from clio_agent.tools.catalog import classification_tags

    assert classification_tags({"destructiveHint": True}) == frozenset()
    assert classification_tags({"readOnlyHint": False}) == frozenset()
    # An explicit open-world mutation is likewise not a bounded write.
    assert classification_tags({"destructiveHint": True, "openWorldHint": True}) == frozenset()
    # Positively-declared closed-world mutation still classifies write.
    assert classification_tags({"destructiveHint": True, "openWorldHint": False}) == frozenset(
        {"write"}
    )


def test_grant_record_synthesizes_kind_for_legacy_rows() -> None:
    """A legacy row without ``kind`` normalizes: kind synthesized from the set pattern field."""
    assert (
        GrantRecord.from_policy_row(
            {"scope": "session", "tool_name_pattern": "shell.*", "action": "deny"}
        ).kind
        == KIND_TOOL
    )
    assert (
        GrantRecord.from_policy_row(
            {"scope": "workspace", "scope_id": "w", "host_pattern": "ok.test", "action": "allow"}
        ).kind
        == KIND_DOMAIN
    )
    assert (
        GrantRecord.from_policy_row(
            {"scope": "session", "path_pattern": "/tmp/*", "action": "ask"}
        ).kind
        == KIND_ROOT
    )


def test_grant_record_round_trips_through_policy_row() -> None:
    """from_policy_row → to_policy_row preserves kind, pattern, scope, and action semantics."""
    row = {
        "scope": "workspace",
        "scope_id": "ws_a",
        "host_pattern": "ok.test",
        "action": "allow",
        "created_from_permission_id": "perm_1",
    }
    grant = GrantRecord.from_policy_row(row)
    assert grant.kind == KIND_DOMAIN
    assert grant.pattern == "ok.test"
    assert grant.decision == "allow"
    round_tripped = grant.to_policy_row()
    assert round_tripped["kind"] == KIND_DOMAIN
    assert round_tripped["host_pattern"] == "ok.test"
    assert round_tripped["scope"] == "workspace"
    assert round_tripped["scope_id"] == "ws_a"
    assert round_tripped["action"] == "allow"
    # The reconstructed row resolves to the same decision through the one matcher.
    assert resolve("domain", "ok.test", policies=[round_tripped], workspace_id="ws_a") == "allow"


def test_domain_kind_preserves_session_scope_leak_guard() -> None:
    """resolve(kind="domain") honours ONLY an explicit workspace-scoped host row (leak guard)."""
    policies = [
        # session-scoped host grant — must NEVER match at the chokepoint for any workspace.
        {"scope": "session", "scope_id": "sess_a", "action": "allow", "host_pattern": "leak.test"},
        # empty workspace scope_id — must NOT act as a wildcard.
        {"scope": "workspace", "scope_id": "", "action": "allow", "host_pattern": "wild.test"},
        # a proper workspace-scoped grant — honoured only for ws_a.
        {"scope": "workspace", "scope_id": "ws_a", "action": "allow", "host_pattern": "ok.test"},
    ]
    assert resolve("domain", "leak.test", policies=policies, workspace_id="ws_a") == ""
    assert resolve("domain", "leak.test", policies=policies, workspace_id="ws_b") == ""
    assert resolve("domain", "wild.test", policies=policies, workspace_id="ws_a") == ""
    assert resolve("domain", "ok.test", policies=policies, workspace_id="ws_a") == "allow"
    assert resolve("domain", "ok.test", policies=policies, workspace_id="ws_b") == ""


def test_domain_rule_port_and_every_workspace_scope() -> None:
    """A ``host:port`` rule matches that port only; ``scope_id "*"`` names every workspace."""
    policies = [
        {"scope": "workspace", "scope_id": "*", "action": "allow", "host_pattern": "git.test:22"},
        {"scope": "workspace", "scope_id": "*", "action": "deny", "host_pattern": "[::1]:8080"},
    ]

    def at(host: str, port: int, ws: str = "ws_a") -> str:
        return resolve("domain", host, policies=policies, workspace_id=ws, port=port)

    assert at("git.test", 22) == "allow" and at("git.test", 22, "ws_b") == "allow"
    assert at("git.test", 443) == "" and at("git.test", 0) == ""  # unknown port fails closed
    assert at("::1", 8080) == "deny" and at("::1", 80) == ""
    assert resolve("domain", "git.test", policies=policies, workspace_id="", port=22) == ""


def test_policy_validation_rejects_a_bad_port_and_session_every_workspace() -> None:
    from clio_agent.gact.runtime.permission_policies import _validate_permission_policies

    rows = [
        {"scope": "workspace", "scope_id": "*", "action": "allow", "host_pattern": "a.test:99999"},
        {"scope": "workspace", "scope_id": "w", "action": "allow", "host_pattern": "a.test:ssh"},
        {"scope": "session", "scope_id": "*", "action": "allow", "host_pattern": "a.test"},
        {"scope": "workspace", "scope_id": "*", "action": "allow", "host_pattern": "a.test:22"},
        {"scope": "workspace", "scope_id": "w", "action": "allow", "host_pattern": "::1"},
    ]
    clean, errors = _validate_permission_policies(rows)
    assert [(e["index"], e["field"]) for e in errors] == [
        (0, "host_pattern"),
        (1, "host_pattern"),
        (2, "scope_id"),
    ]
    assert [row["host_pattern"] for row in clean] == ["a.test:22", "::1"]


def test_tool_kind_treats_empty_scope_id_as_wildcard() -> None:
    """Per-kind divergence: unlike domain, a tool policy's empty scope_id IS a scope wildcard."""
    policies = [{"scope": "session", "scope_id": "", "tool_name_pattern": "*", "action": "deny"}]
    assert resolve("tool", "anything", policies=policies, session_id="sess_x") == "deny"


# ---- P0.1 priority bands (#1059) -----------------------------------------------------------


def test_golden_legacy_no_priority_reproduces_first_match() -> None:
    """MIGRATION GOLDEN: legacy (no-priority) rows resolve IDENTICALLY to first-match.

    An allow-THEN-deny pair on the SAME tool must return the EARLIER row's action, and the
    reversed order must flip the result — proving the descending-by-index migration reproduces
    the old first-match scan exactly (the most-restrictive tie-break never fires for legacy rows).
    """
    allow_then_deny = [
        {"scope": "session", "scope_id": "s", "tool_name_pattern": "shell.exec", "action": "allow"},
        {"scope": "session", "scope_id": "s", "tool_name_pattern": "shell.exec", "action": "deny"},
    ]
    assert resolve("tool", "shell.exec", policies=allow_then_deny, session_id="s") == "allow"

    deny_then_allow = [
        {"scope": "session", "scope_id": "s", "tool_name_pattern": "shell.exec", "action": "deny"},
        {"scope": "session", "scope_id": "s", "tool_name_pattern": "shell.exec", "action": "allow"},
    ]
    assert resolve("tool", "shell.exec", policies=deny_then_allow, session_id="s") == "deny"


def test_priority_band_higher_number_wins_across_bands() -> None:
    """Highest-priority band wins: a lower-priority deny loses to a higher-priority allow."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "*",
            "action": "deny",
            "priority": 40,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "fs_read_file",
            "action": "allow",
            "priority": 50,
        },
    ]
    # allow@50 outranks deny@40 for the read-only subject.
    assert resolve("tool", "fs_read_file", policies=policies, session_id="s") == "allow"


def test_priority_band_specific_write_deny_outranks_broad_allow() -> None:
    """A higher-priority write-scoped deny beats a lower-priority broad allow."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "*",
            "action": "allow",
            "priority": 40,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "fs_write_file",
            "action": "deny",
            "priority": 65,
        },
    ]
    assert resolve("tool", "fs_write_file", policies=policies, session_id="s") == "deny"


def test_priority_band_highest_path_allow_wins() -> None:
    """An even-higher-priority path-scoped allow wins over a write deny for the matching path."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "fs_write_file",
            "action": "deny",
            "priority": 65,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "fs_write_file",
            "path_pattern": "/tmp/*",
            "action": "allow",
            "priority": 70,
        },
    ]
    assert (
        resolve(
            "tool",
            "fs_write_file",
            policies=policies,
            session_id="s",
            path="/tmp/x",
        )
        == "allow"
    )
    # A path outside the allow band still falls to the write deny.
    assert (
        resolve(
            "tool",
            "fs_write_file",
            policies=policies,
            session_id="s",
            path="/etc/x",
        )
        == "deny"
    )


def test_priority_tie_break_most_restrictive_wins() -> None:
    """A TIE at the highest band resolves to the MOST-RESTRICTIVE action (deny > allow)."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.exec",
            "action": "allow",
            "priority": 50,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.exec",
            "action": "deny",
            "priority": 50,
        },
    ]
    assert resolve("tool", "shell.exec", policies=policies, session_id="s") == "deny"
    # Order-independent: the tie-break, not insertion order, decides.
    assert (
        resolve("tool", "shell.exec", policies=list(reversed(policies)), session_id="s") == "deny"
    )


def test_grant_record_round_trips_priority() -> None:
    """A GrantRecord carries an integer ``priority`` through the policy-row round-trip."""
    row = {
        "scope": "session",
        "scope_id": "s",
        "tool_name_pattern": "shell.*",
        "action": "deny",
        "priority": 42,
    }
    grant = GrantRecord.from_policy_row(row)
    assert grant.priority == 42
    assert grant.to_policy_row()["priority"] == 42
    # A legacy row without a priority yields ``None`` (migration owns the default).
    assert GrantRecord.from_policy_row({"scope": "session", "action": "deny"}).priority is None


def test_validate_rejects_malformed_priority() -> None:
    """A non-integer (or bool) priority is REJECTED with a typed reason (no silent default)."""
    _clean, errors = _validate_permission_policies(
        [{"scope": "session", "action": "deny", "priority": "high"}]
    )
    assert any(e["field"] == "priority" for e in errors)
    _clean, bool_errors = _validate_permission_policies(
        [{"scope": "session", "action": "deny", "priority": True}]
    )
    assert any(e["field"] == "priority" for e in bool_errors)
    # A valid integer priority passes and is preserved.
    clean, ok_errors = _validate_permission_policies(
        [{"scope": "session", "action": "deny", "priority": 55}]
    )
    assert ok_errors == []
    assert clean[0]["priority"] == 55


def test_migrate_priorities_stamps_descending_by_index() -> None:
    """Migration stamps unique DESCENDING priorities (first row highest) on legacy rows only."""
    rows = [
        {"scope": "session", "action": "allow"},
        {"scope": "session", "action": "deny"},
        {"scope": "session", "action": "ask", "priority": 999},
    ]
    migrate_priorities(rows)
    assert rows[0]["priority"] == 3
    assert rows[1]["priority"] == 2
    assert rows[2]["priority"] == 999  # explicit priority left untouched


# ---- P0.1 follow-up: sticky runtime appends must not collide with migrated rows -------------


def test_sticky_append_does_not_collide_with_migrated_legacy_row(tmp_path: Path) -> None:
    """REGRESSION: a sticky runtime append must keep appended-last (lowest) precedence.

    Reproduces the confirmed review probe: a store already loaded/migrated with a single legacy
    ``allow(tool='git.*')`` row (migrated to ``priority=1``, since it is the sole row) THEN gets a
    runtime sticky ``deny(tool='git.push')`` row appended through the REAL app code path
    (``_apply_kind_grant`` -> ``_grant_workspace_tool``, exactly what
    ``POST /v1/workspaces/{wid}/grants`` with ``kind="tool"`` calls) — not a hand-built dict.

    Before the fix, the appended row got no explicit ``priority``, so ``resolve()``'s live
    ``_effective_priority`` computed it as ``total - index = 2 - 1 = 1`` -- colliding with the
    legacy row's migrated ``priority=1`` -- and the most-restrictive tie-break fired, flipping the
    result to ``deny``. The fix must keep first-match (appended-last = lowest precedence): the
    legacy ``allow`` row, matched first under the OLD scan order, must still win.
    """
    from clio_agent.gact.routes.workspaces import _apply_kind_grant

    app = build_app(sessions_path=tmp_path / "s.json")
    root = tmp_path / "proj"
    root.mkdir()
    ws = app.state.workspaces.create(name="p", root_path=str(root))

    legacy_row = {
        "scope": "workspace",
        "scope_id": ws.id,
        "tool_name_pattern": "git.*",
        "action": "allow",
    }
    migrate_priorities([legacy_row])
    assert legacy_row["priority"] == 1  # sole row -> migrated to priority=1
    app.state.permission_policies = [legacy_row]

    asyncio.run(_apply_kind_grant(app, ws.id, "tool", {"pattern": "git.push", "decision": "deny"}))

    assert len(app.state.permission_policies) == 2
    appended = app.state.permission_policies[1]
    assert appended["action"] == "deny"
    assert appended["priority"] != legacy_row["priority"]  # no collision

    result = resolve("tool", "git.push", policies=app.state.permission_policies, workspace_id=ws.id)
    assert result == "allow"  # appended-last preserved: first-match (allow) still wins


def test_two_successive_sticky_appends_both_preserve_first_match(tmp_path: Path) -> None:
    """Two successive sticky appends each get a strictly-lower unique priority (monotonic)."""
    from clio_agent.gact.routes.workspaces import _apply_kind_grant

    app = build_app(sessions_path=tmp_path / "s.json")
    root = tmp_path / "proj"
    root.mkdir()
    ws = app.state.workspaces.create(name="p", root_path=str(root))

    legacy_row = {
        "scope": "workspace",
        "scope_id": ws.id,
        "tool_name_pattern": "git.*",
        "action": "allow",
    }
    migrate_priorities([legacy_row])
    app.state.permission_policies = [legacy_row]

    asyncio.run(_apply_kind_grant(app, ws.id, "tool", {"pattern": "git.push", "decision": "deny"}))
    asyncio.run(
        _apply_kind_grant(app, ws.id, "tool", {"pattern": "git.rebase", "decision": "deny"})
    )

    priorities = [row["priority"] for row in app.state.permission_policies]
    assert len(set(priorities)) == 3  # all three rows uniquely prioritized, no collisions

    # First-match preserved for BOTH appended tools: the legacy allow still wins for each.
    assert (
        resolve("tool", "git.push", policies=app.state.permission_policies, workspace_id=ws.id)
        == "allow"
    )
    assert (
        resolve("tool", "git.rebase", policies=app.state.permission_policies, workspace_id=ws.id)
        == "allow"
    )


# ---- P0.2 modes axis + event axis + plan_acl/hook kinds (#1060) ----------------------------


def test_modes_axis_narrows_to_matching_mode() -> None:
    """A row with a non-empty ``modes`` matches ONLY when ``mode`` is one of its entries.

    A deny scoped ``modes=[plan]`` fires under ``mode="plan"`` but is skipped under ``mode="edit"``
    and the default ``mode=""`` — for the latter cases a lower-priority allow row (or ``""``) wins.
    """
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.exec",
            "action": "deny",
            "modes": ["plan"],
            "priority": 50,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.exec",
            "action": "allow",
            "priority": 10,
        },
    ]
    # plan: the higher-priority plan-scoped deny is in scope and wins.
    assert resolve("tool", "shell.exec", policies=policies, session_id="s", mode="plan") == "deny"
    # edit: the plan-scoped deny is skipped; the lower allow is the only match.
    assert resolve("tool", "shell.exec", policies=policies, session_id="s", mode="edit") == "allow"
    # default mode="": the plan-scoped deny is skipped; allow wins.
    assert resolve("tool", "shell.exec", policies=policies, session_id="s") == "allow"

    # With ONLY the plan-scoped deny present, a non-plan mode matches nothing -> "".
    only_plan = [policies[0]]
    assert resolve("tool", "shell.exec", policies=only_plan, session_id="s", mode="edit") == ""
    assert resolve("tool", "shell.exec", policies=only_plan, session_id="s") == ""


def test_on_event_axis_narrows_to_matching_event() -> None:
    """A row with a non-empty ``on`` matches ONLY the named event; absent ``on`` matches any."""
    scoped = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.exec",
            "action": "deny",
            "on": ["PreToolUse"],
        }
    ]
    assert (
        resolve("tool", "shell.exec", policies=scoped, session_id="s", event="PreToolUse") == "deny"
    )
    # A different event (and the default empty event) does not match the on-scoped row.
    assert resolve("tool", "shell.exec", policies=scoped, session_id="s", event="PostToolUse") == ""
    assert resolve("tool", "shell.exec", policies=scoped, session_id="s") == ""

    # A row with NO ``on`` matches any event (backward compat).
    unscoped = [
        {"scope": "session", "scope_id": "s", "tool_name_pattern": "shell.exec", "action": "deny"}
    ]
    assert (
        resolve("tool", "shell.exec", policies=unscoped, session_id="s", event="PreToolUse")
        == "deny"
    )
    assert resolve("tool", "shell.exec", policies=unscoped, session_id="s") == "deny"


def test_axis_backward_compat_rows_without_modes_or_on() -> None:
    """Rows carrying NO ``modes``/``on`` resolve IDENTICALLY to P0.1, with the new params defaulted."""
    # Re-assert the priority-band and tie-break cases with mode/event supplied — no change.
    banded = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "*",
            "action": "deny",
            "priority": 40,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "fs_read_file",
            "action": "allow",
            "priority": 50,
        },
    ]
    # NOTE: mode is deliberately NOT "plan"/"architect" here — those are plan-restricted modes
    # where the built-in plan_acl mode-lock is dynamically raised above every matching user row
    # (adversarial-review finding #1, #1063), so an explicit user priority of 50 would no longer
    # beat the (now-elevated) @40+ deny band there. "edit" isolates what this test actually checks:
    # an axis-less row resolves identically to P0.1 with the new mode/event kwargs supplied.
    assert (
        resolve("tool", "fs_read_file", policies=banded, session_id="s", mode="edit", event="X")
        == "allow"
    )
    tie = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.exec",
            "action": "allow",
            "priority": 50,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.exec",
            "action": "deny",
            "priority": 50,
        },
    ]
    assert (
        resolve("tool", "shell.exec", policies=tie, session_id="s", mode="edit", event="Y")
        == "deny"
    )


def test_plan_acl_and_hook_kinds_round_trip_through_grant_record() -> None:
    """The new ``plan_acl``/``hook`` kinds round-trip through GrantRecord (kind preserved)."""
    for kind in (KIND_PLAN_ACL, KIND_HOOK):
        row = {
            "kind": kind,
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "shell.*",
            "action": "deny",
        }
        grant = GrantRecord.from_policy_row(row)
        assert grant.kind == kind
        assert grant.pattern == "shell.*"
        assert grant.decision == "deny"
        round_tripped = grant.to_policy_row()
        assert round_tripped["kind"] == kind
        assert round_tripped["tool_name_pattern"] == "shell.*"
        assert round_tripped["scope"] == "session"
        assert round_tripped["action"] == "deny"


def test_plan_acl_and_hook_grants_preserve_axis_fields_through_grant_record() -> None:
    """REGRESSION: GrantRecord must NOT silently drop ``modes``/``on`` on round-trip (review finding).

    Before the fix, ``from_policy_row`` never captured the axis fields and ``to_policy_row`` never
    re-emitted them, so a ``plan_acl`` grant scoped ``modes=["plan"]`` (or a ``hook`` grant scoped
    ``on=["PreToolUse"]``) built through ``GrantRecord`` would silently WIDEN to match any
    mode/event the moment it was persisted via ``to_policy_row`` -- exactly the latent
    grant-widening P1.1/P2's plan-ACL/hook authoring would hit.
    """
    plan_row = {
        "kind": KIND_PLAN_ACL,
        "scope": "session",
        "scope_id": "s",
        "tool_name_pattern": "shell.*",
        "action": "deny",
        "modes": ["plan"],
    }
    plan_grant = GrantRecord.from_policy_row(plan_row)
    assert plan_grant.modes == ("plan",)
    assert plan_grant.on == ()
    plan_round_tripped = plan_grant.to_policy_row()
    assert plan_round_tripped["modes"] == ["plan"]
    assert "on" not in plan_round_tripped  # empty axis: no key added (backward-compat row shape)

    hook_row = {
        "kind": KIND_HOOK,
        "scope": "session",
        "scope_id": "s",
        "tool_name_pattern": "shell.*",
        "action": "deny",
        "on": ["PreToolUse"],
    }
    hook_grant = GrantRecord.from_policy_row(hook_row)
    assert hook_grant.on == ("PreToolUse",)
    assert hook_grant.modes == ()
    hook_round_tripped = hook_grant.to_policy_row()
    assert hook_round_tripped["on"] == ["PreToolUse"]
    assert "modes" not in hook_round_tripped

    # The round-tripped rows still enforce the SAME axis-narrowed decision through resolve().
    assert (
        resolve(
            "tool",
            "shell.exec",
            policies=[plan_round_tripped],
            session_id="s",
            mode="plan",
        )
        == "deny"
    )
    assert (
        resolve(
            "tool",
            "shell.exec",
            policies=[plan_round_tripped],
            session_id="s",
            mode="edit",
        )
        == ""
    )
    assert (
        resolve(
            "tool",
            "shell.exec",
            policies=[hook_round_tripped],
            session_id="s",
            event="PreToolUse",
        )
        == "deny"
    )
    assert (
        resolve(
            "tool",
            "shell.exec",
            policies=[hook_round_tripped],
            session_id="s",
            event="PostToolUse",
        )
        == ""
    )

    # A row with NO axis fields at all still round-trips to a row with NO axis keys (no accretion).
    plain_row = {
        "kind": KIND_TOOL,
        "scope": "session",
        "scope_id": "s",
        "tool_name_pattern": "shell.*",
        "action": "deny",
    }
    plain_round_tripped = GrantRecord.from_policy_row(plain_row).to_policy_row()
    assert "modes" not in plain_round_tripped
    assert "on" not in plain_round_tripped


def test_validate_rejects_malformed_modes_and_on() -> None:
    """A non-list (or non-string entry) ``modes``/``on`` is REJECTED with a typed reason."""
    _clean, modes_not_list = _validate_permission_policies(
        [{"scope": "session", "action": "deny", "modes": "plan"}]
    )
    assert any(e["field"] == "modes" for e in modes_not_list)

    _clean, modes_bad_entry = _validate_permission_policies(
        [{"scope": "session", "action": "deny", "modes": ["plan", 3]}]
    )
    assert any(e["field"] == "modes" for e in modes_bad_entry)

    _clean, on_not_list = _validate_permission_policies(
        [{"scope": "session", "action": "deny", "on": {"PreToolUse": True}}]
    )
    assert any(e["field"] == "on" for e in on_not_list)

    _clean, on_bad_entry = _validate_permission_policies(
        [{"scope": "session", "action": "deny", "on": ["PreToolUse", None]}]
    )
    assert any(e["field"] == "on" for e in on_bad_entry)

    # Well-formed axis fields (and the new kinds) pass validation and are preserved.
    clean, ok_errors = _validate_permission_policies(
        [
            {
                "kind": KIND_PLAN_ACL,
                "scope": "session",
                "action": "deny",
                "modes": ["plan"],
                "on": ["PreToolUse"],
            }
        ]
    )
    assert ok_errors == []
    assert clean[0]["modes"] == ["plan"]
    assert clean[0]["on"] == ["PreToolUse"]
    assert clean[0]["kind"] == KIND_PLAN_ACL


# --------------------------------------------------------------------------------------
# P1.1 #1063 — built-in plan-mode ACL as declarative plan_acl rows (deletes the 3x lock).
# --------------------------------------------------------------------------------------

_WRITE_TOOL = "fs_write_file"


def test_default_plan_acl_rows_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine ships banded plan_acl defaults: deny-all @40 and a plan-tool allow-band @50.

    No row lets a file tool write in plan mode: plan_update writes the plan. A fenced
    host also re-allows the shell for read_only (its writes reach only scratch and temp).
    """
    from clio_agent.runtime import sandbox

    monkeypatch.setattr(sandbox, "fence_enforced", lambda: True)
    fenced = [r for r in default_plan_acl_rows() if "read_only" in r["modes"]][1:]
    assert [(r["action"], r["tool_name_pattern"], r["modes"]) for r in fenced] == [
        ("allow", "shell_bash", ["read_only"])
    ]
    monkeypatch.setattr(sandbox, "fence_enforced", lambda: False)  # an unfenced host
    rows = default_plan_acl_rows()
    # 1 deny + one allow row per plan tool + one per architect tool.
    assert len(rows) == 1 + len(PLAN_ACL_PLAN_TOOLS) + len(PLAN_ACL_ARCHITECT_TOOLS)
    assert not [r for r in rows if r.get("path_pattern")]
    deny = rows[0]
    assert deny["action"] == "deny"
    assert deny["priority"] == PLAN_ACL_DENY_PRIORITY == 40
    # read_only (a side session) shares the deny-all row and has no allow band at all.
    assert set(deny["modes"]) == {"plan", "architect", "read_only"}
    assert not [r for r in rows if r["action"] == "allow" and "read_only" in r["modes"]]
    # The allow band re-allows exactly the plan-safe tools, scoped to plan mode, @50 (above deny).
    allow_tools = [r for r in rows[1:] if r["modes"] == ["plan"]]
    assert {r["tool_name_pattern"] for r in allow_tools} == set(PLAN_ACL_PLAN_TOOLS)
    for r in allow_tools:
        assert r["action"] == "allow"
        assert r["priority"] == PLAN_ACL_ALLOW_TOOL_PRIORITY == 50
        assert r["modes"] == ["plan"]

    architect_tools = [r for r in rows[1:] if r["modes"] == ["architect"]]
    assert {r["tool_name_pattern"] for r in architect_tools} == set(PLAN_ACL_ARCHITECT_TOOLS)
    for r in architect_tools:
        assert r["action"] == "allow"
        assert r["priority"] == PLAN_ACL_ALLOW_TOOL_PRIORITY == 50


def test_plan_acl_allows_registered_artifact_publication_in_architect_mode() -> None:
    """Architect may publish a registered artifact, but cannot use arbitrary write tools."""
    assert resolve("tool", "create_artifact", policies=[], session_id="s", mode="architect") == (
        "allow"
    )
    assert resolve("tool", _WRITE_TOOL, policies=[], session_id="s", mode="architect") == "deny"


def test_plan_acl_user_deny_blocks_architect_artifact_publication() -> None:
    """The Architect publication exception does not override an explicit user deny."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "create_artifact",
            "action": "deny",
        }
    ]
    assert (
        resolve("tool", "create_artifact", policies=policies, session_id="s", mode="architect")
        == "deny"
    )


def test_plan_acl_allows_plan_safe_tools_in_plan_mode() -> None:
    """plan_exit / ask_user / web_fetch resolve ALLOW in plan mode; a write tool stays DENIED."""
    for tool_name in PLAN_ACL_PLAN_TOOLS:
        assert resolve("tool", tool_name, policies=[], session_id="s", mode="plan") == "allow", (
            tool_name
        )
    # A write/edit tool is still denied by the @40 deny band (the allow-band is name-scoped).
    assert resolve("tool", _WRITE_TOOL, policies=[], session_id="s", mode="plan") == "deny"


@pytest.mark.parametrize("mode", ["plan", "architect"])
def test_run_code_is_allowed_in_plan_and_deep_research_and_the_shell_is_not(mode: str) -> None:
    """TD47: a script runs in plan mode (read-only kernel, nested calls gated one by one);
    Deep research (``architect``) too: live 2026-11-17 every researcher's script was denied.
    SABOTAGE: drop ``run_code`` from ``PLAN_ACL_PLAN_TOOLS`` or ``PLAN_ACL_ARCHITECT_TOOLS``."""
    assert resolve("tool", "run_code", policies=[], session_id="s", mode=mode) == "allow"
    assert resolve("tool", "shell_bash", policies=[], session_id="s", mode=mode) == "deny"


@pytest.mark.parametrize("mode", ["plan", "architect"])
def test_skill_delegation_preserves_explicit_denial_and_child_write_restrictions(mode: str) -> None:
    assert resolve("tool", "spawn_skill_task", policies=[], session_id="s", mode=mode) == "allow"
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "spawn_skill_task",
            "action": "deny",
        }
    ]
    assert (
        resolve("tool", "spawn_skill_task", policies=policies, session_id="s", mode=mode) == "deny"
    )
    assert resolve("tool", _WRITE_TOOL, policies=[], session_id="s", mode=mode) == "deny"
    assert (
        resolve("tool", "spawn_skill_task", policies=[], session_id="s", mode="read_only") == "deny"
    )


def test_plan_acl_allow_band_beats_user_deny_for_plan_exit() -> None:
    """A user ``deny plan_exit`` cannot strand the model: the dynamic allow-band outranks it."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "plan_exit",
            "action": "deny",
            "priority": 999,
        }
    ]
    assert resolve("tool", "plan_exit", policies=policies, session_id="s", mode="plan") == "allow"
    # Outside plan mode the plan-tool allow-band does not apply — the user deny stands.
    assert resolve("tool", "plan_exit", policies=policies, session_id="s", mode="edit") == "deny"


def test_plan_acl_user_deny_wins_over_allow_band_for_non_plan_exit_tool() -> None:
    """B5 F1 (#1057): a user ``deny web_fetch`` wins in plan mode (tighten-only).

    The plan-tool allow-band re-allows the plan-safe tools above the deny so plan mode isn't
    stranded — but ONLY ``plan_exit`` needs anti-lockout. A user who explicitly denies
    ``web_fetch``/``ask_user`` should have that deny win; the allow-band is suppressed for the
    non-``plan_exit`` tool when any matching user row is a deny.
    """
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "web_fetch",
            "action": "deny",
        }
    ]
    # web_fetch is denied by the user; the allow-band no longer overrides it.
    assert resolve("tool", "web_fetch", policies=policies, session_id="s", mode="plan") == "deny"
    # The SAME store's plan_exit stays allowed — the suppression is name-scoped, not global.
    assert resolve("tool", "plan_exit", policies=policies, session_id="s", mode="plan") == "allow"


def test_plan_acl_user_deny_plan_exit_still_allowed_anti_lockout() -> None:
    """B5 F1 (#1057): even a user ``deny plan_exit`` cannot strand the model — anti-lockout holds."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "plan_exit",
            "action": "deny",
        }
    ]
    assert resolve("tool", "plan_exit", policies=policies, session_id="s", mode="plan") == "allow"


def test_plan_acl_web_fetch_allowed_in_plan_with_empty_store() -> None:
    """B5 F1 (#1057): with no user rows, web_fetch is still allowed in plan mode (unchanged)."""
    assert resolve("tool", "web_fetch", policies=[], session_id="s", mode="plan") == "allow"


@pytest.mark.parametrize(
    "tool", ["web_search", "web_fetch", "literature_search", "literature_lookup"]
)
def test_architect_mode_allows_the_search_tools(tool: str) -> None:
    """Deep research runs as Architect; its researchers must be able to search and read."""
    assert resolve("tool", tool, policies=[], session_id="s", mode="architect") == "allow"
    assert resolve("tool", "fs_write_file", policies=[], session_id="s", mode="architect") == "deny"


def test_plans_dir_uses_agent_workspace_state_in_vcs() -> None:
    """A VCS workspace keeps generated plans outside its checkout."""
    from clio_agent.paths import workspace_state_dir

    p = plans_dir()
    assert p == workspace_state_dir(Path.cwd()) / "plans"
    assert p.is_absolute()


def test_plans_dir_uses_active_session_workspace(tmp_path: Path) -> None:
    """A hosted workspace owns its plan directory even when server cwd is another repo."""

    from clio_agent.paths import workspace_state_dir
    from clio_agent.tools.execution import tool_workspace_context

    workspace = tmp_path / "hosted-workspace"
    with tool_workspace_context(str(workspace)):
        assert plans_dir() == workspace_state_dir(workspace) / "plans"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("plan", "deny"), ("architect", "deny"), ("edit", "")],
)
def test_plan_acl_denies_write_tool_in_plan_and_architect(mode: str, expected: str) -> None:
    """A non-read write tool is denied in plan/architect via the @40 rule; edit is unconstrained."""
    # No persisted user policies — the deny comes purely from the built-in plan_acl default.
    assert (
        resolve("tool", _WRITE_TOOL, policies=[], session_id="s", path="pkg/x.py", mode=mode)
        == expected
    )


def test_plan_mode_denies_file_tool_writes_to_the_plans_dir() -> None:
    """No file-mutating tool writes in plan mode, the plans dir included: plan_update owns it."""
    target = str(plans_dir() / "2026-07-25-my-plan.md")
    assert resolve("tool", _WRITE_TOOL, policies=[], session_id="s", path=target, mode="plan") == (
        "deny"
    )


def test_plan_acl_carve_out_blocks_traversal_escape() -> None:
    """A ``..`` traversal out of the plans dir must NOT satisfy the carve-out (normalized match)."""
    escape = str(plans_dir() / ".." / "src" / "x.py")
    assert resolve("tool", _WRITE_TOOL, policies=[], session_id="s", path=escape, mode="plan") == (
        "deny"
    )
    # Even a ``.md`` traversal (which would match the raw glob because fnmatch ``*`` crosses
    # separators) is blocked once the path is normalized away from the plans dir.
    md_escape = str(plans_dir() / ".." / "evil.md")
    assert (
        resolve("tool", _WRITE_TOOL, policies=[], session_id="s", path=md_escape, mode="plan")
        == "deny"
    )


def test_plan_acl_carve_out_rejects_wrong_extension() -> None:
    """A non-``.md`` write inside the plans dir is still denied (carve-out is ``*.md`` only)."""
    target = str(plans_dir() / "foo.py")
    assert resolve("tool", _WRITE_TOOL, policies=[], session_id="s", path=target, mode="plan") == (
        "deny"
    )


def test_plan_acl_denies_source_write_in_plan_mode() -> None:
    """A plain source-file write in plan mode is denied (only the plans dir is carved out)."""
    assert (
        resolve("tool", _WRITE_TOOL, policies=[], session_id="s", path="src/app.py", mode="plan")
        == "deny"
    )


def test_plans_carve_out_does_not_apply_in_architect() -> None:
    """Architect has no plan-file write (the @70 carve-out is ``modes=[plan]`` only) — deny."""
    target = str(plans_dir() / "plan.md")
    assert (
        resolve("tool", _WRITE_TOOL, policies=[], session_id="s", path=target, mode="architect")
        == "deny"
    )


def test_user_allow_policy_does_not_override_plan_mode_deny() -> None:
    """An explicit user ``allow`` for a source glob does NOT beat the @40 plan_acl deny band."""
    policies = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "*",
            "path_pattern": "src/**",
            "action": "allow",
        }
    ]
    # In edit mode the user allow applies; in plan mode the higher plan_acl deny band wins.
    assert resolve("tool", _WRITE_TOOL, policies=policies, session_id="s", path="src/x.py") == (
        "allow"
    )
    assert (
        resolve(
            "tool", _WRITE_TOOL, policies=policies, session_id="s", path="src/x.py", mode="plan"
        )
        == "deny"
    )


def test_plan_acl_defaults_not_consulted_for_domain_kind() -> None:
    """The plan_acl defaults are tool-kind only — a ``domain`` resolve never sees them."""
    # Even with a plan-ish mode string, a domain resolve with no host policy returns "" (the
    # deny-"*" default must not leak into egress matching).
    assert resolve("domain", "example.com", policies=[], workspace_id="w", mode="plan") == ""


def test_plan_acl_deny_unbypassable_by_large_legacy_migrated_priority() -> None:
    """Adversarial-review finding #1 (#1063): the plan_acl mode-lock must be UNBYPASSABLE.

    P0.1 (#1059) migrates unprioritized legacy USER rows to effective priority ``total - index``
    (first row highest, up to ``total``). A persisted store with MORE than 40 unprioritized legacy
    rows gives its earliest row an effective priority ABOVE the static @40 plan_acl deny floor --
    so a stale ``allow(fs_write_file, src/**)`` sitting first in a 60-row store would
    (pre-fix) OUTRANK the plan-mode deny and punch straight through plan mode. That violates the
    campaign's hard invariant: plan mode overrides user allow-rules, not configurable.
    """
    rows: list[dict] = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": _WRITE_TOOL,
            "path_pattern": "src/**",
            "action": "allow",
        }
    ]
    # Pad to 60 total unprioritized rows so the first row's migrated priority is 60 - 0 == 60,
    # comfortably above the static @40 floor (none of these match the write tool below).
    for _ in range(59):
        rows.append(
            {
                "scope": "session",
                "scope_id": "s",
                "tool_name_pattern": "some.other.tool",
                "action": "ask",
            }
        )
    assert len(rows) == 60

    # The stale legacy allow must NOT punch through the plan-mode deny, no matter its migrated
    # priority.
    assert (
        resolve("tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py", mode="plan")
        == "deny"
    )
    # Outside a plan-restricted mode, the SAME store resolves the legacy allow unchanged (P0's
    # golden migration behavior is untouched by this fix).
    assert resolve("tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py") == "allow"
    # The plans dir is no exception: the plan is written by plan_update, not a file tool.
    target = str(plans_dir() / "foo.md")
    assert (
        resolve("tool", _WRITE_TOOL, policies=rows, session_id="s", path=target, mode="plan")
        == "deny"
    )


# --------------------------------------------------------------------------- #
# P1.2 #1064 — resolve_detail + plan_mode_deny_message                          #
# --------------------------------------------------------------------------- #


def test_plan_mode_deny_message_names_plan_mode_and_plan_file() -> None:
    """The model-facing message states Plan Mode, points at the plan file, and names the tool."""
    message = plan_mode_deny_message("plan", _WRITE_TOOL)
    assert "Plan Mode" in message
    assert "plan_update" in message
    assert _WRITE_TOOL in message


def test_resolve_detail_plan_acl_deny_carries_mode_message() -> None:
    """A plan_acl-authored deny (a write in plan mode) returns the mode-aware deny message."""
    action, deny_message = resolve_detail(
        "tool", _WRITE_TOOL, policies=[], session_id="s", path="src/x.py", mode="plan"
    )
    assert action == "deny"
    assert "Plan Mode" in deny_message
    assert "plan_update" in deny_message


def test_resolve_detail_user_deny_has_no_plan_message() -> None:
    """A user-policy deny (edit mode, no plan lock) resolves to deny with an EMPTY message."""
    rows = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": _WRITE_TOOL,
            "action": "deny",
        }
    ]
    action, deny_message = resolve_detail(
        "tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py", mode="edit"
    )
    assert action == "deny"
    assert deny_message == ""


def test_resolve_detail_plan_file_write_is_denied_toward_plan_update() -> None:
    """A file-tool write to the plans dir is denied in plan mode; the message names plan_update,
    the tool that writes the plan."""
    target = str(plans_dir() / "plan.md")
    action, deny_message = resolve_detail(
        "tool", _WRITE_TOOL, policies=[], session_id="s", path=target, mode="plan"
    )
    assert action == "deny"
    assert "plan_update" in deny_message


def test_plan_mode_deny_message_architect_is_not_plan_text() -> None:
    """Architect-mode deny message must not tell the model it is in/should exit Plan Mode.

    architect has no plan-file carve-out (it proposes diffs, it never writes files), so the
    plan-specific wording — "Plan Mode" and "exit plan mode" — is inaccurate guidance there and
    must not leak into the architect surface (review finding #1).
    """
    message = plan_mode_deny_message("architect", _WRITE_TOOL)
    assert "Plan Mode" not in message
    assert "exit plan mode" not in message.lower()
    assert "Deep research mode" in message and "Architect" not in message
    assert _WRITE_TOOL in message


def test_resolve_detail_architect_deny_is_not_plan_text() -> None:
    """An architect-mode plan_acl deny surfaces architect-accurate text, not Plan Mode wording."""
    action, deny_message = resolve_detail(
        "tool", _WRITE_TOOL, policies=[], session_id="s", path="src/x.py", mode="architect"
    )
    assert action == "deny"
    assert "Plan Mode" not in deny_message
    assert "exit plan mode" not in deny_message.lower()
    assert "Deep research mode" in deny_message and "Architect" not in deny_message


def test_resolve_detail_user_deny_plan_safe_tool_has_no_plan_message() -> None:
    """B5 F1 (#1057): a user ``deny web_fetch`` in plan mode carries NO plan-mode message.

    The plan-ACL deny ``"*"`` band is raised above the user deny (mode-lock unbypassable), so it
    tops the winning band — but the tool is only blocked because the USER denied it: web_fetch is
    plan-safe and its deny persists into edit mode. The mode-aware message ("would modify the
    system... exit plan mode to execute") is doubly misleading here, so ``resolve_detail`` must
    attribute the block to the user deny (empty message → generic denial text at the gate).
    """
    rows = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "web_fetch",
            "action": "deny",
        }
    ]
    action, deny_message = resolve_detail(
        "tool", "web_fetch", policies=rows, session_id="s", mode="plan"
    )
    assert action == "deny"
    assert deny_message == ""
    # The block genuinely persists in edit mode (proving it is a user deny, not a plan lock).
    assert resolve("tool", "web_fetch", policies=rows, session_id="s", mode="edit") == "deny"


def test_resolve_detail_user_deny_write_tool_in_plan_has_no_plan_message() -> None:
    """B5 F1 (#1057): a user ``deny`` of a genuine write tool in plan mode still has no plan text.

    Exiting plan mode would NOT unblock (the user deny outlives the mode), so telling the model to
    "exit plan mode to execute" is misleading — the generic denial text is the honest surface.
    """
    rows = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": _WRITE_TOOL,
            "action": "deny",
        }
    ]
    action, deny_message = resolve_detail(
        "tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py", mode="plan"
    )
    assert action == "deny"
    assert deny_message == ""


def test_resolve_detail_plan_deny_keeps_message_when_edit_would_unblock() -> None:
    """B5 F1 (#1057): a pure plan-mode block (edit mode unblocks) KEEPS the mode-aware message.

    A user ``allow@90`` + broad ``deny@10`` resolves to ALLOW in edit but DENY in plan (the
    allow-band is suppressed by the matching user deny). Here exiting plan mode really does unblock,
    so the plan message is accurate and must be preserved.
    """
    rows = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": _WRITE_TOOL,
            "action": "allow",
            "priority": 90,
        },
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": "*",
            "action": "deny",
            "priority": 10,
        },
    ]
    # Edit mode: the explicit allow@90 wins.
    assert (
        resolve("tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py", mode="edit")
        == "allow"
    )
    action, deny_message = resolve_detail(
        "tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py", mode="plan"
    )
    assert action == "deny"
    assert "Plan Mode" in deny_message


def test_resolve_detail_matches_resolve_action() -> None:
    """resolve_detail's action is byte-identical to resolve for the same arguments."""
    rows = [
        {
            "scope": "session",
            "scope_id": "s",
            "tool_name_pattern": _WRITE_TOOL,
            "path_pattern": "src/**",
            "action": "allow",
        }
    ]
    for mode in ("plan", "edit", "architect"):
        action_only = resolve(
            "tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py", mode=mode
        )
        action_detail, _msg = resolve_detail(
            "tool", _WRITE_TOOL, policies=rows, session_id="s", path="src/x.py", mode=mode
        )
        assert action_only == action_detail


# --------------------------------------------------------------------------------------
# B4 #1057 — grant-resolver kind enforcement (a domain host row must NOT bleed into a
# kind="tool" resolve via a stray ``tool_name_pattern: "*"``).
# --------------------------------------------------------------------------------------


def test_legacy_domain_row_does_not_bleed_into_tool_resolve() -> None:
    """A host-bearing (domain) row must never answer a ``kind="tool"`` resolve (kind-bleed).

    Legacy domain grants were persisted with BOTH ``host_pattern`` and a stray
    ``tool_name_pattern: "*"``; without a kind check the ``"*"`` glob let the domain row's
    ``allow`` leak onto EVERY tool call in the workspace (a security bleed). The same row must
    still answer its own ``kind="domain"`` resolve unchanged.
    """
    legacy_domain = {
        "scope": "workspace",
        "scope_id": "ws_a",
        "host_pattern": "ok.test",
        "tool_name_pattern": "*",  # the stray glob that caused the bleed
        "action": "allow",
    }
    # The bleed: shell_bash (or any tool) must NOT be allowed by a domain row.
    assert (
        resolve("tool", "shell_bash", policies=[legacy_domain], session_id="s", workspace_id="ws_a")
        == ""
    )
    # The domain row still allows its own host resolve (no regression to egress grants).
    assert resolve("domain", "ok.test", policies=[legacy_domain], workspace_id="ws_a") == "allow"


def test_explicit_domain_kind_row_does_not_bleed_into_tool_resolve() -> None:
    """An EXPLICIT ``kind="domain"`` row is likewise inadmissible to a tool resolve."""
    explicit_domain = {
        "kind": KIND_DOMAIN,
        "scope": "workspace",
        "scope_id": "ws_a",
        "host_pattern": "ok.test",
        "tool_name_pattern": "*",
        "action": "allow",
    }
    assert (
        resolve(
            "tool", "shell_bash", policies=[explicit_domain], session_id="s", workspace_id="ws_a"
        )
        == ""
    )
    assert resolve("domain", "ok.test", policies=[explicit_domain], workspace_id="ws_a") == "allow"


def test_legacy_tool_path_row_unregressed_by_kind_enforcement() -> None:
    """A legacy (no-kind) tool+path row still matches a ``kind="tool"`` resolve.

    The kind synthesis is host-presence ONLY: a ``path_pattern``-bearing row is NOT reclassified
    to ``fs_root`` — such sticky tool+path grants have always matched as ``kind="tool"``.
    """
    tool_path = {
        "scope": "session",
        "scope_id": "s",
        "tool_name_pattern": "fs_*",
        "path_pattern": "/data/*",
        "action": "allow",
    }
    assert (
        resolve("tool", "fs_read_file", policies=[tool_path], session_id="s", path="/data/x.txt")
        == "allow"
    )


def test_validate_normalizes_host_bearing_legacy_row() -> None:
    """Load-time normalization: a host-bearing row is stamped ``kind="domain"`` + stray glob dropped."""
    clean, errors = _validate_permission_policies(
        [
            {
                "scope": "workspace",
                "scope_id": "ws_a",
                "host_pattern": "ok.test",
                "tool_name_pattern": "*",
                "action": "allow",
            }
        ]
    )
    assert errors == []
    assert clean[0]["kind"] == KIND_DOMAIN
    assert "tool_name_pattern" not in clean[0]
    # After self-heal the row no longer bleeds into a tool resolve either.
    assert resolve("tool", "shell_bash", policies=clean, session_id="s", workspace_id="ws_a") == ""


def test_validate_rejects_invalid_explicit_kind() -> None:
    """An EXPLICIT ``kind`` that is not a valid discriminator is REJECTED with a typed reason.

    Without boundary validation a garbage/mis-cased kind (``"Domain"``) would fall through
    :func:`grant_resolver._kind_admitted` to the legacy host-presence classification and silently
    mis-route the row (⚑ no-silent-fallback). Absence stays legitimate (kind synthesized at match
    time), and every valid kind passes.
    """
    _clean, bad_kind = _validate_permission_policies(
        [{"kind": "Domain", "scope": "session", "action": "deny"}]
    )
    assert any(e["field"] == "kind" for e in bad_kind)

    _clean, garbage_kind = _validate_permission_policies(
        [{"kind": "nonsense", "scope": "session", "action": "deny"}]
    )
    assert any(e["field"] == "kind" for e in garbage_kind)

    # A missing kind is legitimate (synthesized from row shape); every valid kind is preserved.
    # A read rule's subject is a path, so its row carries the path_pattern it requires.
    def _row(kind: str) -> dict[str, str]:
        row = {"kind": kind, "scope": "session", "action": "deny"}
        if kind == "fs_read":
            row["path_pattern"] = "/secrets/*"
        return row

    clean, ok_errors = _validate_permission_policies(
        [{"scope": "session", "action": "deny"}] + [_row(k) for k in sorted(_VALID_KINDS)]
    )
    assert ok_errors == []
    assert "kind" not in clean[0]
    assert {row["kind"] for row in clean[1:]} == set(_VALID_KINDS)
