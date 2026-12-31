"""CLIO's own web requests trust the certificate authority the machine names."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from clio.host import HostError, HostReason
from clio_agent.gact.app import build_app
from clio_agent.gact.storage import ndp_streaming_worker
from clio_agent.runtime import certificates
from clio_agent.runtime.certificates import SETTINGS, CertificateReason
from clio_agent.search import http, web_sources
from clio_agent.search.fetch import web_fetch
from clio_agent.search.web_sources import WebQuery

from ._host_worlds import ServerWorld

pytestmark = pytest.mark.timeout(600)  # a real server and clio-core on a shared machine

PAGE = "Tide table of the harbor, in meters above the chart datum."


class _Site(BaseHTTPRequestHandler):
    def _answer(self, body: bytes, kind: str) -> None:
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        self._answer(PAGE.encode(), "text/plain")

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["content-length"]))
        found = {"results": [{"title": "Tides", "url": "https://example.org/tides"}]}
        self._answer(json.dumps(found).encode(), "application/json")

    def log_message(self, *_args: Any) -> None:
        return None


def _certificate(
    name: str, key: Any, issuer: x509.Name, signer: Any, *extensions: Any
) -> x509.Certificate:
    now = dt.datetime.now(dt.UTC)
    built = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
    )
    for extension, critical in extensions:
        built = built.add_extension(extension, critical=critical)
    return built.sign(signer, hashes.SHA256())


@pytest.fixture
def site(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """An HTTPS site on this machine and the file of the private authority that signed it."""

    authority_key, key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    lab = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Lab network authority")])
    authority = _certificate(
        "Lab network authority",
        authority_key,
        lab,
        authority_key,
        (x509.BasicConstraints(ca=True, path_length=None), True),
    )
    here = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    served = _certificate("127.0.0.1", key, lab, authority_key, (here, False))
    authority_file, served_file = tmp_path / "authority.pem", tmp_path / "served.pem"
    authority_file.write_bytes(authority.public_bytes(Encoding.PEM))
    served_file.write_bytes(
        key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        + served.public_bytes(Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(served_file)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"https://127.0.0.1:{server.server_port}", authority_file
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def world(tmp_path: Path) -> Iterator[ServerWorld]:
    folder = tmp_path / "bench"
    folder.mkdir()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        yield ServerWorld(app, client, folder)


async def _everywhere(world: ServerWorld, url: str) -> list[str]:
    """What the fetch tool, a plugin's host, a search source and the session of the NDP SDK, which
    runs in a Python without CLIO, got: text, or the error."""
    said = []
    page = await web_fetch(f"{url}/tides")
    said.append(page["content"] if page["ok"] else page["error"]["detail"])
    try:
        said.append((await (await world.host()).web.request(f"{url}/tides")).body.decode())
    except HostError as exc:
        assert exc.reason is HostReason.request_failed
        said.append(str(exc))
    try:
        found = await web_sources.search("service", WebQuery(query="tides"), service_url=url)
        said.append(found.results[0].title)
    except http.SourceError as exc:
        said.append(str(exc))
    with requests.Session() as session:
        session.trust_env = False
        ndp_streaming_worker.trust_this_machine(session, Path(certificates.__file__).read_text())
        try:
            said.append(session.get(f"{url}/tides").text)
        except requests.exceptions.ConnectionError as exc:
            said.append(str(exc))
    await http.client().aclose()  # the next call opens one under the settings of then
    return said


async def test_a_private_authority_is_trusted_when_the_machine_names_it(
    world: ServerWorld, site: tuple[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, authority = site
    world.declares = {"network": (url.removeprefix("https://"),)}
    for setting in SETTINGS:
        monkeypatch.delenv(setting, raising=False)

    refused = await _everywhere(world, url)
    assert all("CERTIFICATE_VERIFY_FAILED" in text for text in refused), refused

    monkeypatch.setenv("SSL_CERT_FILE", str(authority))
    assert await _everywhere(world, url) == [PAGE, PAGE, "Tides", PAGE]

    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "gone.pem"))
    broken = await _everywhere(world, url)
    assert all(CertificateReason.missing in text and "gone.pem" in text for text in broken), broken
