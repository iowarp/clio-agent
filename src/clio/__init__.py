"""``clio``: define CLIO agents and run them from Python, in one namespace.

Installed by ``pip install clio-agent`` (the PyPI name ``clio`` is an unrelated
package). Everything a script or a plugin author uses is here:

- **Running**: :class:`ClioClient`, :class:`ClioOptions`, :class:`RunResult`, the
  typed API and its errors (:mod:`clio_agent.client`).
- **Models**: one class per provider in CLIO's catalog (:class:`ClaudeCode`,
  :class:`Anthropic`, :class:`OpenAI`, ...), all :class:`Provider`.
- **Authoring**: :class:`Agent`, :class:`Plugin`, :func:`tool`, :func:`hook`,
  :class:`Flow`, ... (``clio.agent``, ``clio.plugin``, ...). Plugins hold all content;
  agents hold only their flow, identity, plugin selection and model requirements
  (``docs/design/sdk/agent-sdk.md``). ``clio.Agent`` is the class an agent subclasses;
  a row of ``ClioClient.agents()`` is :class:`AgentInfo`. ``clio_agent.sdk`` is this
  SDK's earlier name, kept for marketplaces written against it.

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

from clio.agent import Agent, AgentDefinitionError, AgentSpec
from clio.hooks import HOOK_EVENTS, HookEvent, hook
from clio.model import Prefers, Requires
from clio.plugin import Pack, Plugin
from clio.subagent import PromptFile, Subagent
from clio.tools import host_call, native_tool, tool
from clio.versions import PluginRef
from clio.workflow import Step, Workflow, WorkflowError
from clio_agent.client import *  # noqa: F403 - the run surface and provider classes
from clio_agent.client import __all__ as _client_names

if TYPE_CHECKING:
    from clio.flow import Flow as Flow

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
__all__ += _client_names


def __getattr__(name: str) -> object:
    # ``Flow`` is a dspy.Module: loaded on first use so ``import clio`` stays light.
    if name == "Flow":
        from clio.flow import Flow  # noqa: PLC0415

        return Flow
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
