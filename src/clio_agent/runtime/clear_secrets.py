"""The secrets CLIO has to keep in plain files, where they are and who may read each.

A sign-in is kept in the vault. A few programs CLIO starts can only take one as a file, and
read it again while they run: a plugin's MCP server follows a token that is renewed under it,
a database reads its password. Those
files are stored secrets like the vault's own entries (:func:`.read_rules.secret_roots`): the
file tools refuse them and every fence closes them. One is *handed* to a child by folder
(``handed`` of :func:`.sandbox.wrap_confined`), and only that child reads it:

* :func:`plugin_folder`: the accounts a plugin's own servers sign in with, and the credentials
  relay takes to a site.

The agent's ``gh`` is no such program: CLIO adds its sign-in outside (:mod:`.github_forward`), with
a certificate whose key is in this process alone (:mod:`.github_authority`).

The rest stay where the program that owns them keeps them, and :func:`outside_the_store` names
their folders: the passwords of the databases CLIO set up, the sign-ins a plugin keeps itself
where there is no keyring, and the access token of a running CLIO server.

A folder is closed, never a file: CLIO saves a file by putting a new one in its place, which a
fence's rule about the old one would not cover. For the same reason a fence closes
:func:`program_folders` whole, the folders plugins and services keep their files in: a sign-in
written there later is closed to the children that already run. A plugin's own server, worker or
hook gets its own folder in it (``handed`` again).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

logger = logging.getLogger(__name__)

#: What a program that keeps its own secrets in a file calls it: the services CLIO sets up
#: (``gact.infrastructure``) and relay, with no keyring.
CREDENTIALS_FILE = "credentials.json"
#: The in-memory folders earlier releases kept a site's ``gh`` account in.
SITE_MEMORY = (Path("/run/lock"), Path("/dev/shm"))  # noqa: S108 - found, never created here


def _store() -> Path:
    """This home's own secret folder, also when its vault is another home's."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    return paths.user_config_dir() / "storage-auth"


def protected_folder() -> Path | None:
    """Where CLIO on Linux keeps the secrets that it must have in plain files and can make again;
    ``None`` elsewhere, and where the runtime state folder is pinned.

    The fence of such a computer may be one that cannot close a folder inside a workspace, and
    the secret store is in the home folder. ``/var/tmp`` is on every Linux, outlives a login
    session, and is no folder programs are given to write. Everybody can make a folder there, so
    one that is not this account's alone is not used. ``clio_core_registry.rs::protected_state_dir``
    is the twin.
    """
    from clio_agent.arc.home_runtime import pinned_state_dir  # noqa: PLC0415 - import cycle

    if not sys.platform.startswith("linux") or pinned_state_dir() is not None:
        return None
    folder = Path(f"/var/tmp/clio-agent-{os.getuid()}")  # noqa: S108 - checked below
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
        found = folder.lstat()
    except OSError as exc:
        logger.warning("reason=protected_folder_unusable path=%s error=%r", folder, exc)
        return None
    if not stat.S_ISDIR(found.st_mode) or found.st_uid != os.getuid() or found.st_mode & 0o077:
        logger.warning("reason=protected_folder_not_own path=%s", folder)
        return None
    return folder


def plugin_folders_root() -> Path:
    """The folder that holds one folder for each plugin CLIO hands a secret to.

    What is in it is a copy of what the vault, or the person, has: a server that starts writes it
    again.
    """
    from clio_agent.arc.home_namespace import (  # noqa: PLC0415 - import cycle
        home_identity,
        namespace_for,
    )

    if (own := protected_folder()) is not None:
        return own / "plugins" / namespace_for(home_identity())
    return _store() / "plugins"


def plugin_folder(plugin: str) -> Path:
    """Where the secrets handed to the servers of ``plugin`` are (it may not exist)."""

    return plugin_folders_root() / plugin


def ticket_folder(plugin: str) -> Path:
    """Where the copy of the person's Kerberos ticket is that the servers of ``plugin`` read
    (:mod:`.kept_copies`; it may not exist)."""

    return plugin_folder(plugin) / "kerberos"


def github_authority_folder() -> Path:
    """Where a key with which CLIO answers the agent's Git for GitHub is for the moment in which
    the TLS library reads it, on a system that has no file in memory (it may not exist)."""

    return _store() / "github-tls"


def private_folder(path: Path) -> Path:
    """``path``, made if it is missing, open to this user alone."""

    from clio_agent.vault.store.windows_acl import restrict_to_current_user  # noqa: PLC0415

    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        path.chmod(0o700)
    restrict_to_current_user(path)
    _given_again(path)
    return path


def private_file(path: Path) -> None:
    """Close ``path`` to all but this user, and to the child it was handed to in its folder."""

    from clio_agent.vault.store.windows_acl import restrict_to_current_user  # noqa: PLC0415

    restrict_to_current_user(path)
    _given_again(path)


def _given_again(path: Path) -> None:
    """On Windows, let the child that was handed ``path``'s folder read what is new there."""

    if os.name == "nt":
        from clio_agent.runtime import (  # noqa: PLC0415 - import cycle
            windows_containers,
            windows_read_access,
        )

        windows_read_access.restored(path)
        windows_containers.restored(path)


def plugin_data_root() -> Path:
    """The folder that holds one folder for the data of each plugin (it may not exist)."""

    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415 - import cycle

    return plugin_store_root(provision=False) / "data"


def service_roots() -> tuple[Path, ...]:
    """The folders CLIO sets services up in, by default (they may not exist)."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    roots = (paths.user_data_dir(), paths.service_data_root(provision=False))
    return tuple(dict.fromkeys(root / "services" for root in roots))


#: The service folders last read from the infrastructure record, and which file they came from.
_RECORDED: tuple[tuple[str, int, int], tuple[Path, ...]] | None = None


def recorded_service_folders() -> tuple[Path, ...]:
    """The folders of the services the person put somewhere else on this computer."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    global _RECORDED  # noqa: PLW0603 - one for the process
    record = paths.server_state_dir() / "infrastructure.json"
    try:
        stat = record.stat()
        key = (str(record), stat.st_mtime_ns, stat.st_size)
        if _RECORDED is None or _RECORDED[0] != key:
            services = json.loads(record.read_text(encoding="utf-8")).get("services") or {}
            named = [
                (service.get("configuration") or {}).get("storage.service_directory")
                for service in services.values()
                if service.get("target_id") == "local"
            ]
            _RECORDED = (key, tuple(Path(str(folder)) for folder in named if folder))
    except FileNotFoundError:
        return ()
    except (OSError, ValueError, AttributeError) as exc:
        logger.warning(
            "reason=service_record_unreadable path=%s error=%s", record, type(exc).__name__
        )
        return ()
    return _RECORDED[1]


def program_folders() -> tuple[Path, ...]:
    """The folders a fence closes whole, whatever is in them when a child starts.

    A fence rules only on a folder that is there, so a missing one of CLIO's own is made.
    """

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    try:
        own = (plugin_data_root(), *service_roots())
    except (paths.HomeDirectoryUnavailable, ValueError):
        return ()  # an account with no home folder has none of these
    for folder in own:
        if folder.is_dir():
            continue
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # then no child of this account makes it either
            logger.warning(
                "reason=program_folder_not_made path=%s error=%s", folder, type(exc).__name__
            )
    return (*own, *recorded_service_folders())


def plugin_sign_in_folders() -> tuple[Path, ...]:
    """The folders in which plugins keep sign-ins of their own, in their data folders."""

    data = plugin_data_root()
    found = (*data.glob(f"*/{CREDENTIALS_FILE}"), *data.glob(f"*/*/{CREDENTIALS_FILE}"))
    return tuple(file.parent for file in found)


def service_password_folders() -> tuple[Path, ...]:
    """The folders of the services CLIO set up that hold a password."""

    return (
        *(file.parent for root in service_roots() for file in root.glob(f"*/*/{CREDENTIALS_FILE}")),
        *(folder for folder in recorded_service_folders() if (folder / CREDENTIALS_FILE).is_file()),
    )


def server_records() -> Iterator[Path]:
    """Where CLIO's servers on this computer publish their access token for the desktop app."""

    from clio_agent.arc.home_runtime import host_runtime_dir, pinned_state_dir  # noqa: PLC0415

    for folder in (protected_folder(), host_runtime_dir(create=False), pinned_state_dir()):
        if folder is not None:
            yield folder / "gact-servers"


def _left_in_memory() -> Iterator[Path]:
    """The in-memory ``gh`` folders earlier releases left on a site when they were killed."""

    if sys.platform.startswith("linux"):
        for memory in SITE_MEMORY:
            for folder in memory.glob(f"clio-gh-{os.getuid()}-*"):
                owner = folder.name.rpartition("-")[2]
                if not Path("/proc", owner).exists():
                    yield folder


def outside_the_store() -> tuple[Path, ...]:
    """The folders with a secret in a plain file that are not in the secret store."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    found: list[Path] = []
    if (own := protected_folder()) is not None:
        found.append(own)  # whole, since a home's folder in it may be made later
    for look in (plugin_sign_in_folders, service_password_folders, server_records):
        try:
            found += look()
        except (paths.HomeDirectoryUnavailable, ValueError):
            continue  # an account with no home folder has none of these
    return tuple(found)


def retire_old_places() -> None:
    """Remove the copies earlier releases kept where the agent's tools could read them.

    Each was a copy of a sign-in the vault has, so nothing is signed out: the grant sync
    writes the current one in its place in the secret store, and holds the one of ``gh``.
    """

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415 - import cycle

    for ticket in plugin_folders_root().glob("*/kerberos"):
        shutil.rmtree(ticket, ignore_errors=True)  # of a CLIO that ended; made again when needed
    store = plugin_store_root(provision=False)
    gh = paths.user_cache_dir() / "github-cli"
    kept = (store / "grants", store / "handoff", gh / "account", gh / "site-account")
    keys = (github_authority_folder(),) if sys.platform.startswith("linux") else ()
    if plugin_folders_root() != (earlier := _store() / "plugins"):
        keys = (*keys, earlier)
    for old in (*kept, *keys, _store() / "gh", *_left_in_memory()):
        if not old.is_dir():
            continue
        try:
            shutil.rmtree(old)
        except OSError as exc:
            logger.warning(
                "reason=old_sign_in_copy_not_removed path=%s error=%s", old, type(exc).__name__
            )
        else:
            logger.info("reason=old_sign_in_copy_removed path=%s", old)


__all__ = [
    "github_authority_folder",
    "outside_the_store",
    "plugin_data_root",
    "plugin_folder",
    "plugin_folders_root",
    "plugin_sign_in_folders",
    "private_file",
    "private_folder",
    "protected_folder",
    "program_folders",
    "recorded_service_folders",
    "retire_old_places",
    "server_records",
    "service_password_folders",
    "service_roots",
    "ticket_folder",
]
