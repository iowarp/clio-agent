"""Exercise a generic ACP peer against the installed service, without a coding engine."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "e2e"))
from conftest import Clio, Model, tool_parts, wait_for  # noqa: E402
from test_acp_peer import _install_notebook  # noqa: E402

import clio_agent  # noqa: E402

OUT = ROOT / "evidence"
OUT.mkdir()
REPORT = {"peer": "ACP notebook fixture; no coding worker or model inference"}


def stage(name: str) -> None:
    print(name, flush=True)
    REPORT["stage"] = name
    (OUT / "receipt.json").write_text(json.dumps(REPORT, indent=2) + "\n")


def drive(page: Page, clio: Clio) -> None:
    stage("Create a trusted notebook session")
    _install_notebook(clio, clio.root / "notebook")
    created = clio.post("/v1/external-agents/notebook/sessions", {"workspace_id": "ws_default"})
    sid = created["session"]["id"]
    REPORT["session"] = sid
    route = f"/v1/sessions/{sid}"
    clio.post(route + "/external-agent/settings", {"config_id": "compact", "value": True})
    page.add_init_script(
        "localStorage.setItem('clio.recent-connections',JSON.stringify([{endpoint:location.origin,label:'CLIO'}]));"
    )
    page.set_default_timeout(45000)
    page.goto(clio.url + f"/workspaces/ws_default/sessions/{sid}", wait_until="domcontentloaded")
    composer = page.locator('textarea:visible, [contenteditable="true"]:visible').first
    composer.click()
    page.keyboard.type("Publish notes")
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(route + "/messages")):
        page.keyboard.press("Enter")
    tools = page.locator('[data-slot="tool-activity"][id^="tool-"]')
    timeline = page.locator('[data-slot="transcript-activity-timeline"]')

    def capture(name: str, waiting: set[str]) -> None:
        stage(name)
        expect(timeline).to_have_count(1, timeout=60000)
        if not waiting:
            disclosure = timeline.locator('[data-run-summary] [data-slot="activity-disclosure"]')
            expect(disclosure).to_be_visible(timeout=20000)
            if disclosure.get_attribute("aria-expanded") == "false":
                disclosure.click()
        expect(tools).to_have_count(2, timeout=20000)
        for key in ("print", "copy"):
            tool = page.locator(f"#tool-{key}")
            expect(tool).to_be_visible()
            action = tool.locator('[data-slot="tool-action-text"]')
            if key == "print" and not waiting:
                expect(action).to_have_text("Denied")
                expect(action).to_have_accessible_name("Show result for denied Publish notes")
                expect(tool.locator('[data-slot="activity-argument"]')).to_have_text(
                    "Publish notes"
                )
            else:
                expect(action).to_have_text("Publish notes")
            tone = "running" if key in waiting else "stopped" if key == "print" else "success"
            expect(tool.locator('[data-slot="status-indicator"]')).to_have_attribute(
                "data-tone", tone
            )
            expect(tool.locator('[data-slot="activity-waiting"]')).to_have_count(
                int(key in waiting)
            )
        expect(page.locator('[id^="tool-waiting:"]')).to_have_count(0)
        expect(page.get_by_text("Tool details unavailable", exact=True)).to_have_count(0)
        expect(
            page.locator("[data-sonner-toast]").filter(has_text="could not be shown")
        ).to_have_count(0)
        REPORT[name] = tools.evaluate_all(
            "nodes => nodes.map(n => ({id:n.id,text:n.innerText,tone:n.querySelector('[data-slot=status-indicator]')?.dataset.tone}))"
        )
        page.screenshot(path=OUT / f"{name}.png", animations="disabled")

    with clio.client() as client:
        stage("Check both permission links")
        cards = wait_for(
            lambda: (
                rows
                if len(rows := clio.get(route + "/interactions")["interactions"]) == 2
                else None
            ),
            60,
            "both notebook permissions",
        )
        links = {row["source"].get("invocation_id"): row["payload"] for row in cards}
        REPORT["links"] = [
            [key, obj["tool_call"]["input"]["tool_call_id"]] for key, obj in links.items()
        ]
        assert links.keys() == {"print", "copy"}
        for key, payload in links.items():
            assert payload["tool_call"]["tool_name"] == "external_execute"
            assert payload["tool_call"]["input"]["tool_call_id"] == key
            assert payload["tool_call"]["input"]["title"] == "publication_access"
        capture("01-concurrent", {"print", "copy"})
        page.reload(wait_until="domcontentloaded")
        capture("02-pending-reload", {"print", "copy"})
        client.permissions.respond(links["copy"]["permission_id"], "allow")
        expect(page.locator('#tool-copy [data-slot="status-indicator"]')).to_have_attribute(
            "data-tone", "success", timeout=30000
        )
        capture("03-one-pending", {"print"})
        page.get_by_role("button", name="Decline", exact=True).click()
        wait_for(lambda: client.sessions.get(sid).status == "idle", 60, "settled session")
        parts = tool_parts(client.messages.list(sid), "publish_notes")
        calls = [p for p in parts if p.type == "tool_call"]
        REPORT["recorded"] = [[p.call_id, p.status, p.tool_title] for p in calls]
        assert sorted(REPORT["recorded"]) == [
            ["copy", "completed", "Publish notes"],
            ["print", "denied", "Publish notes"],
        ]
        assert not client.permissions.list(session_id=sid, status="pending").permissions
        capture("04-settled", set())
        page.reload(wait_until="domcontentloaded")
        capture("05-settled-reload", set())
        stage("Concurrent ACP approvals verified")


def main() -> None:
    assert Path(clio_agent.__file__).is_relative_to(sys.prefix)
    for key, directory in (
        ("agent", "."),
        ("web", "external/gact-tui"),
        ("marketplace", "external/clio-agent-marketplace"),
    ):
        REPORT[key] = subprocess.check_output(
            ["git", "-C", directory, "rev-parse", "HEAD"], text=True
        ).strip()
    REPORT["run"] = os.environ["GITHUB_RUN_ID"]
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        model = Model()
        clio = Clio(
            root,
            model,
            workspace=root / "Notebook",
            extra_env={"CLIO_WEB_DIR": str(ROOT / "external/gact-tui/web/dist")},
        )
        try:
            stage("Start installed CLIO and sandboxed Chrome")
            clio.start()
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
                page = browser.new_page(viewport={"width": 1600, "height": 1040}, locale="en-US")
                try:
                    drive(page, clio)
                except BaseException:
                    page.screenshot(path=OUT / "blocked.png")
                    stage(REPORT["stage"])
                    raise
                finally:
                    browser.close()
        finally:
            clio.close()
            model.close()


if __name__ == "__main__":
    main()
