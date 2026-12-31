"""Flows: an agent's orchestration program, run on the task layer.

See ``docs/design/sdk/orchestration-semantics.md``. A flow is a :class:`clio.Flow`
contributed by a plugin (``react``, the default, is the runtime's own);
:mod:`clio_agent.flows.runner` runs the agent's selected flow for a turn, and
:mod:`clio_agent.flows.context` gives it the ``ctx`` primitives, each an ordinary CLIO task.
"""

from __future__ import annotations

#: The default flow's id: the runtime provides it, whatever plugins an agent carries.
REACT = "react"
#: The flows nobody starts by name: the agent's own loop, and what runs a workflow.
INTERNAL_FLOWS = frozenset({REACT, "workflow"})
