"""GitHub for a fenced child: where its ``gh`` and Git find CLIO, which adds the sign-in.

CLIO starts a child that may use a GitHub account behind this module, inside the fence, and
hands it :data:`ROUTE_VARIABLE`: nothing in it is a sign-in. :func:`prepare` turns it into

* a configuration folder for ``gh`` (``GH_CONFIG_DIR``) in the child's temporary folder. Its
  ``hosts.yml`` has a placeholder for a token, and its ``http_unix_socket`` names a socket
  this module listens on, so ``gh`` sends its requests there unencrypted;
* settings for Git, for GitHub's addresses alone: a proxy on a loopback port of this module, the
  certificate CLIO answers with, and a sign-in that is the placeholder. They are in a file in
  that folder, which one setting in the environment includes (``GIT_CONFIG_COUNT``).

Both carry each connection to CLIO in a tunnel to :data:`GITHUB_AUTHORITY` through the child's
own proxy, as :mod:`net_udp_client` does for UDP. CLIO answers it (:mod:`github_forward`).
The first line in the tunnel says which of the two it is, and proves that the connection is
this child's: the socket is in a folder of this user alone, so its line has the child's key.
A loopback port is open to every program of the computer, so there Git gives the key itself.

Where the tunnel cannot be opened, ``gh`` gets an answer that says why, and nothing else.

Like :mod:`net_connect` this runs on CLIO's interpreter in isolated mode, so it imports only
the standard library and its own folder. ``python -I net_github.py -- PROGRAM ARGS`` runs a
program that has no other endpoint of CLIO's.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any, Protocol

if __package__:
    from clio_agent.runtime import net_connect as _connect
else:  # a script in isolated mode: its folder is not on the path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import net_connect as _connect  # type: ignore[no-redef]

#: What CLIO hands the child, as JSON. It is taken out of the environment before the program
#: starts.
ROUTE_VARIABLE = "CLIO_GITHUB_ROUTE"
#: The tunnel's target: in 2001:db8::/32 (RFC 3849), so it never reaches a real host.
GITHUB_HOST = "2001:db8::c112"
GITHUB_PORT = 443
GITHUB_AUTHORITY = f"[{GITHUB_HOST}]:{GITHUB_PORT}"
#: The first word of the tunnel's first line.
SPEAKS_GH = "gh"
SPEAKS_GIT = "git"
#: The user name Git gives CLIO's proxy, with the child's key as its password.
PROXY_USER = "clio"

_FOLDER = ".clio-gh"
_STALE_S = 60.0
_AF_UNIX = 1


class _Listener(Protocol):
    def accept(self) -> tuple[socket.socket, Any]: ...

    def close(self) -> None: ...


class _WindowsUnixListener:
    """A Unix socket on Windows, which has them and whose Python does not."""

    def __init__(self, path: str) -> None:
        name = path.encode("utf-8")
        if len(name) > 107:
            raise OSError(f"the socket path is too long: {path}")
        self._library: Any = ctypes.WinDLL("ws2_32", use_last_error=True)  # type: ignore[attr-defined]
        for call in ("socket", "accept"):
            getattr(self._library, call).restype = ctypes.c_size_t
        address = _AF_UNIX.to_bytes(2, "little") + name.ljust(108, b"\0")
        self._handle = self._library.socket(_AF_UNIX, int(socket.SOCK_STREAM), 0)
        self._refuse(self._handle == ctypes.c_size_t(-1).value)
        handle = ctypes.c_size_t(self._handle)
        self._refuse(self._library.bind(handle, address, len(address)) != 0)
        self._refuse(self._library.listen(handle, 64) != 0)

    def _refuse(self, failed: bool) -> None:
        if failed:
            raise OSError(f"Windows refused the socket (error {self._library.WSAGetLastError()})")

    def accept(self) -> tuple[socket.socket, Any]:
        taken = self._library.accept(ctypes.c_size_t(self._handle), None, None)
        self._refuse(taken == ctypes.c_size_t(-1).value)
        return socket.socket(_AF_UNIX, socket.SOCK_STREAM, 0, fileno=taken), None

    def close(self) -> None:
        self._library.closesocket(ctypes.c_size_t(self._handle))


def _unix_listener(path: Path) -> _Listener:
    if sys.platform == "win32":
        return _WindowsUnixListener(str(path))
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(path))
        listener.listen(64)
    except OSError:
        listener.close()
        raise
    return listener


class Endpoint:
    """The two listeners of one child, and what its programs are told of them."""

    def __init__(self, route: dict[str, Any], environment: MutableMapping[str, str]) -> None:
        self._key = str(route["key"])
        self._proxy = str(route.get("proxy") or _connect.proxy_from_environment(dict(environment)))
        self._relay = "" if route.get("proxy") else environment.get(_connect.RELAY_VARIABLE, "")
        self.folder = _new_folder()
        self._listeners: list[tuple[_Listener, str]] = []
        names = [str(name) for name in route["sites"]]
        settings = str(route["settings"])
        try:
            if names:
                door = self.folder / "s"
                self._listeners.append((_unix_listener(door), f"{SPEAKS_GH} {self._key}"))
                settings += f"http_unix_socket: {json.dumps(str(door))}\n"
                port = socket.create_server(("127.0.0.1", 0), backlog=64)
                self._listeners.append((port, SPEAKS_GIT))
                authority = self.folder / "clio.pem"
                authority.write_text(str(route["certificate"]), encoding="ascii")
                address = f"http://{PROXY_USER}:{self._key}@127.0.0.1:{port.getsockname()[1]}"
                placeholder = str(route["placeholder"])
                _tell_git(environment, names, address, authority, placeholder, self.folder / "git")
            for name, text in (("config.yml", settings), ("hosts.yml", str(route["hosts"]))):
                (self.folder / name).write_text(text, encoding="utf-8")
                (self.folder / name).chmod(0o600)
        except BaseException:
            self.close()
            raise
        environment["GH_CONFIG_DIR"] = str(self.folder)

    def serve(self) -> None:
        """Answer on both listeners until this process ends."""
        for listener, speaks in self._listeners:
            threading.Thread(target=self._accept, args=(listener, speaks), daemon=True).start()

    def close(self) -> None:
        """Stop listening here (a forked process may go on)."""
        for listener, _speaks in self._listeners:
            listener.close()

    def remove(self) -> None:
        """Stop, and remove the folder."""
        self.close()
        shutil.rmtree(self.folder, ignore_errors=True)

    def _accept(self, listener: _Listener, speaks: str) -> None:
        while True:
            try:
                client, _from = listener.accept()
            except OSError:
                return
            threading.Thread(target=self._carry, args=(client, speaks), daemon=True).start()

    def _carry(self, client: socket.socket, speaks: str) -> None:
        try:
            if not self._proxy or self._proxy.lower().startswith("socks"):
                raise OSError("the sandbox has no route to CLIO")
            tunnel, first = _connect.open_tunnel(GITHUB_HOST, GITHUB_PORT, self._proxy, self._relay)
            tunnel.sendall(speaks.encode("ascii") + b"\n")
        except OSError as exc:
            _refuse(client, exc)
            return
        _connect._join(client, tunnel, first, b"")


def _refuse(client: socket.socket, why: OSError) -> None:
    """Tell ``gh`` or Git that CLIO does not answer, once it has asked."""
    said = f"CLIO does not answer, and only CLIO has the GitHub sign-in: {why}"
    body = json.dumps({"message": said, "reason": "github_forwarder_unavailable"}).encode()
    head = (
        "HTTP/1.1 502 Bad Gateway\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )
    try:
        client.settimeout(5.0)
        client.recv(64 * 1024)
        client.sendall(head.encode("ascii") + body)
        client.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    finally:
        client.close()


def _tell_git(
    environment: MutableMapping[str, str],
    names: list[str],
    proxy: str,
    authority: Path,
    placeholder: str,
    file: Path,
) -> None:
    """Add Git's settings for GitHub's addresses to the ones the environment has already.

    They go in ``file``: one of them is empty, and PowerShell gives a program no variable
    that is.
    """
    rows: list[tuple[str, str]] = []
    if certificates := environment.pop("GIT_SSL_CAINFO", ""):
        # It would win over the certificate named for one address below.
        rows.append(("http.sslCAInfo", certificates))
    for name in names:
        site = f"https://{name}"
        rows += [
            # The person's own sign-in for GitHub is asked by CLIO, outside.
            (f"credential.{site}.helper", ""),
            (f"credential.{site}.helper", _GIT_HELPER.format(placeholder)),
            (f"http.{site}/.proxy", proxy),
            (f"http.{site}/.proxyAuthMethod", "basic"),
            (f"http.{site}/.sslCAInfo", authority.as_posix()),
        ]
        if os.name == "nt":  # Git for Windows may use the system's certificates instead
            rows += [
                (f"http.{site}/.schannelUseSSLCAInfo", "true"),
                (f"http.{site}/.schannelCheckRevoke", "false"),
            ]
    text = environment.get("GIT_CONFIG_COUNT", "")
    count = int(text) if text.isdigit() else 0
    with file.open("w", encoding="utf-8", newline="\n") as settings:
        for key, value in rows:
            section, _, rest = key.partition(".")
            place, _, name = rest.rpartition(".")
            head = f"{section} {_quoted(place)}" if place else section
            settings.write(f"[{head}]\n{name} = {_quoted(value)}\n")
    environment[f"GIT_CONFIG_KEY_{count}"] = "include.path"
    environment[f"GIT_CONFIG_VALUE_{count}"] = file.as_posix()
    environment["GIT_CONFIG_COUNT"] = str(count + 1)
    for variable in ("NO_PROXY", "no_proxy"):  # Git would go straight to a host named there
        if kept := environment.get(variable, ""):
            environment[variable] = ",".join(
                entry for entry in kept.split(",") if not _covers(entry.strip(), names)
            )


def _quoted(text: str) -> str:
    """``text`` as a value or a subsection in a file of Git's settings."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


#: Git's sign-in for GitHub: the placeholder, which CLIO replaces.
_GIT_HELPER = "!printf 'username=x-access-token\\npassword={}\\n';:"


def _covers(entry: str, names: list[str]) -> bool:
    domain = entry.lower().lstrip("*").lstrip(".")
    return bool(domain) and any(name == domain or name.endswith("." + domain) for name in names)


def _new_folder() -> Path:
    """A folder of this child's in its temporary one, after the ones killed children left."""
    parent = Path(tempfile.gettempdir()) / _FOLDER
    parent.mkdir(mode=0o700, exist_ok=True)
    for left in parent.iterdir():
        try:
            if time.time() - left.stat().st_mtime > _STALE_S and not _answers(left / "s"):
                shutil.rmtree(left, ignore_errors=True)
        except OSError:
            continue
    return Path(tempfile.mkdtemp(prefix="", dir=parent))


def _answers(door: Path) -> bool:
    if sys.platform == "win32":
        return door.exists()  # the folder is the container's own and goes with it
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(1.0)
        probe.connect(str(door))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def prepare() -> Endpoint | None:
    """Set this process up from :data:`ROUTE_VARIABLE`, or do nothing without it.

    A failure is said on standard error: then no program has a GitHub account, and none is
    given a token instead.
    """
    text = os.environ.pop(ROUTE_VARIABLE, "")
    if not text:
        return None
    try:
        route = json.loads(text)
        if route.get("error"):
            raise OSError(route["error"])
        return Endpoint(route, os.environ)
    except (OSError, ValueError, KeyError) as exc:
        _connect._say(
            f"gh and Git have no GitHub account here (github_forwarder_unavailable): {exc}"
        )
        return None


def main(argv: list[str]) -> int:
    if __package__:
        from clio_agent.runtime import net_udp_client as _udp
    else:
        import net_udp_client as _udp  # type: ignore[no-redef]

    if argv[:1] != ["--"] or len(argv) < 2:
        _connect._say("usage: net_github.py -- PROGRAM [ARGS...]")
        return 2
    return _udp._run_program(argv[1:], None, {})


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
