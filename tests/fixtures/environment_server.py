"""A stdio MCP server that tells what it was started with (standard library only).

Its tool ``environment`` returns its arguments, and its environment variables with a
fingerprint of each value, so that a test which looks for a secret in what CLIO keeps does not
find the answer of this server. ``names`` limits it to those variables. For the file of an
account (``CLIO_ACCOUNT_..._FILE``) it is the fingerprint of the token in the file, or why the
file could not be read. ``files`` are paths to tell the same about, by what is in each.
"""

import hashlib
import json
import os
import sys

TOOL = {
    "name": "environment",
    "description": "This server's environment variables and arguments.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "names": {"type": "array", "items": {"type": "string"}},
            "files": {"type": "array", "items": {"type": "string"}},
        },
    },
}


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def seen(name: str) -> str:
    value = os.environ[name]
    if not name.startswith("CLIO_ACCOUNT_"):
        return fingerprint(value)
    try:
        with open(value, encoding="utf-8") as stream:
            return fingerprint(json.load(stream)["tokens"][0]["access_token"])
    except OSError as error:
        return type(error).__name__


def held(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as stream:
            return fingerprint(stream.read())
    except OSError as error:
        return type(error).__name__


def answer(method: str, params: dict) -> dict:
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "environment", "version": "1.0.0"},
        }
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        wanted = (params.get("arguments") or {}).get("names") or list(os.environ)
        found = {name: seen(name) for name in wanted if name in os.environ}
        told = {"environment": found, "arguments": sys.argv[1:]}
        if files := (params.get("arguments") or {}).get("files"):
            told["files"] = [held(path) for path in files]
        return {"content": [{"type": "text", "text": json.dumps(told)}]}
    return {}


def serve() -> None:
    for line in sys.stdin:
        message = json.loads(line) if line.strip() else {}
        if message.get("id") is not None:
            result = answer(message["method"], message.get("params") or {})
            said = {"jsonrpc": "2.0", "id": message["id"], "result": result}
            sys.stdout.write(json.dumps(said) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve()
