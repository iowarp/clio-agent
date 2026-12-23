"""``Secret``: a key or token a script passes on without it ever being printed.

``Secret.env("NAME")`` names a variable of the script's environment, read when the value
is needed; ``Secret("value")`` wraps a value the script already has::

    Anthropic("claude-sonnet-5-5", api_key=Secret.env("TEAM_KEY"))
    Remote("https://clio.lab.example", token=Secret.env("CLIO_TOKEN"))

Neither ``repr`` nor ``str`` shows the value, and a secret cannot be pickled.
"""

from __future__ import annotations

import hmac
import os
from typing import Any, NoReturn

from clio_agent.client.errors import ClioSDKError


class SecretUnavailable(ClioSDKError):
    """A :class:`Secret` names an environment variable that is not set."""


class Secret:
    """A value that is never shown.

    Example:
        >>> Secret("sk-abc")
        Secret(***)
        >>> Secret.env("TEAM_KEY")
        Secret.env('TEAM_KEY')
    """

    __slots__ = ("_name", "_value")

    _name: str | None
    _value: str | None

    def __init__(self, value: str) -> None:
        if not isinstance(value, str) or not value:
            raise ValueError("Secret needs a non-empty text value")
        self._value = value
        self._name = None

    @classmethod
    def env(cls, name: str) -> Secret:
        """The secret in the environment variable ``name``, read when it is used."""

        if not isinstance(name, str) or not name.strip():
            raise ValueError("Secret.env needs the name of an environment variable")
        secret = cls.__new__(cls)
        secret._name = name.strip()
        secret._value = None
        return secret

    @property
    def variable(self) -> str:
        """The environment variable it names; empty for a value the script gave."""

        return self._name or ""

    def reveal(self) -> str:
        """The value itself.

        Raises:
            SecretUnavailable: The variable it names is not set, or is empty.
        """

        if self._value is not None:
            return self._value
        value = os.environ.get(self._name or "", "")
        if not value:
            raise SecretUnavailable(
                f"The environment variable {self._name} is not set, and Secret.env"
                f"({self._name!r}) needs it. Set {self._name} in this script's environment."
            )
        return value

    def __repr__(self) -> str:
        return f"Secret.env({self._name!r})" if self._name is not None else "Secret(***)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        if self._value is None or other._value is None:
            return self._value is other._value and self._name == other._name
        return hmac.compare_digest(self._value.encode(), other._value.encode())

    def __hash__(self) -> int:
        # The name only: a hash of the value would let a log confirm a guess.
        return hash((Secret, self._name))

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
