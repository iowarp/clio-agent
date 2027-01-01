"""The GitHub accounts of the agent's ``gh`` and Git, which stay in this process.

``gh`` and Git in the agent's shell and kernels work with an account they never have: they
send a placeholder, or no sign-in at all, and :mod:`.github_forward` adds the token outside
the fence. This module says which accounts there are and holds the token of each:

* ``GH_TOKEN`` or ``GITHUB_TOKEN`` of CLIO's own environment, which ``gh`` prefers over any
  account. :mod:`.command_environment` keeps both variables out of what a command sees;
* the GitHub link of CLIO (:func:`hold_account`, kept current by the grant sync). It is kept in
  memory: earlier releases wrote it to a ``hosts.yml``, which every command could read;
* the person's own ``gh`` sign-in, for the hosts the two above leave out. Its folder is a stored
  secret (:func:`.read_rules.secret_roots`), so no file tool and no fenced child reads it.

A site's CLIO (``CLIO_VAULT_DIR``) uses the vault it was given and never the last one.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HOST = "github.com"
#: gh's configuration schema version: "1" means gh's multi-account migration has run.
CONFIG_VERSION = "1"
HOSTS_FILE = "hosts.yml"
CONFIG_FILE = "config.yml"
#: ``gh``'s own order.
TOKEN_VARIABLES = ("GH_TOKEN", "GITHUB_TOKEN")
#: What ``gh`` holds in place of a token, behind the prefix of the real one: ``gh`` reads the
#: kind of a token from its prefix.
PLACEHOLDER = "ClioAddsTheTokenOutsideTheSandbox"
_PREFIX = re.compile(r"(?:gh[a-z]|github_pat)_")
# GitHub token formats are documented as these characters; nothing else is taken for one.
_TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")
_USER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,38})")
_HOST_NAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")
_ASK_TIMEOUT_S = 20.0
_ASKED_FOR_S = 600.0


class Source(StrEnum):
    """Where the token of an account comes from."""

    environment = "environment"
    link = "link"
    own_gh = "own_gh"


@dataclass(frozen=True)
class Account:
    """One GitHub host the agent's ``gh`` and Git are signed in to."""

    host: str
    source: Source
    user: str = ""
    git_protocol: str = "https"
    #: Empty where the person's ``gh`` keeps it in the system's keyring (:meth:`secret`).
    token: str = field(default="", repr=False)

    @property
    def placeholder(self) -> str:
        """What stands for the token inside the fence."""

        kind = _PREFIX.match(self.token)
        return (kind.group() if kind else "gho_") + PLACEHOLDER

    def answers(self, host: str) -> bool:
        """Whether ``host`` is one of this account's own: the site, its API, uploads, gists."""

        prefixes = ("", "api.", "uploads.", "gist.")
        return host in {prefix + self.host for prefix in prefixes}

    def secret(self) -> str:
        """The token, asked of the person's ``gh`` where that keeps it; empty when it has none."""

        return self.token or _asked(self.host)


_LOCK = threading.Lock()
_LINKED: Account | None = None
_SYNCED = False
_ASKED: dict[tuple[str, str], tuple[float, str]] = {}


def valid_login(user: str) -> bool:
    """Whether ``user`` has GitHub's login format (only such a name is used)."""

    return bool(_USER.fullmatch(user))


def hold_account(token: str, user: str = "") -> bool:
    """Use ``token`` as CLIO's GitHub link for the agent; ``True`` when it changed.

    Raises:
        ValueError: ``token`` or ``user`` is not in a format GitHub uses.
    """

    global _LINKED, _SYNCED  # noqa: PLW0603 - one link for the process
    if not _TOKEN.fullmatch(token):
        raise ValueError("The GitHub link token is not in a GitHub token format")
    if user and not valid_login(user):
        raise ValueError("The GitHub link user name is not a GitHub login")
    account = Account(HOST, Source.link, user, token=token)
    with _LOCK:
        changed, _LINKED, _SYNCED = _LINKED != account, account, True
    return changed


def drop_account() -> bool:
    """Forget the link's token; ``True`` when there was one."""

    global _LINKED, _SYNCED  # noqa: PLW0603 - one link for the process
    with _LOCK:
        held, _LINKED, _SYNCED = _LINKED is not None, None, True
    return held


def linked_account() -> Account | None:
    """The link as it is held now."""

    return _LINKED


def sync_from_vault() -> bool:
    """Hold the GitHub (or Copilot) access token of the active vault, or none where it has none.

    Returns ``True`` when that changed anything.
    """
    from clio_schemas.vault import Bearer, VaultError  # noqa: PLC0415

    from clio_agent.vault import get_vault  # noqa: PLC0415

    vault = get_vault()
    cred = None
    for provider in ("github", "copilot"):
        try:
            cred = vault.get(provider)
            break
        except VaultError:
            continue
    if cred is None or not isinstance(cred.secret, Bearer):
        return drop_account()
    token = cred.secret.token.strip()
    if not _TOKEN.fullmatch(token):
        return drop_account()
    user = str(cred.metadata.get("login") or cred.metadata.get("user") or "").strip()
    return hold_account(token, user if valid_login(user) else "")


def on_site() -> bool:
    """Whether this CLIO runs on a site, with the vault it was given there."""

    return bool(os.environ.get("CLIO_VAULT_DIR", "").strip())


def _current_link() -> Account | None:
    """The link, read from the vault first on a site (a lease ends there at any time) and where
    a command comes before the first grant sync."""

    if on_site() or not _SYNCED:
        try:
            sync_from_vault()
        except Exception as exc:  # noqa: BLE001 - a command starts without the account
            logger.warning("reason=github_vault_unreadable error=%s", type(exc).__name__)
            if on_site():
                drop_account()
    return _LINKED


def own_config_folder() -> Path:
    """Where the person's own ``gh`` keeps its sign-in, by ``gh``'s own rules."""

    if named := os.environ.get("GH_CONFIG_DIR", "").strip():
        return Path(named)
    if config := os.environ.get("XDG_CONFIG_HOME", "").strip():
        return Path(config) / "gh"
    if sys.platform == "win32" and (roaming := os.environ.get("APPDATA", "").strip()):
        return Path(roaming) / "GitHub CLI"
    return Path.home() / ".config" / "gh"


def _own_accounts() -> list[Account]:
    """The hosts the person's own ``gh`` is signed in to."""

    import yaml  # noqa: PLC0415 - only with a sign-in of the person's

    try:
        said: Any = yaml.safe_load((own_config_folder() / HOSTS_FILE).read_text(encoding="utf-8"))
    except (OSError, RuntimeError, UnicodeError):
        return []
    except yaml.YAMLError:  # its text may hold the token, so it is not quoted
        logger.warning("reason=own_gh_sign_in_unreadable")
        return []
    accounts = []
    for host, row in (said if isinstance(said, dict) else {}).items():
        name = str(host).lower()
        if not _HOST_NAME.fullmatch(name) or not isinstance(row, dict):
            continue
        user, token = str(row.get("user") or ""), str(row.get("oauth_token") or "")
        accounts.append(
            Account(
                name,
                Source.own_gh,
                user if valid_login(user) else "",
                "ssh" if row.get("git_protocol") == "ssh" else "https",
                token if _TOKEN.fullmatch(token) else "",
            )
        )
    return accounts


def accounts(*, agent: bool) -> tuple[Account, ...]:
    """The accounts a child may use without having them, one for each host.

    ``agent`` is a child that runs what the agent writes, a shell or a kernel. Any other child,
    such as an MCP server the person declared, has the person's own ``gh`` alone, as it would
    outside CLIO.
    """

    found = {} if on_site() else {account.host: account for account in _own_accounts()}
    if agent:
        named = next((os.environ[name] for name in TOKEN_VARIABLES if os.environ.get(name)), "")
        if named.strip():
            found[HOST] = Account(HOST, Source.environment, token=named.strip())
        elif (link := _current_link()) is not None:
            found[HOST] = link
    return tuple(found.values())


def settings_document(own: bool) -> str:
    """The ``config.yml`` of a fenced ``gh``: the person's own settings with ``own``."""

    text = ""
    if own:
        try:
            text = (own_config_folder() / CONFIG_FILE).read_text(encoding="utf-8")
        except (OSError, RuntimeError, UnicodeError):
            text = ""
    kept = [line for line in text.splitlines() if not line.startswith("http_unix_socket:")]
    if not any(line.startswith("version:") for line in kept):
        kept.append(f'version: "{CONFIG_VERSION}"')
    return "\n".join(kept) + "\n"


def hosts_document(found: tuple[Account, ...]) -> str:
    """The ``hosts.yml`` of a fenced ``gh``: every account with its placeholder."""

    lines = []
    for account in found:
        lines += [
            f"{account.host}:",
            f"    oauth_token: {json.dumps(account.placeholder)}",
            f"    git_protocol: {account.git_protocol}",
        ]
        if account.user:
            lines.append(f"    user: {json.dumps(account.user)}")
    return "\n".join(lines) + "\n" if lines else "{}\n"


def _outside_environment() -> dict[str, str]:
    """The person's own environment for a program that asks their sign-in, and asks nobody."""

    from clio_agent.runtime.git_executable import with_bundled_git  # noqa: PLC0415
    from clio_agent.runtime.github_cli import without_bus_launch  # noqa: PLC0415

    dropped = {*TOKEN_VARIABLES, "GIT_ASKPASS", "SSH_ASKPASS"}
    environment = {name: value for name, value in os.environ.items() if name not in dropped}
    environment |= {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    with_bundled_git(environment)
    return without_bus_launch(environment)


def _ask(argv: list[str], said: str) -> str:
    """What ``argv`` prints, run outside the fence and away from any repository's settings."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    folder = paths.user_config_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        done = subprocess.run(  # noqa: S603 - fixed programs, no shell
            argv,
            input=said,
            env=_outside_environment(),
            cwd=folder,
            capture_output=True,
            text=True,
            timeout=_ASK_TIMEOUT_S,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        logger.warning(
            "reason=github_sign_in_not_asked program=%s error=%s", argv[0], type(exc).__name__
        )
        return ""
    return done.stdout if done.returncode == 0 else ""


def _kept(key: tuple[str, str], ask: list[str], said: str = "") -> str:
    """The answer of ``ask``, kept for some minutes: a keyring is slow and may ask the person."""

    with _LOCK:
        at, answer = _ASKED.get(key, (0.0, ""))
    if not at or time.monotonic() - at > _ASKED_FOR_S:
        answer = _ask(ask, said)
        with _LOCK:
            _ASKED[key] = (time.monotonic(), answer)
    return answer


def _asked(host: str) -> str:
    """The token the person's own ``gh`` keeps in the system's keyring for ``host``."""

    from clio_agent.runtime.github_cli import installed_github_cli  # noqa: PLC0415

    program = shutil.which("gh") or installed_github_cli()
    if program is None:
        return ""
    answer = _kept(("gh", host), [str(program), "auth", "token", "--hostname", host]).strip()
    return answer if _TOKEN.fullmatch(answer) else ""


def person_git_sign_in(host: str) -> tuple[str, str]:
    """``(user, password)`` of the person's own Git for ``host``, or two empty texts.

    Git in the agent's shell used it before a command was kept from it, and it may reach a
    repository CLIO's link does not.
    """

    environment = _outside_environment()
    program = shutil.which("git", path=environment.get("PATH"))
    if program is None:
        return "", ""
    answer = _kept(
        ("git", host),
        [program, "-c", "core.askPass=", "credential", "fill"],
        f"protocol=https\nhost={host}\n\n",
    )
    row = dict(line.split("=", 1) for line in answer.splitlines() if "=" in line)
    return (row.get("username", ""), row["password"]) if row.get("password") else ("", "")


def forget_asked(host: str) -> None:
    """Ask the person's programs again next time: GitHub refused what they gave."""

    with _LOCK:
        for program in ("gh", "git"):
            _ASKED.pop((program, host), None)


__all__ = [
    "HOST",
    "PLACEHOLDER",
    "TOKEN_VARIABLES",
    "Account",
    "Source",
    "accounts",
    "drop_account",
    "forget_asked",
    "hold_account",
    "hosts_document",
    "linked_account",
    "on_site",
    "own_config_folder",
    "person_git_sign_in",
    "settings_document",
    "sync_from_vault",
    "valid_login",
]
