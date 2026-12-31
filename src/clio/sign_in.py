"""``SignIn``: a sign-in CLIO adds to requests of a plugin's code, which never has it.

::

    sign_ins = [
        SignIn("ndp", connection=Connection.ndp, hosts=["catalog.example.org"]),
        SignIn("tracker", title="Tracker API key", hosts=["tracker.example.org"]),
    ]
    capabilities = [Capability.web]

    found = await host.web.request("https://catalog.example.org/v1/sets", sign_in="ndp")

The first uses a connection the person has saved in CLIO. The second is a secret of the
plugin's own, which the person gives CLIO once: on the plugin's card, or when a request first needs
it, which then waits. The card names the connection and the hosts before the person trusts the
plugin.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass
from enum import StrEnum

from clio._paths import Place, placed
from clio.errors import PluginDefinitionError
from clio.names import named
from clio.setting import NAME

#: The name of a computer or its address, with a port when it is not a usual one.
HOST = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*(:[1-9][0-9]{0,4})?")
#: The name of a header, and the word before the sign-in in it.
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}")


class Connection(StrEnum):
    """A connection a person can save in CLIO, whose token or key a request can carry.

    It goes only to the hosts of its own service, such as ``api.github.com`` for ``github``. NDP
    endpoints are the person's own, so ``ndp`` takes the host of theirs. To ask a model, use
    ``host.models`` in place of the provider's key.
    """

    ndp = "ndp"
    globus = "globus"
    github = "github"
    google_drive = "google_drive"
    dropbox = "dropbox"
    box = "box"
    argonne = "argonne"
    anthropic = "anthropic"
    openai = "openai"
    gemini = "gemini"
    openrouter = "openrouter"
    mercury = "mercury"


@dataclass(frozen=True)
class SignIn:
    """A sign-in for ``host.web.request(..., sign_in=name)``.

    Attributes:
        name: What the code names it by: letters, digits, ``_`` and ``-``.
        hosts: The only hosts it is sent to, such as ``api.example.org``. They need not be in
            ``network`` too. With a ``connection``, they are hosts of its service.
        connection: The person's saved connection it uses (:class:`Connection`). Without one it
            is a secret the person gives this plugin.
        title: For a secret of the plugin's own, what the person is asked for, such as
            ``Tracker API key``. At most 40 characters.
        description: A sentence under the title, such as where to get the key.
        header: The header that carries it.
        scheme: The word before it in the header; empty for none.
    """

    name: str
    _: KW_ONLY
    hosts: Sequence[str]
    connection: Connection | None = None
    title: str = ""
    description: str = ""
    header: str = "Authorization"
    scheme: str = "Bearer"
    _place: Place = placed()

    def __post_init__(self) -> None:
        where = f"SignIn({self.name!r})"
        if not isinstance(self.name, str) or not NAME.fullmatch(self.name):
            raise PluginDefinitionError(
                f"{where}: a name is letters, digits, _ and -, starting with a letter, at most 64"
            )
        if self.connection is not None:
            try:
                named(f"{where}: connection", self.connection, Connection)
            except TypeError as exc:
                raise PluginDefinitionError(str(exc)) from exc
        for field in ("title", "description", "header", "scheme"):
            if not isinstance(getattr(self, field), str):
                raise PluginDefinitionError(f"{where}: {field} must be text")
        if len(self.title.strip()) > 40 or not (self.title.strip() or self.connection):
            raise PluginDefinitionError(
                f"{where} needs a title of 1 to 40 characters: what the person is asked for, "
                'such as title="Tracker API key"'
            )
        if isinstance(self.hosts, str) or not isinstance(self.hosts, Sequence) or not self.hosts:
            raise PluginDefinitionError(
                f'{where} needs the hosts it is for: hosts=["api.example.org"]'
            )
        for host in self.hosts:
            if not isinstance(host, str) or not HOST.fullmatch(host):
                raise PluginDefinitionError(
                    f"{where}: {host!r} is not a host name. Write the exact name of a computer, "
                    "such as api.example.org, with no https://, path or *"
                )
        if not _WORD.fullmatch(self.header):
            raise PluginDefinitionError(f"{where}: {self.header!r} is not the name of a header")
        if self.scheme and not _WORD.fullmatch(self.scheme):
            raise PluginDefinitionError(f"{where}: {self.scheme!r} is not one word")
        object.__setattr__(self, "hosts", tuple(dict.fromkeys(host.lower() for host in self.hosts)))


__all__ = ["HOST", "Connection", "SignIn"]
