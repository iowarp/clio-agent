"""The code plugin: CLIO's coding engine as a defined subagent.

Every agent carries it (``Agent.plugins``); an agent delta can drop it.
"""

from clio_agent.sdk import Plugin


class Code(Plugin):
    id = "code"
    version = "1.0.0"
