"""``Url``: an address, checked where the script writes it."""

from __future__ import annotations

from urllib.parse import urlsplit


class Url(str):
    """An ``http`` or ``https`` address, for a plugin's input: ``Url("http://ha.local:8123")``.

    It is text, so it can be used wherever a script needs the address itself.

    Raises:
        ValueError: It is not an address, or has a user name or password in it.
    """

    __slots__ = ()

    def __new__(cls, address: str) -> Url:
        text = address.strip()
        parts = urlsplit(text)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"Url takes an address such as http://host:8123; got {address!r}")
        if parts.username or parts.password:
            raise ValueError(
                "Url takes no user name or password: a plugin takes those as inputs of their own"
            )
        return super().__new__(cls, text)


__all__ = ["Url"]
