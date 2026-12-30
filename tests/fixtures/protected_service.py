"""A small service that needs a key, and remembers what it was asked and with which headers."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


@dataclass
class Service:
    """The service while it runs."""

    keys: dict[str, str]
    host: str = ""
    items: list[str] = field(default_factory=lambda: ["a book"])
    #: Each request: its method and path, and its headers by lowercase name.
    asked: list[tuple[str, dict[str, str]]] = field(default_factory=list)


@contextmanager
def protected_service(**keys: str) -> Iterator[Service]:
    """Serve ``/items`` on this computer. ``GET`` needs the header ``authorization`` and ``POST``
    the header ``x_desk_key`` when ``keys`` gives them a value."""

    service = Service({name.replace("_", "-"): value for name, value in keys.items()})

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, header: str) -> None:
            headers = {name.lower(): value for name, value in self.headers.items()}
            service.asked.append((f"{self.command} {self.path}", headers))
            body = self.rfile.read(int(headers.get("content-length") or 0))
            wanted = service.keys.get(header)
            allowed = wanted is None or headers.get(header) == wanted
            if allowed and body:
                service.items.append(json.loads(body)["item"])
            said = {"items": service.items} if allowed else {"error": "a key is needed"}
            # It says the key back, as a careless service does in its errors.
            text = json.dumps({**said, "you": headers.get(header, "")}).encode()
            self.send_response(200 if allowed else 401)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def do_GET(self) -> None:
            self._answer("authorization")

        def do_POST(self) -> None:
            self._answer("x-desk-key")

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    service.host = f"127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield service
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def shelf_plugin(source: Path, to: Path, host: str) -> Path:
    """The shelf plugin of ``source`` in ``to``, for the service at ``host``."""

    folder = to / "shelf"
    for path in (path for path in source.rglob("*") if path.is_file()):
        if "__pycache__" in path.parts:
            continue
        target = folder / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        text = path.read_text(encoding="utf-8").replace("127.0.0.1:8811", host)
        target.write_text(text, encoding="utf-8")
    return folder
