"""The folder a run works in: the one given, the script's current one, or a :class:`Scratch`."""

from __future__ import annotations

import dataclasses
import logging
import os
import shutil
import tempfile
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from clio.settings import SettingValue

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient

logger = logging.getLogger("clio_agent.client")

#: Deleting a workspace first stops what its sessions still run.
_DELETE_TIMEOUT_S = 90.0
_DEFAULT_WORKSPACE = "ws_default"


class Scratch:
    """A new empty folder as the workspace, for one agent instance.

    Every run of the instance works in it. When the instance closes, or the script exits,
    the folder, its workspace in CLIO and the sessions that ran there are removed::

        with Triage(workspace=Scratch()) as triage:
            triage.run("...")
    """

    def __repr__(self) -> str:
        return "Scratch()"


def check(value: Any) -> Any:
    """``value`` when it can be a workspace.

    Raises:
        TypeError: It is not a path or a :class:`Scratch`.
        ValueError: It is an empty path.
    """

    if isinstance(value, Scratch):
        return value
    if not isinstance(value, str | os.PathLike):
        raise TypeError(f"workspace takes a folder's path or Scratch(); got {value!r}")
    if not str(value).strip():
        raise ValueError("workspace must name a folder; leave it out for the current one")
    return value


class ScratchFolders:
    """The scratch folders one agent instance made."""

    def __init__(self) -> None:
        self._made: dict[tuple[int, int], tuple[str, str]] = {}
        self._remove: list[Callable[[], None]] = []

    def workspace(self, scratch: Scratch, client: ClioClient) -> tuple[str, str]:
        """``(workspace id, folder)`` for ``scratch`` on ``client``'s server, made once.

        Raises:
            ValueError: The server is on another machine, where this script can make no
                folder and remove none.
        """

        key = (id(scratch), id(client))
        if key in self._made:
            return self._made[key]
        if not client.options.is_local:
            raise ValueError(
                "workspace=Scratch() needs a CLIO server on this machine: the server at "
                f"{client.options.base_url} keeps its files on its own. Give the path of a "
                "folder there."
            )
        folder = os.path.realpath(tempfile.mkdtemp(prefix="clio-scratch-"))
        try:
            workspace = client._workspace(folder)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        self._made[key] = workspace

        def remove() -> None:
            if self._made.pop(key, None) is not None:
                _remove(client, *workspace)

        self._remove.append(remove)
        client._before_close.append(remove)
        return workspace

    def close(self) -> None:
        """Remove every folder made, with its workspace. Doing it twice does nothing."""

        while self._remove:
            self._remove.pop()()


def _remove(client: ClioClient, workspace_id: str, folder: str) -> None:
    from clio_agent.client.errors import ClioSDKError  # noqa: PLC0415 - the client's code

    client._workspace_ids.pop(folder, None)
    try:
        path = f"/v1/workspaces/{workspace_id}"
        client._request("DELETE", path, timeout=_DELETE_TIMEOUT_S)
    except (ClioSDKError, RuntimeError) as exc:  # RuntimeError: the client was closed
        logger.warning(
            "the workspace of scratch folder %s stays in CLIO reason=scratch_workspace_not_removed "
            "error=%s",
            folder,
            exc,
        )
    try:
        shutil.rmtree(folder)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning(
            "scratch folder %s was not removed reason=scratch_folder_not_removed error=%s; "
            "delete it yourself",
            folder,
            exc,
        )


def place(
    setting: SettingValue | None, client: ClioClient, scratch: ScratchFolders
) -> tuple[str, SettingValue]:
    """The workspace id of a run on ``client``'s server, and its folder there with its source.

    With none given it is the folder the script runs from; on another machine, where that
    folder does not exist, the server's own default workspace.
    """

    if setting is None and not client.options.is_local:
        default = client.workspaces.get(_DEFAULT_WORKSPACE)
        return default.id, SettingValue(default.root_path, "server")
    if setting is not None and isinstance(setting.value, Scratch):
        workspace_id, folder = scratch.workspace(setting.value, client)
        return workspace_id, SettingValue(folder, setting.source)
    given, source = (setting.value, setting.source) if setting else (".", "default")
    options = dataclasses.replace(client.options, workspace=os.fspath(given))
    workspace_id, folder = client._workspace(options.workspace_path())
    return workspace_id, SettingValue(folder, source)


__all__ = ["Scratch", "ScratchFolders", "check", "place"]
