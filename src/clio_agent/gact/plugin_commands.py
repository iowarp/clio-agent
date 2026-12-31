"""Commands of a plugin that run one of its functions (``@command``).

The command table has a row for each (:func:`function_row`), beside the commands that are text.
Running one (:func:`run_function`) calls the function where the plugin's code runs
(:mod:`clio_agent.plugins.running`), with what the person typed after the name and a
``PluginHost`` when it asks for one. No turn has to run. What it returns becomes the command's
``result`` (:mod:`clio_agent.gact.routes.commands`):

================  ====================================================================
``command.note``  ``system_message``: shown in the conversation; the agent does not read it
``command.draft`` ``draft``: text for the message box, kept nowhere
``command.prompt`` ``turn``: the text starts a turn, as a command file's does
nothing           ``done``
================  ====================================================================
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio.commands import CommandAnswer
from clio.host import HostError
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugins.code import PluginCodeError
from clio_agent.plugins.declaration import PartKind
from clio_agent.plugins.running import PartFailed, WorkerUnavailable, run_part

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

__all__ = ["CommandFailed", "function_row", "run_function"]


class CommandFailed(Exception):  # noqa: N818 - says what happened, as ``PartFailed`` does
    """A command's function did not give an answer.

    Attributes:
        reason: ``command_failed`` when the plugin's code raised, else why it could not be
            run: a :class:`~clio_agent.hooks._worker.WorkerProblem` or a finding's code.
        where: The plugin's own line, when it is known.
    """

    def __init__(self, reason: str, message: str, where: str = "") -> None:
        super().__init__(message)
        self.reason, self.where = reason, where


def function_row(record: Mapping[str, Any]) -> dict[str, Any]:
    """The table's row of a command that runs a function, from the resolution's."""

    from clio_agent.gact.runtime.command_table import command_row  # noqa: PLC0415 - it uses this

    name, plugin = str(record["id"]), str(record["plugin"])
    return command_row(
        name,
        plugin,
        kind="command",
        source="plugin",
        plugin=plugin,
        title=str(record.get("title") or f"/{name}"),
        description=str(record.get("description") or ""),
        argument_hint=str(record.get("arguments") or ""),
        aliases=[f"/{alias}" for alias in record.get("aliases") or ()],
        path=str(record["module"]),
        root=str(record.get("root") or ""),
        function=name,
    )


async def run_function(
    app: FastAPI, session_id: str, row: Mapping[str, Any], typed: str
) -> CommandAnswer:
    """What the function of ``row`` answers to ``typed``, the text after the command's name.

    Raises:
        CommandFailed: It gave none, and why.
    """

    from clio_agent.plugin_host import host_for  # noqa: PLC0415 - heavy

    name, plugin = str(row["function"]), str(row["plugin"])
    try:
        host = await run_off_loop(lambda: host_for(plugin, None, session_id, app=app, part=name))
        answer: CommandAnswer = await run_part(host, PartKind.command, name, {"args": typed})
        return answer
    except PartFailed as failed:
        said = f"{failed.code}: {failed}" if failed.code else str(failed)
        raise CommandFailed("command_failed", said, failed.where) from failed
    except WorkerUnavailable as gone:
        raise CommandFailed(str(gone.problem), str(gone), gone.where) from gone
    except PluginCodeError as broken:
        at = broken.finding
        raise CommandFailed(at.code.value, at.message, f"{at.file}:{at.line}") from broken
    except HostError as refused:
        raise CommandFailed(str(refused.reason), str(refused)) from refused
    except Exception as exc:  # noqa: BLE001 - CLIO's own plugins run here: their code failed
        logger.exception("command failed reason=command_failed plugin=%s command=%s", plugin, name)
        raise CommandFailed("command_failed", f"{type(exc).__name__}: {exc}") from exc
