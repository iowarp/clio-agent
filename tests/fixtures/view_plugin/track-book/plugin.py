"""A second plugin with a viewer for the files of ``field-lab``. A test fixture.

gact-tui's ``journey-open-with.spec.ts`` saves it in My plugins and accepts it there: its tab and
its page in the left bar then appear, and its viewer stands beside the one of ``field-lab`` in
Open with. ``views/list.js`` answers ``clio/unsupported`` for a file cut off in the middle.
"""

from clio import Plugin, Tab, Viewer


class TrackBook(Plugin):
    """Lists the heights of recorded tracks."""

    id = "track-book"
    title = "Track book"
    version = "1.0.0"
    tabs = [
        Tab("book", title="Track book", icon="list", page="views/book.html"),
        Tab("shelf", title="Track shelf", icon="list", page="views/book.html", navigation=True),
    ]
    viewers = [Viewer("list", title="Track list", files=["*.track"], page="views/list.html")]
