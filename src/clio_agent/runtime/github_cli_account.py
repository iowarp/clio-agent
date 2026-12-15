"""The GitHub CLI account the agent's shell uses: CLIO's own GitHub link, in gh's own config.

When the person has linked GitHub in CLIO, the server writes that link's current access
token to a gh configuration folder CLIO owns (:func:`account_config_dir`), and every shell
and kernel CLIO starts names that folder as ``GH_CONFIG_DIR`` (:func:`linked_config_dir`).
``gh`` then reads its account from there, the way it reads ``gh auth login``'s, so the
agent's ``gh`` uses the same link as Copilot and GitHub data sources.

Only the short-lived access token is written, never the refresh token, and it is written to
a file rather than the environment, so ``env`` or ``printenv`` in a transcript never shows
it. The folder exists only while the link is usable; signing out removes it. Without a link
nothing is set, and the host's own ``gh`` account (or ``GH_TOKEN``) stays as it was.

``config.yml`` declares gh's current config version so gh never rewrites the folder (its
multi-account migration would otherwise try to, and to ask GitHub for the user name).
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from clio_agent import paths
from clio_agent.secrets.windows_acl import restrict_to_current_user

HOST = "github.com"
#: gh's configuration schema version: "1" means gh's multi-account migration has run.
CONFIG_VERSION = "1"
HOSTS_FILE = "hosts.yml"
CONFIG_FILE = "config.yml"
# GitHub token formats are documented as these characters; nothing else is written to YAML.
_TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")
_USER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_CLEANUP_REGISTERED: set[Path] = set()


def _cleanup_remote_gh_root(root: Path) -> None:
    try:
        shutil.rmtree(root, ignore_errors=True)
    except OSError:
        pass


def _remote_gh_dir() -> Path | None:
    """When a remote grant covers GitHub, keep ``hosts.yml`` strictly on ``tmpfs``.

    On Linux, CLIO's Codex sandbox masks ``$XDG_RUNTIME_DIR`` (``/run/user/{uid}``)
    with ``mode=000`` (protecting host control sockets and the relay issuer socket)
    and mounts a private ``/dev`` over ``/dev/shm``. ``/run/lock`` is a standard
    Linux ``tmpfs`` mount visible read-only inside the sandbox, so placing an
    owner-only ``0700``/``0600`` ``gh`` folder there keeps the leased access token
    strictly in RAM (zero disk writes) while remaining readable to fenced ``gh``.
    """
    from clio_agent.grants.remote_broker import (  # noqa: PLC0415
        _linux_mount_fstype,
        get_active_remote_grant_session,
    )

    remote = get_active_remote_grant_session()
    if remote is not None and remote.covers_provider("github"):
        if sys.platform.startswith("linux"):
            uid = getattr(os, "getuid", lambda: 0)()
            for candidate in (Path("/run/lock"), Path("/dev/shm")):
                if (
                    candidate.is_dir()
                    and not candidate.is_symlink()
                    and os.access(candidate, os.W_OK | os.X_OK)
                    and _linux_mount_fstype(candidate) in {"tmpfs", "ramfs"}
                ):
                    proc_root = candidate / f"clio-gh-{uid}-{os.getpid()}"
                    if proc_root not in _CLEANUP_REGISTERED:
                        _CLEANUP_REGISTERED.add(proc_root)
                        atexit.register(_cleanup_remote_gh_root, proc_root)
                    return proc_root / remote.grant_id / "gh"
        return remote.materializer.root / remote.grant_id / "gh"
    return None


def account_config_dir() -> Path:
    """CLIO's gh configuration folder for the linked account (it may not exist).

    It sits in CLIO's cache, which fenced commands may read, and outside the stored-secrets
    folders the read rules block, so a fenced ``gh`` can read it. Under a remote
    credential grant it lives strictly on the grant's ``tmpfs`` directory so no secret
    file ever touches ``CLIO_AGENT_HOME`` and revocation wipes it immediately.
    """

    remote_dir = _remote_gh_dir()
    if remote_dir is not None:
        return remote_dir
    return paths.user_cache_dir() / "github-cli" / "account"


def valid_login(user: str) -> bool:
    """Whether ``user`` has GitHub's login format (only such a name is written)."""

    return bool(_USER.fullmatch(user))


def hosts_document(token: str, user: str = "") -> str:
    """The ``hosts.yml`` gh reads for ``token`` (and ``user``, when known)."""

    if not _TOKEN.fullmatch(token):
        raise ValueError("The GitHub link token is not in a GitHub token format")
    lines = [f"{HOST}:", f'    oauth_token: "{token}"', "    git_protocol: https"]
    if user:
        if not valid_login(user):
            raise ValueError("The GitHub link user name is not a GitHub login")
        lines.append(f'    user: "{user}"')
    return "\n".join(lines) + "\n"


def _write(path: Path, text: str) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=".gh-", dir=path.parent)
    try:
        fchmod = getattr(os, "fchmod", None)
        if os.name == "posix" and fchmod is not None:
            fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        restrict_to_current_user(Path(temporary))
        os.replace(temporary, path)
        restrict_to_current_user(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_account(token: str, user: str = "") -> bool:
    """Write the linked account for gh; ``True`` when a file changed."""

    root = account_config_dir()
    # Ensure intermediate remote tmpfs directories are owner-only (0700).
    for ancestor in reversed(root.parents):
        if ancestor.name.startswith("clio-gh-") or ancestor.name.startswith("grt_"):
            ancestor.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(ancestor, 0o700)
            except OSError:
                pass
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    restrict_to_current_user(root)
    changed = False
    for name, text in (
        (CONFIG_FILE, f'version: "{CONFIG_VERSION}"\n'),
        (HOSTS_FILE, hosts_document(token, user)),
    ):
        path = root / name
        try:
            if path.read_text(encoding="utf-8") == text:
                continue
        except (FileNotFoundError, UnicodeError):
            pass
        _write(path, text)
        changed = True
    return changed


def remove_account() -> bool:
    """Remove the linked account's gh files; ``True`` when one existed."""

    root = account_config_dir()
    removed = False
    for name in (HOSTS_FILE, CONFIG_FILE):
        try:
            (root / name).unlink()
            removed = True
        except FileNotFoundError:
            continue
    if _remote_gh_dir() is not None:
        for d in (root, root.parent):
            try:
                d.rmdir()
            except OSError:
                break
    return removed


def linked_config_dir() -> Path | None:
    """The folder to name as ``GH_CONFIG_DIR``, or ``None`` when GitHub is not linked."""

    from clio_agent.grants.remote_broker import get_active_remote_grant_session  # noqa: PLC0415

    remote = get_active_remote_grant_session()
    if (
        remote is not None
        and remote.covers_provider("github")
        and remote.is_provider_revoked("github")
    ):
        # Keep GH_CONFIG_DIR isolated to an empty owner-only tmpfs folder so a
        # revoked remote grant can never fall back to an ambient host ~/.config/gh.
        revoked_dir = account_config_dir().parent / "revoked"
        for ancestor in reversed(revoked_dir.parents):
            if ancestor.name.startswith("clio-gh-") or ancestor.name.startswith("grt_"):
                ancestor.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    os.chmod(ancestor, 0o700)
                except OSError:
                    pass
        revoked_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(revoked_dir, 0o700)
        except OSError:
            pass
        return revoked_dir
    try:
        root = account_config_dir()
    except (paths.HomeDirectoryUnavailable, ValueError):
        return None
    return root if (root / HOSTS_FILE).is_file() else None


__all__ = [
    "CONFIG_VERSION",
    "HOST",
    "account_config_dir",
    "hosts_document",
    "linked_config_dir",
    "remove_account",
    "valid_login",
    "write_account",
]
