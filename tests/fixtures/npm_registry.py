"""An npm registry on this computer, for what fetches packages: its HTTP protocol and its files."""

from __future__ import annotations

import base64
import hashlib
import http.server
import io
import json
import tarfile
import threading
import time
from typing import Any
from urllib.parse import unquote


def tarball(files: dict[str, str], *, link: str = "") -> bytes:
    """A package as the registry has it: everything below ``package/``."""

    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, text in files.items():
            entry = tarfile.TarInfo(f"package/{name}")
            entry.size = len(text.encode())
            archive.addfile(entry, io.BytesIO(text.encode()))
        if link:
            entry = tarfile.TarInfo("package/out")
            entry.type, entry.linkname = tarfile.SYMTYPE, link
            archive.addfile(entry)
    return out.getvalue()


class Registry:
    """The packages it has, and what it was asked for."""

    def __init__(self) -> None:
        self.packages: dict[str, dict[str, dict[str, Any]]] = {}
        self.files: dict[str, bytes] = {}
        self.asked: list[str] = []
        self.authorized: list[str] = []
        self.slow_s = 0.0
        #: While it is not set, no file is given out.
        self.open = threading.Event()
        self.open.set()
        registry = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def do_GET(self) -> None:  # noqa: N802 - the name the server calls
                registry._answer(self)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def publish(self, name: str, version: str, files: dict[str, str], **said: Any) -> None:
        """Put a version of a package there. ``said`` is what its ``package.json`` has beside."""

        stated = {"name": name, "version": version, **said}
        data = tarball({"package.json": json.dumps(stated), **files})
        path = f"{name}/-/{name.rpartition('/')[2]}-{version}.tgz"
        self.files[path] = data
        digest = base64.b64encode(hashlib.sha512(data).digest()).decode()
        dist = {
            "tarball": self.url + path,
            "integrity": f"sha512-{digest}",
            "unpackedSize": sum(map(len, files.values())),
        }
        self.packages.setdefault(name, {})[version] = {**stated, "dist": dist}

    def _answer(self, request: http.server.BaseHTTPRequestHandler) -> None:
        path = unquote(request.path.lstrip("/"))
        self.authorized.append(request.headers.get("Authorization") or "")
        if path in self.files:
            self.asked.append(path)
            time.sleep(self.slow_s)
            self.open.wait(60)
            body = self.files[path]
        elif path in self.packages:
            versions = self.packages[path]
            body = json.dumps(
                {"name": path, "dist-tags": {"latest": list(versions)[-1]}, "versions": versions}
            ).encode()
        else:
            request.send_error(404)
            return
        request.send_response(200)
        request.send_header("Content-Length", str(len(body)))
        request.end_headers()
        request.wfile.write(body)

    def close(self) -> None:
        """Stop serving."""

        self.server.shutdown()
        self.server.server_close()
