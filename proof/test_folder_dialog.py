"""Exercise the installed folder dialog on a real conflicting workspace PATCH."""

import hashlib
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from playwright.sync_api import expect
from test_activity import capture, page, record


@pytest.mark.timeout(300)
def test_folder_dialog(clio, page, tmp_path):
    root = tmp_path.resolve()
    primary = root / "Source"
    taken = root / ("Research-" + "a" * 57)
    headers = {**clio._headers(), "X-GACT-Version": "0.3"}
    with httpx.Client(base_url=clio.url, headers=headers, timeout=30) as api:

        def create(name, path):
            path.mkdir()
            response = api.post("/v1/workspaces", json={"name": name, "root_path": str(path)})
            assert response.status_code == 201, response.text
            return response.json()

        conflict = create("Research Archive", taken)
        source = create("Folder Dialog Source", primary)
        endpoint = "/v1/workspaces/" + source["id"]
        scripts = []
        page.on(
            "response",
            lambda r: scripts.append(r)
            if r.request.resource_type == "script" and r.status == 200
            else None,
        )
        page.goto(clio.url + "/settings/folders", wait_until="domcontentloaded")
        expect(page.locator('[data-slot="folders-settings"]')).to_be_visible()
        picker = page.locator("#folders-workspace")
        expect(picker).to_be_visible()
        if source["display_name"] not in picker.inner_text():
            picker.click()
            page.get_by_role("menuitemradio", name=source["display_name"]).first.click()
        expect(page.locator("#folders-name")).to_have_value(source["display_name"])
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({"width": width, "height": height})
            page.get_by_role("button", name="Change", exact=True).click()
            entry = page.locator("#folders-primary-path")
            expect(entry).to_have_value(source["path"])
            entry.fill(conflict["path"])
            with page.expect_response(
                lambda r: r.request.method == "PATCH" and urlsplit(r.url).path == endpoint
            ) as pending:
                page.get_by_role("button", name="Change folder", exact=True).click()
            response = pending.value
            assert response.status == 409, response.text()
            alert = page.locator('[data-slot="change-primary-folder"] [role="alert"]')
            expect(alert).to_be_visible()
            message = f'{conflict["path"]} is already the folder of workspace "{conflict["display_name"]}"'
            expect(alert).to_contain_text(message)
            metrics = alert.evaluate("""el => {
                const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                const range = document.createRange(); range.selectNodeContents(el);
                const lines = [...range.getClientRects()];
                return {lines: lines.length, width: el.clientWidth, scroll: el.scrollWidth,
                  height: el.clientHeight, scrollHeight: el.scrollHeight,
                  whiteSpace: s.whiteSpace, overflowWrap: s.overflowWrap,
                  visible: lines.every(t => t.left >= -1 && t.right <= innerWidth + 1 &&
                      t.top >= 0 && t.bottom <= innerHeight && t.left >= r.left - 1 &&
                      t.right <= r.right + 1 && t.bottom <= r.bottom + 1)};
            }""")
            record(
                "folder conflict",
                viewport=width,
                status=response.status,
                message=message,
                **metrics,
            )
            capture(page, f"folder-conflict-{width}")
            assert metrics["whiteSpace"] == "normal" and metrics["lines"] > 1
            assert metrics["scroll"] <= metrics["width"] + 1
            assert metrics["scrollHeight"] <= metrics["height"] + 1 and metrics["visible"]
            page.get_by_role("button", name="Cancel", exact=True).click()
            expect(alert).to_have_count(0)
            assert api.get(endpoint).raise_for_status().json()["path"] == source["path"]

        dist = Path(os.environ["CLIO_WEB_DIR"])
        marker = b"min-w-0 pt-2 text-xs whitespace-normal break-words text-destructive"
        assets = [p for p in dist.rglob("*.js") if marker in p.read_bytes()]
        assert assets, "No installed dialog module"
        for asset in assets:
            hits = [
                r for r in scripts if r.url == clio.url + "/" + asset.relative_to(dist).as_posix()
            ]
            if hits:
                served = hits[0].body()
                assert served == asset.read_bytes()
                record(
                    "installed and served",
                    asset=asset.name,
                    sha256=hashlib.sha256(served).hexdigest(),
                )
                return
        pytest.fail("Installed folder dialog module not loaded by the browser")
