"""Adapt globusfs file reads to CLIO snapshots, retaining native Transfer jobs."""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Iterator, cast
from urllib.parse import urlsplit

import globus_sdk
import httpx
from globusfs import GlobusFileSystem
from globusfs.credentials import AnonymousCredentials, CallableToken, GlobusCredentials
from globusfs.transfer import TransferMetadata

from clio_agent.gact.storage.auth import StorageAuth
from clio_agent.gact.storage.globus import GlobusSource
from clio_agent.gact.storage.globus_consent import GlobusConsentRequired
from clio_agent.gact.storage.models import FileEntry
from clio_agent.gact.storage.names import resolve_remote
from clio_agent.gact.storage.transfers import check_grant_active
from clio_agent.grants import GrantError

logger = logging.getLogger(__name__)


class GlobusDownload:
    """Bind the upstream filesystem to one approved source and CLIO's private vault."""

    capabilities = GlobusSource.capabilities

    def __init__(self, source: GlobusSource, auth: StorageAuth) -> None:
        self.source = source
        self.auth = auth
        self.collection = source.record.configuration.collection_id
        try:
            endpoint = source.client.get_endpoint(self.collection)
        except globus_sdk.GlobusAPIError:
            raise ValueError("Globus collection download information is unavailable") from None
        address = endpoint.get("https_server")
        if not address:
            raise ValueError(
                "This collection does not offer direct downloads. Connect receiving storage "
                "for this CLIO host to use a native Globus transfer."
            )
        url = urlsplit(address)
        if (
            endpoint.get("id") != self.collection
            or url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
        ):
            raise ValueError("Globus returned an invalid collection download address")
        self.scopes = [f"https://auth.globus.org/scopes/{self.collection}/https"]
        if endpoint.get("entity_type") == "GCSv5_mapped_collection" and not endpoint.get(
            "high_assurance"
        ):
            self.scopes.append(f"https://auth.globus.org/scopes/{self.collection}/data_access")
        https_base = address.rstrip("/")
        self._anonymous_https = False
        credentials: GlobusCredentials
        try:
            self._token(self.collection)
            credentials = CallableToken(self._token)
        except (GlobusConsentRequired, GrantError) as exc:
            if isinstance(exc, GrantError) and exc.code != "provider_credential_unavailable":
                raise
            if not self._supports_public_guest_https(endpoint, https_base):
                raise
            self._anonymous_https = True
            credentials = AnonymousCredentials()
        self.fs = GlobusFileSystem(
            collection_id=self.collection,
            https_url=https_base,
            metadata=TransferMetadata(source.client),
            credentials=credentials,
            skip_instance_cache=True,
            allow_redirects=False,
        )

    def _supports_public_guest_https(self, endpoint: object, https_base: str) -> bool:
        """Return whether a public GCSv5 guest collection serves HTTPS reads without collection consent."""
        if not isinstance(endpoint, globus_sdk.GlobusHTTPResponse):
            return False
        if not bool(endpoint.get("public")):
            return False
        if endpoint.get("entity_type") != "GCSv5_guest_collection":
            return False
        root = "/" + self.source.record.source.root.strip("/")
        probe_url = f"{https_base}{root}" if root != "/" else f"{https_base}/"
        try:
            response = httpx.head(probe_url, timeout=10.0, follow_redirects=False)
        except httpx.HTTPError as exc:
            logger.info(
                "globus_download_public_guest_probe_failed collection=%s https_url=%s error=%s",
                self.collection,
                https_base,
                exc,
            )
            return False
        if response.status_code in {401, 403}:
            logger.info(
                "globus_download_public_guest_requires_consent collection=%s https_url=%s status=%s",
                self.collection,
                https_base,
                response.status_code,
            )
            return False
        logger.info(
            "globus_download_public_guest_https collection=%s https_url=%s probe_status=%s",
            self.collection,
            https_base,
            response.status_code,
        )
        return True

    def _token(self, collection: str) -> str:
        check_grant_active("globus")
        if collection != self.collection:
            raise PermissionError("The credential belongs to another collection")
        try:
            return self.auth.token(self.source.record, resource_server=collection)
        except GrantError as exc:
            if exc.code == "provider_credential_unavailable":
                raise GrantError(
                    "provider_credential_unavailable",
                    f"The forwarded Globus grant does not include a collection HTTPS token for "
                    f"{self.collection}; authorize scope {self.scopes[0]} on the issuing CLIO "
                    "and grant again.",
                    detail={
                        **exc.detail,
                        "collection_id": self.collection,
                        "required_scope": self.scopes[0],
                    },
                ) from exc
            raise
        except PermissionError:
            raise GlobusConsentRequired(self.scopes) from None

    def entries(
        self,
        *,
        progress: Callable[[int], None] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> list[FileEntry]:
        """Retain bounded native metadata traversal and special-file validation."""
        check_grant_active("globus")
        return self.source.entries(progress=progress, cancelled=cancelled)

    def open_read(self, entry: FileEntry) -> BinaryIO:
        """Delegate ranged reads, buffering and backend retries to globusfs."""
        check_grant_active("globus")
        entry = FileEntry.model_validate(entry.model_dump())
        path = self.source.record.source.root.rstrip("/") + "/" + entry.source_path
        open_kwargs: dict[str, object] = {
            "size": entry.size,
            "block_size": 1024 * 1024,
        }
        if not self._anonymous_https:
            # HTTPFile's small-file path also needs the collection credential.
            open_kwargs["headers"] = {"Authorization": "Bearer " + self._token(self.collection)}
        return cast(
            BinaryIO,
            self.fs.open(
                f"globus://{self.collection}{path}",
                "rb",
                **open_kwargs,
            ),
        )

    def apply(self, path: str, content: Path | None, expected: str | None) -> str | None:
        """Delegate linked writes to globusfs's authenticated PUT and DELETE methods."""
        if self.source.record.linked_access == "read_only":
            raise PermissionError("This Globus link is read only")
        if self._anonymous_https:
            raise GlobusConsentRequired(self.scopes)
        FileEntry(path=path, kind="file")
        current = next((row for row in self.entries() if row.path == path), None)
        if (current.revision if current else None) != expected:
            raise ValueError("The Globus file changed; review this edit again")
        remote = (
            current.source_path
            if current
            else resolve_remote(path, lambda folder: self.source._names(folder))
        )
        target = f"{self.collection}{self.source.record.source.root.rstrip('/')}/{remote}"
        if content is None:
            self.fs.rm_file(target)
            return None
        # HTTPFileSystem.put_file loses Globus's collection URL and credentials;
        # pipe_file is globusfs's supported authenticated replacement operation.
        self.fs.pipe_file(target, content.read_bytes())
        return next(row.revision for row in self.entries() if row.path == path)

    def close(self) -> None:
        """Release this operation's upstream HTTP session."""
        if self.fs._session is not None:
            self.fs.close_session(self.fs.loop, self.fs._session)


@contextmanager
def download_source(source: GlobusSource, auth: StorageAuth) -> Iterator[GlobusDownload]:
    """Own one library filesystem for one materialization attempt."""
    adapter = GlobusDownload(source, auth)
    try:
        yield adapter
    finally:
        adapter.close()
