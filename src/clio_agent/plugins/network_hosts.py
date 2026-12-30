"""The hosts a plugin may reach: how one is written, and where it is.

An entry of a plugin's ``network``, and a host the person approved for it, is an exact host
name or an IPv4 address in lowercase, with ``:port`` when the port is not a usual one. It may
be another computer on the internet, one on the person's own network, or this computer: the
person's trust covers all three, so the card says which it is (:func:`place_of`).

An entry on the internet is reached over TLS only. One that is nearer is reached with or
without, because a service there seldom has a certificate.
"""

from __future__ import annotations

import ipaddress
import re
from enum import StrEnum

__all__ = ["HostPlace", "check_host", "place_of", "split_host"]

_NAME = re.compile(
    r"(?=.{1,253}$)[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*"
)
#: Endings that only a network of one's own gives out.
_LOCAL_ENDINGS = (".local", ".lan", ".internal", ".home.arpa")


class HostPlace(StrEnum):
    """Where a host is, seen from what connects to it."""

    internet = "internet"
    #: The person's own network: a private or link-local address, or a name only it knows.
    local_network = "local_network"
    #: ``localhost`` and the addresses that stay on the machine. For a page that is the
    #: computer CLIO is shown on; for the plugin's worker, the one the agent runs on.
    this_computer = "this_computer"


def split_host(entry: str) -> tuple[str, int | None]:
    """The host of an entry, and its port when it states one."""
    host, colon, port = entry.partition(":")
    return host, int(port) if colon else None


def place_of(entry: str) -> HostPlace:
    """Where the host of an entry is, by its name or address alone. Nothing is looked up.

    An MCP server's address may also be IPv6, which no entry is.
    """
    host = entry if entry.count(":") > 1 else entry.partition(":")[0]
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if host == "localhost" or host.endswith(".localhost"):
            return HostPlace.this_computer
        near = "." not in host or host.endswith(_LOCAL_ENDINGS)
        return HostPlace.local_network if near else HostPlace.internet
    if address.is_loopback or address.is_unspecified:
        return HostPlace.this_computer
    return HostPlace.internet if address.is_global else HostPlace.local_network


def check_host(entry: str) -> str:
    """``entry`` as it is kept.

    Raises:
        ValueError: It is no exact host; the message says what it is instead.
    """
    if entry.startswith("[") or entry.count(":") > 1:
        raise ValueError("is an IPv6 address; write a host name, localhost or 127.0.0.1")
    host, colon, port = entry.partition(":")
    if "/" in entry or not _NAME.fullmatch(host):
        raise ValueError("is not a host name")
    if host.rsplit(".", 1)[-1].isdigit():  # an address, in the one spelling allowed
        try:
            address = ipaddress.IPv4Address(host)
        except ValueError:
            raise ValueError("is not a host name") from None
        if address.is_unspecified or address.is_multicast or address == _BROADCAST:
            raise ValueError("is not the address of one computer")
    if colon:
        if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
            raise ValueError("does not have a port from 1 to 65535")
        usual = {443} if place_of(host) is HostPlace.internet else {80, 443}
        if int(port) in usual:
            raise ValueError(f"has a usual port; leave out :{port}")
    return entry


_BROADCAST = ipaddress.IPv4Address("255.255.255.255")
