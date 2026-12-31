"""Explores without changing anything, writes a plan, and carries it out step by step.

A port of pi's ``plan-mode``:
https://github.com/badlogic/pi-mono/tree/5af5d4a/packages/coding-agent/examples/extensions/plan-mode
"""

import re
from dataclasses import asdict, dataclass, field

from clio import Capability, On, Plugin, PluginHost, Power, Setting, command, hook
from clio.hooks import PromptSource, TurnStatus, ViewRole
from clio.marketplace.default import shell

#: What changes files: the tools that are gone while the agent plans.
EDITS = ("fs_write_file", "fs_edit_file", "fs_git_commit", "run_python", "create_artifact")
CARRY_OUT = "Execute the plan (track progress)"
STAY = "Stay in plan mode"
REFINE = "Refine the plan (say how in the comment)"

MARK = "[PLAN MODE ACTIVE]"
PLANNING = f"""{MARK}
You are in plan mode - a read-only exploration mode for safe analysis.

Restrictions:
- The tools that write and edit files are not there
- The shell runs an allowlist of read-only commands

Ask clarifying questions when something is open.

Create a detailed numbered plan under a "Plan:" header:

Plan:
1. First step description
2. Second step description
...

Do NOT attempt to make changes - just describe what you would do."""

CHANGES_SOMETHING = re.compile(
    r"\b(rm|rmdir|mv|cp|mkdir|touch|chmod|chown|chgrp|ln|tee|truncate|dd|shred|sudo|su|kill"
    r"|pkill|killall|reboot|shutdown|vim?|nano|emacs|code|subl)\b|>"
    r"|\b(npm|yarn|pnpm|pip|apt|apt-get|brew)\s+"
    r"(add|install|uninstall|remove|update|upgrade|ci|link|publish|purge)\b"
    r"|\bgit\s+(add|commit|push|pull|merge|rebase|reset|checkout|branch\s+-d|stash|cherry-pick"
    r"|revert|tag|init|clone)\b"
    r"|\b(systemctl|service)\b.*\b(start|stop|restart|enable|disable)\b",
    re.IGNORECASE,
)
ONLY_READS = re.compile(
    r"\s*((cat|head|tail|less|more|grep|find|ls|pwd|echo|printf|wc|sort|uniq|diff|file|stat|du|df"
    r"|tree|which|whereis|type|env|printenv|uname|whoami|id|date|cal|uptime|ps|top|htop|free|curl"
    r"|jq|awk|rg|fd|bat|eza)\b"
    r"|git\s+(status|log|diff|show|branch|remote|ls-|config\s+--get)"
    r"|(npm|yarn)\s+(list|ls|view|info|search|outdated|audit|why)\b"
    r"|(node|python)\s+--version|sed\s+-n|wget\s+-O\s*-)",
    re.IGNORECASE,
)
STEP = re.compile(r"^\s*\d+[.)]\s+(.+)$", re.MULTILINE)
DONE = re.compile(
    r"\[DONE\s*:?\s*(\d+)\]|\bDone\s*:\s*(\d+)\b"
    r"|\bStep\s*(\d+)\s+(?:is\s+)?(?:done|completed?|finished)\b",
    re.IGNORECASE,
)
ALL_DONE = re.compile(
    r"(all|every)\s+steps?\s+(are\s+|is\s+)?(done|completed?|finished)"
    r"|\bplan\s+(is\s+)?(completed?|done)\b",
    re.IGNORECASE,
)


@dataclass
class Plan:
    """Where the conversation is. The newest record of the plugin holds it."""

    phase: str = "off"  # or planning, or executing
    steps: list[str] = field(default_factory=list)
    done: list[int] = field(default_factory=list)

    @property
    def left(self) -> list[str]:
        """The steps that are not done, with their numbers."""
        return [f"{n}. {s}" for n, s in enumerate(self.steps, 1) if n not in self.done]

    @property
    def is_done(self) -> bool:
        return self.phase == "executing" and not self.left

    def shown(self) -> str:
        marks = {n: "x" if n in self.done else " " for n in range(1, len(self.steps) + 1)}
        return "\n".join(f"{n}. [{marks[n]}] {s}" for n, s in enumerate(self.steps, 1))


async def read(host: PluginHost) -> Plan:
    last = await host.records.tail("plan")
    if last:
        return Plan(**last[0].body)
    return Plan("planning" if await host.settings.get("start_in_plan_mode") else "off")


async def save(host: PluginHost, plan: Plan) -> None:
    await host.records.append("plan", asdict(plan))
    await show(host, plan)


async def show(host: PluginHost, plan: Plan) -> None:
    """The line beside the message box."""
    lines = {"planning": "Planning", "executing": f"{len(plan.done)}/{len(plan.steps)} steps done"}
    await host.session.status(lines.get(plan.phase, ""))


def steps_of(text: str) -> list[str]:
    """The numbered steps under the last ``Plan:`` header."""
    _, header, after = re.sub(r"\*\*(.+?)\*\*", r"\1", text).rpartition("Plan:")
    return [step.strip() for step in STEP.findall(after)] if header else []


@command("plan", title="Switch plan mode on or off")
async def toggle(args: str, host: PluginHost):
    """Switches between exploring without changes and working as usual."""
    plan = Plan("off" if (await read(host)).phase == "planning" else "planning")
    await save(host, plan)
    if plan.phase == "planning":
        return command.note("Plan mode is on. The tools that write files are gone.")
    return command.note("Plan mode is off. Every tool is back.")


@command("todos", title="Show the steps of the plan")
async def todos(args: str, host: PluginHost):
    """Shows the plan and which of its steps are done."""
    plan = await read(host)
    if not plan.steps:
        return command.note("There is no plan yet. Make one with /plan.")
    return command.note(f"The plan:\n{plan.shown()}")


@hook(On.turn_start, title="Brief the agent on the plan", may=[Power.add, Power.change])
async def brief(ev, host: PluginHost):
    """Takes the editing tools away while planning, and says which steps are left after it."""
    plan = await read(host)
    await show(host, plan)
    if plan.phase == "planning":
        left = [tool for tool in ev.tools if tool not in EDITS]
        return [hook.add(PLANNING), hook.change(tools=left)]
    if plan.phase == "executing" and plan.left and ev.source is not PromptSource.plugin:
        steps = "\n".join(plan.left)
        return hook.add(
            f"[EXECUTING PLAN - Full tool access enabled]\n\nRemaining steps:\n{steps}\n\n"
            "Execute each step in order.\n"
            "After completing a step, include a [DONE:n] tag in your response."
        )


@hook(
    On.tool_call,
    title="Only commands that read",
    tools=[shell.tools.shell_bash],
    may=[Power.deny],
    fail_closed=True,
)
async def only_reading(ev, host: PluginHost):
    """Refuses a command that could change something while the agent plans."""
    words = ev.arguments["command"]
    if ONLY_READS.match(words) and not CHANGES_SOMETHING.search(words):
        return
    if (await read(host)).phase == "planning":
        return hook.deny(
            "Plan mode: this command is not on the list of those that only read. The person "
            f"switches plan mode off with /plan.\nCommand: {words}"
        )


@hook(On.before_model, title="Forget that it was planning", may=[Power.change])
async def forget(ev, host: PluginHost):
    """Leaves the notes of plan mode out once it is over."""
    old = [
        part.id
        for message in ev.view.messages
        if message.role is ViewRole.developer
        for part in message.parts
        if part.type == "text" and MARK in part.text
    ]
    if old and (await read(host)).phase != "planning":
        return hook.change(view=ev.view.drop(old))


@hook(On.step_end, title="Mark the steps that are done", may=[])
async def mark(ev, host: PluginHost):
    """Reads [DONE:n] in what the agent says, and counts the steps."""
    plan = await read(host)
    if plan.phase != "executing":
        return
    said = {int(next(filter(None, found))) for found in DONE.findall(f"{ev.thinking}\n{ev.text}")}
    new = {n for n in said if n <= len(plan.steps)} - set(plan.done)
    if new:
        plan.done = sorted({*plan.done, *new})
        await save(host, plan)


@hook(On.answer, title="Say that the plan is done", may=[Power.note])
async def finished(ev, host: PluginHost):
    """Says so under the answer once every step is done, and ends the plan."""
    plan = await read(host)
    if plan.phase == "executing" and ALL_DONE.search(ev.answer):
        plan.done = list(range(1, len(plan.steps) + 1))
    if plan.is_done:
        await save(host, Plan())
        return hook.note("Plan complete: " + "; ".join(plan.steps))


@hook(On.turn_settled, title="Ask what to do with the plan", may=[Power.follow_up])
async def what_next(ev, host: PluginHost):
    """Asks whether to carry the plan out, stay in plan mode or refine the plan."""
    plan = await read(host)
    if plan.phase != "planning" or ev.status is not TurnStatus.completed:
        return
    plan.steps = steps_of(ev.answer or "") or plan.steps
    if not plan.steps or host.session.is_unattended:
        return
    await save(host, plan)
    answer = await host.questions.ask(
        f"The plan has {len(plan.steps)} steps:\n{plan.shown()}\n\nWhat next?",
        options=[CARRY_OUT, STAY, REFINE],
    )
    if answer.choice == CARRY_OUT:
        await save(host, Plan("executing", plan.steps))
        return hook.follow_up(
            "Execute the plan.\n\nRemaining steps:\n" + "\n".join(plan.left) + "\n\n"
            f"Start with: {plan.steps[0]}\n"
            "After completing a step, include a [DONE:n] tag in your response."
        )
    if answer.choice == REFINE and answer.comment:
        return hook.follow_up(answer.comment)


class PlanMode(Plugin):
    """Explores without changing anything, writes a plan, and follows it step by step."""

    hooks = [brief, only_reading, forget, mark, finished, what_next]
    commands = [toggle, todos]
    settings = [Setting("start_in_plan_mode", "Start every conversation in plan mode", False)]
    capabilities = [
        Capability.questions,
        Capability.records,
        Capability.session,
        Capability.settings,
    ]
