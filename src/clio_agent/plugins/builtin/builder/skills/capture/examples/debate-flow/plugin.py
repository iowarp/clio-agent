"""A flow is written in a module of its own, because the server imports that one."""

from clio import Plugin

from .debate import Debate


class DebateFlow(Plugin):
    """Two sides argue a question in rounds; a judge decides."""

    flows = [Debate]
