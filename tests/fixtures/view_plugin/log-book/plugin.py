"""A plugin whose viewer saves as the person types. A test fixture.

``views/log.js`` is a text area on the open file. It saves at each pause with ``view.save``, and puts
what somebody else wrote meanwhile into what is being typed: the saving of an editor, without one.
gact-tui's ``journey-view-typing.spec.ts`` types in it.
"""

from clio import Plugin, Viewer
from clio.host import Capability


class LogBook(Plugin):
    """An editor for the log of an observing night that saves as you type."""

    id = "log-book"
    title = "Log book"
    version = "1.0.0"
    capabilities = [Capability.save_changes]
    viewers = [
        Viewer("log", title="Night log", files=["*.night"], page="views/log.html", edits=True)
    ]
