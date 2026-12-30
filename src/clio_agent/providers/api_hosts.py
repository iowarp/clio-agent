"""The hosts of a provider's own API: the only ones a key or sign-in to it may be sent to.

They are read from where CLIO has them already: the address of each model provider
(:mod:`clio_agent.providers.catalog`) and the addresses a saved sign-in is tried at
(:mod:`clio_agent.vault.probe`).
"""

from __future__ import annotations

from functools import cache
from urllib.parse import urlsplit

#: Connections whose endpoints are the person's own, so no list of them exists.
_ENDPOINTS_OF_THE_PERSON = frozenset({"ndp"})


@cache
def provider_api_hosts(connection: str) -> frozenset[str] | None:
    """The hosts of the service a connection signs in to.

    Args:
        connection: Its id in the vault's catalog, or an alias.

    Returns:
        The hosts; ``None`` for a connection whose endpoints the person defines.

    Raises:
        LookupError: CLIO knows no host of the provider.
    """

    from clio_agent.providers.catalog import PROVIDERS  # noqa: PLC0415
    from clio_agent.vault.catalog import default_catalog  # noqa: PLC0415
    from clio_agent.vault.probe import SIGN_IN_URLS  # noqa: PLC0415

    known = default_catalog()
    name = known.canonical_id(connection)
    if name in _ENDPOINTS_OF_THE_PERSON:
        return None
    # The two catalogs name some providers differently; the variable of the key is the same.
    keys = {variable for kind in known.require(name).kinds for variable in kind.env_names}
    urls = [
        *SIGN_IN_URLS.get(name, ()),
        *(row.api_base for row in PROVIDERS if row.id == name or row.api_key_env in keys),
    ]
    hosts = frozenset(host for url in urls if (host := urlsplit(url).hostname))
    if not hosts:
        raise LookupError(f"CLIO knows no host of {connection}")
    return hosts


__all__ = ["provider_api_hosts"]
