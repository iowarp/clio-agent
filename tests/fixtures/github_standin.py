"""A GitHub on this computer, behind a site proxy, that remembers who signed in and how.

CLIO reaches it as it reaches GitHub on a network with a proxy: ``HTTPS_PROXY`` names
:attr:`GitHub.proxy`, which leads ``github.com``, ``api.github.com`` and
``uploads.github.com`` here and no other host anywhere, and ``SSL_CERT_FILE`` names the
authority that signed its certificate. Git talks to a real ``git http-backend``. The one
repository, ``ada/notes``, is private: only :attr:`GitHub.token` opens it.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import json
import os
import re
import shutil
import socket
import socketserver
import ssl
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOSTS = ("github.com", "api.github.com", "uploads.github.com")
REPOSITORY = "ada/notes"
#: A Git host of the person's that is not GitHub, which CLIO has no account for.
OTHER_HOST = "example.org"


@dataclass
class GitHub:
    """The stand-in while it runs."""

    token: str
    folder: Path
    #: What CLIO's environment needs to find it.
    proxy: str = ""
    certificates: Path = Path()
    #: Each request: its host, method and path, and its ``Authorization``.
    asked: list[tuple[str, str, str]] = field(default_factory=list)
    pulls: list[dict[str, Any]] = field(default_factory=list)
    uploaded: bytes = b""

    @property
    def repository(self) -> Path:
        return self.folder / f"{REPOSITORY}.git"

    def signed_in(self) -> set[str]:
        """Every ``host method path`` that came with the real token."""
        return {f"{host} {what}" for host, what, said in self.asked if self.opens(said)}

    def opens(self, authorization: str) -> bool:
        scheme, _, value = authorization.partition(" ")
        if scheme == "Basic":
            value = base64.b64decode(value).decode().partition(":")[2]
        return value == self.token


def git(*args: str, cwd: Path) -> str:
    """Git as the person who made the repository, with nobody's settings."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    who = {f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER") for k, v in _ADA.items()}
    env = {**clean, **who, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(  # noqa: S603
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=False, timeout=60
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


_ADA = {"NAME": "Ada", "EMAIL": "ada@example.org"}


def _certificate(folder: Path, served: Sequence[str]) -> tuple[Path, Path]:
    """The authority's certificate, and the key and certificate of the hosts ``served``."""

    now = datetime.datetime.now(datetime.UTC)
    top, own = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())

    def name(text: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])

    def made(who: str, key: ec.EllipticCurvePrivateKey, more: x509.ExtensionType) -> bytes:
        return (
            x509.CertificateBuilder()
            .subject_name(name(who))
            .issuer_name(name("test authority"))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(more, critical=False)
            .sign(top, hashes.SHA256())
            .public_bytes(serialization.Encoding.PEM)
        )

    authority, hosts = folder / "authority.pem", folder / "hosts.pem"
    authority.write_bytes(
        made("test authority", top, x509.BasicConstraints(ca=True, path_length=0))
    )
    names = x509.SubjectAlternativeName([x509.DNSName(host) for host in served])
    hosts.write_bytes(
        own.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + made(served[0], own, names)
    )
    return authority, hosts


class _Site(BaseHTTPRequestHandler):
    """The proxy's front door, then GitHub itself inside the tunnel."""

    protocol_version = "HTTP/1.1"
    github: GitHub
    tls: ssl.SSLContext
    host = ""
    served: Sequence[str] = HOSTS

    def do_CONNECT(self) -> None:
        host = self.path.partition(":")[0]
        if self.path not in {f"{name}:443" for name in self.served}:
            self.send_error(403)
            return
        self.send_response_only(200)
        self.end_headers()
        self.close_connection = True
        with contextlib.suppress(OSError), self.tls.wrap_socket(self.connection, True) as inside:
            handler = type("Inside", (type(self),), {"host": host})
            handler(inside, self.client_address, self.server)

    def _take(self) -> bytes:
        if self.headers.get("Transfer-Encoding") != "chunked":
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = b""
        while size := int(self.rfile.readline(), 16):
            body += self.rfile.read(size)
            self.rfile.readline()
        self.rfile.readline()
        return body

    def _say(self, status: int, body: Any, kind: str = "application/json") -> None:
        text = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        if status == 401:
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
        self.send_header("Content-Type", kind)
        self.send_header("X-Oauth-Scopes", "repo, read:org")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)

    def _serve(self) -> None:
        github, body = self.github, self._take()
        said = self.headers.get("Authorization", "")
        github.asked.append((self.host, f"{self.command} {self.path}", said))
        if not github.opens(said):
            self._say(401, {"message": "Bad credentials"})
        elif self.host == HOSTS[2]:
            github.uploaded = body
            self._say(201, {"name": "field.bin", "state": "uploaded", "size": len(body)})
        elif self.host in (HOSTS[0], OTHER_HOST):
            self._git(body)
        elif self.path == "/graphql":
            self._graphql(json.loads(body))
        elif self.path == "/user":
            self._say(200, {"login": "ada", "id": 1})
        else:
            self._say(404, {"message": "Not Found"})

    do_GET = do_POST = _serve

    def _git(self, body: bytes) -> None:
        path, _, query = self.path.partition("?")
        env = {
            "PATH": os.environ["PATH"],
            "GIT_PROJECT_ROOT": str(self.github.folder),
            "GIT_HTTP_EXPORT_ALL": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "REQUEST_METHOD": self.command,
            "REMOTE_USER": "ada",
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
            "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
        }
        done = subprocess.run(["git", "http-backend"], input=body, env=env, capture_output=True)
        head, _, rest = done.stdout.partition(b"\r\n\r\n")
        fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n") if line)
        status = int(fields.get("Status", "200").split()[0])
        self._say(status, rest, fields.get("Content-Type", "text/plain"))

    def _graphql(self, asked: dict[str, Any]) -> None:
        """The answers ``gh repo clone`` and ``gh pr`` need."""

        query, given = asked["query"], asked.get("variables") or {}
        owner = {"id": "U1", "login": "ada", "name": "Ada"}
        main = {"name": "main", "target": {"oid": "0" * 40}}
        repository: dict[str, Any] = {
            "id": "R1",
            "name": "notes",
            "owner": owner,
            "nameWithOwner": REPOSITORY,
            "url": f"https://github.com/{REPOSITORY}",
            "hasIssuesEnabled": True,
            "hasWikiEnabled": False,
            "isPrivate": True,
            "viewerPermission": "ADMIN",
            "description": "",
            "defaultBranchRef": main,
            "parent": None,
            "mergeCommitAllowed": True,
            "rebaseMergeAllowed": True,
            "squashMergeAllowed": True,
            "pullRequestTemplates": [],
            "issueTemplates": [],
        }
        opened = [p for p in self.github.pulls if given.get("headRefName") in (None, p["head"])]
        shown = [
            {
                "id": "P1",
                "number": number,
                "title": pull["title"],
                "body": pull["body"],
                "state": "OPEN",
                "url": f"https://github.com/{REPOSITORY}/pull/{number}",
                "baseRefName": "main",
                "headRefName": pull["head"],
                "headRefOid": "0" * 40,
                "headRepository": {"id": "R1", "name": "notes", "nameWithOwner": REPOSITORY},
                "headRepositoryOwner": owner,
                "isCrossRepository": False,
                "isDraft": False,
                "maintainerCanModify": False,
                "author": owner,
                "mergeable": "MERGEABLE",
                "additions": 1,
                "deletions": 0,
                "commits": {"nodes": [], "totalCount": 1, "edges": []},
                "assignees": {"nodes": [], "totalCount": 0},
                "labels": {"nodes": [], "totalCount": 0},
                "projectCards": {"nodes": [], "totalCount": 0},
                "projectItems": {"nodes": [], "totalCount": 0},
                "reviews": {"nodes": [], "totalCount": 0, "pageInfo": {"hasNextPage": False}},
                "comments": {"nodes": [], "totalCount": 0, "pageInfo": {"hasNextPage": False}},
                "reviewRequests": {"nodes": [], "totalCount": 0},
                "reactionGroups": [],
            }
            for number, pull in enumerate(opened, start=1)
        ]
        data: dict[str, Any] = {"repository": repository, "viewer": owner}
        if "mutation" in query:
            wanted = given["input"]
            pull = {"title": wanted["title"], "body": wanted.get("body", "")}
            self.github.pulls.append({**pull, "head": wanted["headRefName"]})
            url = f"https://github.com/{REPOSITORY}/pull/{len(self.github.pulls)}"
            data = {"createPullRequest": {"pullRequest": {"id": "P1", "url": url}}}
        elif "__type(" in query:
            fields = [{"name": "isInMergeQueue"}, {"name": "isMergeQueueEnabled"}]
            names = re.findall(r"(\w+): __type", query)
            data = {name: {"fields": fields, "inputFields": []} for name in names}
        elif "PullRequestProjectItems" in query:  # gh takes no field it did not ask for
            page = {"hasNextPage": False, "endCursor": ""}
            none = {"totalCount": 0, "nodes": [], "pageInfo": page}
            data = {"repository": {"pullRequest": {"projectItems": none}}}
        elif "pullRequests(" in query:
            repository["pullRequests"] = {"nodes": shown, "totalCount": len(shown)}
        elif "pullRequest(" in query:
            repository["pullRequest"] = shown[0] if shown else None
        self._say(200, {"data": data})

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


def _repository(github: GitHub) -> None:
    start = github.folder / "start"
    start.mkdir()
    git("init", "-q", "-b", "main", cwd=start)
    (start / "notes.md").write_text("first\n", encoding="utf-8")
    git("add", ".", cwd=start)
    git("commit", "-q", "--no-gpg-sign", "-m", "first", cwd=start)
    git("clone", "-q", "--bare", str(start), str(github.repository), cwd=github.folder)


@contextmanager
def github_standin(folder: Path, token: str, served: Sequence[str] = HOSTS) -> Iterator[GitHub]:
    """Serve ``ada/notes`` from ``folder``, for ``token`` alone, as the hosts ``served``."""

    folder.mkdir(parents=True)
    authority, hosts = _certificate(folder, served)
    github = GitHub(token, folder, certificates=authority)
    _repository(github)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(hosts)
    with _serving(type("Site", (_Site,), {"github": github, "tls": tls, "served": served})) as port:
        github.proxy = f"http://127.0.0.1:{port}"
        yield github


@contextmanager
def ssh_host(folder: Path, home: Path) -> Iterator[int]:
    """A real sshd on this computer that lets this account in with the key it puts in the
    ``.ssh`` of ``home``; its port. OpenSSH takes the account's own home folder for ``~``, so
    the ``config`` there names every file, and nothing of the account's own is read."""

    folder.mkdir(parents=True)
    keys = home / ".ssh"
    keys.mkdir(mode=0o700, parents=True, exist_ok=True)
    for key in (folder / "host", keys / "id_ed25519"):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    (folder / "allowed").write_text((keys / "id_ed25519.pub").read_text())
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    settings = {
        "ListenAddress": f"127.0.0.1:{port}",
        "HostKey": folder / "host",
        "AuthorizedKeysFile": folder / "allowed",
        "PidFile": "none",
        "StrictModes": "no",
        "UsePAM": "no",
        "PasswordAuthentication": "no",
        "KbdInteractiveAuthentication": "no",
    }
    (folder / "sshd_config").write_text("".join(f"{k} {v}\n" for k, v in settings.items()))
    name, _, public = (folder / "host.pub").read_text().partition(" ")
    (keys / "known_hosts").write_text(f"[127.0.0.1]:{port} {name} {public}")
    (keys / "config").write_text(
        f"Host *\n  Port {port}\n  IdentityFile {keys / 'id_ed25519'}\n  IdentitiesOnly yes\n"
        f"  UserKnownHostsFile {keys / 'known_hosts'}\n  BatchMode yes\n"
    )
    program = shutil.which("sshd", path=f"{os.environ['PATH']}:/usr/sbin")
    assert program, "this computer has no sshd"
    with (folder / "log").open("wb") as log:
        server = subprocess.Popen(  # noqa: S603
            [program, "-D", "-e", "-f", str(folder / "sshd_config")], stderr=log
        )
    try:
        for _ in range(100):
            with contextlib.suppress(OSError):
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            assert server.poll() is None, (folder / "log").read_text()
            time.sleep(0.05)
        yield port
    finally:
        server.terminate()
        server.wait()


@contextmanager
def _serving(handler: type[BaseHTTPRequestHandler]) -> Iterator[int]:
    """Serve ``handler`` on a port of this computer."""

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            return

    server = Server(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
