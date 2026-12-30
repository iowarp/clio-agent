"""The float program's view: the fleet and a float's profile, from its data service."""

import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

API = os.environ.get("FLEET_API", "").rstrip("/")
VIEW = "ui://float-fleet/view"
TOOLS = [
    {
        "name": "show_fleet",
        "description": "Open the program's fleet view: every float on a map, a region optional.",
        "inputSchema": {"type": "object", "properties": {"region": {"type": "string"}}},
        "_meta": {"ui": {"resourceUri": VIEW, "visibility": ["model", "app"]}},
    },
    {
        "name": "float_profile",
        "description": "One float's latest temperature profile (depth in m, temperature in degC).",
        "inputSchema": {
            "type": "object",
            "properties": {"float_id": {"type": "string"}},
            "required": ["float_id"],
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
]
PAGE = (Path(__file__).parent / "view.html").read_text(encoding="utf-8")


def fetch(path, **query):
    url = API + path + ("?" + urllib.parse.urlencode(query) if query else "")
    with urllib.request.urlopen(url, timeout=20) as response:
        return json.load(response)


def call(name, args):
    if name == "show_fleet":
        region = args.get("region") or ""
        return {"floats": fetch("/floats", **({"region": region} if region else {}))}
    if name == "float_profile":
        return fetch("/floats/" + urllib.parse.quote(str(args["float_id"])) + "/profile")
    raise KeyError(name)


def reply(rid, result=None, error=None):
    body = {"jsonrpc": "2.0", "id": rid, **({"error": error} if error else {"result": result})}
    sys.stdout.write(json.dumps(body) + "\n")
    sys.stdout.flush()


for raw in sys.stdin:
    msg = json.loads(raw) if raw.strip() else {}
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if rid is None:
        continue
    if method == "initialize":
        reply(
            rid,
            {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "float-fleet", "version": "0.1.0"},
            },
        )
    elif method == "tools/list":
        reply(rid, {"tools": TOOLS})
    elif method == "tools/call":
        try:
            data = call(params.get("name"), params.get("arguments") or {})
        except (OSError, ValueError, KeyError) as exc:
            reply(
                rid,
                {
                    "content": [{"type": "text", "text": f"The program's service: {exc}"}],
                    "isError": True,
                },
            )
            continue
        reply(
            rid,
            {
                "content": [{"type": "text", "text": json.dumps(data)}],
                "structuredContent": data if isinstance(data, dict) else {"items": data},
            },
        )
    elif method == "resources/list":
        reply(
            rid,
            {
                "resources": [
                    {"uri": VIEW, "name": "float-fleet", "mimeType": "text/html;profile=mcp-app"}
                ]
            },
        )
    elif method == "resources/read":
        reply(
            rid,
            {"contents": [{"uri": VIEW, "mimeType": "text/html;profile=mcp-app", "text": PAGE}]},
        )
    else:
        reply(rid, error={"code": -32601, "message": f"no method {method}"})
