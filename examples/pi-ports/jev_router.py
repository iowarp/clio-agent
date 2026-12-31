"""Plans on a strong model and carries the plan out on a cheaper one.

A port of pi's ``jev-router``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/jev-router.ts
"""

from clio import (
    Capability,
    On,
    Plugin,
    PluginHost,
    Power,
    Purpose,
    Role,
    RoleKind,
    Setting,
    hook,
)
from clio.hooks import ViewRole
from clio.host import CompletionRequest, HostError

EDITS = ("fs_write_file", "fs_edit_file")
QUESTION = """\
How demanding is the software engineering work requested in the text?
standard: Ordinary features, fixes, reviews, or questions
complex: Subtle design, cross-cutting changes, or hard debugging"""


def this_turn(view):
    """The person's last message, and what came after it."""
    at = max((n for n, m in enumerate(view.messages) if m.role is ViewRole.user), default=0)
    return view.messages[at], view.messages[at + 1 :]


async def planning_model(ev, host: PluginHost) -> dict:
    """The model that plans: the strong one for complex work."""
    strong = await host.settings.get("complex_model")
    standard = await host.settings.get("standard_model")
    if ev.previous_model in (strong, standard):  # no cache is lost by going on with it
        return {"model": ev.previous_model, "why": "it was in use"}
    asked = this_turn(ev.view)[0].text[:16_000]
    request = CompletionRequest(asked, instructions=QUESTION, labels=("standard", "complex"))
    try:
        rated = await host.models.complete("complexity", request)
    except HostError as error:
        return {"model": standard, "why": f"the work could not be rated: {error}"}
    return {"model": strong if rated.label == "complex" else standard, "why": rated.label}


@hook(
    On.before_model,
    title="Pick the model",
    may=[Power.route],
    purposes=[Purpose.agent, Purpose.compaction],
)
async def pick(ev, host: PluginHost):
    """Plans on one model, and goes to the cheaper one after the first edit."""
    cheap = await host.settings.get("implementation_model")
    if ev.purpose != Purpose.agent:
        return hook.route(cheap)
    last = await host.records.tail("phase")
    phase = last[0].body if last else None
    if phase is None:
        phase = {"phase": "planning", **await planning_model(ev, host)}
        await host.records.append("phase", phase)
    elif phase["phase"] == "planning" and any(
        part.type == "tool_result" and part.tool in EDITS and not part.is_error
        for message in this_turn(ev.view)[1]
        for part in message.parts
    ):
        phase = {"phase": "implementation", "model": cheap, "why": "the first edit was made"}
        await host.records.append("phase", phase)
    return hook.route(phase["model"])


class JevRouter(Plugin):
    """Plans on a strong model, and has a cheaper one do the work after the first edit."""

    hooks = [pick]
    roles = {
        "complexity": Role("Says how demanding the work is", kind=RoleKind.classifier),
    }
    settings = [
        Setting("complex_model", "Plans complex work", "codex/gpt-5.6-sol"),
        Setting("standard_model", "Plans ordinary work", "codex/gpt-5.6-terra"),
        Setting("implementation_model", "Carries the plan out", "codex/gpt-5.6-luna"),
    ]
    capabilities = [Capability.models, Capability.records, Capability.settings]
