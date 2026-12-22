"""The core plugin: carried by every agent whose class does not leave it out."""

from clio import Plugin


class Core(Plugin):
    id = "core"
    version = "1.0.0"
