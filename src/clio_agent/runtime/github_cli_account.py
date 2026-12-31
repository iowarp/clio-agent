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
from clio_agent.runtime.clear_secrets import SITE_MEMORY, gh_folder
from clio_agent.vault.store.windows_acl import restrict_to_current_user

HOST = "github.com"
#: gh's configuration schema version: "1" means gh's multi-account migration has run.
CONFIG_VERSION = "1"
HOSTS_FILE = "hosts.yml"
CONFIG_FILE = "config.yml"
# GitHub token formats are documented as these characters; nothing else is written to YAML.
_TOKEN = re.compile(r"[A-Za-z0-9_]{20,255}")
_USER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_CLEANUP_REGISTERED: set[Path] = set()


def _cleanup_site_gh_root(root: Path) -> None:
    try:
        shutil.rmtree(root, ignore_errors=True)
    except OSError:
        pass


def _linux_mount_fstype(target: Path) -> str:
    if not sys.platform.startswith("linux"):
        return ""
    try:
        resolved = os.path.realpath(str(target))
        best_len = -1
        best_fs = ""
        with open("/proc/mounts", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mountpoint = parts[1].replace("\\040", " ")
                if resolved == mountpoint or resolved.startswith(mountpoint.rstrip("/") + "/"):
                    if len(mountpoint) > best_len:
                        best_len = len(mountpoint)
                        best_fs = parts[2]
        return best_fs
    except OSError:
        return ""


def _site_gh_dir() -> Path | None:
    """When running against a site vault (``CLIO_VAULT_DIR``), keep ``hosts.yml`` on ``tmpfs`` when possible."""
    if not os.environ.get("CLIO_VAULT_DIR", "").strip():
        return None
    if sys.platform.startswith("linux"):
        uid = getattr(os, "getuid", lambda: 0)()
        for candidate in SITE_MEMORY:
            if (
                candidate.is_dir()
                and not candidate.is_symlink()
                and os.access(candidate, os.W_OK | os.X_OK)
                and _linux_mount_fstype(candidate) in {"tmpfs", "ramfs"}
            ):
                proc_root = candidate / f"clio-gh-{uid}-{os.getpid()}"
                if proc_root not in _CLEANUP_REGISTERED:
                    _CLEANUP_REGISTERED.add(proc_root)
                    atexit.register(_cleanup_site_gh_root, proc_root)
                return proc_root / "gh"
    return gh_folder() / "site-account"


def account_config_dir() -> Path:
    """CLIO's gh configuration folder for the linked account (it may not exist).

    It is a stored secret (:mod:`.clear_secrets`), closed to the file tools and to every
    server; the fence of a shell and of a kernel opens it (:func:`handed_folders`), because
    their ``gh`` signs in with it. Under a site vault it
    prefers ``tmpfs`` on Linux so leased access tokens stay in RAM and exit cleanup wipes them.
    """

    site_dir = _site_gh_dir()
    if site_dir is not None:
        return site_dir
    return gh_folder() / "account"


def handed_folders() -> tuple[Path, ...]:
    """What the fence of a shell or a kernel opens of the stored secrets: its ``gh`` account."""

    try:
        root = account_config_dir()
    except (paths.HomeDirectoryUnavailable, ValueError):
        return ()
    return tuple(folder for folder in (root, root.parent / "revoked") if folder.is_dir())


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
    for ancestor in reversed(root.parents):
        if ancestor.name.startswith("clio-gh-"):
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


def sync_from_vault() -> bool:
    """Read the GitHub/Copilot access token from the active Vault and write ``hosts.yml``.

    Removes the handout file if no valid token is available in the Vault.
    Returns ``True`` when the handout changed.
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
    if cred is None or not isinstance(cred.secret, Bearer) or not cred.secret.token.strip():
        return remove_account()
    token = cred.secret.token.strip()
    user = str(cred.metadata.get("login") or cred.metadata.get("user") or "").strip()
    if user and not valid_login(user):
        user = ""
    if not _TOKEN.fullmatch(token):
        return remove_account()
    return write_account(token, user)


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
    if _site_gh_dir() is not None:
        for d in (root, root.parent):
            try:
                d.rmdir()
            except OSError:
                break
    return removed


def linked_config_dir() -> Path | None:
    """The folder to name as ``GH_CONFIG_DIR``, or ``None`` when GitHub is not linked."""

    if os.environ.get("CLIO_VAULT_DIR", "").strip():
        try:
            sync_from_vault()
        except Exception:  # noqa: BLE001
            pass
        try:
            root = account_config_dir()
        except (paths.HomeDirectoryUnavailable, ValueError):
            return None
        if (root / HOSTS_FILE).is_file():
            return root
        # On a site vault without an active GitHub token, keep GH_CONFIG_DIR isolated
        # to an empty owner-only folder so ambient ~/.config/gh is never used.
        revoked_dir = root.parent / "revoked"
        for ancestor in reversed(revoked_dir.parents):
            if ancestor.name.startswith("clio-gh-"):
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
    "handed_folders",
    "hosts_document",
    "linked_config_dir",
    "remove_account",
    "sync_from_vault",
    "valid_login",
    "write_account",
]
