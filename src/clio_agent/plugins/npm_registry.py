"""The npm registry CLIO asks for a plugin's npm packages, and its two requests.

CLIO fetches with its own HTTP client: no Node.js and no ``npm`` is needed, and nothing but an
address and a file is exchanged. The address is the one the person's ``npm`` uses, read as npm
reads it: the variable ``npm_config_registry``, then ``registry`` in ``.npmrc`` (the person's,
or the file ``npm_config_userconfig`` names, then ``npm_config_globalconfig``), else npm's public
registry. A scope can have one of its own (``@lab:registry=``), and a registry's sign-in
(``//npm.example.org/:_authToken=``) is sent to that address and no other. So a company's mirror
that npm is set up for serves plugins too, as uv's index does for Python packages.

A lock made with the public registry is fetched from the mirror, as npm does: the SHA-512 in the
lock says whether the mirror has the same file.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from clio_agent.plugins.environment_errors import PackageProblem, PluginPackagesError
from clio_agent.runtime.certificates import requests_session

if TYPE_CHECKING:
    import requests

__all__ = ["PUBLIC", "NpmRegistry", "registry"]

#: npm's own registry, and its address in the locks npm writes.
PUBLIC = "https://registry.npmjs.org/"
#: The short form of a package's record: versions, what each needs, and its file.
_ABBREVIATED = "application/vnd.npm.install-v1+json"
#: Seconds to connect, and seconds a registry may say nothing.
_TIMEOUT = (10, 60)
_TRIES = 3
_CHUNK = 256 * 1024
_VARIABLE = re.compile(r"\$\{([^}]+)\}")


@dataclass(frozen=True)
class NpmRegistry:
    """Where npm packages come from on this computer.

    Attributes:
        address: The registry, ending with ``/``.
        scopes: The registries of some scopes, by ``@scope``.
        sign_ins: What each address is sent in ``Authorization``, by ``//host/path/``.
        offline: npm is set to use no network.
    """

    address: str = PUBLIC
    scopes: Mapping[str, str] = field(default_factory=dict)
    sign_ins: Mapping[str, str] = field(default_factory=dict, repr=False)
    offline: bool = False
    _session: requests.Session = field(default_factory=requests_session, repr=False, compare=False)

    @property
    def host(self) -> str:
        """The registry's computer, for a person to read."""

        return urlsplit(self.address).netloc.rpartition("@")[2]

    def package(self, name: str) -> dict[str, Any] | None:
        """What the registry says of the package ``name``; ``None`` when it has none.

        Raises:
            PluginPackagesError: It did not answer, or refused.
        """

        scope = name.partition("/")[0] if name.startswith("@") else ""
        url = self.scopes.get(scope, self.address) + quote(name, safe="@")
        answer = self._get(url, {"Accept": _ABBREVIATED}, name)
        if answer.status_code == 404:
            return None
        try:
            found = answer.json()
            return found if isinstance(found.get("versions"), dict) else None
        except (ValueError, AttributeError) as exc:
            raise PluginPackagesError(
                PackageProblem.npm_no_network,
                f"{_shown(url)} did not answer as an npm registry does.",
            ) from exc

    def download(
        self, url: str, sha512: str, target: Path, got: Callable[[int], None] = lambda size: None
    ) -> None:
        """Write the file at ``url`` to ``target``, once it is the one ``sha512`` names.

        Args:
            url: Its address in the lock.
            sha512: Its SHA-512 there.
            target: Where it goes. Nothing is left there when this raises.
            got: Is told how many bytes came, as they come.

        Raises:
            PluginPackagesError: It did not come, or is another file.
        """

        import requests  # noqa: PLC0415 - heavy

        url = self._here(url)
        for tries_left in reversed(range(_TRIES)):
            digest, count = hashlib.sha512(), 0
            try:
                answer = self._get(url, {"Accept-Encoding": "identity"}, url, stream=True)
                if answer.status_code != 200:
                    raise PluginPackagesError(
                        PackageProblem.npm_packages_not_found,
                        f"The registry has no {_shown(url)} ({answer.status_code}).",
                    )
                with answer, target.open("wb") as out:
                    for chunk in answer.iter_content(_CHUNK):
                        out.write(chunk)
                        digest.update(chunk)
                        count += len(chunk)
                        got(len(chunk))
                break
            except requests.RequestException as exc:
                target.unlink(missing_ok=True)
                got(-count)
                if not tries_left:
                    raise _silent(url) from exc
                time.sleep(1)
        if digest.hexdigest() != sha512:
            target.unlink(missing_ok=True)
            raise PluginPackagesError(
                PackageProblem.npm_package_hash_mismatch,
                f"The download {_shown(url)} is not the file that was accepted.",
            )

    def _here(self, url: str) -> str:
        """A lock's address of npm's public registry as one of this registry."""

        if not url.startswith(PUBLIC):
            return url
        path = url.removeprefix(PUBLIC)
        return self.scopes.get(path.partition("/")[0], self.address) + path

    def _get(
        self, url: str, headers: dict[str, str], what: str, *, stream: bool = False
    ) -> requests.Response:
        import requests  # noqa: PLC0415 - heavy

        if self.offline:
            raise PluginPackagesError(
                PackageProblem.npm_no_network, "npm is set to work offline (npm_config_offline)."
            )
        bare = url.partition(":")[2]
        for prefix, sign_in in self.sign_ins.items():
            if bare.startswith(prefix):
                headers = {**headers, "Authorization": sign_in}
                break
        try:
            answer = self._session.get(url, headers=headers, timeout=_TIMEOUT, stream=stream)
        except requests.RequestException as exc:
            if stream:
                raise
            raise _silent(url) from exc
        if answer.status_code in (401, 403):
            raise PluginPackagesError(
                PackageProblem.npm_no_network,
                f"The npm registry at {urlsplit(url).hostname} refused {_shown(what)}: it wants "
                f"a sign-in, or does not allow it ({answer.status_code}).",
            )
        if answer.status_code >= 500 or answer.status_code == 429:
            if stream:
                raise requests.ConnectionError(f"status {answer.status_code}")
            raise _silent(url)
        return answer


def registry(environ: Mapping[str, str] | None = None, home: Path | None = None) -> NpmRegistry:
    """The registry this computer is set up for.

    Args:
        environ: The variables to read; this process's.
        home: Where ``.npmrc`` is; the person's home.

    Raises:
        PluginPackagesError: ``npm_registry_invalid``.
    """

    env = os.environ if environ is None else environ
    named = {
        key.lower().removeprefix("npm_config_"): value
        for key, value in env.items()
        if key.lower().startswith("npm_config_") and value
    }
    files = [
        Path(named["globalconfig"]) if "globalconfig" in named else None,
        Path(named["userconfig"]) if "userconfig" in named else (home or Path.home()) / ".npmrc",
    ]
    said: dict[str, str] = {}
    for file in files:
        if file is not None:
            said |= _settings(file, env)
    said |= named
    scopes = {
        key.removesuffix(":registry"): _address(value)
        for key, value in said.items()
        if key.startswith("@") and key.endswith(":registry")
    }
    return NpmRegistry(
        address=_address(said.get("registry") or PUBLIC),
        scopes=scopes,
        sign_ins=dict(sorted(_sign_ins(said).items(), key=lambda row: -len(row[0]))),
        offline=said.get("offline", "").lower() in ("true", "1"),
    )


def _settings(file: Path, env: Mapping[str, str]) -> dict[str, str]:
    """The lines of an ``.npmrc``; none when there is no such file."""

    try:
        lines = file.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    found = {}
    for line in lines:
        key, equals, value = line.strip().partition("=")
        if equals and key[0] not in "#;":
            value = _VARIABLE.sub(lambda match: env.get(match[1], ""), value.strip().strip("\"'"))
            found[key.strip()] = value
    return found


def _address(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        shown = value.rpartition("@")[2]
        raise PluginPackagesError(
            PackageProblem.npm_registry_invalid, f"{shown!r} is no address of an npm registry."
        )
    return value.rstrip("/") + "/"


def _sign_ins(said: Mapping[str, str]) -> dict[str, str]:
    """``Authorization`` for each address ``.npmrc`` has a sign-in for."""

    found: dict[str, str] = {}
    for key, value in said.items():
        address, _, what = key.rpartition(":")
        if not address.startswith("//") or not value:
            continue
        if what == "_authToken":
            found[address] = f"Bearer {value}"
        elif what == "_auth":
            found.setdefault(address, f"Basic {value}")
        elif what == "username" and (secret := said.get(f"{address}:_password")):
            plain = f"{value}:{base64.b64decode(secret).decode('utf-8', 'replace')}"
            found.setdefault(address, f"Basic {base64.b64encode(plain.encode()).decode()}")
    return found


def _shown(url: str) -> str:
    """An address without a sign-in, or a name as it is."""

    parts = urlsplit(url)
    return f"{parts.netloc.rpartition('@')[2]}{parts.path}" if parts.netloc else url


def _silent(url: str) -> PluginPackagesError:
    return PluginPackagesError(
        PackageProblem.npm_no_network, f"The npm registry did not answer ({_shown(url)})."
    )
