"""Exercise the installed Web folder picker against a real 8.3 name and server restart."""

import ctypes
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from playwright.sync_api import expect
from test_activity import capture, page, record


@pytest.mark.timeout(420)
def test_folder_promotion(own_clio, page, tmp_path):
    server = own_clio("promotion")
    server.start()
    assert server.get("/v1/system/sandbox")["active"]
    primary = tmp_path / "LabOne"
    secondary = tmp_path / "LabTwoOther"
    primary.mkdir()
    secondary.mkdir()
    with tempfile.TemporaryDirectory(dir=os.environ["TEMP"]) as temp:
        promoted = Path(temp).resolve() / "Distinct Folder With Long Name"
        promoted.mkdir()
        buf = ctypes.create_unicode_buffer(4096)
        assert 0 < ctypes.windll.kernel32.GetShortPathNameW(str(promoted), buf, len(buf)) < len(buf)
        alias = buf.value
        assert "~" in Path(alias).name and os.path.samefile(alias, promoted)
        assert not os.path.samefile(secondary, promoted)
        record("alias", short=alias, long=str(promoted), secondary=str(secondary))
        headers = {**server._headers(), "X-GACT-Version": "0.3"}
        source = httpx.post(
            server.url + "/v1/workspaces",
            headers=headers,
            json={"name": "Folder Identity Lab", "root_path": str(primary)},
            timeout=30,
        ).raise_for_status().json()
        endpoint = "/v1/workspaces/" + source["id"]
        settings = server.url + "/settings/folders"
        lists = page.locator('[data-slot="folders-lists"]')

        def open_settings():
            page.goto(settings, wait_until="domcontentloaded")
            picker = page.locator("#folders-workspace")
            expect(picker).to_be_visible()
            if source["display_name"] not in picker.inner_text():
                picker.click()
                page.get_by_role("menuitemradio", name=source["display_name"]).first.click()
            expect(page.locator("#folders-name")).to_have_value(source["display_name"])

        def rows(label, paths):
            group = lists.get_by_role("group", name=label, exact=True)
            titles = group.locator('[data-slot="item-row-title"] span.font-mono[data-hint]')
            expect(group.locator('[data-slot="item-row"]')).to_have_count(len(paths))
            expect(titles).to_have_count(len(paths))
            for n, path in enumerate(paths):
                title = titles.nth(n)
                expect(title).to_be_visible()
                expect(title).to_have_attribute("data-hint", str(path))
                expect(title).to_contain_text(Path(path).name)

        def verify(phase):
            rows("Primary folder", [alias])
            rows("Additional folders", [secondary])
            expect(lists.locator('[data-slot="item-row"]')).to_have_count(2)
            api = httpx.get(server.url + endpoint, headers=headers, timeout=30).raise_for_status().json()
            assert [(f["primary"], f["path"]) for f in api["source_folders"]] == [
                (True, alias), (False, str(secondary)),
            ], api
            assert server.get(endpoint)["config"]["granted_write_roots"] == [str(secondary)]
            lists.scroll_into_view_if_needed()
            record(phase, workspace=source["id"], folders=api["source_folders"], rendered=lists.inner_text())
            capture(page, phase)
            page.get_by_role("button", name="Change", exact=True).click()
            expect(page.locator("#folders-primary-path")).to_have_value(alias)
            page.get_by_role("button", name="Cancel", exact=True).click()
            expect(page.locator("#folders-primary-path")).to_have_count(0)

        open_settings()
        rows("Primary folder", [primary])
        for path in (promoted, secondary):
            page.get_by_role("button", name="Add folder", exact=True).click()
            entry = page.locator("#folders-allow-path")
            entry.fill(str(path))
            with page.expect_response(
                lambda r: r.request.method == "POST" and urlsplit(r.url).path == endpoint + "/grants"
            ) as request:
                page.get_by_role("button", name="Allow folder", exact=True).click()
            assert request.value.ok, request.value.text()
            expect(entry).to_have_count(0)
        rows("Additional folders", [promoted, secondary])
        capture(page, "before-promotion")
        page.get_by_role("button", name="Change", exact=True).click()
        entry = page.locator("#folders-primary-path")
        expect(entry).to_have_value(str(primary))
        entry.fill(alias)
        with page.expect_response(
            lambda r: r.request.method == "PATCH" and urlsplit(r.url).path == endpoint
        ) as changed:
            page.get_by_role("button", name="Change folder", exact=True).click()
        response = changed.value
        assert response.status == 200, response.text()
        assert response.request.post_data_json["root_path"] == alias
        record("Web PATCH", path=alias, status=response.status)
        expect(entry).to_have_count(0)
        verify("promoted-1440")
        page.goto("about:blank")
        process = server.process
        server.stop()
        assert process.returncode == 0
        server.start()
        assert server.get("/v1/system/sandbox")["active"]
        record("server restarted", starts=server.starts, exit_code=process.returncode)
        for width, height in ((390, 844), (1440, 900)):
            page.set_viewport_size({"width": width, "height": height})
            open_settings()
            verify(f"reopened-{width}")
        server.stop()
