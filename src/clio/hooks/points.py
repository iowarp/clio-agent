"""The moments of an agent's work a hook can run at."""

from __future__ import annotations

from enum import StrEnum


class On(StrEnum):
    """The moments a hook can run at, for :func:`hook`: ``@hook(On.tool_call)``."""

    #: A conversation is created.
    session_start = "session_start"
    #: Before a conversation is forked or rewound.
    session_fork = "session_fork"
    #: A conversation is closed.
    session_end = "session_end"
    #: A message is accepted, before anything is added to it.
    prompt_submit = "prompt_submit"
    #: A typed command, before it reaches the model (``plugin:command`` in ``command_name``).
    prompt_expansion = "prompt_expansion"
    #: Before the prompt and the tools of a turn are built.
    turn_start = "turn_start"
    #: Before every request to a model.
    before_model = "before_model"
    #: After every reply of a model, before it is shown or recorded.
    after_model = "after_model"
    #: A request to a model failed after the provider's own retries.
    model_failed = "model_failed"
    #: Before every tool call.
    tool_call = "tool_call"
    #: After every tool call, one that raised an error included.
    tool_result = "tool_result"
    #: A step is recorded, before the next request.
    step_end = "step_end"
    #: The released name of :attr:`step_end`.
    tool_batch = "tool_batch"
    #: Before the conversation is compacted.
    pre_compact = "pre_compact"
    #: After a compaction succeeded or failed.
    post_compact = "post_compact"
    #: Before a subagent starts.
    subagent_start = "subagent_start"
    #: A subagent finished, before its caller reads the answer.
    subagent_stop = "subagent_stop"
    #: The agent wants to end the turn.
    stop = "stop"
    #: The final answer, before it is saved.
    answer = "answer"
    #: After the turn is published.
    turn_settled = "turn_settled"


#: SDK event names and the CLIO hook events they fire on (the names ``hooks.json`` uses).
HOOK_EVENTS: dict[str, str] = {
    On.tool_call: "PreToolUse",
    On.tool_result: "PostToolUse",
    On.tool_batch: "PostToolBatch",
    On.prompt_submit: "UserPromptSubmit",
    On.prompt_expansion: "UserPromptExpansion",
    On.stop: "Stop",
    On.answer: "Answer",
    On.session_start: "SessionStart",
    On.session_end: "SessionEnd",
    On.subagent_start: "SubagentStart",
    On.subagent_stop: "SubagentStop",
    On.pre_compact: "PreCompact",
    On.before_model: "BeforeModel",
    On.after_model: "AfterModel",
    On.session_fork: "SessionFork",
    On.turn_start: "TurnStart",
    On.model_failed: "ModelFailed",
    On.step_end: "StepEnd",
    On.post_compact: "PostCompact",
    On.turn_settled: "TurnSettled",
}
