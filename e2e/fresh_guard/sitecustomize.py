"""Proof-only guard: forbid remote DNS and TCP connections from the Python service."""

import ipaddress
import socket
import sys


def local(event, args):
    if event not in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname"}:
        return
    address = args[1] if event == "socket.connect" else args[0]
    host = address[0] if isinstance(address, tuple) else address
    if host in (None, "", "localhost", "0.0.0.0", "::", socket.gethostname()):
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise OSError("Offline hosted proof: nonlocal address refused")


sys.addaudithook(local)
