"""Hooks: functions CLIO calls as the agent works, which can change what it does.

A plugin lists them on its class, and a released plugin has them in
``ai.iowarp.clio/hooks/*.py``::

    @hook(On.tool_call, title="Ask before deleting files", tools=[shell.tools.shell_bash],
          may=[Power.ask])
    def confirm_delete(ev):
        "Asks before a command that deletes files."
        if DANGEROUS.search(ev.arguments["command"]):
            return hook.ask("This command deletes files. Run it?")

:class:`On` names the moments, and each has an event class with typed fields
(:mod:`clio.hooks.events`). A hook may be ``async``. It returns ``None`` to let things be, one
action or a list of them: ``hook.deny``, ``hook.ask``, ``hook.change``, ``hook.answer``,
``hook.add``, ``hook.route``, ``hook.again``, ``hook.compact``, ``hook.finish``,
``hook.follow_up``, ``hook.note``, ``hook.check``, ``hook.revise``. ``may`` lists the ones it
uses; one that is not listed, or that the moment does not take, is refused.

Every hook has an id, ``<plugin>.<function name>`` unless ``id=`` says
otherwise, so ``before=`` and ``after=`` can reference it. Resolution orders
hooks from child to parent (the plugins a subclass or a user delta adds run
before the ones its parent carried), applies ``before``/``after``, and rejects a
cycle.

Hooks written before the actions existed return ``hook.allow(context)``, ``hook.deny(reason)``,
``hook.replace(output)`` or the mapping they make (``decision``, ``reason``,
``additional_context``), or raise :class:`PermissionError` to deny with that message. All of
this still works. So does what an ``answer`` hook returned: ``note`` (a line shown under the
answer), ``check`` (``{"passed": bool, "text": str}``) and ``answer`` (a replacement, shown as
a revision with ``reason``)::

    @hook("answer")
    def cite_check(ev):
        if "http" not in (ev.answer or ""):
            return {"check": {"passed": False, "text": "No source is cited."}}

``fail_closed`` says what an exception inside a hook does: ``True`` stops what it was asked
about, else that goes on as if the hook were not there. A script's own hook (``hooks = [...]``
on an ``Agent`` class) also has it decide what happens when the script is not running:
``True`` refuses, and otherwise the hook is skipped.

This package needs the standard library only, so a plugin's own process can load it.
"""

from clio.hooks.calls import ArtifactEdge, ArtifactUse, CallRecord, ContextSize
from clio.hooks.events import EVENT_OF, HookEvent
from clio.hooks.points import HOOK_EVENTS, On
from clio.hooks.spec import HookSpec, hook
from clio.hooks.view import ModelView, ViewError, ViewRole
from clio.hooks.words import (
    CallOrigin,
    CallStatus,
    ChangeField,
    CompactReason,
    ForkKind,
    HookMode,
    Power,
    PromptSource,
    Purpose,
    Shows,
    TurnKept,
    TurnStatus,
    Unattended,
)

__all__ = [
    "EVENT_OF",
    "HOOK_EVENTS",
    "ArtifactEdge",
    "ArtifactUse",
    "CallOrigin",
    "CallRecord",
    "CallStatus",
    "ChangeField",
    "CompactReason",
    "ContextSize",
    "ForkKind",
    "HookEvent",
    "HookMode",
    "HookSpec",
    "ModelView",
    "On",
    "Power",
    "PromptSource",
    "Purpose",
    "Shows",
    "TurnKept",
    "TurnStatus",
    "Unattended",
    "ViewError",
    "ViewRole",
    "hook",
]
