"""Account grant files a plugin's server reads (HS4).

A plugin declares ``accounts`` (a provider and its scopes). For each, CLIO keeps a
private JSON file with the user's current grant and names it in the server's
environment as ``CLIO_ACCOUNT_<PROVIDER>_FILE``. The token is never in the
environment or in tool arguments. The file exists only while a grant does.

Format, version 1::

    {"version": 1, "provider": "globus", "written_at": "<iso>",
     "tokens": [{"resource_server": "...", "access_token": "...",
                 "token_type": "Bearer", "expires_at": "<iso>", "scopes": [...]}]}

It is a file because the server runs longer than a token lives: it reads the file again when
CLIO renews the token. The files are stored secrets
(:mod:`clio_agent.runtime.clear_secrets`), closed to the agent's tools and to every other
child; the fence opens a plugin's folder to that plugin's own servers.

Refresh tokens are never written. Writes are atomic (temporary file, then rename),
in a directory only the user can read.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from clio_agent.runtime.clear_secrets import (
    plugin_folder,
    plugin_folders_root,
    private_file,
    private_folder,
)
from clio_agent.vault.store.windows_acl import restrict_to_current_user

GRANT_FILE_VERSION = 1
_TOKEN_FIELDS = ("resource_server", "access_token", "token_type", "expires_at", "scopes")


def grants_root() -> Path:
    """The private directory holding every plugin's grant files."""

    return plugin_folders_root()


def grant_path(plugin: str, provider: str) -> Path:
    """Where ``plugin``'s grant for ``provider`` is written (it may not exist)."""

    return plugin_folder(plugin) / f"{provider}.json"


def grant_document(provider: str, tokens: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The version 1 grant document for ``tokens`` (only the documented fields)."""

    rows = []
    for token in tokens:
        row = {key: token.get(key) for key in _TOKEN_FIELDS}
        row["resource_server"] = str(row["resource_server"] or "")
        row["access_token"] = str(row["access_token"] or "")
        row["token_type"] = str(row["token_type"] or "Bearer")
        row["expires_at"] = str(row["expires_at"] or "")
        row["scopes"] = [str(scope) for scope in row["scopes"] or []]
        if row["access_token"]:
            rows.append(row)
    return {
        "version": GRANT_FILE_VERSION,
        "provider": provider,
        "written_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "tokens": rows,
    }


def write_grant(plugin: str, provider: str, tokens: Sequence[Mapping[str, Any]]) -> Path | None:
    """Atomically write ``plugin``'s grant for ``provider``; remove it when no token remains.

    Returns the path written, or ``None`` when the grant was removed.
    """

    path = grant_path(plugin, provider)
    document = grant_document(provider, tokens)
    if not document["tokens"]:
        remove_grant(plugin, provider)
        return None
    private_folder(path.parent.parent)
    private_folder(path.parent)
    descriptor, temporary = tempfile.mkstemp(prefix=".grant-", dir=path.parent)
    try:
        fchmod = getattr(os, "fchmod", None)
        if os.name == "posix" and fchmod is not None:
            fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(document, handle, separators=(",", ":"))
        restrict_to_current_user(Path(temporary))
        os.replace(temporary, path)
        private_file(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return path


def remove_grant(plugin: str, provider: str) -> bool:
    """Delete ``plugin``'s grant file for ``provider``; ``True`` when one existed."""

    path = grant_path(plugin, provider)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def remove_grants_for_provider(provider: str) -> int:
    """Delete every plugin's grant file for ``provider`` (called on provider sign-out)."""
    root = grants_root()
    if not root.is_dir():
        return 0
    removed = 0
    for plugin_dir in root.iterdir():
        if not plugin_dir.is_dir():
            continue
        candidate = plugin_dir / f"{provider}.json"
        try:
            candidate.unlink()
            removed += 1
        except FileNotFoundError:
            continue
    return removed


def read_grant(plugin: str, provider: str) -> dict[str, Any] | None:
    """The grant document as written, or ``None`` when there is none."""

    try:
        return json.loads(grant_path(plugin, provider).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def sync_grant_from_vault(
    plugin: str,
    provider: str,
    *,
    account: str | None = None,
    resource_server: str = "",
) -> Path | None:
    """Read an access token from the active Vault and write the mode-0600 handout file.

    Only the access token is written — never renewal/refresh material. Removes the
    handout file if the Vault has no usable credential for ``provider``.
    """
    from clio_schemas.vault import Bearer, VaultError  # noqa: PLC0415

    from clio_agent.vault import get_vault  # noqa: PLC0415

    try:
        cred = get_vault().get(provider, account=account)
    except VaultError:
        remove_grant(plugin, provider)
        return None
    if not isinstance(cred.secret, Bearer) or not cred.secret.token.strip():
        remove_grant(plugin, provider)
        return None
    expires_at = (
        cred.expires_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
        if cred.expires_at is not None
        else ""
    )
    row: dict[str, Any] = {
        "resource_server": resource_server or str(cred.resource or provider),
        "access_token": cred.secret.token.strip(),
        "token_type": "Bearer",
        "expires_at": expires_at,
        "scopes": list(cred.scopes),
    }
    return write_grant(plugin, provider, [row])


__all__ = [
    "GRANT_FILE_VERSION",
    "grant_document",
    "grant_path",
    "grants_root",
    "read_grant",
    "remove_grant",
    "remove_grants_for_provider",
    "sync_grant_from_vault",
    "write_grant",
]
