"""One hosted macOS browser take. The qualified checkout stays unmodified."""

import json
import os
import re
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path
from uuid import uuid4

import httpx
import psutil
from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "e2e"))
from conftest import MODEL_ID, Clio, Model, tool_turn, wait_for  # noqa: E402

import clio_agent  # noqa: E402
import clio_coder  # noqa: E402
from clio_coder.fx_packaging import resolve_fx_binary  # noqa: E402

OUT = ROOT / "evidence"
OUT.mkdir()
ENTRY = Path(sysconfig.get_path("scripts")) / "clio-coder"
REPORT = {"model": "scripted LM Studio, no live credentials", "runner": "macos-15"}


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


def stage(name: str) -> None:
    print(name, flush=True)
    REPORT["stage"] = name
    (OUT / "receipt.json").write_text(json.dumps(REPORT, indent=2) + "\n")


def workers(clio: Clio, sid: str) -> dict:
    """Check the running process tree without saving environment or raw commands."""
    engine, source = resolve_fx_binary()
    assert engine and source.startswith("packaged:")
    commands = {}
    engines = []
    helpers = []
    for proc in psutil.Process(clio.process.pid).children(recursive=True):
        try:
            argv = proc.cmdline()
            exe = Path(proc.exe())
            parent = proc.ppid()
        except psutil.NoSuchProcess:
            continue
        if "acp" not in argv:
            if exe.name == "fx":
                assert exe.samefile(engine) and argv[1:3] == ["session", "fork"]
            continue
        index = argv.index("acp")
        print("ACP process", proc.pid, parent, exe.name, "command index", index, flush=True)
        if index and Path(argv[index - 1]).name == "clio-coder":
            assert Path(argv[index - 1]).samefile(ENTRY)
            assert argv[index:] == ["acp", "--session", sid]
            if index == 6 and argv[1] == "-I" and argv[3:5] == ["socks5", "--"]:
                # The in-fence SOCKS server forks before exec, retaining the target argv.
                assert Path(argv[2]).samefile(
                    Path(clio_agent.__file__).parent / "runtime/net_udp_client.py"
                )
                assert exe.samefile(psutil.Process().exe())
                helpers.append(
                    {"pid": proc.pid, "parent": parent, "helper": "net_udp_client.py socks5"}
                )
                continue
            commands[proc.pid] = (parent, exe, index)
        else:
            assert exe.samefile(engine) and argv[index:] == ["acp"], exe.name
            engines.append((proc.pid, parent))
    # Sandbox wrappers also carry the exact worker command after their own arguments.
    assert len(engines) == 1, engines
    engine_pid, worker_pid = engines[0]
    parent, interpreter, index = commands.pop(worker_pid)
    assert len(helpers) == 1 and helpers[0]["parent"] == worker_pid
    # On macOS sys.executable is a framework launcher, not the running Mach-O image.
    worker = {
        "installed_python": interpreter.samefile(psutil.Process().exe()),
        "command_index": index,
    }
    fence = []
    while parent in commands:
        parent, binary, index = commands.pop(parent)
        assert index > 2 and not binary.samefile(engine)
        fence.append(binary.name)
    return {
        "fence": fence,
        "worker": worker,
        "helpers": helpers,
        "worker_pid": worker_pid,
        "engine_pid": engine_pid,
        "engine_parent": worker_pid,
        "engine": source,
        "other_acp_processes": [(pid, p, exe.name, i) for pid, (p, exe, i) in commands.items()],
    }


def drive(page: Page, clio: Clio, receipt: str, base: str) -> None:
    def shot(name: str) -> None:
        page.screenshot(path=OUT / f"{name}.png", animations="disabled")

    page.set_default_timeout(60000)
    launches = []
    page.on(
        "request",
        lambda r: launches.append(r.url.split("/v1/")[1])
        if r.method == "POST" and re.search(r"/v1/external-agents/[^/]+/sessions$", r.url)
        else None,
    )
    page.on(
        "response",
        lambda r: print("HTTP", r.status, r.url.split("?")[0], flush=True)
        if r.status >= 400 and r.url.startswith(clio.url)
        else None,
    )
    page.add_init_script(
        "localStorage.setItem('clio.recent-connections',JSON.stringify([{endpoint:location.origin,label:'CLIO'}]));"
    )
    stage("Open Code via sidebar")
    page.goto(clio.url, wait_until="domcontentloaded", timeout=90000)
    tab = page.get_by_role("button", name="Code", exact=True)
    tab.click(timeout=100000)
    expect(page).to_have_url(re.compile(r"/code$"))
    page.get_by_label("Session title", exact=True).fill("Review a release note")
    page.locator("select").filter(has=page.locator('option[value="ws_default"]')).select_option(
        "ws_default"
    )
    new = page.get_by_role("button", name="New Code session", exact=True)
    expect(new).to_be_enabled(timeout=30000)
    shot("01-code")
    stage("Create the ACP session from Code")
    with page.expect_response(
        lambda r: r.request.method == "POST"
        and r.url.endswith("/v1/external-agents/clio-coder/sessions"),
        timeout=150000,
    ) as response:
        new.click()
    created = response.value.json()
    assert response.value.status == 201, created.get("error", {}).get("error")
    session, peer = created["session"], created["external_agent"]
    sid = session["id"]
    assert peer["agent_name"] == peer["id"] == "clio-coder"
    assert peer["plugin_id"] == "coding" and peer["protocol"] == "acp"
    assert Path(peer["executable"]).samefile(ENTRY)
    assert (
        session["model"]["provider_id"] == "lm_studio" and session["model"]["model_id"] == MODEL_ID
    )
    assert session["approval_mode"] == "ask"
    tree = Path(peer["worktree_path"])
    assert Path(peer["repo_root"]).samefile(clio.workspace) and not tree.samefile(clio.workspace)
    assert git(tree, "rev-parse", "HEAD") == base
    REPORT.update(
        session=sid,
        worker=peer["agent_name"],
        executable=peer["executable"],
        plugin=peer["plugin_id"],
        protocol=peer["protocol"],
        branch=peer["branch"],
        provider=session["model"],
        before=workers(clio, sid),
    )
    stage("Request the edit in the browser")
    page.wait_for_url(re.compile(f"/sessions/{sid}"))
    page.evaluate("""() => {
        window.gaps = [];
        new MutationObserver(() => {
            for (const toast of document.querySelectorAll('[data-sonner-toast]')) {
                if (/live updates? could not be shown/i.test(toast.textContent)) {
                    const reason = toast.querySelector('details')?.textContent || toast.textContent;
                    if (!window.gaps.includes(reason)) window.gaps.push(reason.slice(0, 500));
                }
            }
        }).observe(document.body, {childList: true, subtree: true, characterData: true});
    }""")
    composer = page.locator('textarea:visible, [contenteditable="true"]:visible').first
    composer.click()
    page.keyboard.type("Create release.txt with the release note for review.")
    with page.expect_request(
        lambda r: r.method == "POST" and r.url.endswith(f"/sessions/{sid}/messages")
    ):
        page.keyboard.press("Enter")
    stage("Check edit permission before approving")
    approve = page.get_by_role("button", name=re.compile("^Approve once", re.I))
    approve.wait_for(timeout=130000)
    with clio.client() as client:
        (permission,) = client.permissions.list(session_id=sid, status="pending").permissions
        assert permission.tool_call.tool_name == "external_edit"
        assert "release.txt" in str(permission.tool_call)
        assert not (tree / "release.txt").exists() and not (clio.workspace / "release.txt").exists()
        REPORT.update(permission="external_edit", pending=workers(clio, sid))
        notice = page.locator("[data-sonner-toast]").filter(has_text="could not be shown").first
        if notice.is_visible():
            notice.locator("summary").click(timeout=3000)
            REPORT["update_notice"] = notice.locator("details").inner_text()[:500]
            shot("02-update-notice")
            stage("Rejected frame before approval")
            raise AssertionError(REPORT["update_notice"])
        activity = page.locator('[data-slot="tool-activity"][id^="tool-"]')
        expect(activity).to_be_visible(timeout=15000)
        expect(activity.locator('[data-slot="activity-argument"]')).to_contain_text("release.txt")
        expect(activity.locator('[data-slot="status-indicator"]')).to_have_attribute(
            "data-tone", "running"
        )
        expect(page.get_by_text("Tool details unavailable", exact=True)).to_have_count(0)
        REPORT.update(tool_id=activity.get_attribute("id"), pending_row=activity.inner_text())
        action = activity.locator('[data-slot="tool-action-text"]')
        heading = page.locator(
            '[data-interaction-kind="permission"] [data-slot="pending-interaction-title"]'
        )
        expect(action).to_have_text("Writing")
        expect(heading).to_have_text("Writing")
        REPORT.update(
            approval_heading=heading.inner_text(),
            request_title=permission.tool_call.input["title"],
            operation=action.inner_text(),
        )
        assert REPORT["request_title"] == "file_mutation"
        shot("02-approval")
        stage("Check permission identity in technical details")
        page.locator('[data-slot="permission-info-button"]').click()
        dialog = page.get_by_role("dialog")
        expect(dialog).to_contain_text("external_edit")
        expect(dialog).to_contain_text("file_mutation")
        shot("02-technical")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        for checkout in (tree, clio.workspace):
            assert git(checkout, "rev-parse", "HEAD") == base
            assert not git(checkout, "status", "--porcelain", "--untracked-files=all")
            assert not (checkout / "release.txt").exists()
        REPORT["clean_before_approval"] = True
        stage("Approve once and await the worker's reply")
        approve.click()
        page.get_by_text("The release note is ready for review.", exact=False).first.wait_for(
            timeout=120000
        )
        wait_for(lambda: client.sessions.get(sid).status == "idle", 60, "settled Code session")
        answer = next(
            m for m in client.messages.list(sid) if m.role == "assistant" and m.stop_reason
        )
        code = answer.metadata["external_agent"]["report"]
        assert code["files_total"] == 1 and code["files"][0]["path"] == "release.txt"
        assert (tree / "release.txt").read_bytes() == (receipt + "\n").encode()
        assert not client.permissions.list(session_id=sid, status="pending").permissions
        expect(activity.locator('[data-slot="status-indicator"]')).to_have_attribute(
            "data-tone", "success", timeout=15000
        )
        assert activity.get_attribute("id") == REPORT["tool_id"]
        expect(action).to_have_text(REPORT["operation"])
        (call,) = [p for p in answer.parts if p.type == "tool_call"]
        assert call.tool_title == REPORT["operation"] and call.tool_name == "write_file"
        REPORT.update(recorded_title=call.tool_title, recorded_name=call.tool_name)
        expect(page.get_by_text("Tool details unavailable", exact=True)).to_have_count(0)
        REPORT["completed_row"] = activity.inner_text()
        shot("03-reply")
        disclosure = activity.locator('[data-slot="activity-disclosure"]')
        if disclosure.get_attribute("aria-expanded", timeout=5000) == "false":
            disclosure.click()
        expect(activity.locator('[data-slot="activity-info"]')).to_be_visible(timeout=5000)
        REPORT["details"] = activity.inner_text()[:700]
        shot("03-details")
        stage("Check the settled tool's technical identifier")
        activity.locator('[data-slot="activity-info"]').click()
        expect(dialog).to_contain_text(call.tool_name)
        shot("03-technical")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
    REPORT.update(approved_once=True, written=receipt, after=workers(clio, sid))
    stage("Select the same session and review the rendered diff")
    tab.click()
    recent = page.locator("li").filter(has=page.get_by_role("button", name="Open", exact=True))
    recent.get_by_role("button", name=peer["branch"]).click()
    show = page.get_by_role("button", name=re.compile("Show the workbench", re.I))
    if show.is_visible():
        show.click()
    panel = page.locator('[data-slot="external-agent-diff-panel"]')
    expect(panel.locator("pre")).to_contain_text("+" + receipt, timeout=60000)
    expect(panel.locator("li")).to_contain_text("release.txt")
    shot("04-review")
    assert panel.locator("pre").inner_text().strip() == code["diff"].strip()
    assert git(clio.workspace, "rev-parse", "HEAD") == base
    assert not (clio.workspace / "release.txt").exists()
    assert not git(clio.workspace, "status", "--porcelain", "--untracked-files=all")
    assert launches == ["external-agents/clio-coder/sessions"]
    REPORT.update(
        launches=launches,
        source_clean=True,
        source_head=base,
        separate_worktree=True,
        report_matches_rendered_patch=True,
        patch=code["diff"],
    )
    stage("Check the full launch chain and identity across the three snapshots")
    for sample in (REPORT["before"], REPORT["pending"], REPORT["after"]):
        assert sample["worker"] == {"installed_python": True, "command_index": 2}
        assert sample["fence"] == ["codex"] and not sample["other_acp_processes"], sample
    assert REPORT["before"] == REPORT["pending"] == REPORT["after"]
    REPORT["rejected_frames"] = page.evaluate("window.gaps")
    assert REPORT["rejected_frames"] == [], REPORT["rejected_frames"]
    stage("Approved edit and browser review verified")


def main() -> None:
    assert Path(clio_agent.__file__).is_relative_to(sys.prefix)
    assert Path(clio_coder.__file__).is_relative_to(sys.prefix)
    REPORT.update(
        clio=git(ROOT, "rev-parse", "HEAD"),
        web=git(ROOT / "external/gact-tui", "rev-parse", "HEAD"),
        marketplace=git(ROOT / "external/clio-agent-marketplace", "rev-parse", "HEAD"),
        run=os.environ["GITHUB_RUN_ID"],
    )
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        model = Model()
        clio = Clio(
            root,
            model,
            workspace=root / "Release-notes",
            extra_env={"CLIO_WEB_DIR": str(ROOT / "external/gact-tui/web/dist")},
        )
        try:
            stage("Start the installed service and disposable Git repository")
            git(clio.workspace, "init", "-b", "main")
            git(
                clio.workspace,
                "-c",
                "user.name=CI",
                "-c",
                "user.email=ci@example.org",
                "commit",
                "--allow-empty",
                "-m",
                "Initial",
            )
            base = git(clio.workspace, "rev-parse", "HEAD")
            receipt = "Release note: browser approval verified " + uuid4().hex[:8]
            model.play(
                tool_turn(
                    "release.txt",
                    "write_file",
                    {"path": "release.txt", "content": receipt + "\n"},
                    say="Preparing the release note.",
                    then="The release note is ready for review.",
                )
            )
            clio.start()
            clio.post(
                "/v1/providers/servers", {"preset_id": "lm_studio", "address": model.base_url}
            )
            httpx.patch(
                clio.url + "/v1/session-defaults",
                headers={"Authorization": f"Bearer {clio.token}"},
                json={"provider_id": "lm_studio", "model_id": MODEL_ID, "approval_mode": "ask"},
                timeout=30,
            ).raise_for_status()
            with sync_playwright() as pw:
                browser = pw.chromium.launch(chromium_sandbox=True)
                page = browser.new_page(viewport={"width": 1600, "height": 1040}, locale="en-US")
                try:
                    drive(page, clio, receipt, base)
                except Exception:
                    page.screenshot(path=OUT / "blocked.png")
                    raise
                finally:
                    browser.close()
        finally:
            office = clio.home / "cache" / "document-office"
            try:
                wait_for(
                    lambda: not list(office.glob("office-extract-*")), 150, "Office image detach"
                )
            finally:
                clio.close()
                model.close()


if __name__ == "__main__":
    main()
