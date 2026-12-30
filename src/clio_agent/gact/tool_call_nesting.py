"""Which tool call a call was made from, for calls made inside another call.

A ``run_code`` script's tool calls are children of its call: it binds its own call id
in :data:`PARENT_CALL_ID` for the calls it dispatches, and the observer stamps
``parent_call_id`` on each child's ``tool.call.started`` payload and live ``tool_call``
part, so readers can nest the rows under the script's.

A model's own tool call is the other kind: its ``tool.call.started`` payload names the
model's call id and the agent context scope that made it (:func:`started_call_fields`).
The step records that call in the scope only when it ends, so after a restart this is
what ties a started call to the context it is missing from
(:mod:`clio_agent.gact.lost_model_calls`).
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from clio_agent.plugin_host._caller import CALLING_PAGE, CALLING_PLUGIN

__all__ = ["PARENT_CALL_ID", "live_call_metadata", "nested_call_fields", "started_call_fields"]

PARENT_CALL_ID: ContextVar[str] = ContextVar("clio_parent_call_id", default="")


def nested_call_fields() -> dict[str, Any]:
    """The call this one was made inside, and the plugin whose code made it, or the page a
    person made it on; ``{}`` for a call of the agent's own."""
    parent, plugin = PARENT_CALL_ID.get(), CALLING_PLUGIN.get()
    page = None if parent or plugin else CALLING_PAGE.get()
    return {
        **({"parent_call_id": parent} if parent else {}),
        **({"calling_plugin": plugin} if plugin else {}),
        **({"page": page.wire()} if page else {}),
    }


def started_call_fields(call_id: str) -> dict[str, Any]:
    """A started call's links: its parent call, or the model call and scope it is.

    ``call_id`` is the observer's id for the call. It is the model's own call only when
    the agent loop's slot reported this id first; a tool that runs other tools keeps
    the slot, so its inner calls are not named as the model's.
    """
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.artifacts.observer_bridge import MODEL_CALL_SLOT  # noqa: PLC0415

    fields = nested_call_fields()
    if "parent_call_id" in fields:
        from clio_agent.gact.approval_wait_timing import register_call_parent  # noqa: PLC0415

        register_call_parent(call_id, str(fields["parent_call_id"]))
    slot = MODEL_CALL_SLOT.get() or {}
    scope = context.active_react_scope()
    if fields or slot.get("call_id") != call_id or not slot.get("model_call_id") or not scope:
        return fields
    return {
        "model_call_id": str(slot["model_call_id"]),
        "context_scope": context.run_keyed_scope(scope),
    }


def live_call_metadata(started_at: str, thought_step_id: str | None) -> dict[str, Any]:
    """The metadata of a live ``tool_call`` part when it starts."""
    return {
        "started_at": started_at,
        "stream_source": "live",
        "telemetry_source": "live_observer",
        **({"thought_step_id": thought_step_id} if thought_step_id else {}),
        **nested_call_fields(),
    }
