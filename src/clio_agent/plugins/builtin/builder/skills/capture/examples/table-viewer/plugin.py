"""A viewer for ``.csv`` files. The page reads the open file itself, so there is no function."""

from clio import Plugin, Viewer


class TableViewer(Plugin):
    """Shows a CSV file as a table that can be sorted by any column."""

    viewers = [
        Viewer(
            "table",
            title="Sortable table",
            icon="table",
            files=["*.csv"],
            page="views/table.html",
        )
    ]
