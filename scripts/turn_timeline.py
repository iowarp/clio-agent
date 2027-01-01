#!/usr/bin/env python3
"""Print where the time of a conversation's turns went.

Reads a live conversation from its server, or a saved record: the message list of
``GET /v1/sessions/{sid}/messages``, a session export (``.json`` or ``.json.gz``), or the
stored transcript::

    python scripts/turn_timeline.py sess_cf5a6060c5c6 --url http://127.0.0.1:17800
    python scripts/turn_timeline.py main.json
    python scripts/turn_timeline.py main.json --json

Each turn lists its steps (the model's time, how much it wrote, each tool call with the size
of its argument and result, the waits), then its totals, its largest arguments, the
arguments that repeat an earlier one and the tools called again at once. A server with
sign-in reads its token from ``CLIO_GACT_BEARER_TOKEN``.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[0]))
import access_key  # noqa: E402, F401 - signs what this asks CLIO

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from clio_agent.gact.turn_timeline import build_timeline, render_timeline  # noqa: E402


def from_record(path: Path) -> dict[str, Any]:
    """The timeline of a saved record."""
    data = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    record = json.loads(data)
    if isinstance(record, list):
        return build_timeline(record)
    if not isinstance(record.get("messages"), list):
        raise SystemExit(f"{path} holds no messages: save the message list or export the session.")
    return build_timeline(record["messages"], record.get("semantic_events") or ())


def from_server(url: str, session: str) -> dict[str, Any]:
    """The timeline the server gives for a conversation."""
    request = urllib.request.Request(f"{url.rstrip('/')}/v1/sessions/{session}/timeline")
    if token := os.environ.get("CLIO_GACT_BEARER_TOKEN"):
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=120) as reply:  # noqa: S310
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{url} answered {exc.code}: {exc.read().decode()[:500]}") from None
    except urllib.error.URLError as exc:
        raise SystemExit(f"{url} does not answer: {exc.reason}") from None


def main(argv: Sequence[str] | None = None) -> int:
    """Print the timeline; returns the process exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("session", help="a session id, or the path of a saved record")
    parser.add_argument("--url", default="http://127.0.0.1:17800", help="the CLIO server")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    args = parser.parse_args(argv)
    saved = Path(args.session)
    timeline = from_record(saved) if saved.is_file() else from_server(args.url, args.session)
    print(json.dumps(timeline, indent=2) if args.json else render_timeline(timeline))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
