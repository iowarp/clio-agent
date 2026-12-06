"""``clio``: define CLIO agents and run them from Python, in one namespace.

Installed by ``pip install clio-agent`` (the PyPI name ``clio`` is an unrelated
package). Everything a script or a plugin author uses is here:

- **Running**: :class:`ClioClient`, :class:`ClioOptions`, :class:`RunResult`, the
  typed API and its errors (:mod:`clio_agent.client`).
- **Models**: one class per provider in CLIO's catalog (:class:`ClaudeCode`,
  :class:`Anthropic`, :class:`OpenAI`, ...), all :class:`Provider`.
- **Authoring**: :class:`Agent`, :class:`Plugin`, :func:`tool`, :func:`hook`,
  :class:`Flow`, ... (:mod:`clio_agent.sdk`). ``clio.Agent`` is the class an agent
  subclasses; a row of ``ClioClient.agents()`` is :class:`AgentInfo`.

Importing ``clio`` loads no server code and no model engine (``Flow`` loads its
engine on first use).

Example:
    >>> from clio import Agent, ClaudeCode, ClioClient, ClioOptions
    >>> class Triage(Agent):
    ...     id = "triage"
    ...     role = "a bug triager that reproduces a report and fixes it"
    ...     plugins = Agent.plugins + ["workspace", "shell"]
    >>> options = ClioOptions(agent=Triage, provider=ClaudeCode(model="claude-sonnet-5-5"))
    >>> with ClioClient(options=options) as c:
    ...     print(c.run("parse_duration('1h30m') returns 1800").text)
"""

from typing import TYPE_CHECKING

from clio_agent.client import *  # noqa: F403 - the run surface and provider classes
from clio_agent.client import __all__ as _client_names
from clio_agent.sdk import (
    HOOK_EVENTS,
    Agent,
    AgentDefinitionError,
    AgentSpec,
    HookEvent,
    Pack,
    Plugin,
    PluginRef,
    Prefers,
    PromptFile,
    Requires,
    Step,
    Subagent,
    Workflow,
    WorkflowError,
    hook,
    host_call,
    native_tool,
    tool,
)

if TYPE_CHECKING:
    from clio_agent.sdk.flow import Flow as Flow

__all__ = [
    "HOOK_EVENTS",
    "Agent",
    "AgentDefinitionError",
    "AgentSpec",
    "Flow",
    "HookEvent",
    "Pack",
    "Plugin",
    "PluginRef",
    "Prefers",
    "PromptFile",
    "Requires",
    "Step",
    "Subagent",
    "Workflow",
    "WorkflowError",
    "hook",
    "host_call",
    "native_tool",
    "tool",
]
# ``Agent`` is the SDK class here; the client's listing row is ``AgentInfo``.
__all__ += [name for name in _client_names if name != "Agent"]


def __getattr__(name: str) -> object:
    # ``Flow`` is a dspy.Module: loaded on first use so ``import clio`` stays light.
    if name == "Flow":
        from clio_agent.sdk.flow import Flow  # noqa: PLC0415

        return Flow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
