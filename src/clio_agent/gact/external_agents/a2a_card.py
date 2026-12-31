"""An agent's A2A card: read, checked, and said again as plain data.

The card is what an agent says of itself. :func:`read` fetches it with the protocol's own
SDK (:class:`a2a.client.A2ACardResolver`), which also reads a card of protocol 0.3, and
:class:`ReadCard` says whether CLIO can call that agent and why not. Every text in it is
another party's: it is cut to a length, and only ever passed on as data.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
from a2a.client import A2ACardResolver
from a2a.client.errors import AgentCardResolutionError
from a2a.types.a2a_pb2 import AgentCard, AgentInterface, AgentSkill, SecurityScheme
from a2a.utils.constants import (
    AGENT_CARD_WELL_KNOWN_PATH,
    PROTOCOL_VERSION_CURRENT,
    TransportProtocol,
)
from packaging.version import InvalidVersion, Version

from clio.external import LOOPBACK
from clio_agent.gact.external_agents.types import A2A_SETTINGS_EXTENSION_URI, ExternalAgentError
from clio_agent.runtime.certificates import tls_context

#: The bindings CLIO speaks. gRPC needs a package CLIO does not carry.
BINDINGS = (TransportProtocol.JSONRPC.value, TransportProtocol.HTTP_JSON.value)
#: The extensions of the protocol CLIO knows.
EXTENSIONS = frozenset({A2A_SETTINGS_EXTENSION_URI})

#: Where a card is, by protocol 1.0, and by the first versions of 0.x.
_CARD_PATHS = (AGENT_CARD_WELL_KNOWN_PATH, "/.well-known/agent.json")
_CARD_TIMEOUT_S = 15.0

_NAME, _DESCRIPTION, _SKILL_DESCRIPTION, _EXAMPLE, _WORD = 200, 4_000, 2_000, 500, 200
_SKILLS, _EXAMPLES, _WORDS = 50, 10, 20
_ADDRESS = 2_000
#: The most an agent that may delegate to a peer is told of it.
_DELEGATION_TEXT = 8_000
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

_SCHEMES = {
    "api_key_security_scheme": "api_key",
    "oauth2_security_scheme": "oauth2",
    "open_id_connect_security_scheme": "openid",
    "mtls_security_scheme": "mtls",
}
#: Schemes whose credential is an access token, sent as a bearer token.
_TOKEN_SCHEMES = frozenset({"oauth2", "openid"})


def _text(value: str, limit: int) -> str:
    return _CONTROL.sub("", value).strip()[:limit]


def _words(values: Iterable[str]) -> list[str]:
    return [word for value in list(values)[:_WORDS] if (word := _text(value, _WORD))]


def _skill(skill: AgentSkill) -> dict[str, Any]:
    skill_id = skill.id or skill.name
    return {
        "id": _text(skill_id, _NAME),
        "name": _text(skill.name or skill_id, _NAME),
        "description": _text(skill.description, _SKILL_DESCRIPTION),
        "tags": _words(skill.tags),
        "examples": [
            text for item in skill.examples[:_EXAMPLES] if (text := _text(item, _EXAMPLE))
        ],
        "input_modes": _words(skill.input_modes),
        "output_modes": _words(skill.output_modes),
    }


def _scheme(scheme: SecurityScheme) -> str:
    kind = scheme.WhichOneof("scheme") or ""
    if kind == "http_auth_security_scheme":
        return _text(scheme.http_auth_security_scheme.scheme, _WORD).lower() or "http"
    return _SCHEMES.get(kind, "unknown")


def _version(interface: AgentInterface) -> tuple[int, int] | None:
    """The protocol version of an interface; one that says none speaks the current one."""

    try:
        parsed = Version(interface.protocol_version or PROTOCOL_VERSION_CURRENT)
    except InvalidVersion:
        return None
    return parsed.major, parsed.minor


def _same_server(url: str, card_url: str) -> bool:
    """Whether an interface is on the server its card came from.

    CLIO sends the peer's token there, so a card cannot name another server.
    """

    try:
        endpoint, origin = httpx.URL(url), httpx.URL(card_url)
    except httpx.InvalidURL:
        return False
    hosts = {endpoint.host, origin.host}
    return (
        (endpoint.scheme, endpoint.port) == (origin.scheme, origin.port)
        and (len(hosts) == 1 or hosts <= LOOPBACK)
        and not (endpoint.userinfo or endpoint.query or endpoint.fragment)
    )


@dataclass(frozen=True)
class ReadCard:
    """A card CLIO read, and what CLIO makes of it."""

    card: AgentCard
    #: Where it was found.
    url: str
    #: Whether CLIO sends this agent a token.
    token_given: bool = False

    def _unusable(self, interface: AgentInterface) -> str:
        """Why CLIO cannot call ``interface``, as a code, or ``""``."""

        if interface.protocol_binding not in BINDINGS:
            return "a2a_binding_unsupported"
        version = _version(interface)
        if version is None or not (version[0] == 1 or (0, 3) <= version < (1, 0)):
            return "a2a_version_unsupported"
        if not _same_server(interface.url, self.url):
            return "a2a_invalid_endpoint"
        return ""

    @property
    def interface(self) -> AgentInterface | None:
        """The interface CLIO calls: of the first binding the card offers that CLIO speaks,
        the one with the highest version. ``None`` when CLIO can call none."""

        usable = [item for item in self.card.supported_interfaces if not self._unusable(item)]
        same = [item for item in usable if item.protocol_binding == usable[0].protocol_binding]
        return max(same, key=lambda item: _version(item) or (0, 0), default=None)

    def callable_card(self) -> AgentCard:
        """The card with only the interface CLIO calls, for the SDK's client to be made from."""

        only = AgentCard()
        only.CopyFrom(self.card)
        del only.supported_interfaces[:]
        if (interface := self.interface) is not None:
            only.supported_interfaces.append(interface)
        return only

    def supports(self, extension: str) -> bool:
        """Whether the card lists the protocol extension ``extension``."""

        return any(item.uri == extension for item in self.card.capabilities.extensions)

    @property
    def problems(self) -> list[dict[str, str]]:
        """Why CLIO cannot call this agent, and what to do about each reason."""

        found: list[tuple[str, str]] = []
        if self.interface is None:
            found.append(self._no_interface())
        unknown = [
            _text(item.uri, _WORD)
            for item in self.card.capabilities.extensions
            if item.required and item.uri not in EXTENSIONS
        ]
        if unknown:
            message = f"The agent requires protocol extensions CLIO lacks: {', '.join(unknown)}"
            found.append(("a2a_extension_required", message))
        auth = self.auth
        if auth["required"] and not auth["supported"]:
            named = ", ".join(auth["schemes"]) or "a scheme its card does not describe"
            hint = (
                "Sign in to it elsewhere, and give the access token here as its token"
                if _TOKEN_SCHEMES & set(auth["schemes"])
                else "CLIO can send a bearer token only"
            )
            found.append(("a2a_auth_unsupported", f"The agent wants {named}. {hint}"))
        elif auth["required"] and not self.token_given:
            found.append(("a2a_token_required", "The agent wants a bearer token. Give its token"))
        return [{"code": code, "message": message} for code, message in found]

    def _no_interface(self) -> tuple[str, str]:
        interfaces = self.card.supported_interfaces
        codes = {self._unusable(item) for item in interfaces}
        offers = ", ".join(
            f"{_text(item.protocol_binding, _WORD)} {_text(item.protocol_version, _WORD)}".strip()
            or "an unnamed binding"
            for item in interfaces[:_WORDS]
        )
        if "a2a_invalid_endpoint" in codes:
            return (
                "a2a_invalid_endpoint",
                "The card names an address on another server than the one it came from, and CLIO "
                "calls an agent only there. Ask the agent's operator to publish the card where "
                "the agent answers",
            )
        if "a2a_version_unsupported" in codes:
            speaks, code = "A2A 1.x and 0.3", "a2a_version_unsupported"
        else:
            speaks, code = f"the bindings {' and '.join(BINDINGS)}", "a2a_binding_unsupported"
        return code, (
            f"CLIO speaks {speaks}, and the card offers {offers}. Ask the agent's operator to "
            "serve one that CLIO speaks"
        )

    @property
    def auth(self) -> dict[str, Any]:
        """What the agent needs to be called, and whether CLIO can give it."""

        schemes = {key: _scheme(value) for key, value in self.card.security_schemes.items()}
        accepted = {"bearer"} | (_TOKEN_SCHEMES if self.token_given else set())
        # One requirement is enough, and all the schemes of a requirement are needed together.
        needs = [
            {schemes.get(key, "unknown") for key in requirement.schemes}
            for requirement in self.card.security_requirements
        ]
        required = bool(needs) and all(needs)
        return {
            "required": required,
            "schemes": sorted(set(schemes.values())),
            "supported": not required or any(need <= accepted for need in needs),
            "token_given": self.token_given,
        }

    def _said(self) -> dict[str, Any]:
        """What the agent says of itself, cut to length."""

        card = self.card
        provider = {
            "organization": _text(card.provider.organization, _NAME),
            "url": _text(card.provider.url, _ADDRESS),
        }
        return {
            "name": _text(card.name, _NAME),
            "description": _text(card.description, _DESCRIPTION),
            "version": _text(card.version, _NAME),
            "provider": provider if any(provider.values()) else None,
            "skills": [_skill(item) for item in card.skills[:_SKILLS] if item.id or item.name],
        }

    @staticmethod
    def _address(interface: AgentInterface) -> dict[str, Any]:
        return {
            "binding": _text(interface.protocol_binding, _WORD),
            "version": _text(interface.protocol_version or PROTOCOL_VERSION_CURRENT, _WORD),
            "url": _text(interface.url, _ADDRESS),
        }

    def _protocol(self) -> dict[str, Any] | None:
        return None if (found := self.interface) is None else self._address(found)

    def to_dict(self) -> dict[str, Any]:
        """The card as ``POST /v1/external-agents/card`` answers it."""

        card, problems = self.card, self.problems
        return {
            "card_url": self.url,
            **self._said(),
            "documentation_url": _text(card.documentation_url, _ADDRESS) or None,
            "icon_url": _text(card.icon_url, _ADDRESS) or None,
            "protocol": self._protocol(),
            "interfaces": [
                {**self._address(item), "usable": not self._unusable(item)}
                for item in card.supported_interfaces[:_WORDS]
            ],
            "capabilities": {
                "streaming": card.capabilities.streaming,
                "push_notifications": card.capabilities.push_notifications,
                "extended_card": card.capabilities.extended_agent_card,
            },
            "input_modes": _words(card.default_input_modes),
            "output_modes": _words(card.default_output_modes),
            "auth": self.auth,
            "signed": bool(card.signatures),
            "usable": not problems,
            "problems": problems,
        }

    def summary(self) -> dict[str, Any]:
        """What the settings of a conversation and the list of peers show of a live agent."""

        capabilities = self.card.capabilities
        protocol = self._protocol()
        return {
            **self._said(),
            "url": protocol["url"] if protocol else "",
            "protocol": protocol,
            "capabilities": {
                "streaming": capabilities.streaming,
                "pushNotifications": capabilities.push_notifications,
                "extensions": [
                    {
                        "uri": _text(item.uri, _WORD),
                        "description": _text(item.description, _DESCRIPTION),
                        "required": item.required,
                    }
                    for item in capabilities.extensions[:_WORDS]
                ],
            },
        }

    def snapshot(self) -> dict[str, Any]:
        """What a person's peer keeps of the card."""

        return {**self._said(), "fetched_at": datetime.now(timezone.utc).isoformat()}


async def read(
    address: str, headers: Mapping[str, str] | None = None, *, timeout: float = _CARD_TIMEOUT_S
) -> ReadCard:
    """Read the card at ``address``, or of the server there.

    Args:
        address: The card's address (``.json``), or the server's, which has the card at a
            well-known path.
        headers: Sent with the request, such as the agent's token. A redirect is not followed,
            so they reach no other server.
        timeout: Seconds for each request.

    Raises:
        ExternalAgentError: ``a2a_card_unavailable``, ``a2a_card_invalid`` or
            ``a2a_token_refused``; ``details.field`` names the form field it is about.
    """

    base = address.strip().rstrip("/")
    sent = dict(headers or {})
    token_given = any(key.lower() == "authorization" for key in sent)
    paths = ("/",) if base.endswith(".json") else _CARD_PATHS
    failures: list[ExternalAgentError] = []
    async with httpx.AsyncClient(headers=sent, timeout=timeout, verify=tls_context()) as client:
        resolver = A2ACardResolver(client, base)
        for path in paths:
            url = base if path == "/" else base + path
            try:
                card = await resolver.get_agent_card(relative_card_path=path)
            except (AgentCardResolutionError, httpx.InvalidURL) as exc:
                failures.append(_failure(exc, url, token_given=token_given))
                continue
            if card.name.strip() and card.supported_interfaces:
                return ReadCard(card, url, token_given)
            failures.append(_not_a_card(url, "it has no name, or no address to call it at"))
    order = ("a2a_token_refused", "a2a_card_invalid", "a2a_card_unavailable")
    raise min(failures, key=lambda failure: order.index(failure.reason))


def _not_a_card(url: str, why: str) -> ExternalAgentError:
    return ExternalAgentError(
        f"What answered at {url} is not an agent card: {why}",
        reason="a2a_card_invalid",
        field="card",
        url=url,
    )


def _failure(
    exc: AgentCardResolutionError | httpx.InvalidURL, url: str, *, token_given: bool
) -> ExternalAgentError:
    status = getattr(exc, "status_code", None)
    if status in (401, 403):
        why = "refused its token" if token_given else "gives its card only with a token"
        return ExternalAgentError(
            f"The agent at {url} {why} (HTTP {status})",
            reason="a2a_token_refused",
            field="token",
            url=url,
        )
    cause = exc.__cause__
    if status is None and cause is not None and not isinstance(cause, httpx.HTTPError):
        return _not_a_card(url, _text(str(cause), _WORD))
    why = f"HTTP {status}" if status is not None else _text(str(cause or exc), _WORD)
    if status is not None and 300 <= status < 400:
        why += ", a redirect, which CLIO does not follow: give the address it leads to"
    return ExternalAgentError(
        f"Could not fetch an agent card from {url}: {why or 'no answer'}",
        reason="a2a_card_unavailable",
        field="card",
        url=url,
    )


def read_now(address: str, headers: Mapping[str, str] | None = None) -> ReadCard:
    """:func:`read` for a thread that runs no event loop."""

    return asyncio.run(read(address, headers))


__all__ = ["BINDINGS", "ReadCard", "read", "read_now"]
