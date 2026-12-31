"""The fixed words of hooks: powers, purposes, how a reply is shown, and what an event says."""

from __future__ import annotations

from enum import StrEnum


class Power(StrEnum):
    """What a hook may do, for ``may=``: ``@hook(On.tool_call, may=[Power.ask])``.

    A hook that returns something ``may`` does not list is refused.
    """

    #: Refuse, or send the agent back to work.
    deny = "deny"
    #: Put a question to the person.
    ask = "ask"
    #: Replace what the event carries.
    change = "change"
    #: Answer in place of the tool, the model or the whole turn.
    answer = "answer"
    #: Add text the agent reads.
    add = "add"
    #: Send the request to another model.
    route = "route"
    #: Repeat the request.
    again = "again"
    #: Compact the conversation now.
    compact = "compact"
    #: End the turn after this step.
    finish = "finish"
    #: Start another turn after this one.
    follow_up = "follow_up"
    #: Show a line under the final answer.
    note = "note"
    #: Show a passed or failed check under the final answer.
    check = "check"
    #: Give a revised final answer.
    revise = "revise"


class ChangeField(StrEnum):
    """What ``hook.change(...)`` can replace. Each point takes some of these."""

    #: The arguments of a tool call.
    arguments = "arguments"
    #: The text of a message, a command's prompt or a model's reply.
    text = "text"
    #: The result of a tool call, or the answer of a subagent.
    result = "result"
    #: ``True`` marks a tool call as failed.
    failed = "failed"
    #: What the model sees (:class:`~clio.hooks.view.ModelView`).
    view = "view"
    #: The settings of the request, such as ``temperature``.
    params = "params"
    #: The ids of the tool calls of a reply that stay; the others are dropped.
    calls = "calls"
    #: A subagent's task.
    task = "task"
    #: The names of the tools the turn has; the others are left out.
    tools = "tools"
    #: What a compaction's summary should be about.
    focus = "focus"
    #: The ids of the records a compaction keeps word for word.
    keep = "keep"
    #: The summary itself, in place of one a model writes.
    summary = "summary"


class Purpose(StrEnum):
    """What a request to a model is for. A plugin's own role is named by its text."""

    #: The agent's own work.
    agent = "agent"
    compaction = "compaction"
    #: The turn's typed answer.
    answer = "answer"
    memory = "memory"
    title = "title"  # type: ignore[assignment]  # a word that is a method of text too


class Shows(StrEnum):
    """How a reply is shown while a hook that may change it has not run yet."""

    #: Held back until the hook has run.
    after = "after"
    #: Shown as it comes, and replaced by the changed one.
    live = "live"


class Unattended(StrEnum):
    """What a behavior wants of its question where nobody can be reached, as in a script."""

    #: Nothing of its own: the run's setting answers.
    allow = "allow"
    #: It is refused, also where the run accepts what nobody was asked.
    deny = "deny"


class PromptSource(StrEnum):
    """Who sent the message a turn works on."""

    person = "person"
    script = "script"
    schedule = "schedule"
    #: The agent that started this subagent.
    parent = "parent"
    plugin = "plugin"


class CallOrigin(StrEnum):
    """Where a tool call comes from."""

    agent = "agent"
    #: A script the agent runs with ``run_code``.
    code = "code"
    flow = "flow"
    #: A page of a plugin.
    view = "view"
    #: A plugin's own code, through ``host.tools``.
    plugin = "plugin"
    #: An agent outside CLIO that asked for permission.
    peer = "peer"


class CallStatus(StrEnum):
    """What became of a tool call."""

    running = "running"
    completed = "completed"
    failed = "failed"
    #: It did not run: a rule, a hook or the person refused it.
    refused = "refused"
    #: It was stopped before it ended.
    stopped = "stopped"


class CompactReason(StrEnum):
    """Why a conversation is compacted."""

    #: The person, the agent or a plugin asked for it.
    asked = "asked"
    #: The context reached the size CLIO compacts at.
    threshold = "threshold"
    #: A request no longer fitted. It can be shaped but not refused.
    overflow = "overflow"


class ForkKind(StrEnum):
    """How a conversation starts again from an earlier message."""

    fork = "fork"
    rewind = "rewind"


class TurnKept(StrEnum):
    """How much stays of the turn a conversation is forked or rewound to."""

    #: The whole turn, the answer included.
    whole = "whole"
    #: What began it, and not all that came of it.
    part = "part"
    #: Nothing: it is the first turn left out.
    none = "none"


class TurnStatus(StrEnum):
    """How a turn, or a subagent, ended."""

    completed = "completed"
    failed = "failed"
    #: The person stopped it.
    stopped = "stopped"


class HookMode(StrEnum):
    """What the person lets behaviors do, for a conversation, a plugin or one behavior."""

    #: They act.
    on = "on"
    #: They run, nothing they return is applied, and the turn shows what they would have done.
    watch = "watch"
    #: They do not run.
    off = "off"


def name_of[Word: StrEnum](value: str, words: type[Word], where: str) -> Word:
    """``value`` as one of ``words``; its text is accepted.

    Raises:
        ValueError: It is none of them. The message lists them.
    """

    try:
        return words(value)
    except ValueError:
        known = ", ".join(f"{words.__name__}.{word.name}" for word in words)
        raise ValueError(f"{where}: {value!r} is not one of {known}") from None
