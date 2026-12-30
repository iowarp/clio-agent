"""The earlier name of :mod:`clio`, CLIO's SDK: write ``from clio import ...``.

Kept so marketplaces and plugins written before the SDK moved to ``clio`` keep
loading. Every name here, and each submodule (``clio_agent.sdk.flow`` and the rest),
is the same object as in ``clio``: a class an old marketplace subclasses is the class
the runtime checks against.
"""

from clio import (
    HOOK_EVENTS,
    Agent,
    AgentDefinitionError,
    AgentSpec,
    Flow,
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
