"""What a plugin's page may load, connect to and do: the headers of its two documents.

A page is untrusted code. It runs in a frame inside a frame:

* The **outer document** (:mod:`clio_agent.gact.views.frame_document`) is CLIO's. Its
  ``frame-src`` names the page's address and nothing else, so the page cannot carry data out
  by navigating itself, which no policy of the page's own can stop.
* The **page** gets :func:`page_headers`. Beyond what it makes itself,
  it loads from and connects to that address, the hosts its plugin declared and those the
  person approved for it, over TLS. A host is never a frame: that would show another site
  under the plugin's name.

Two headers carry that. The content policy decides every request. It says nothing of a peer
connection, or of a connection a browser opens ahead of a request it then blocks, and either
carries data out in what it sends or in the name it looks up. ``Connection-Allowlist`` closes
those in Chromium; the desktop app closes them in WebKitGTK by turning the features off. Which
engine keeps what in is :mod:`clio_agent.gact.views.containment`.

Both have an opaque origin: the ``sandbox`` directive applies however the document is opened,
so an address opened in a browser tab has no authority over CLIO's origin either.

A policy names the page's full address and never ``'self'``: in these documents ``'self'``
is the whole service, ``/v1`` included. The address has a path, and a browser ignores the
path of a source after a redirect, so the routes never redirect.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Sequence
from urllib.parse import quote

__all__ = [
    "VIEW_ROUTE",
    "frame_headers",
    "is_view_route",
    "page_address",
    "page_headers",
    "report_address",
    "service_address",
]

#: What a frame uses without a bearer token, which it cannot send: the two routes it loads,
#: and where the engine reports what it blocked. The opening in the path admits a request (:mod:`clio_agent.gact.auth`,
#: :mod:`clio_agent.gact.origin_guard`).
VIEW_ROUTE = re.compile(
    r"^(?:GET /v1/views/[A-Za-z0-9_-]{22,128}/(?:frame|page/.+)"
    r"|POST /v1/views/[A-Za-z0-9_-]{22,128}/report)$",
    re.DOTALL,
)

_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?$")

_COMMON = {
    # The address holds the opening: it is never told to anyone.
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    # A name looked up is data sent, and no content policy covers a lookup.
    "X-DNS-Prefetch-Control": "off",
    # A page turned off or replaced must not come back from a cache.
    "Cache-Control": "no-store",
}


def is_view_route(method: str, path: str) -> bool:
    """Whether a request is for a view's outer document or its files, or a report of it."""
    return VIEW_ROUTE.match(f"{method} {path}") is not None


def service_address(scheme: str, host: str) -> str | None:
    """This service as the browser addressed it, or ``None`` if a policy cannot name it.

    A content policy has no way to write an IPv6 address, so ``[::1]`` is refused rather
    than served with a policy that blocks the page's own files.

    Args:
        scheme: ``http`` or ``https``.
        host: The request's ``Host`` header.
    """
    if scheme not in {"http", "https"} or not _HOST.match(host):
        return None
    return f"{scheme}://{host}"


def page_address(service: str, opening: str) -> str:
    """The folder a view's files are served from, ending in ``/``."""
    return f"{service}/v1/views/{quote(opening, safe='')}/page/"


def report_address(service: str, opening: str) -> str:
    """Where the engine reports what it blocked in a view.

    Named with ``report-uri``, which every engine sends at once: a report by the newer
    ``report-to`` waits up to a minute, and Chromium drops the first when both are there.
    """
    return f"{service}/v1/views/{quote(opening, safe='')}/report"


def _allowlist(*patterns: str) -> str:
    """The ``Connection-Allowlist`` of URL patterns a document may connect to at all."""
    return f"({' '.join(json.dumps(pattern) for pattern in patterns)})"


def frame_headers(address: str, *, report: str, script: str, style: str) -> dict[str, str]:
    """The headers of the outer document.

    Args:
        address: The page's address, from :func:`page_address`.
        report: Where to report, from :func:`report_address`.
        script: The ``sha256-`` source of its one script.
        style: The ``sha256-`` source of its one style sheet.
    """
    policy = [
        "default-src 'none'",
        f"script-src '{script}'",
        f"style-src '{style}'",
        f"frame-src {address}",
        "base-uri 'none'",
        "form-action 'none'",
        "webrtc 'block'",
        "sandbox allow-scripts",
        f"report-uri {report}",
    ]
    return {
        **_COMMON,
        "Content-Security-Policy": "; ".join(policy),
        "Connection-Allowlist": _allowlist(f"{address}*", report),
    }


def page_headers(address: str, network: Sequence[str], *, report: str) -> dict[str, str]:
    """The headers of every file of a page.

    Code built from strings is allowed: it adds no reach to a document without an origin,
    and h5web and WebAssembly need it. Inline script is not: the browser reads speculation
    rules, which fetch other addresses, from inline script only.

    Args:
        address: The page's address, from :func:`page_address`.
        network: The hosts the plugin declared, and those the person approved for it, each
            with a port when it is not 443.
        report: Where to report, from :func:`report_address`.
    """
    hosts = [host for host in network if not _is_here(host.partition(":")[0])]
    secure = [f"https://{host}" for host in hosts]
    sockets = [f"wss://{host}" for host in hosts]
    policy = [
        "default-src 'none'",
        " ".join(["script-src", address, "blob: 'unsafe-eval' 'wasm-unsafe-eval'", *secure]),
        " ".join(["style-src", address, "blob: 'unsafe-inline'", *secure]),
        " ".join(["img-src", address, "blob: data:", *secure]),
        " ".join(["font-src", address, "blob: data:", *secure]),
        " ".join(["media-src", address, "blob: data:", *secure]),
        " ".join(["connect-src", address, "blob: data:", *secure, *sockets]),
        "worker-src blob:",
        "frame-src 'none'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        "webrtc 'block'",
        "sandbox allow-scripts",
        f"report-uri {report}",
    ]
    return {
        **_COMMON,
        "Content-Security-Policy": "; ".join(policy),
        "Connection-Allowlist": _allowlist(
            f"{address}*", report, *(f"{host}/*" for host in [*secure, *sockets])
        ),
        # A document without an origin loads its modules and WebAssembly across origins.
        "Access-Control-Allow-Origin": "*",
    }


def _is_here(host: str) -> bool:
    """Whether a declared host is this computer or a network address on its own link.

    The manifest and :data:`~clio_agent.gact.views.contract.NetworkHost` refuse these
    already; the policy is the last place that could let one through.
    """
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified or address.is_link_local
