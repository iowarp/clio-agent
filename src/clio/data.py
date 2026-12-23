"""Data a run's workspace must have: folders, buckets, repositories and accounts.

::

    from clio import Secret, data

    gauges = data.folder("/data/gauges")                                   # read only
    scans = data.s3("s3://noaa-goes16", region="us-east-1")                # a public bucket
    private = data.s3("s3://lab-private/runs",
                      access_key=Secret.env("AWS_ACCESS_KEY_ID"),
                      secret_key=Secret.env("AWS_SECRET_ACCESS_KEY"))

    class Hydro(Ndp):
        data = [gauges, scans]

Before a run's session is made, each source its workspace lacks is attached to it; one that
is there already is used as it is. A source belongs to the workspace, so later sessions of
it have the source too: a run that must leave none behind uses ``workspace=Scratch()``.
Attaching copies nothing. The agent reads a source with its connected-data tools, which
every agent built on ``Standard`` carries: a folder's files at once, and of a bucket, a
repository or an account what it downloads.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from clio_agent.client.api.sources import SourceMode
from clio_agent.client.connection import ServerSetupError
from clio_agent.client.errors import ClioAPIError
from clio_agent.client.secret import Secret

if TYPE_CHECKING:
    from clio_agent.client.api.sources import Source
    from clio_agent.client.client import ClioClient

#: Seconds to wait for a folder's list of files.
_LINK_S = 600.0
_MODES = ("read_only", "working_copy", "write_enabled")
#: The providers whose data needs a person's account.
SIGN_INS = {"globus": "Globus", "google_drive": "Google Drive"}

#: The settings that say which source of a provider one is, besides its root.
_WHICH = (
    "collection_id",
    "ssh_profile",
    "github_ref",
    "s3_endpoint_url",
    "s3_access",
    "s3_profile",
)


class DataSourceUnavailable(ServerSetupError):
    """The server cannot attach a data source a run names."""


@dataclass(frozen=True)
class DataSource:
    """One source, as :func:`folder`, :func:`s3` and their siblings make it.

    Attributes:
        provider: What it is, as the server names it.
        root: Where it is, as its provider names it.
        label: What people and agents see.
        mode: ``read_only``, ``working_copy`` (edits stay in a copy) or ``write_enabled``.
        configuration: The provider's own settings.
        credentials: Its keys, each a ``Secret``.
        resources: For ``ndp``: the resources of the dataset, by name or id.
    """

    provider: str
    root: str
    label: str
    mode: SourceMode = "read_only"
    configuration: Mapping[str, str] = field(default_factory=dict)
    credentials: Mapping[str, Secret] = field(default_factory=dict)
    resources: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"{self.provider} {self.root}"


def _source(
    provider: str,
    root: str | os.PathLike[str],
    label: str | None,
    *,
    mode: SourceMode = "read_only",
    credentials: Mapping[str, Secret | None] | None = None,
    **configuration: str | None,
) -> DataSource:
    where = os.fspath(root).strip()
    if not where:
        raise ValueError(f"a {provider} source needs to say where it is")
    if mode not in _MODES:
        raise ValueError(f"mode is one of {', '.join(_MODES)}; got {mode!r}")
    keys = {name: value for name, value in (credentials or {}).items() if value is not None}
    for name, value in keys.items():
        if not isinstance(value, Secret):
            raise TypeError(f"{name} is a secret: give it as Secret.env(...) or Secret(value)")
    name = where.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]
    return DataSource(
        provider,
        where,
        (label or name or provider)[:120],
        mode,
        {key: value for key, value in configuration.items() if value},
        keys,
    )


def folder(
    path: str | os.PathLike[str], *, label: str | None = None, mode: SourceMode = "read_only"
) -> DataSource:
    """A folder of the machine CLIO runs on. ``~`` is your home folder when that is this one."""

    return _source("local", path, label, mode=mode)


def s3(
    url: str,
    *,
    region: str | None = None,
    endpoint: str | None = None,
    access_key: Secret | None = None,
    secret_key: Secret | None = None,
    profile: str | None = None,
    label: str | None = None,
) -> DataSource:
    """A bucket, or a folder of one: ``s3://bucket/folder``. Always read only.

    A public one needs nothing more. A private one takes ``access_key`` and ``secret_key``,
    or the name of an AWS ``profile`` on the machine CLIO runs on.
    """

    if not url.startswith("s3://"):
        raise ValueError(f"s3 takes an address such as s3://bucket/folder; got {url!r}")
    if (access_key is None) != (secret_key is None):
        raise ValueError("s3 takes access_key and secret_key together")
    if profile and access_key is not None:
        raise ValueError("s3 takes a profile, or access_key and secret_key; not both")
    access = "keys" if access_key is not None else "profile" if profile else "anonymous"
    return _source(
        "s3",
        url,
        label,
        credentials={"access_key_id": access_key, "secret_access_key": secret_key},
        s3_access=access,
        s3_region=region,
        s3_endpoint_url=endpoint,
        s3_profile=profile,
    )


def sftp(
    target: str,
    *,
    profile: str | None = None,
    password: Secret | None = None,
    private_key: Secret | None = None,
    passphrase: Secret | None = None,
    label: str | None = None,
    mode: SourceMode = "read_only",
) -> DataSource:
    """A folder on another machine over SSH: ``polaris:/lus/grand/runs``.

    The host is a name of the SSH configuration of the machine CLIO runs on, or
    ``user@host``. Its own key or agent signs in, unless a ``password`` or a
    ``private_key`` is given. A host that asks for a code cannot be used by a script.
    """

    host, _, path = target.partition(":")
    if not host.strip() or not path.strip():
        raise ValueError(f"sftp takes host:/folder; got {target!r}")
    if password is not None and private_key is not None:
        raise ValueError("sftp takes a password or a private_key; not both")
    how = "password" if password is not None else "key" if private_key is not None else "configured"
    return _source(
        "sftp",
        path,
        label,
        mode=mode,
        credentials={"password": password, "private_key": private_key, "passphrase": passphrase},
        ssh_profile=profile or host,
        ssh_origin="clio",
        ssh_authentication=how,
    )


def github(
    url: str, *, ref: str | None = None, label: str | None = None, mode: SourceMode = "read_only"
) -> DataSource:
    """A GitHub repository, at a branch, a tag or a commit.

    A public one needs nothing more; a private one needs the server's GitHub sign-in.
    """

    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError(f"github takes the repository's address; got {url!r}")
    return _source("github", url, label, mode=mode, github_ref=ref)


def globus(
    collection: str,
    path: str = "/",
    *,
    label: str | None = None,
    mode: SourceMode = "read_only",
) -> DataSource:
    """A folder of a Globus collection, by the collection's id. Needs the Globus sign-in."""

    if not collection.strip():
        raise ValueError("globus takes a collection's id")
    return _source("globus", path, label or collection, mode=mode, collection_id=collection)


def drive(folder: str, *, label: str | None = None, mode: SourceMode = "read_only") -> DataSource:
    """A Google Drive folder, by its address or id. Needs the Google Drive sign-in."""

    return _source("google_drive", folder, label, mode=mode)


def obsidian(vault: str | os.PathLike[str], *, label: str | None = None) -> DataSource:
    """An Obsidian vault: its folder on the machine CLIO runs on."""

    return _source("obsidian", vault, label)


def ndp(
    dataset: str, resources: Sequence[str], *, endpoint: str = "", label: str | None = None
) -> DataSource:
    """Resources of a dataset in the National Data Platform's catalog.

    ``dataset`` is its name or id, and ``resources`` names or ids of what to use of it.
    Protected data needs the NDP sign-in.
    """

    if isinstance(resources, str) or not resources:
        raise ValueError("ndp takes the resources to use, as a list of their names or ids")
    made = _source("ndp", dataset, label, endpoint=endpoint)
    return DataSource(
        "ndp", made.root, made.label, configuration=made.configuration, resources=tuple(resources)
    )


# --------------------------------------------------------------------------- #
# attaching
# --------------------------------------------------------------------------- #


def attach(client: ClioClient, workspace_id: str, sources: Sequence[DataSource]) -> list[Source]:
    """Attach what the workspace lacks of ``sources``; every one of them, in order.

    Raises:
        DataSourceUnavailable: The server cannot attach one; the message says why.
    """

    if not sources:
        return []
    there = client.sources.list(workspace_id)
    found: list[Source] = []
    for wanted in sources:
        existing = next((row for row in there if _same(client, wanted, row)), None)
        try:
            if existing is None:
                row = _add(client, workspace_id, wanted)
                there.append(row)
            elif not existing.connected:
                row = client.sources.reconnect(workspace_id, existing.id)
            else:
                row = existing
        except ClioAPIError as exc:
            raise DataSourceUnavailable(
                f"CLIO could not attach the data source {wanted}: {exc.info.message}"
            ) from exc
        found.append(row)
    return found


def link(client: ClioClient, session_id: str, sources: Sequence[Source]) -> None:
    """Show the files of each folder among ``sources`` to the session's agent, and wait.

    Reads their list of files again, so a file added since the last run is there. The files
    of another provider are not listed: a bucket may hold millions, and the agent downloads
    what it needs of one.

    Raises:
        DataSourceUnavailable: The files of one could not be listed; the message says why.
    """

    for source in sources:
        if source.provider not in ("local", "obsidian"):
            continue
        try:
            row = client.sources.link(source.workspace_id, source.id, session_id=session_id)
            work = row.indexing_operation
            if work is not None and work.task_handle:
                client.tasks.wait(session_id, work.task_handle, timeout=_LINK_S)
            done = client.sources.operations(source.workspace_id, source.id)
            work = next((op for op in done if work is not None and op.id == work.id), work)
        except ClioAPIError as exc:
            raise DataSourceUnavailable(
                f"CLIO could not list the files of {source.root}: {exc.info.message}"
            ) from exc
        if work is not None and work.state != "completed":
            why = work.error or f"it is still {work.state} after {_LINK_S:.0f} s"
            raise DataSourceUnavailable(f"CLIO could not list the files of {source.root}: {why}")


def _root(client: ClioClient, wanted: DataSource) -> str:
    """Where ``wanted`` is, as the server on this machine or another is told it."""

    here = client._in_process or client.options.is_local
    if wanted.provider in ("local", "obsidian") and here:
        return str(Path(wanted.root).expanduser().resolve())
    return wanted.root


def _same(client: ClioClient, wanted: DataSource, row: Source) -> bool:
    """Whether ``row`` is ``wanted``: its provider, its place, and which one of it."""

    has = (row.model_extra or {}).get("configuration") or {}
    which = {key: value for key, value in wanted.configuration.items() if key in _WHICH}
    if wanted.provider == "ndp":
        return False  # the server gives the same selection the same source
    return (
        row.provider == wanted.provider
        and row.mode == wanted.mode
        and row.root.rstrip("/") == _root(client, wanted).rstrip("/")
        and all(str(has.get(key) or "") == value for key, value in which.items())
    )


def _add(client: ClioClient, workspace_id: str, wanted: DataSource) -> Source:
    if wanted.provider == "ndp":
        return _add_ndp(client, workspace_id, wanted)
    provider: Any = wanted.provider
    return client.sources.add(
        workspace_id,
        provider,
        _root(client, wanted),
        label=wanted.label,
        mode=wanted.mode,
        configuration=wanted.configuration,
        credentials=dict(wanted.credentials) or None,
    )


def _add_ndp(client: ClioClient, workspace_id: str, wanted: DataSource) -> Source:
    from clio_agent.client.api._base import LONG_REQUEST_S  # noqa: PLC0415
    from clio_agent.client.api.sources import Source  # noqa: PLC0415

    def send(path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = client._request("POST", path, json=body, timeout=LONG_REQUEST_S)
        return dict(response.json())

    endpoint = wanted.configuration.get("endpoint", "")
    query = {"query": wanted.root, "endpoint_id": endpoint, "limit": 100}
    rows = send("/v1/storage/ndp/search", query).get("datasets") or []
    row = next((r for r in rows if wanted.root in (r.get("id"), r.get("name"))), None)
    if row is None:
        raise DataSourceUnavailable(
            f"The NDP catalog has no dataset named {wanted.root!r}. Give its name or id as the "
            "catalog has it."
        )
    ids: list[str] = []
    for name in wanted.resources:
        match = [r for r in row["resources"] if name in (r.get("id"), r.get("name"), r.get("path"))]
        if not match:
            has = ", ".join(str(r.get("name") or r.get("id")) for r in row["resources"][:20])
            raise DataSourceUnavailable(
                f"The NDP dataset {wanted.root} has no resource {name!r}. It has: {has}."
            )
        ids.append(str(match[0]["id"]))
    body = {"endpoint_id": row["endpoint"]["id"], "dataset_id": row["id"], "resource_ids": ids}
    return Source.model_validate(send(f"/v1/workspaces/{workspace_id}/sources/ndp", body))


__all__ = [
    "SIGN_INS",
    "DataSource",
    "DataSourceUnavailable",
    "attach",
    "drive",
    "folder",
    "github",
    "globus",
    "link",
    "ndp",
    "obsidian",
    "s3",
    "sftp",
]
