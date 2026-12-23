"""``Secret``: a key or token a script passes on without it ever being printed.

A secret says where its value is, and is read when the value is needed::

    Secret.env("TEAM_KEY")            # a variable of the script's environment
    Secret.vault("team-tracker")      # saved once on this machine: clio-agent setup asks for it
    Secret.file("/run/secrets/key")   # the text of a file, as a container is given one
    Secret(value)                     # a value the script already has

    Anthropic("claude-sonnet-5-5", api_key=Secret.env("TEAM_KEY"))
    Remote("https://clio.lab.example", token=Secret.env("CLIO_TOKEN"))

Neither ``repr`` nor ``str`` shows the value, and a secret cannot be pickled. A script never
asks a person for one: ``clio-agent setup`` does that beforehand, in a terminal.
"""

from __future__ import annotations

import hmac
import os
from pathlib import Path
from typing import Any, Literal, NoReturn

from clio_agent.client.errors import ClioSDKError

#: Where :meth:`Secret.vault` keeps its secrets in the machine's vault.
_VAULT_PREFIX = "script-secret/"


class SecretUnavailable(ClioSDKError):
    """A :class:`Secret` names a variable, a saved secret or a file that is not there."""


class Secret:
    """A value that is never shown.

    Example:
        >>> Secret("sk-abc")
        Secret(***)
        >>> Secret.env("TEAM_KEY")
        Secret.env('TEAM_KEY')
    """

    __slots__ = ("_kind", "_name", "_value")

    _kind: Literal["value", "env", "vault", "file"]
    _name: str
    _value: str | None

    def __init__(self, value: str) -> None:
        if not isinstance(value, str) or not value:
            raise ValueError("Secret needs a non-empty text value")
        self._kind, self._name, self._value = "value", "", value

    @classmethod
    def env(cls, name: str) -> Secret:
        """The secret in the environment variable ``name``, read when it is used."""

        return cls._named("env", name, "the name of an environment variable")

    @classmethod
    def vault(cls, name: str) -> Secret:
        """The secret saved as ``name`` in CLIO's vault on this machine.

        The name is yours to choose. ``clio-agent setup <script.py>`` asks for a value once
        and saves it.
        """

        return cls._named("vault", name, "the name it is saved under")

    @classmethod
    def file(cls, path: str | os.PathLike[str]) -> Secret:
        """The text of the file at ``path``, without the space around it."""

        return cls._named("file", os.fspath(path), "the path of a file")

    @classmethod
    def _named(cls, kind: Literal["env", "vault", "file"], name: str, needs: str) -> Secret:
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Secret.{kind} needs {needs}")
        secret = cls.__new__(cls)
        secret._kind, secret._name, secret._value = kind, name.strip(), None
        return secret

    @property
    def variable(self) -> str:
        """The environment variable it names; empty for any other secret."""

        return self._name if self._kind == "env" else ""

    @property
    def saved_as(self) -> str:
        """The name it has in the vault; empty for any other secret."""

        return self._name if self._kind == "vault" else ""

    @property
    def available(self) -> bool:
        """Whether there is a value to read now."""

        try:
            return bool(self.reveal())
        except SecretUnavailable:
            return False

    def reveal(self) -> str:
        """The value itself.

        Raises:
            SecretUnavailable: What it names is not there, or is empty.
        """

        if self._value is not None:
            return self._value
        if self._kind == "vault":
            value = self._saved()
            missing = (
                f"No secret is saved as {self._name!r} on this machine, and {self!r} needs it. "
                "Save it once: clio-agent setup <your script>."
            )
        elif self._kind == "file":
            try:
                value = Path(self._name).expanduser().read_text(encoding="utf-8").strip()
                missing = f"The file {self._name} is empty, and {self!r} reads its secret there."
            except (OSError, UnicodeDecodeError) as exc:
                raise SecretUnavailable(
                    f"{self!r} cannot be read: {getattr(exc, 'strerror', None) or 'not text'}."
                ) from None
        else:
            value = os.environ.get(self._name, "")
            missing = (
                f"The environment variable {self._name} is not set, and {self!r} needs it. Set "
                f"{self._name} in this script's environment."
            )
        if not value:
            raise SecretUnavailable(missing)
        return value

    def _saved(self) -> str:
        from clio_agent.vault import (  # noqa: PLC0415 - only a saved secret needs it
            SecretStoreBlockedError,
            SecretVaultLockedError,
            get_vault,
        )

        try:
            return get_vault().secret(_VAULT_PREFIX + self._name) or ""
        except (SecretStoreBlockedError, SecretVaultLockedError) as exc:
            raise SecretUnavailable(f"{self!r} cannot be read: {exc}") from None

    def save(self, value: str) -> None:
        """Keep ``value`` in the vault, for a :meth:`vault` secret.

        Raises:
            TypeError: It is another kind of secret.
        """

        if self._kind != "vault":
            raise TypeError(f"{self!r} is not kept in the vault; only Secret.vault(name) is")
        from clio_agent.vault import get_vault  # noqa: PLC0415 - only a saved secret needs it

        get_vault().set_secret(_VAULT_PREFIX + self._name, value)

    def __repr__(self) -> str:
        return "Secret(***)" if self._kind == "value" else f"Secret.{self._kind}({self._name!r})"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        if self._value is None or other._value is None:
            return (self._kind, self._name) == (other._kind, other._name)
        return hmac.compare_digest(self._value.encode(), other._value.encode())

    def __hash__(self) -> int:
        # The name only: a hash of the value would let a log confirm a guess.
        return hash((Secret, self._kind, self._name))

    def __copy__(self) -> Secret:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> Secret:
        return self

    def __reduce__(self) -> NoReturn:
        raise TypeError("a Secret cannot be pickled: pass Secret.env(name) in the other process")


def reveal(value: str | Secret | None) -> str | None:
    """The text of a key given as text or as a :class:`Secret`."""

    return value.reveal() if isinstance(value, Secret) else value


__all__ = ["Secret", "SecretUnavailable", "reveal"]
