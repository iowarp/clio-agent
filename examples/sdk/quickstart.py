"""The README's first script: an agent that calls a function here and returns typed data.

    python quickstart.py

It needs the Claude Code CLI, signed in on this machine. For another provider, change the
``model`` line, for example to ``Anthropic("claude-sonnet-5-5")``.
"""

from clio import ClaudeCode, tool
from clio.marketplace.default import StandardAgent

LEVELS = {"boise": [2.1, 2.2, 2.4, 2.9], "payette": [1.8, 1.9, 1.7, 1.6]}


@tool(read_only=True)
def gauge_levels(river: str) -> list[float]:
    """Daily water levels, in metres, of one river: boise or payette."""
    return LEVELS[river]


class Hydrologist(StandardAgent):
    """A hydrologist who reads river gauges."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    tools = [gauge_levels]
    output_schema = dict[str, float]


result = Hydrologist.run("How far did each river rise or fall, first day to last?")
print(result.text)
print(result.output)  # for example {'boise': 0.8, 'payette': -0.2}
