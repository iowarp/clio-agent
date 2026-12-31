"""Writes the summary of a compaction with a model of its own.

A port of pi's ``custom-compaction``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/custom-compaction.ts
"""

import json

from clio import Capability, On, Plugin, PluginHost, Power, Role, hook
from clio.host import CompletionRequest

INSTRUCTIONS = """\
You are a conversation summarizer. Create a comprehensive summary of this conversation that captures:

1. The main goals and objectives discussed
2. Key decisions made and their rationale
3. Important code changes, file modifications, or technical details
4. Current state of any ongoing work
5. Any blockers, issues, or open questions
6. Next steps that were planned or suggested

Be thorough but concise. The summary will replace the ENTIRE conversation history, so include all
information needed to continue the work effectively.

Format the summary as structured markdown with clear sections."""


def written(message) -> str:
    """A message as text, with the calls of tools in it."""
    lines = []
    for part in message.parts:
        if part.type == "tool_call":
            lines.append(f"(calls {part.tool} with {json.dumps(dict(part.arguments))})")
        elif part.type != "media" and part.text:
            lines.append(part.text)
    return f"[{message.role}] " + "\n".join(lines)


@hook(On.pre_compact, title="Own summary", may=[Power.change])
async def summarize(ev, host: PluginHost):
    """Has the model of the role Summary write the summary. If that fails, CLIO writes it."""
    said = "\n\n".join(written(message) for message in ev.messages)
    text = f"<conversation>\n{said}\n</conversation>"
    if ev.previous_summary:
        text = f"Previous session summary for context:\n{ev.previous_summary}\n\n{text}"
    if ev.focus:
        text = f"{text}\n\nThe person asked to focus on: {ev.focus}"
    request = CompletionRequest(text, instructions=INSTRUCTIONS, max_tokens=8192)
    answer = await host.models.complete("summary", request)
    if answer.text.strip():
        return hook.change(summary=answer.text)


class CustomCompaction(Plugin):
    """Summarizes a long conversation with a model you choose for it."""

    hooks = [summarize]
    roles = {"summary": Role("Writes the summary of a compaction", title="Summary")}
    capabilities = [Capability.models]
