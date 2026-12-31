"""What ``@`` can name in the message box, added by a plugin: a :class:`Mention`.

::

    @view_data("find-runs")
    async def find_runs(request: dict, host: PluginHost):
        "The runs whose name has the typed text in it."
        rows = (await host.records.query("run")).records
        return [{"id": row.id, "title": row.body["name"]} for row in rows
                if request["text"].lower() in row.body["name"].lower()]

    @view_data("describe-run")
    async def describe_run(request: dict, host: PluginHost):
        "What the agent reads about the run the person picked."
        run = await host.records.get(request["id"])
        return {"title": run.body["name"], "text": f"The run {run.id}: {run.body['summary']}"}

    class Lab(Plugin):
        "Keeps the lab's runs."

        mentions = [Mention("run", title="Runs", find=find_runs, describe=describe_run)]
        data = [find_runs, describe_run]

``@`` then has a group "Runs". With ``files``, a mention is about places inside those files
instead: ``@run.h5::/entry/data`` names one, and ``host.file`` is the file.

Both functions are data functions: they read, change nothing and never ask the person anything.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field

from clio._paths import Place, placed
from clio.errors import PluginDefinitionError
from clio.views import DataSpec, checked_labels, checked_patterns


@dataclass(frozen=True)
class Mention:
    """A kind of thing ``@`` can name, or the places inside a type of file.

    ``find`` gets ``{"text": ...}``, what the person typed, and gives a list of what fits, best
    first, each ``{"id": ..., "title": ..., "detail": ..., "inside": ...}``. Only ``id`` is
    needed: ``title`` is what the menu shows for it, ``detail`` tells it from the others, and
    ``inside=True`` says that more can be listed below it.

    ``describe`` gets ``{"id": ...}``, what was picked, and gives ``{"text": ...}``, what the
    agent reads about it. ``title`` names it in the message, and ``file`` is the path of a file
    of the workspace to give the agent with it.

    With ``files`` the text and the id are a place in the file, with ``/`` between its levels.
    ``/entry/da`` is typed for what is in ``/entry`` and has ``da`` in its name.

    Attributes:
        id: Its name in the plugin: lowercase letters, digits and ``-``, at most 32.
        title: What the group in the menu says, at most 40 characters.
        find: The data function that lists what fits the typed text.
        describe: The data function that says what the picked one is.
        files: The names of the files it finds places in, as patterns: ``["*.h5"]``.
        icon: The name of an icon.
        titles: The title in other languages, such as ``{"es": "Ejecuciones"}``.
    """

    id: str
    _: KW_ONLY
    title: str
    find: DataSpec
    describe: DataSpec
    files: Sequence[str] = ()
    icon: str = ""
    titles: Mapping[str, str] = field(default_factory=dict, hash=False)
    _place: Place = placed()

    def __post_init__(self) -> None:
        where = checked_labels(self)
        object.__setattr__(self, "files", checked_patterns(where, "files", self.files))
        for name in ("find", "describe"):
            if not isinstance(getattr(self, name), DataSpec):
                raise PluginDefinitionError(
                    f"{where}: {name} is a function with @view_data; got {getattr(self, name)!r}"
                )


__all__ = ["Mention"]
