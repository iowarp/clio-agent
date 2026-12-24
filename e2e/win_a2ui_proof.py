"""Synthetic public data only. Observe actual provider inputs and rendered pixels."""

import base64
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

from conftest import Clio, Model, scripted, tool_turn, wait_for
from playwright.sync_api import sync_playwright
import clio_agent

assert Path(clio_agent.__file__).resolve().is_relative_to(sys.prefix)
print("INSTALLED", clio_agent.__file__)
root = Path(os.environ["RUNNER_TEMP"]) / "a2ui-proof"
shots = root / "shots"
shots.mkdir(parents=True)
model = Model()
server = Clio(root, model, workspace=root / "workspace")
catalog = "https://iowarp.ai/a2ui/catalogs/clio-workspace/v1"
metadata = {"a2uiClientCapabilities": {"v0.9": {"supportedCatalogIds": [catalog]}}}
provider = []
fixed = not os.environ["PRODUCT"].startswith("6518277e5")


class Vision(scripted.Handler):
    def _json(self, status, payload):
        for row in payload.get("models", []):
            row["capabilities"] = {"vision": True, "trained_for_tool_use": True}
        for row in payload.get("data", []):
            row["capabilities"] = ["vision", "tool_use"]
        super()._json(status, payload)

    def _complete(self, body):
        provider.append(body)
        super()._complete(body)


model.server.RequestHandlerClass = Vision


def call(sid, name, **args):
    prompt = f"Public synthetic example {len(provider)} for {name}."
    model.play(tool_turn(prompt, name, args, say="Checking the sample.", then="Observed."))
    route = f"/v1/sessions/{sid}"
    n = len(provider)
    server.post(
        route + "/messages", {"parts": [{"type": "text", "text": prompt}], "metadata": metadata}
    )
    wait_for(lambda: len(provider) > n and server.get(route)["status"] == "idle", 85, name)
    for body in reversed(provider[n:]):
        convo = scripted.Conversation(body)
        if convo.tool_outcomes and convo.tool_outcomes[-1]["name"].endswith(name):
            row = convo.tool_outcomes[-1]
            print("PROVIDER", name, row["text"][:1750])
            return row["json"]
    print(
        "MISSED",
        name,
        [(r["rule"], r["after_tool"], r["tool_result"]) for r in model.requests()[-4:]],
    )
    raise AssertionError(name)


def sample(mode):
    sid = server.post("/v1/sessions", {"workspace_id": "ws_default", "title": mode})["id"]
    chart = dict(
        component="clio.chart.v1",
        id="points",
        dataUri="observations.csv",
        preset="scatter",
        xField="day",
        yField="value",
        entityField="station",
        height=220,
    )
    table = dict(component="clio.data-table.v1", id="records", dataUri="locations.csv")
    if mode == "same":
        table["dataUri"] = chart["dataUri"]
    if mode == "independent":
        table["dataUri"] = "supplies.csv"
    if mode in ("linked", "separate"):
        chart.update(selection={"path": "/selection/site"}, selectionField="station")
        table.update(
            selection={"path": "/selection/site" if mode == "linked" else "/selection/other"},
            selectionField="code",
        )
    components = [dict(component="Column", id="root", children=["points", "records"]), chart, table]
    print("SCENARIO", mode, sid)
    args = {"components": components}
    if mode == "large":
        components[0]["children"].append("appendix")
        components.append(
            dict(
                component="clio.data-table.v1",
                id="appendix",
                columns=["description"],
                rows=[{"description": f"{i} " + "Instrument reading. " * 55} for i in range(100)],
            )
        )
        (server.workspace / "large.json").write_text(json.dumps(components))
        args = {"components_path": "large.json"}
    created = call(sid, "create_a2ui_surface", surface_id="sample", catalog_id=catalog, **args)
    assert created and created.get("ok") is not False, created
    if mode == "unlinked":
        for args in ({}, {"viewer_id": "closed-viewer"}):
            refusal = call(sid, "capture_a2ui_surface", surface_id="sample", **args)
            assert refusal["ok"] is False and refusal["reason"] == "a2ui_viewer_unavailable"
            assert not refusal.get("path") and not refusal.get("artifact_id")
            if fixed:
                assert "inspect_a2ui_surface" in refusal["hint"]
    inspected = call(sid, "inspect_a2ui_surface", surface_id="sample")
    if mode == "large":
        assert inspected["definition_too_large"] and inspected["selection_notice"]
        return sid
    assert not inspected["viewers"] and len(inspected["components"]) == 3
    uris = [x["dataUri"] for x in inspected["components"] if "dataUri" in x]
    assert all(uri.startswith("artifact://") for uri in uris) and len(set(uris)) == (
        1 if mode == "same" else 2
    )
    print("INSPECTED", mode, uris, sorted(inspected), inspected.get("selection_notice"))
    assert bool(inspected.get("selection_notice")) == (fixed and mode not in ("linked", "same"))
    return sid


def browser_check(browser, sid):
    page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="en-US")
    page.set_default_timeout(35000)
    url = server.url + f"/workspaces/ws_default/sessions/{sid}"
    feedback = []
    page.on(
        "request",
        lambda req: feedback.append(req.post_data_json)
        if req.url.endswith("/a2ui/visual-feedback")
        else None,
    )
    page.on("pageerror", lambda e: print("WEB ERROR", str(e)[:210].replace(server.token, "***")))
    try:
        page.goto(url, wait_until="domcontentloaded")
        endpoint = page.locator("#endpoint")
        endpoint.or_(page.locator('[data-slot="clio-composer"]:visible').first).first.wait_for()
        if endpoint.is_visible():
            endpoint.fill(server.url)
            if page.locator("#service-name").is_visible():
                page.locator("#service-name").fill("CLIO")
            page.get_by_role("button", name="Connect", exact=True).click()
            endpoint.wait_for(state="hidden")
            page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(6500)
        print("VISIBLE", page.locator("body").inner_text()[-1300:].replace(server.token, "***"))
        print("FEEDBACK", len(feedback), str(feedback[-1:])[:550])
        page.screenshot(path=shots / "web.png")
        inspected = call(sid, "inspect_a2ui_surface", surface_id="sample")
        assert inspected["capture_targets"] and any(x["ready"] for x in inspected["viewers"])
        n = len(provider)
        result = call(
            sid,
            "capture_a2ui_surface",
            surface_id="sample",
            expected_revision=inspected["revision"],
        )
        images = [
            x
            for body in provider[n:]
            for x in re.findall(r"data:image/png;base64,([A-Za-z0-9+/=]+)", json.dumps(body))
        ]
        data = Path(result["path"]).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        assert data.startswith(b"\x89PNG") and result["sha256"] == digest and result["artifact_id"]
        assert any(base64.b64decode(image) == data for image in images)
        (shots / "rendered.png").write_bytes(data)
        print("REAL RENDER", len(data), digest, result["artifact_id"], "identical provider PNG")
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            page.wait_for_timeout(750)
            rows = page.locator('[data-slot="tool-activity"]')
            print("ROWS", width, rows.all_inner_texts()[-8:])
            for name, marker, index in (
                ("Inspected widget", "Independent views need no change", 0),
                ("Inspect rendered widget", "Structural inspection cannot verify", 1),
            ):
                row = rows.filter(has_text=name).nth(index)
                row.scroll_into_view_if_needed()
                button = row.locator("button[aria-expanded]").first
                if not button.count():
                    button = row.locator('[data-slot="tool-action-text"]').first
                button.press("Enter")
                page.wait_for_timeout(650)
                print("EXPANDED", width, row.inner_text()[:1250])
                row.get_by_text(marker, exact=False).first.wait_for(timeout=6500)
                row.evaluate("e => e.scrollIntoView({block:'center'})")
                page.wait_for_timeout(300)
                page.screenshot(path=shots / f"{width}-{index}.png")
                button.press("Enter")
    finally:
        print("LAST VIEW", page.locator("body").inner_text()[-850:].replace(server.token, "***"))
        page.screenshot(path=shots / "last.png")
        page.context.close()


try:
    print("ISOLATED", root, server.port, server.core_port)
    (server.workspace / "observations.csv").write_text(
        "station,day,value\nOak,1,6\nAsh,2,3\nElm,3,8\n"
    )
    (server.workspace / "locations.csv").write_text("code,region\nElm,West\nAsh,North\nOak,South\n")
    (server.workspace / "supplies.csv").write_text("material,units\nGlass,7\nPaper,9\n")
    server.start()
    assert server.get("/v1/system/sandbox")["active"]
    sid = sample("unlinked")
    for mode in ("linked", "independent", "same", "separate", "large"):
        sample(mode)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
        try:
            browser_check(browser, sid)
        finally:
            browser.close()
finally:
    try:
        if server.process and server.process.poll() is None:
            server._remember_tree()
            server.post("/v1/server/shutdown", timeout=20)
            rc = server.process.wait(timeout=90)
            print("SHUTDOWN", rc)
            assert rc == 0
            server.process = None
    finally:
        server.close()
        model.close()
