"""The stream tools: open a stream, read its state and newest entries, stop it."""

from clio import Plugin, native_tool


class Streaming(Plugin):
    """Streams: named artifacts whose entries live in clio-core, written many times a second by
    a script, shown live in the side panel and by the dashboards bound to them (open_stream,
    read_stream, stop_stream and the stream binding in run_python)."""

    title = "Streams"
    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["streams", "live", "monitoring", "dashboards"]
    tools = [
        native_tool("open_stream"),
        native_tool("read_stream"),
        native_tool("stop_stream"),
    ]
