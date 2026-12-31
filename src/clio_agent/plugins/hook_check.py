"""What ``plugin check`` says of how a behavior fails: the choice its author has to make.

A behavior that fails has said nothing, and the work goes on, unless it has ``fail_closed=True``.
For one that may refuse, either can be right, so its author says which. Where nothing can be
stopped, ``fail_closed=True`` promises what does not happen.
"""

from __future__ import annotations

from pathlib import Path

from clio.hooks.words import Power
from clio_agent.hooks._points import WhenItFails, point_of
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import HookPart
from clio_agent.plugins.findings import Finding, FindingCode
from clio_agent.plugins.records import Diagnostic, PluginRecord
from clio_agent.plugins.source import PluginSource

#: What ``fail_closed=True`` does at a point, for the author who chooses.
_CLOSED = {
    WhenItFails.refuse: "to refuse then",
    WhenItFails.withhold: "to withhold the content then",
}


def failure_diagnostics(record: PluginRecord) -> list[Diagnostic]:
    """The behaviors of a plugin whose author has not said, or cannot say, what a failure does."""

    if record.format != "agent-plugins" or not record.valid:
        return []
    parts = PluginClassReader().read(PluginSource.at(Path(record.root))).of(HookPart)
    found = [finding for part in parts if (finding := _of(part)) is not None]
    return [finding.diagnostic(record.id, "warning") for finding in found]


def _of(part: HookPart) -> Finding | None:
    fails = point_of(part.point.value).fails
    if fails is WhenItFails.nothing:
        if not part.fail_closed:
            return None
        return Finding(
            code=FindingCode.hook_failure_stops_nothing,
            message=f"`{part.name}` has fail_closed=True, and at On.{part.point.name} there is "
            "nothing to stop: the work goes on when it fails.",
            file=part.file,
            line=part.line,
            fix="Leave fail_closed out.",
        )
    unsaid = part.fail_closed is None and part.declares_powers
    if not unsaid or Power.deny.value not in {power.value for power in part.powers}:
        return None
    return Finding(
        code=FindingCode.hook_failure_unsaid,
        message=f"`{part.name}` may refuse, and does not say what happens when it fails itself.",
        file=part.file,
        line=part.line,
        fix=f"Add fail_closed=True {_CLOSED[fails]}, or fail_closed=False to let the work go on.",
    )


__all__ = ["failure_diagnostics"]
