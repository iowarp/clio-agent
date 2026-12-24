"""Isolated Windows proof. Never print browser URLs, authorization payloads or headers."""

import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from conftest import Clio, Model, scripted, wait_for
from playwright.sync_api import sync_playwright
import clio_agent

assert Path(clio_agent.__file__).resolve().is_relative_to(sys.prefix)
assert not (
    {
        "CLIO_DEFAULT_MARKETPLACE",
        "ALCF_INFERENCE_TOKEN",
        "CLIO_ARGONNE_TOKEN",
        "NDP_API_URL",
        "CLIO_VAULT_DIR",
        "CLIO_HOME_VAULT_DIR",
    }
    & os.environ.keys()
)
mode = sys.argv[1]
root = Path(os.environ["RUNNER_TEMP"]) / f"fresh-{mode}"
shots = root / "shots"
shots.mkdir(parents=True)
guard = Path(__file__).parent / "fresh_guard"
sys.path.insert(0, str(guard))
import sitecustomize

events = []
requests = []


class Provider(scripted.Handler):
    def _complete(self, body):
        requests.append(scripted.Conversation(body))
        super()._complete(body)


class Catalog(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        url = urlsplit(self.path)
        action = url.path.split("/")[-1]
        events.append(
            (action, parse_qs(url.query).get("q"), bool(self.headers.get("Authorization")))
        )
        if action == "organization_list":
            result = ["synthetic_hydrology"]
        elif action == "package_search":
            result = {
                "count": 1,
                "results": [
                    {
                        "id": "synthetic-lake",
                        "name": "lake",
                        "title": "Synthetic Lake Measurements",
                        "organization": {"name": "synthetic_hydrology"},
                        "resources": [
                            {
                                "id": "gauge-series",
                                "name": "gauge.csv",
                                "format": "CSV",
                                "url": base + "/not-for-download.csv",
                            }
                        ],
                    }
                ],
            }
        else:
            self.send_error(404)
            return
        data = json.dumps({"success": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


model = Model()
model.server.RequestHandlerClass = Provider
catalog = ThreadingHTTPServer(("127.0.0.1", 0), Catalog)
worker = threading.Thread(target=catalog.serve_forever, daemon=True)
worker.start()
base = f"http://127.0.0.1:{catalog.server_port}"
env = {
    "CLIO_STORAGE_NDP_ENDPOINTS": json.dumps(
        [
            {
                "id": "ndp",
                "name": "Synthetic CKAN",
                "server": "global",
                "url": base,
                "catalog_url": base,
            }
        ]
    ),
    "PYTHONPATH": str(guard),
    "USERPROFILE": str(root),
    "HOME": str(root),
    ("CLIO_VAULT_DIR" if mode == "site" else "CLIO_HOME_VAULT_DIR"): str(root / "vault"),
    "CLIO_HOST_STATE_DIR": str(root / "coordination"),
    "CLIO_KIT_CACHE_DIR": str(root / "kit"),
    "NO_PROXY": "localhost,127.0.0.1,::1",
    "HTTPS_PROXY": "http://127.0.0.1:1",
    "HTTP_PROXY": "http://127.0.0.1:1",
}
server = Clio(root, model, workspace=root / "workspace", extra_env=env)


def signed_out():
    reasons = []
    for target in ("argonne_sophia", "argonne_metis"):
        row = server.get(f"/v1/providers/{target}/models")
        reason = re.sub(r"https?://\S+|[\w-]{32,}", "[redacted]", str(row.get("error") or ""))
        reasons.append(reason)
        print(
            "SIGNED OUT",
            target,
            "models",
            len(row["models"]),
            "source",
            row.get("source"),
            "auth",
            row.get("auth"),
            "reason",
            reason[:350],
        )
        assert not row["models"] and row.get("auth") == "missing"
        assert row["source"] == "unavailable" and "not signed in" in reason and target in reason


def validate_authorization():
    from clio_agent.providers import argonne_auth

    for target, forced in (("argonne_metis", False), ("argonne_sophia", True)):
        subject = "/v1/auth/subjects/model:argonne:default"
        try:
            flow = server.post(
                f"/v1/providers/{target}/auth",
                {"action": "start", **({"method": "browser", "force": True} if forced else {})},
            )
            assert flow["state"] == "signing_in" and flow["subject_id"] == "model:argonne:default"
            parsed = urlsplit(flow["browser"]["authorization_url"])
            query = parse_qs(parsed.query, keep_blank_values=True)
            flags = {
                "globus": parsed.scheme == "https"
                and parsed.hostname == "auth.globus.org"
                and parsed.path.endswith("/authorize"),
                "policy_only": [k for k in query if k.startswith("session_required_")]
                == ["session_required_policies"],
                "alcf_policy": query.get("session_required_policies")
                == ["83732ff2-9c42-4548-b5ce-17e498c84f6a"],
                "code": query.get("response_type") == ["code"],
                "client": query.get("client_id") == [argonne_auth.AUTH_CLIENT_ID],
                "scopes": {argonne_auth.GATEWAY_SCOPE, "openid"}
                <= set(query.get("scope", [""])[0].split()),
                "pkce": query.get("code_challenge_method") == ["S256"]
                and bool(query.get("code_challenge", [""])[0]),
                "prompt": (query.get("prompt") == ["login"]) == forced,
                "paste": not flow["browser"]["loopback"]
                and "paste" in flow["instructions"].lower(),
            }
            print("OFFLINE AUTH", target, flags)
            assert all(flags.values())
        finally:
            canceled = server.post(subject + "/cancel", {})
            assert canceled["state"] == "signed_out" and not canceled.get("pending_flow")
            current = server.get(subject)
            assert current["state"] == "signed_out" and not current.get("pending_flow")
            print("CANCELLED", target, "signed_out, no pending flow")


def picker():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1"],
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900}, locale="en-US", service_workers="block"
        )
        context.route(
            "**/*",
            lambda route: route.continue_()
            if urlsplit(route.request.url).hostname == "127.0.0.1"
            else route.abort(),
        )
        page = context.new_page()
        page.set_default_timeout(15000)
        try:
            url = server.url + "/workspaces/ws_default/new"
            page.goto(url, wait_until="domcontentloaded")
            endpoint = page.locator("#endpoint")
            trigger = page.locator('[data-tour="model-picker"]:visible').first
            endpoint.or_(trigger).first.wait_for(timeout=60000)
            if endpoint.is_visible():
                endpoint.fill(server.url)
                if page.locator("#service-name").is_visible():
                    page.locator("#service-name").fill("CLIO")
                page.get_by_role("button", name="Connect", exact=True).click()
                endpoint.wait_for(state="hidden")
                page.goto(url, wait_until="domcontentloaded")
            trigger.click()
            page.wait_for_timeout(1800)
            family = page.get_by_text("ALCF inference", exact=True).first
            sophia = page.get_by_text("Sophia", exact=True).first
            if not sophia.is_visible():
                family.click()
            for target in ("Sophia", "Metis"):
                page.get_by_text(target, exact=True).first.click()
                page.wait_for_timeout(1200)
                login = page.get_by_role("button", name="Log in", exact=True).first
                login.wait_for()
                assert login.is_enabled()
                print(
                    "PICKER",
                    target,
                    "Log in enabled",
                    login.is_enabled(),
                    "pending",
                    page.get_by_text("Waiting for you", exact=True).count(),
                )
                page.screenshot(path=shots / f"{target}.png")
        finally:
            page.screenshot(path=shots / "last.png")
            context.close()
            browser.close()


def empty():
    prefix = "/v1/workspaces/ws_default"
    sources = server.get(prefix + "/sources")["sources"]
    endpoints = server.get(prefix + "/ndp-endpoints")["endpoints"]
    print("WORKSPACE sources", len(sources), "endpoints", len(endpoints))
    assert not sources and not endpoints


search = "connected_data_search_ndp"
org = "connected_data_ndp_organizations"
tiles = "connected_data_ndp_tiles_covering"
connect = "connected_data_ndp_endpoint_connect"
gated = {
    "connected_data_ndp_endpoint_operations",
    "connected_data_ndp_upload_artifact",
    "connected_data_ndp_endpoint_request",
}
ndp = {search, org, tiles, connect, *gated}


def turn(sid, name, args):
    prompt = f"Synthetic discovery check {len(requests)}."
    model.play(
        [
            {
                "when": {"user": prompt, "step": 0},
                "reply": {"calls": [{"name": name, "arguments": args}]},
            }
        ],
        default={"text": "Observation complete."},
    )
    start = len(requests)
    route = "/v1/sessions/" + sid
    response = httpx.post(
        server.url + route + "/messages",
        headers=server._headers(),
        json={"parts": [{"type": "text", "text": prompt}]},
        timeout=45,
    )
    if not response.is_success:
        print(
            "SUBMISSION",
            response.status_code,
            re.sub(
                r"https?://\S+|[\w-]{32,}", "[redacted]", response.text.replace(server.token, "***")
            )[:450],
        )
        response.raise_for_status()

    def finished():
        status = server.get(route)["status"]
        return len(requests) > start and status not in {"running", "stopping"} and status

    try:
        status = wait_for(finished, 90, name)
        print("SETTLED", name, status, "provider requests", len(requests) - start)
        assert status == "idle" and len(requests) > start
    finally:
        if len(requests) == start or server.get(route)["status"] != "idle":
            print(
                "OBSERVED",
                server.get(route)["status"],
                "calls",
                len(requests) - start,
                "catalog events",
                events,
            )

            def redact(text):
                return re.sub(
                    r"https?://\S+|[\w-]{32,}", "[redacted]", text.replace(server.token, "***")
                )

            msgs = server.get(route + "/messages")
            for msg in (msgs.get("messages", []) if isinstance(msgs, dict) else msgs)[:4]:
                print(
                    "MESSAGE",
                    msg.get("role"),
                    redact(str(msg.get("error")))[:400],
                    [
                        (
                            p.get("type"),
                            p.get("status"),
                            redact(str(p.get("text") or p.get("error") or ""))[:280],
                        )
                        for p in msg.get("parts", [])[:4]
                    ],
                )
            print(
                "SERVICE",
                redact(
                    "\n".join(
                        line
                        for line in server.log_tail(30000).splitlines()
                        if re.search(
                            "error|failed|refused|unavailable|denied|exception", line, re.I
                        )
                    )
                )[-2400:],
            )
    reqs = requests[start:]
    before = next(c for c in reqs if prompt in c.user)
    offered = set(before.offered) & ndp
    print(
        "MODEL",
        name,
        "listed",
        sorted(offered),
        "in prompt",
        sorted(x for x in ndp if x in before.system),
    )
    latest = next(
        (
            c.tool_outcomes[-1]
            for c in reversed(reqs)
            if c.tool_outcomes and c.tool_outcomes[-1]["name"] == name
        ),
        None,
    )
    if latest is None:
        print("No current call", name, "available search", "search_tools" in before.offered)
        raise AssertionError(name)
    print("RESULT", name, latest["text"][:300], latest["text"][-350:])
    return offered, latest


def inspect(sid):
    data = server.get(f"/v1/sessions/{sid}/agent")
    r = data["resolution"]
    plugins = [p.get("id", p.get("ref")) for p in r["plugins"]]
    identity = {k: r["agent"].get(k) for k in ("id", "ref", "name", "version")}
    print(
        "RESOLUTION",
        identity,
        "plugins",
        plugins,
        "claims",
        sorted(set(r["tool_names"]) & ndp),
        "withheld",
        [(x["name"], x["reason"]) for x in data["withheld_tools"] if x["name"] in ndp],
    )
    return identity, plugins


def discovery():
    wait_for(lambda: "agent_ready" in server.get("/v1/health")["boot"]["marks"], 80, "agent_ready")
    print("READY", list(server.get("/v1/health")["boot"]["marks"]))
    lm = server.get("/v1/providers/lm")
    print("LM", {k: lm.get(k) for k in ("provider", "model", "configured", "state")})
    empty()
    sid = server.post("/v1/sessions", {"workspace_id": "ws_default", "title": "Default inventory"})[
        "id"
    ]
    ident, plugins = inspect(sid)
    offered, found = turn(sid, "search_tools", {"query": "+" + search})
    assert ident["ref"] == "clio/standard" and "ndp" not in plugins
    assert not offered and f"## {search} " not in found["text"]
    _, found = turn(sid, "search_tools", {"query": "ndp"})
    print("DEFAULT NDP OFFER", found["text"][-600:])
    assert not events
    for option in ({"add": ["ndp"]}, {"ref": "clio/ndp"}):
        if "ref" in option:
            sid = server.post("/v1/sessions", {"workspace_id": "ws_default", "title": "NDP agent"})[
                "id"
            ]
        httpx.patch(
            server.url + f"/v1/sessions/{sid}/agent",
            headers=server._headers(),
            json=option,
            timeout=45,
        ).raise_for_status()
        ident, plugins = inspect(sid)
        assert "ndp" in plugins
        empty()
        offered, found = turn(sid, org, {"query": "synthetic"})
        assert {search, org, tiles} <= offered and not offered & gated
        assert found["json"]["organizations"][0]["id"] == "synthetic_hydrology"
        offered, found = turn(sid, search, {"query": "Synthetic Lake"})
        dataset = found["json"]["datasets"][0]
        assert dataset["id"] == "synthetic-lake" and dataset["resources"][0]["id"] == "gauge-series"
        assert "url" not in dataset["resources"][0] and not offered & gated
        offered, found = turn(sid, "search_tools", {"query": "+" + connect})
        assert f"## {connect} " in found["text"] and not offered & gated
        for name in sorted(gated):
            offered, found = turn(sid, "search_tools", {"query": "+" + name})
            assert f"## {name} " not in found["text"] and not offered & gated
        empty()
    print("LOCAL CKAN ONLY", events)
    assert sum(action == "package_search" for action, _, _ in events) == 2
    assert all(
        not auth and action in ("package_search", "organization_list") for action, _, auth in events
    )


try:
    print(
        "OWNED",
        mode,
        server.port,
        server.core_port,
        catalog.server_port,
        "installed",
        clio_agent.__file__,
    )
    server.start()
    assert server.get("/v1/system/sandbox")["active"]
    m = next(
        x for x in server.get("/v1/plugins/marketplaces")["marketplaces"] if x["name"] == "clio"
    )
    print("DEFAULT MARKETPLACE", m["commit"], m["default"], m["trusted"])
    assert (
        m["default"] and m["trusted"] and m["commit"] == "3d007198cc09da5e611cb55ecd16c1785e949d20"
    )
    if mode in {"alcf", "baseline"}:
        try:
            signed_out()
        finally:
            try:
                picker()
            finally:
                validate_authorization()
        signed_out()
        assert not events
    elif mode == "site":
        signed_out()
        assert not events
    else:
        discovery()
finally:
    try:
        if server.process and server.process.poll() is None:
            server._remember_tree()
            server.post("/v1/server/shutdown", timeout=20)
            rc = server.process.wait(timeout=90)
            print("SHUTDOWN", mode, rc)
            assert rc == 0
            server.process = None
    finally:
        server.close()
        model.close()
        catalog.shutdown()
        worker.join(5)
        catalog.server_close()
