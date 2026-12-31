"""The one GitHub link: CLIO's GitHub sign-in and what each consumer may do with it.

The person links GitHub once (the CLIO GitHub App device flow, started from Settings >
Sources or from the GitHub Copilot model row). The grant is kept once, in the shared
account vault (:class:`~clio_agent.gact.storage.auth.StorageAuth`). Every consumer asks
this module for it instead of keeping a sign-in of its own:

* ``copilot``  -- the GitHub Copilot model provider;
* ``sources``  -- GitHub data sources and their internal ``gh`` reads;
* ``agent_gh`` -- ``gh`` and Git in the agent's shell and kernels. They never get the token: CLIO
  adds it outside the fence (:mod:`clio_agent.runtime.github_forward`), from the account
  :func:`sync_agent_gh` keeps current.

A consumer gets the token, or a :class:`GitHubLinkStatus` whose typed ``reason`` and plain
``message`` say why not, which extra access is missing and how to link again. The reasons
reach the API on the GitHub row of ``GET /v1/storage/providers`` (``github_link``).

What a link may access is read from what GitHub returned, never guessed: the token's
documented prefix names its kind, and an OAuth grant's ``scope`` is recorded at sign-in.
A GitHub App user token (``ghu_``, CLIO's own app) carries no OAuth scopes; it reaches the
repositories the CLIO GitHub App is installed on, within the app's permissions.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, replace
from typing import Any

from clio_agent.gact.storage.accounts import owned_by, usable
from clio_agent.gact.storage.auth import StorageAuth, application
from clio_agent.gact.storage.github_oauth import account_url

logger = logging.getLogger(__name__)

PROVIDER = "github"
COPILOT = "copilot"
SOURCES = "sources"
AGENT_GH = "agent_gh"
CONSUMERS = (COPILOT, SOURCES, AGENT_GH)

NOT_LINKED = "github_not_linked"
LINK_EXPIRED = "github_link_expired"
APP_CHANGED = "github_app_changed"
ACCESS_MISSING = "github_access_missing"
ACCESS_UNRECORDED = "github_access_unrecorded"
#: ``GH_TOKEN``/``GITHUB_TOKEN`` in CLIO's environment, used in place of the link.
HOST_TOKEN = "github_cli_host_token"

#: The existing step that links GitHub (one device-flow sign-in for every consumer).
LINK_STEP = {"method": "POST", "path": "/v1/storage/accounts/github/auth/start"}

#: GitHub's documented token prefixes.
TOKEN_KINDS = {
    "ghu_": "github_app_user",
    "gho_": "oauth_app",
    "github_pat_": "fine_grained_pat",
    "ghp_": "classic_pat",
}
#: Kinds whose access is a list of OAuth scopes GitHub returned with the grant.
SCOPED_KINDS = {"oauth_app", "classic_pat"}
#: OAuth scopes a consumer needs: ``repo`` reaches private repositories; gh's own
#: documented minimum for its account adds ``read:org``.
REQUIRED_SCOPES: dict[str, tuple[str, ...]] = {
    COPILOT: (),
    SOURCES: ("repo",),
    AGENT_GH: ("repo", "read:org"),
}
#: Scopes GitHub documents as including another.
_IMPLIED_BY = {"read:org": ("write:org", "admin:org")}
_PURPOSE = {
    COPILOT: "GitHub Copilot models",
    SOURCES: "GitHub data sources",
    AGENT_GH: "the agent's GitHub CLI (gh)",
}
#: Why the last :func:`sync_agent_gh` could not use a usable link, until one succeeds.
_agent_gh_failure: GitHubLinkStatus | None = None


def token_kind(token: str) -> str:
    """The kind of a GitHub token from its documented prefix, ``unknown`` otherwise."""

    return next(
        (kind for prefix, kind in TOKEN_KINDS.items() if token.startswith(prefix)), "unknown"
    )


def missing_scopes(granted: str, consumer: str) -> list[str]:
    """The scopes ``consumer`` needs that the space-or-comma separated ``granted`` lacks."""

    have = {scope.strip() for scope in granted.replace(",", " ").split() if scope.strip()}
    return [
        scope
        for scope in REQUIRED_SCOPES[consumer]
        if scope not in have and not have.intersection(_IMPLIED_BY.get(scope, ()))
    ]


@dataclass(frozen=True)
class GitHubLinkStatus:
    """One consumer's view of the GitHub link; never holds credential material."""

    consumer: str
    usable: bool
    reason: str = ""
    message: str = ""
    token_kind: str = ""
    missing_access: tuple[str, ...] = ()
    #: What a usable link reaches, when GitHub limits it beyond the consumer's needs.
    access_limit: str = ""

    def wire(self) -> dict[str, Any]:
        """The API shape (``github_link.consumers[<consumer>]``)."""

        return {
            "usable": self.usable,
            "reason": self.reason or None,
            "message": self.message,
            "token_kind": self.token_kind or None,
            "missing_access": list(self.missing_access),
            "access_limit": self.access_limit or None,
            "link_step": None if self.usable else LINK_STEP,
        }


class GitHubLinkUnavailable(PermissionError):
    """A consumer asked for the GitHub link and cannot use it; ``status`` says why."""

    def __init__(self, status: GitHubLinkStatus) -> None:
        super().__init__(status.message)
        self.status = status
        self.reason = status.reason


class GitHubLink:
    """The person's GitHub link on this CLIO, for every consumer."""

    def __init__(self, auth: StorageAuth, principal: str, clio_id: str) -> None:
        self.auth = auth
        self.principal = principal
        self.clio_id = clio_id

    @classmethod
    def of(cls, service: Any) -> GitHubLink:
        """The link of a :class:`~clio_agent.gact.storage.service.StorageService`."""

        return cls(service.auth, service.principal, service.store.clio_id)

    def _account(self) -> dict[str, Any] | None:
        """The account the vault would use (newest usable), else the newest one saved."""

        with self.auth._lock:
            owned = [
                dict(entry)
                for entry in self.auth._entries().values()
                if entry.get("kind") == "account"
                and owned_by(entry, self.principal, self.clio_id, "local", PROVIDER)
            ]

        def saved_at(entry: dict[str, Any]) -> float:
            value = entry.get("saved_at", 0)
            return float(value) if isinstance(value, (int, float)) else 0.0

        return max([e for e in owned if usable(e)] or owned, key=saved_at, default=None)

    def _blocked(self, consumer: str, reason: str, message: str, **fields: Any) -> GitHubLinkStatus:
        return GitHubLinkStatus(consumer, False, reason, message, **fields)

    def _link_status(self, consumer: str) -> GitHubLinkStatus:
        purpose = _PURPOSE[consumer]
        entry = self._account()
        if entry is None:
            vault = self.auth.vault()
            if vault.identity.role == "site":
                from clio_schemas.vault import (  # noqa: PLC0415
                    CredentialExpired,
                    CredentialMissing,
                    VaultError,
                )

                try:
                    vault.get(PROVIDER)
                except CredentialExpired as exc:
                    return self._blocked(
                        consumer,
                        LINK_EXPIRED,
                        str(exc),
                        token_kind="delegated",
                    )
                except (CredentialMissing, VaultError) as exc:
                    return self._blocked(
                        consumer,
                        NOT_LINKED,
                        str(exc),
                        token_kind="delegated",
                    )
                return GitHubLinkStatus(consumer, True, token_kind="delegated")
            if vault.posture().locked and vault.list(provider=PROVIDER):
                return self._blocked(
                    consumer,
                    "vault_locked",
                    "The encrypted credential vault is locked. "
                    f"Unlock it in Security settings to use GitHub for {purpose}.",
                )
            return self._blocked(
                consumer,
                NOT_LINKED,
                f"GitHub is not linked in CLIO. Link GitHub once to use it for {purpose}.",
            )
        tokens = entry.get("tokens")
        tokens = tokens if isinstance(tokens, dict) else {}
        kind = token_kind(str(tokens.get("access_token") or ""))
        if not usable(entry):
            return self._blocked(
                consumer,
                LINK_EXPIRED,
                "CLIO's GitHub link expired or GitHub refused it. Link GitHub again.",
                token_kind=kind,
            )
        if (
            not tokens.get("non_expiring")
            and float(tokens.get("expires_at", 0)) <= time.time()
            and tokens.get("client_id") != application(PROVIDER).client_id
        ):
            return self._blocked(
                consumer,
                APP_CHANGED,
                "CLIO's GitHub app changed since GitHub was linked. Link GitHub again.",
                token_kind=kind,
            )
        if kind in SCOPED_KINDS and REQUIRED_SCOPES[consumer]:
            if "scope" not in tokens:
                return self._blocked(
                    consumer,
                    ACCESS_UNRECORDED,
                    "CLIO did not record which access GitHub granted this link. "
                    f"Link GitHub again to use it for {purpose}.",
                    token_kind=kind,
                )
            if missing := missing_scopes(str(tokens["scope"]), consumer):
                names = ", ".join(f"'{scope}'" for scope in missing)
                return self._blocked(
                    consumer,
                    ACCESS_MISSING,
                    f"CLIO's GitHub link lacks the {names} access {purpose} need. "
                    "Link GitHub again and grant it.",
                    token_kind=kind,
                    missing_access=tuple(missing),
                )
        elif kind != "github_app_user" and consumer == AGENT_GH:
            return self._blocked(
                consumer,
                ACCESS_UNRECORDED,
                "CLIO cannot tell what this GitHub link may access, so it does not give it to "
                f"{purpose}. Link GitHub again with CLIO's GitHub app.",
                token_kind=kind,
            )
        limit = (
            "Only repositories the CLIO GitHub App is installed on, within its permissions. "
            f"Add repositories at {account_url()}."
            if kind == "github_app_user" and consumer != COPILOT
            else ""
        )
        return GitHubLinkStatus(consumer, True, token_kind=kind, access_limit=limit)

    def status(self, consumer: str) -> GitHubLinkStatus:
        """Whether ``consumer`` can use the link, and if not, the typed reason."""

        status = self._link_status(consumer)
        if consumer == AGENT_GH and status.usable and _agent_gh_failure is not None:
            return _agent_gh_failure
        if consumer == AGENT_GH and status.usable:
            from clio_agent.runtime import github_cli_account, github_forward  # noqa: PLC0415

            names = github_cli_account.TOKEN_VARIABLES
            variable = next((name for name in names if os.environ.get(name)), "")
            if variable:
                return replace(
                    status,
                    usable=False,
                    reason=HOST_TOKEN,
                    message=f"{variable} is set in CLIO's environment, so the agent's gh uses "
                    f"that token instead of CLIO's GitHub link. Unset {variable} and restart "
                    "CLIO to use the link.",
                )
            if (problem := github_forward.last_problem()) is not None:
                return replace(status, usable=False, reason=problem.reason, message=problem.message)
        return status

    def credential(self, consumer: str, *, refresh_within: float = 60.0) -> tuple[str, int]:
        """``(token, seconds left)`` for ``consumer``; :class:`GitHubLinkUnavailable` if not."""

        from clio_schemas.vault import VaultError  # noqa: PLC0415

        status = self._link_status(consumer)
        if not status.usable:
            raise GitHubLinkUnavailable(status)
        try:
            return self.auth.account_token(
                self.principal, self.clio_id, PROVIDER, refresh_within=refresh_within
            )
        except VaultError as exc:
            blocked = self._blocked(
                consumer,
                getattr(exc, "code", LINK_EXPIRED),
                str(exc),
                token_kind=status.token_kind,
            )
            raise GitHubLinkUnavailable(blocked) from exc
        except PermissionError as exc:
            after = self._link_status(consumer)
            if after.usable:
                after = self._blocked(consumer, LINK_EXPIRED, str(exc), token_kind=after.token_kind)
            raise GitHubLinkUnavailable(after) from exc

    def denied_message(self) -> str:
        """What to tell the person when GitHub denies a linked repository read."""

        status = self.status(SOURCES)
        if not status.usable:
            return status.message
        if status.token_kind == "github_app_user":
            return (
                "GitHub could not access this repository or folder. Check the address, and "
                f"allow this repository for the CLIO GitHub App at {account_url()}."
            )
        return "GitHub could not access this repository or folder. Check the address."

    def wire(self) -> dict[str, Any]:
        """The ``github_link`` field of the GitHub row in ``GET /v1/storage/providers``."""

        consumers = {consumer: self.status(consumer).wire() for consumer in CONSUMERS}
        vault = self.auth.vault()
        site_linked = vault.identity.role == "site" and bool(vault.list(provider=PROVIDER))
        return {
            "linked": self._account() is not None or site_linked,
            "consumers": consumers,
            "link_step": LINK_STEP,
            "account_url": account_url(),
        }


def sync_agent_gh(link: GitHubLink, *, refresh_within: float) -> GitHubLinkStatus:
    """Keep the account CLIO uses for the agent's gh and Git equal to the link, or drop it.

    It is held only while the link is usable for ``agent_gh``; the access token is refreshed
    when it expires within ``refresh_within`` seconds. A host ``GH_TOKEN`` is used in its
    place, and :meth:`GitHubLink.status` reports that.
    """

    global _agent_gh_failure
    from clio_agent.runtime import github_cli_account  # noqa: PLC0415

    _agent_gh_failure = None
    status = link._link_status(AGENT_GH)
    if status.usable:
        try:
            token, _ = link.credential(AGENT_GH, refresh_within=refresh_within)
            user = link.auth.account_name(link.principal, link.clio_id, PROVIDER)
            # Only the token is needed; a profile label that is not a GitHub login is left out.
            user = user if github_cli_account.valid_login(user) else ""
            changed = github_cli_account.hold_account(token, user)
        except GitHubLinkUnavailable as exc:
            status = exc.status
        except ValueError as exc:  # GitHub refused the refresh, or an unexpected token format
            status = replace(status, usable=False, reason=LINK_EXPIRED, message=str(exc))
            _agent_gh_failure = status
            logger.warning("agent gh account not held reason=%s detail=%s", status.reason, exc)
        else:
            if changed:
                logger.info("agent gh account held reason=github_linked")
            return status
    if github_cli_account.drop_account():
        logger.info("agent gh account dropped reason=%s", status.reason)
    return status


__all__ = [
    "ACCESS_MISSING",
    "ACCESS_UNRECORDED",
    "AGENT_GH",
    "APP_CHANGED",
    "CONSUMERS",
    "COPILOT",
    "HOST_TOKEN",
    "LINK_EXPIRED",
    "LINK_STEP",
    "NOT_LINKED",
    "SOURCES",
    "GitHubLink",
    "GitHubLinkStatus",
    "GitHubLinkUnavailable",
    "missing_scopes",
    "sync_agent_gh",
    "token_kind",
]
