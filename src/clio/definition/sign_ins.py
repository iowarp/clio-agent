"""``sign_ins``: the person's sign-ins that CLIO adds to requests of a plugin's code
(:class:`clio.SignIn`). The plugin's card shows each with its hosts."""

from __future__ import annotations

from typing import Any

from clio.definition import PLUGIN
from clio.definition._lists import at, merged, parts_of
from clio.sign_in import SignIn

ATTRIBUTES = {
    "sign_ins": "sign-ins CLIO adds to its requests, which its code never sees (`SignIn`)"
}
APPLIES_TO = PLUGIN
HOLDS = (SignIn,)


def _name(entry: SignIn) -> str:
    return entry.name


def check(owner: type, name: str, value: Any) -> None:
    """A list of ``SignIn``, each name once."""

    parts_of(owner, name, value, SignIn, "SignIn", _name)


def declare(owner: type, name: str) -> dict[str, Any]:
    """Each sign-in."""

    return {
        "parts": [
            {
                "kind": "sign_in",
                "name": entry.name,
                "title": entry.title.strip(),
                "description": entry.description.strip(),
                "connection": entry.connection.value if entry.connection is not None else None,
                "hosts": list(entry.hosts),
                "header": entry.header,
                "scheme": entry.scheme,
                **at(owner, entry._place),
            }
            for entry in merged(owner, name, _name)
        ]
    }
