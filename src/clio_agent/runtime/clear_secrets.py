"""The secrets CLIO has to keep in plain files, where they are and who may read each.

A sign-in is kept in the vault. A few programs CLIO starts can only take one as a file, and
read it again while they run: a plugin's MCP server follows a token that is renewed under it,
``gh`` reads its account from its own configuration, a database reads its password. Those
files are stored secrets like the vault's own entries (:func:`.read_rules.secret_roots`): the
file tools refuse them and every fence closes them. One is *handed* to a child by folder
(``handed`` of :func:`.sandbox.wrap_confined`), and only that child reads it:

* :func:`plugin_folder`: the accounts a plugin's own servers sign in with, and the credentials
  relay takes to a site;
* :func:`gh_folder`: the GitHub account of the ``gh`` in the agent's shell and kernels.

The rest stay where the program that owns them keeps them, and :func:`outside_the_store` names
their folders: the passwords of the databases CLIO set up, the sign-ins a plugin keeps itself
where there is no keyring, and the access token of a running CLIO server.

A folder is closed, never a file: CLIO saves a file by putting a new one in its place, which a
fence's rule about the old one would not cover.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

logger = logging.getLogger(__name__)

#: What a program that keeps its own secrets in a file calls it: the services CLIO sets up
#: (``gact.infrastructure``) and relay, with no keyring.
CREDENTIALS_FILE = "credentials.json"
#: The in-memory folders a site's ``gh`` account is kept in.
SITE_MEMORY = (Path("/run/lock"), Path("/dev/shm"))  # noqa: S108 - found, never created here


def _store() -> Path:
    """This home's own secret folder, also when its vault is another home's."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    return paths.user_config_dir() / "storage-auth"


def plugin_folders_root() -> Path:
    """The folder that holds one folder for each plugin CLIO hands a secret to."""

    return _store() / "plugins"


def plugin_folder(plugin: str) -> Path:
    """Where the secrets handed to the servers of ``plugin`` are (it may not exist)."""

    return plugin_folders_root() / plugin


def gh_folder() -> Path:
    """Where the configuration folders of the agent's ``gh`` are (it may not exist)."""

    return _store() / "gh"


def private_folder(path: Path) -> Path:
    """``path``, made if it is missing, open to this user alone."""

    from clio_agent.vault.store.windows_acl import restrict_to_current_user  # noqa: PLC0415

    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        path.chmod(0o700)
    restrict_to_current_user(path)
    return path


def plugin_sign_in_folders() -> tuple[Path, ...]:
    """The folders in which plugins keep sign-ins of their own, in their data folders."""

    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415 - import cycle

    data = plugin_store_root(provision=False) / "data"
    found = (*data.glob(f"*/{CREDENTIALS_FILE}"), *data.glob(f"*/*/{CREDENTIALS_FILE}"))
    return tuple(file.parent for file in found)


def service_password_folders() -> tuple[Path, ...]:
    """The folders of the services CLIO set up that hold a password."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    roots = dict.fromkeys((paths.user_data_dir(), paths.service_data_root(provision=False)))
    return tuple(
        file.parent
        for root in roots
        for file in (root / "services").glob(f"*/*/{CREDENTIALS_FILE}")
    )


def _server_records() -> Iterator[Path]:
    """Where CLIO's servers on this computer publish their access token for the desktop app."""

    from clio_agent.arc.home_runtime import host_runtime_dir, pinned_state_dir  # noqa: PLC0415

    for folder in (host_runtime_dir(create=False), pinned_state_dir()):
        if folder is not None:
            yield folder / "gact-servers"


def _site_gh() -> Iterator[Path]:
    """The in-memory ``gh`` folders of this user's servers on a site."""

    if sys.platform.startswith("linux") and os.environ.get("CLIO_VAULT_DIR", "").strip():
        for memory in SITE_MEMORY:
            yield from memory.glob(f"clio-gh-{os.getuid()}-*")


def outside_the_store() -> tuple[Path, ...]:
    """The folders with a secret in a plain file that are not in the secret store."""

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    found: list[Path] = [*_site_gh()]
    for look in (plugin_sign_in_folders, service_password_folders, _server_records):
        try:
            found += look()
        except (paths.HomeDirectoryUnavailable, ValueError):
            continue  # an account with no home folder has none of these
    return tuple(found)


def retire_old_places() -> None:
    """Remove the copies earlier releases kept where the agent's tools could read them.

    Each was a copy of a sign-in the vault has, so nothing is signed out: the grant sync
    writes the current one in its place in the secret store.
    """

    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load
    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415 - import cycle

    store = plugin_store_root(provision=False)
    gh = paths.user_cache_dir() / "github-cli"
    for old in (store / "grants", store / "handoff", gh / "account", gh / "site-account"):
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
    "gh_folder",
    "outside_the_store",
    "plugin_folder",
    "plugin_folders_root",
    "plugin_sign_in_folders",
    "private_folder",
    "retire_old_places",
    "service_password_folders",
]
