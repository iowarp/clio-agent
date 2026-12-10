"""A ``run_code`` script's approval covers its nested calls by approval mode (TD16)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from clio_agent.gact.app import _make_permission_gate, _tool_session_context, build_app
from clio_agent.gact.code_mode import grants
from tests.turn_signals import TURN_SIGNAL_BACKSTOP_S

pytestmark = pytest.mark.usefixtures("host_agent_executor")

#: A non-read call no catalog tag classifies: every mode but bypass asks for it.
_NON_READ = "shell.exec"


def _session(client: Any, mode: str) -> str:
    return client.post("/v1/sessions", json={"title": "t", "approval_mode": mode}).json()["id"]


def _pending(app: Any) -> dict[str, Any]:
    deadline = time.time() + TURN_SIGNAL_BACKSTOP_S
    while time.time() < deadline:
        rows = [r for r in app.state.permissions.values() if r["status"] == "pending"]
        if rows:
            return rows[0]
        time.sleep(0.02)
    raise AssertionError("no permission question appeared")


# spotter-ai and spotter-watcher need SPOTTER set up; `covers()` is unit-tested for them.
@pytest.mark.parametrize("mode", ["auto-edits", "ai-review"])
def test_the_script_approval_covers_nested_calls(tmp_path: Path, mode: str) -> None:
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, mode)
        gate = _make_permission_gate(app)
        token = grants.bind_grant(grants.ScriptGrant("call_1", "await tools.shell.exec()"))
        try:
            with _tool_session_context(sid):
                assert gate(_NON_READ, {"cmd": "ls"}) == "allow"
        finally:
            grants.reset_grant(token)
        (row,) = app.state.permissions.values()
        assert (row["status"], row["reason"]) == ("auto_approved", grants.REASON_SCRIPT_GRANT)


def test_a_script_keeps_the_approval_mode_it_was_accepted_with(tmp_path: Path) -> None:
    """CK10: a script approved under bypass keeps bypass for its nested calls after the
    session's mode changes to ask; a call outside the script follows the new mode.

    SABOTAGE: read the session's mode in the gate again (``current.approval_mode``)
    and the script's call asks."""
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        gate = _make_permission_gate(app)
        grant = grants.ScriptGrant("call_1", "await tools.shell.exec()", approval_mode="bypass")
        token = grants.bind_grant(grant)
        try:
            with _tool_session_context(sid):
                assert gate(_NON_READ, {"cmd": "ls"}) == "allow"
        finally:
            grants.reset_grant(token)
        assert grants.approval_mode(app.state.sessions.get(sid)) == "ask"


def test_without_a_script_the_same_call_asks(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "auto-edits")
        gate = _make_permission_gate(app)
        result: dict[str, str] = {}

        def fire() -> None:
            with _tool_session_context(sid):
                result["decision"] = gate(_NON_READ, {"cmd": "ls"})

        thread = threading.Thread(target=fire)
        thread.start()
        row = _pending(app)
        assert "script" not in row
        assert (
            client.post(f"/v1/permissions/{row['id']}", json={"action": "deny"}).status_code == 204
        )
        thread.join(timeout=5)
        assert result["decision"] == "deny"


def test_ask_mode_asks_with_the_script_and_allow_script_covers_the_rest(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        gate = _make_permission_gate(app)
        grant = grants.ScriptGrant("call_9", "for f in files:\n    await tools.shell.exec(f)")
        result: dict[str, str] = {}

        def fire() -> None:
            token = grants.bind_grant(grant)
            try:
                with _tool_session_context(sid):
                    result["first"] = gate(_NON_READ, {"cmd": "a"})
                    result["second"] = gate(_NON_READ, {"cmd": "b"})
            finally:
                grants.reset_grant(token)

        thread = threading.Thread(target=fire)
        thread.start()
        row = _pending(app)
        assert row["script"] == {"call_id": "call_9", "code": grant.code}
        assert row["actions"][-1] == grants.ALLOW_SCRIPT
        assert grant.asking.locked()  # the script's one open question
        answer = client.post(f"/v1/permissions/{row['id']}", json={"action": grants.ALLOW_SCRIPT})
        assert answer.status_code == 204
        thread.join(timeout=5)
        assert result == {"first": "allow", "second": "allow"}
        assert grant.covered and not grant.asking.locked()
        reasons = [r.get("reason") for r in app.state.permissions.values()]
        assert grants.REASON_SCRIPT_GRANT in reasons


def test_allow_script_on_the_scripts_own_question_covers_all_its_calls(tmp_path: Path) -> None:
    """Take 1r: one answer approves the script and its calls (an upload in chunks asks
    once, not once per chunk), named in its code or not."""
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        gate = _make_permission_gate(app)
        code = "for c in chunks:\n    await tools.shell.exec(c)"
        result: dict[str, Any] = {}

        def fire(action_key: str) -> None:
            grant = grants.ScriptGrant("call_7", code)
            with _tool_session_context(sid):
                with grants.approving(grant):
                    result[action_key] = [gate("run_code", {"code": code})]
                token = grants.bind_grant(grant)
                try:
                    result[action_key] += [gate(_NON_READ, {"cmd": c}) for c in "abc"]
                finally:
                    grants.reset_grant(token)

        thread = threading.Thread(target=fire, args=("script",))
        thread.start()
        row = _pending(app)
        assert row["tool_call"]["tool_name"] == "run_code"
        assert row["script"] == {"call_id": "call_7", "code": code}
        assert row["actions"][-1] == grants.ALLOW_SCRIPT
        answer = client.post(f"/v1/permissions/{row['id']}", json={"action": grants.ALLOW_SCRIPT})
        assert answer.status_code == 204
        thread.join(timeout=5)
        assert result["script"] == ["allow"] * 4
        asked = [r for r in app.state.permissions.values() if r.get("status") != "auto_approved"]
        assert len(asked) == 1  # only the script's own question


def test_allow_once_on_the_script_covers_the_calls_its_code_names(tmp_path: Path) -> None:
    """Take 1t: under ``ask``, "Allow once" on a script covers the nested calls its code
    names; a call it does not name still asks.

    SABOTAGE: drop ``grant.approved`` from ``covers()`` and the named call asks."""
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        gate = _make_permission_gate(app)
        code = "for c in chunks:\n    await tools.lab.download(path=c)"
        grant = grants.ScriptGrant("call_8", code, servers=("lab",))
        result: dict[str, Any] = {}

        def fire() -> None:
            with _tool_session_context(sid):
                with grants.approving(grant):
                    result["script"] = gate("run_code", {"code": code})
                token = grants.bind_grant(grant)
                try:
                    result["named"] = [gate("lab_download", {"path": c}) for c in "ab"]
                    result["unnamed"] = gate("lab_delete", {"path": "a"})
                finally:
                    grants.reset_grant(token)

        thread = threading.Thread(target=fire)
        thread.start()
        first = _pending(app)
        client.post(f"/v1/permissions/{first['id']}", json={"action": "allow"})
        unnamed = _pending(app)
        assert unnamed["tool_call"]["tool_name"] == "lab_delete"
        assert unnamed["actions"][-1] == grants.ALLOW_SCRIPT
        client.post(f"/v1/permissions/{unnamed['id']}", json={"action": "deny"})
        thread.join(timeout=5)
        assert result == {"script": "allow", "named": ["allow", "allow"], "unnamed": "deny"}
        covered = [
            r
            for r in app.state.permissions.values()
            if r.get("reason") == grants.REASON_SCRIPT_GRANT
        ]
        assert len(covered) == 2
        assert grant.approved and not grant.covered


def test_a_script_names_its_calls_by_attribute_or_by_name() -> None:
    grant = grants.ScriptGrant(
        "c",
        "r = await tools.lab.download(path=p)\nawait tools.call('lab_status', id=1)\n"
        "await tools.fs_read_file(path=p)",
        servers=("lab",),
    )
    assert grant.names("lab_download") and grant.names("lab_status")
    assert grant.names("fs_read_file")
    assert not grant.names("lab_delete") and not grant.names("lab")


def test_a_binding_the_script_uses_names_the_tools_its_own_source_names() -> None:
    """QA: ``await browser.open(url)`` asked again for ``browser_open`` after "Allow once" on
    the script, because the script's text names the binding, not the tool.

    SABOTAGE: return an empty set from ``binding_tools`` and ``browser_open`` is unnamed."""
    source = (
        "async def _call(name, **a):\n    return await tools.call(name, **a)\n"
        "class Browser:\n    async def open(self, url):\n"
        "        return await _call('browser_open', url=url)\n"
        "    async def act(self):\n        return await _call('browser_act')\n"
        "export = Browser()\n"
    )
    bindings = {"browser": {"source": source, "digest": "d"}}
    tools = ("browser_open", "browser_act", "browser_evaluate", "shell_bash")
    used = grants.binding_tools("page = await browser.open('https://example.org')", bindings, tools)
    assert used == {"browser_open", "browser_act"}
    assert grants.binding_tools("print(1)", bindings, tools) == frozenset()
    grant = grants.ScriptGrant("c", "await browser.open(u)", bound_tools=used)
    assert grant.names("browser_open") and not grant.names("browser_evaluate")


def test_allow_once_on_a_nested_call_covers_only_that_same_call_in_the_script() -> None:
    """One intent, one answer: "Allow once" on a nested call covers the same tool with the
    same arguments for the rest of that script; other arguments, another script ask."""
    from clio_agent.gact.runtime.grants import GRANTOR_USER

    grant = grants.ScriptGrant("c", "await tools.call(name, path='a')")
    token = grants.bind_grant(grant)
    try:
        assert not grants.covers("ask", "lab_delete", {"path": "a"})
        grants.answered({"action": "allow", "grantor": GRANTOR_USER}, "lab_delete", {"path": "a"})
        assert grants.covers("ask", "lab_delete", {"path": "a"})
        assert not grants.covers("ask", "lab_delete", {"path": "b"})
    finally:
        grants.reset_grant(token)
    other = grants.bind_grant(grants.ScriptGrant("d", "await tools.call(name, path='a')"))
    try:
        assert not grants.covers("ask", "lab_delete", {"path": "a"})
    finally:
        grants.reset_grant(other)


def test_only_a_persons_allow_of_the_script_covers_its_named_calls() -> None:
    from clio_agent.gact.runtime.grants import GRANTOR_REVIEWER, GRANTOR_USER

    for grantor, approved in ((GRANTOR_USER, True), (GRANTOR_REVIEWER, False)):
        grant = grants.ScriptGrant("c", "await tools.lab.download()", servers=("lab",))
        with grants.approving(grant):
            grants.answered({"action": "allow", "grantor": grantor})
        assert grant.approved is approved
        token = grants.bind_grant(grant)
        try:
            assert grants.covers("ask", "lab_download") is approved
        finally:
            grants.reset_grant(token)


def test_allow_script_is_refused_on_a_question_that_does_not_offer_it(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        gate = _make_permission_gate(app)

        def fire() -> None:
            with _tool_session_context(sid):
                gate(_NON_READ, {"cmd": "ls"})

        thread = threading.Thread(target=fire)
        thread.start()
        row = _pending(app)
        refused = client.post(f"/v1/permissions/{row['id']}", json={"action": grants.ALLOW_SCRIPT})
        assert refused.status_code == 422
        client.post(f"/v1/permissions/{row['id']}", json={"action": "deny"})
        thread.join(timeout=5)


def _background_question(app: Any, sid: str, stop: threading.Event) -> tuple[dict, Any]:
    """Ask the gate as a background script's nested call would; the row and the thread."""
    from clio_agent.gact import code_task_context as native_code

    result: dict[str, Any] = {}

    def fire() -> None:
        token = native_code._BACKGROUND_TASK.set(native_code.BackgroundTask("task_bg", stop))
        try:
            with _tool_session_context(sid):
                result["decision"] = _make_permission_gate(app)(_NON_READ, {"cmd": "ls"})
        finally:
            native_code._BACKGROUND_TASK.reset(token)

    thread = threading.Thread(target=fire, daemon=True)
    thread.start()
    return result, thread


def test_a_background_scripts_question_is_its_tasks_and_outlives_an_unrelated_stop(
    tmp_path: Path,
) -> None:
    """CT8: the question is tagged with the script's task; Stop on whatever turn the
    session runs then does not deny it; cancelling the task does.

    SABOTAGE: take the cancel token from the session's turn again -> the unrelated Stop
    denies the question -> red."""
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "auto-edits")
        stop = threading.Event()
        result, thread = _background_question(app, sid, stop)
        row = _pending(app)
        assert row["task_handle"] == "task_bg"
        unrelated = threading.Event()
        app.state.cancel_events[sid] = unrelated
        unrelated.set()  # the person stops a later turn of the same conversation
        time.sleep(0.5)
        assert thread.is_alive() and row["status"] == "pending"
        stop.set()  # the background task is cancelled
        thread.join(timeout=5)
        assert result["decision"] == "deny"


def test_a_background_scripts_question_resumes_on_the_answer_with_no_turn(
    tmp_path: Path,
) -> None:
    """With no turn running, the person's answer reaches the waiting script."""
    from fastapi.testclient import TestClient

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "auto-edits")
        result, thread = _background_question(app, sid, threading.Event())
        row = _pending(app)
        assert (
            client.post(f"/v1/permissions/{row['id']}", json={"action": "allow"}).status_code == 204
        )
        thread.join(timeout=5)
        assert result["decision"] == "allow"


def test_site_domain_grant_covers_sibling_subdomains_without_widening_shared_hosts(
    tmp_path: Path,
) -> None:
    """Finding #11: approving one subdomain of a site covers its sibling subdomains,
    while shared hosting suffixes (github.io) stay bounded to their tenant and explicit
    subdomain denies still win."""
    from fastapi.testclient import TestClient

    from clio_agent.gact.browser import host_gate
    from clio_agent.gact.runtime.grant_resolver import KIND_BROWSER_HOST
    from clio_agent.gact.runtime.grants import GRANTOR_USER

    assert host_gate.site_domain_for_host("www.blender.org") == "blender.org"
    assert host_gate.site_domain_for_host("download.blender.org") == "blender.org"
    assert host_gate.site_domain_for_host("a.b.blender.org") == "blender.org"
    assert host_gate.site_domain_for_host("www.example.com.mx") == "example.com.mx"
    assert host_gate.site_domain_for_host("shop.example.co.za") == "example.co.za"
    assert host_gate.site_domain_for_host("foo.github.io") == "foo.github.io"
    assert host_gate.site_domain_for_host("bar.foo.github.io") == "foo.github.io"
    assert host_gate.site_domain_for_host("myblog.blogspot.com") == "myblog.blogspot.com"
    assert host_gate.site_domain_for_host("app.azurestaticapps.net") == "app.azurestaticapps.net"
    assert host_gate.site_domain_for_host("sub.corp.local") == "sub.corp.local"
    assert host_gate.site_domain_for_host("127.0.0.1") == "127.0.0.1"
    assert host_gate.site_domain_for_host("::1") == "::1"
    assert host_gate.site_domain_for_host("localhost") == "localhost"

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        host_gate.grant(app, sid, "www.blender.org", grantor=GRANTOR_USER)
        assert host_gate.decision_for(app, sid, "blender.org") == "allow"
        assert host_gate.decision_for(app, sid, "download.blender.org") == "allow"
        assert host_gate.decision_for(app, sid, "notblender.org") == ""

        host_gate.grant(app, sid, "foo.github.io", grantor=GRANTOR_USER)
        assert host_gate.decision_for(app, sid, "foo.github.io") == "allow"
        assert host_gate.decision_for(app, sid, "bar.github.io") == ""

        app.state.permission_policies.append(
            {
                "kind": KIND_BROWSER_HOST,
                "scope": "session",
                "scope_id": sid,
                "host_pattern": "admin.blender.org",
                "action": "deny",
                "priority": 100,
                "grantor": GRANTOR_USER,
            }
        )
        assert host_gate.decision_for(app, sid, "admin.blender.org") == "deny"


def test_over_wide_saved_browser_host_grants_are_dropped_on_load_and_ignored(
    tmp_path: Path,
) -> None:
    """Finding #11 security: persisted browser_host allow rows whose host_pattern is a
    public or private suffix (e.g. com.mx, blogspot.com, github.io) must be dropped on load
    and never honored as wide grants at match time."""
    import json

    from clio_agent.gact.runtime.grant_resolver import KIND_BROWSER_HOST, resolve
    from clio_agent.gact.runtime.permission_policies import _load_permission_policies

    policies_file = tmp_path / "policies.json"
    policies_file.write_text(
        json.dumps(
            {
                "policies": [
                    {
                        "kind": KIND_BROWSER_HOST,
                        "scope": "workspace",
                        "scope_id": "ws1",
                        "host_pattern": "com.mx",
                        "action": "allow",
                    },
                    {
                        "kind": KIND_BROWSER_HOST,
                        "scope": "workspace",
                        "scope_id": "ws1",
                        "host_pattern": "*.blogspot.com",
                        "action": "allow",
                    },
                    {
                        "kind": KIND_BROWSER_HOST,
                        "scope": "session",
                        "scope_id": "s1",
                        "host_pattern": "github.io",
                        "action": "allow_session",
                    },
                    {
                        "kind": KIND_BROWSER_HOST,
                        "scope": "workspace",
                        "scope_id": "ws1",
                        "host_pattern": "example.com.mx",
                        "action": "allow",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    loaded = _load_permission_policies(policies_file)
    assert [row["host_pattern"] for row in loaded] == ["example.com.mx"]

    # Belt-and-suspenders: even an unvalidated in-memory row never widens a public suffix.
    raw_wide = [
        {
            "kind": KIND_BROWSER_HOST,
            "scope": "workspace",
            "scope_id": "ws1",
            "host_pattern": "com.mx",
            "action": "allow",
        }
    ]
    assert (
        resolve(KIND_BROWSER_HOST, "www.example.com.mx", policies=raw_wide, workspace_id="ws1")
        == ""
    )
    assert (
        resolve(KIND_BROWSER_HOST, "www.example.com.mx", policies=loaded, workspace_id="ws1")
        == "allow"
    )
    assert resolve(KIND_BROWSER_HOST, "other.com.mx", policies=loaded, workspace_id="ws1") == ""


def test_browser_tools_under_ask_defer_to_host_gate_and_honor_host_grants(
    tmp_path: Path,
) -> None:
    """Finding #11: under Ask first, browser_open/browser_navigate defer to host_gate
    instead of asking a duplicate tool-level question, and once a site is granted,
    navigation and page actions on that site (including sibling subdomains) auto-approve."""
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from clio_agent.gact.browser import host_gate
    from clio_agent.gact.browser import service as browser_service
    from clio_agent.gact.runtime.grants import GRANTOR_USER

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        gate = _make_permission_gate(app)
        with _tool_session_context(sid):
            # Before any host grant, browser_open defers to host_gate (no duplicate tool prompt).
            assert gate("browser_open", {"url": "https://www.blender.org"}) == "allow"
            # Once the site is granted, navigate + act on a sibling subdomain are covered.
            host_gate.grant(app, sid, "www.blender.org", grantor=GRANTOR_USER)
            assert (
                gate("browser_navigate", {"page": "p1", "url": "https://download.blender.org"})
                == "allow"
            )
            fake_page = SimpleNamespace(
                id="p1",
                session_id=sid,
                closed=False,
                host=lambda: "download.blender.org",
            )
            svc = browser_service.service()
            svc.pages["p1"] = fake_page  # type: ignore[assignment]
            try:
                assert gate("browser_act", {"page": "p1", "action": "click"}) == "allow"
                assert gate("browser_evaluate", {"page": "p1", "script": "1+1"}) == "allow"
                assert gate("browser_close", {"page": "p1"}) == "allow"
            finally:
                svc.pages.pop("p1", None)
        reasons = [r.get("reason") for r in app.state.permissions.values()]
        assert host_gate.REASON_HOST_GATE_DEFERRED in reasons
        assert reasons.count(host_gate.REASON_HOST_GRANTED) == 4


def test_session_approved_run_code_still_covers_named_calls_in_script(tmp_path: Path) -> None:
    """Finding #11: when run_code is already allowed by a user's session rule, its
    ScriptGrant is marked approved so named calls inside the script don't re-ask."""
    from fastapi.testclient import TestClient

    from clio_agent.gact.runtime.grant_resolver import KIND_TOOL
    from clio_agent.gact.runtime.grants import GRANTOR_USER
    from clio_agent.gact.runtime.permission_policies import _appended

    app = build_app(sessions_path=tmp_path / "s.json")
    with TestClient(app) as client:
        sid = _session(client, "ask")
        _appended(
            app,
            {
                "kind": KIND_TOOL,
                "scope": "session",
                "scope_id": sid,
                "tool_name_pattern": "run_code",
                "action": "allow_session",
                "grantor": GRANTOR_USER,
            },
        )
        gate = _make_permission_gate(app)
        grant = grants.ScriptGrant("c", "await tools.lab.download()", servers=("lab",))
        with _tool_session_context(sid):
            with grants.approving(grant):
                assert gate("run_code", {"code": grant.code}) == "allow"
            assert grant.approved is True
            token = grants.bind_grant(grant)
            try:
                assert gate("lab_download", {}) == "allow"
            finally:
                grants.reset_grant(token)
