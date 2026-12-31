"""A plugin whose pages are made of CLIO's own parts, without a build step. A test fixture.

``views/samples.js`` imports React and the parts from the view kit, and ``views/solid.js`` its 3D
viewport; gact-tui's ``journey-plugin-view.spec.ts`` uses both. ``views/cells.js`` is plain HTML and
edits: what is typed into its table is offered to the person's Save, which
``journey-view-save.spec.ts`` presses.
"""

from clio import Plugin, Tab, Viewer


class SampleBench(Plugin):
    """The samples of a survey by depth, a viewer for their scans and an editor of their tables."""

    id = "sample-bench"
    title = "Sample bench"
    version = "1.0.0"
    tabs = [Tab("samples", title="Samples", icon="list", page="views/samples.html")]
    viewers = [
        Viewer("solid", title="Solid", files=["*.scan"], page="views/solid.html"),
        Viewer(
            "cells",
            title="Cells",
            icon="table",
            files=["*.cells"],
            companions=["*.log"],
            page="views/cells.html",
            edits=True,
        ),
    ]
