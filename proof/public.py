"""Hosted public MCP and installed marketplace provenance proof. No model or credentials."""

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from fastmcp import Client
from clio_agent.plugins.loader import import_plugin_module
from clio_agent.plugins.service import DEFAULT_MARKETPLACE_COMMIT, PluginService
from clio_agent.search import literature_sources as src
from clio_agent.tools.servers.literature_server import literature_server
from clio_agent.tools.servers.web_server import web_server

pin = "86d0ff372117a695d1d5cdd1b5b2b56612bb93ac"
doi = "10.1088/2041-8205/783/1/l16"
wid = "W2005092503"
assert DEFAULT_MARKETPLACE_COMMIT == pin
assert Path(src.__file__).is_relative_to(sys.prefix)
assert not any(os.environ.get(k) for k in ("OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY"))
service = PluginService()
service.ensure_default_marketplace()
records = {r.id: r for r in service.store.installed_records() if r.marketplace == "clio"}
for name in ("deep-research", "literature", "web"):
    assert not records[name].errors, records[name].errors
root = Path(records["deep-research"].root).resolve()
evidence = import_plugin_module(root, "evidence.py")
loaded = Path(evidence.__file__).resolve()
assert loaded == root / "ai.iowarp.clio" / "evidence.py"
digest = hashlib.sha256(loaded.read_bytes()).hexdigest()
assert digest == "4fe85e3dea7ca897fcca7310ab93a63e9f454faa156fabc275841dd3961d0462", digest
print("INSTALLED", src.__file__, pin, loaded, digest)


async def call(client, tool, **args):
    result = await client.call_tool(tool, args, raise_on_error=False)
    body = result.structured_content
    if not body:
        body = json.loads(result.content[0].text)
    print(
        "MCP", tool, args, body.get("ok"), body.get("sources"), body.get("error"), body.get("notes")
    )
    return body


def paper(work, label):
    print("PAPER", label, work["ids"], work.get("readable_url"), work["found_in"])
    assert work["ids"]["doi"] == doi and "arxiv" not in work["ids"]
    assert "arxiv.org" not in work["readable_url"].lower()
    assert "biblio/1326044" not in str(work["ids"])
    assert "arxiv.org/abs/biblio/" not in json.dumps(work)


async def main():
    raw = await src.openalex_work(wid, key="")
    assert src.norm_doi(raw["doi"]) == doi
    locations = [item.get("landing_page_url") for item in raw["locations"]]
    print("SOURCE", raw["id"], raw["display_name"], locations)
    assert any("/biblio/1326044" in (url or "") for url in locations)
    paper(src.openalex_record(raw).full(), "source")
    async with Client(literature_server) as lit:
        search = await call(lit, "search", query="Voyager 1 heliopause", field="physical", limit=10)
        assert search["ok"]
        full = json.loads(Path(search["payload_file"]).read_text())
        for data in (search, full):
            matches = [w for w in data["works"] if w["ids"].get("doi") == doi]
            assert len(matches) == 1, [w["ids"] for w in data["works"]]
            paper(matches[0], "merged")
        verified = []
        for identifier in (wid, doi):
            result = await call(lit, "lookup", id=identifier, include=["versions"])
            assert result["ok"]
            paper(result["work"], "lookup")
            paper(json.loads(Path(result["payload_file"]).read_text())["work"], "lookup-full")
            verified.append(result)
        for value, ident in (
            ("https://arxiv.org/pdf/1706.03762v7.pdf", "1706.03762"),
            ("https://doi.org/10.48550/arXiv.hep-th/9711200", "hep-th/9711200"),
        ):
            result = await call(lit, "lookup", id=value, include=["versions"])
            assert result["ok"], result.get("error")
            work = result["work"]
            print("GENUINE", work["ids"], work["readable_url"], work["title"])
            assert (
                work["ids"].get("arxiv") == ident
                and work["readable_url"] == f"https://arxiv.org/abs/{ident}"
            )
        invalid = await call(
            lit, "lookup", id="https://www.osti.gov/biblio/1326044", include=["versions"]
        )
        assert not invalid["ok"] and invalid["error"]["code"] == "invalid_arguments"

    rows = [
        {"task": {"backend": {"server": "literature"}, "status": "completed"}, "value": data}
        for data in [search, *verified]
    ]
    papers = evidence.paper_records(rows)
    paper(evidence.paper_for(src.doi_url(doi), papers), "installed-marketplace")
    assert evidence.paper_for("https://arxiv.org/abs/biblio/1326044", papers) is None
    urls = [verified[0]["work"]["readable_url"], src.doi_url(doi)]
    urls.extend(
        url for url in locations if url and urlsplit(url).hostname in ("www.osti.gov", "osti.gov")
    )
    async with Client(web_server) as web:
        for url in dict.fromkeys(urls):
            if urlsplit(url).hostname not in (
                "doi.org",
                "iopscience.iop.org",
                "www.osti.gov",
                "osti.gov",
            ):
                continue
            body = await call(web, "fetch", url=url, max_chars=40000)
            text = body.get("content", "").lower()
            print("FETCH", body.get("status"), body.get("url"), len(text), doi in text)
            if body.get("ok") and "voyager" in text and (doi in text or "heliopause" in text):
                row = {
                    "task": {
                        "kind": "MCP",
                        "status": "completed",
                        "handle": "live",
                        "owner": {"assignment_id": "public"},
                        "backend": {"server": "web"},
                        "tool": "fetch",
                    },
                    "value": body,
                    "result_reference": {"sha256": hashlib.sha256(text.encode()).hexdigest()},
                }
                bound = evidence.source_records([row], {"public"})["live"]
                assert bound["requested_url"] == url and bound["source_url"] == body["url"]
                print("ACCESS", bound["requested_url"], bound["source_url"], bound["http_status"])
                break
        else:
            raise AssertionError("no verified readable public page")
    print("PASS PUBLIC MCP")


asyncio.run(main())
