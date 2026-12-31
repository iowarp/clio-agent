"""A plugin whose page is made of CLIO's own parts, without a build step. A test fixture.

``views/samples.js`` imports React and the parts from the view kit; gact-tui's
``journey-plugin-view.spec.ts`` uses it.
"""

from clio import Plugin, Tab


class SampleBench(Plugin):
    """The samples of a survey, by depth."""

    id = "sample-bench"
    title = "Sample bench"
    version = "1.0.0"
    tabs = [Tab("samples", title="Samples", icon="list", page="views/samples.html")]
