"""The builder plugin: CLIO makes the plugins a person asks for, or turns sessions into them.

Every agent carries it beside ``guide``, which it requires; an agent delta can drop it.
"""

from clio import Plugin


class Builder(Plugin):
    id = "builder"
    version = "1.0.0"
    requires = ["guide"]
