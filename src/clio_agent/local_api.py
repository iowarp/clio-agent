"""Call the CLIO server on this computer with its access key, for the launchers.

``python -I -m clio_agent.local_api <command> --port N``:

* ``token``: the server's access key, from its owner-only record; nothing when it has none.
* ``get PATH``: the body of a ``GET``.
* ``link [--ui URL]``: an address that opens the web app signed in, once.

It exits 1 with a sentence on stderr when the server does not answer. A server of a release that
asked for no key is called without one. Kept light: the launchers wait for it.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def recorded_token(port: int) -> str | None:
    """The access key the server on ``port`` published, or ``None``."""

    from clio_agent.gact.server_credentials import credential_record_paths  # noqa: PLC0415

    for path in credential_record_paths(port):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        token = record.get("bearer_token") if isinstance(record, dict) else None
        return token if isinstance(token, str) and token else None
    return None


def call(port: int, path: str, method: str = "GET", timeout_s: float = 10.0) -> str:
    """The body the server on ``port`` answers with. Raises ``OSError`` when it does not."""

    token = recorded_token(port)
    request = urllib.request.Request(  # noqa: S310 - a loopback address
        f"http://127.0.0.1:{port}{path}",
        method=method,
        headers={"Authorization": f"Bearer {token}"} if token else {},
    )
    # Loopback is this computer: never through a site's proxy.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout_s) as response:
        return str(response.read().decode("utf-8"))


def signed_in_link(port: int, ui: str = "") -> str:
    """An address that opens the web app of the server on ``port`` with the key, once."""

    page = (ui or f"http://127.0.0.1:{port}").rstrip("/") + "/"
    try:
        code = json.loads(call(port, "/v1/sign-in/codes", "POST"))["code"]
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 405):
            return page  # a release that asks for no key
        raise
    return f"{page}#sign-in={code}"


def main(argv: list[str] | None = None) -> int:
    """Run one command; its exit code."""

    parser = argparse.ArgumentParser(prog="clio_agent.local_api")
    parser.add_argument("command", choices=("token", "get", "link"))
    parser.add_argument("path", nargs="?", default="")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--ui", default="", help="where the web app is, when not on the server")
    given = parser.parse_args(argv)
    try:
        if given.command == "token":
            print(recorded_token(given.port) or "")
        elif given.command == "get":
            print(call(given.port, given.path))
        else:
            print(signed_in_link(given.port, given.ui))
    except (OSError, ValueError, KeyError) as exc:
        print(f"CLIO on port {given.port} did not answer: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
