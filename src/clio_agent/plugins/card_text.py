"""The plugin card in English, for ``clio-agent plugin check`` and for a question about trust
shown where the card itself cannot be drawn.

:mod:`.card` works out what a plugin can do as lines of data, and the app writes them in the
person's language. This writes the same lines for a terminal, one sentence each. What the
author says of the plugin comes last and is marked as the author's words.
"""

from __future__ import annotations

from collections.abc import Iterable

from clio.host import Capability
from clio_agent.plugins.card import (
    AddsLine,
    BehaviorLine,
    Card,
    CardDifference,
    CardLine,
    ChangesLine,
    ConnectionLine,
    DownloadsLine,
    HandsWorkLine,
    IdentityLine,
    InstallsLine,
    InstallsNpmLine,
    NamesLine,
    OnlineLine,
    OwnAccessLine,
    ProjectLine,
    ReplacesLine,
    RequiresLine,
    RunsLine,
    SecretLine,
    SeesLine,
    SharesSandboxLine,
    SignInLine,
    StartsLine,
    StopsLine,
    Subject,
    UsesLine,
    ViewLine,
)
from clio_agent.plugins.declaration import PartKind, PluginKind, Power, Shows
from clio_agent.plugins.network_hosts import HostPlace
from clio_agent.plugins.servers import Identity

_SUBJECTS = {
    Subject.message: "your messages",
    Subject.reply: "the agent's replies",
    Subject.tool_call: "the tool calls it makes",
    Subject.tool_result: "the results of its tools",
    Subject.instructions: "the agent's instructions",
    Subject.tools: "the tools it has",
    Subject.model_request: "what is sent to the model",
    Subject.model: "which model answers",
    Subject.context: "what the agent reads beside the conversation",
    Subject.turn: "the agent's work on a message",
    Subject.compaction: "how a long conversation is shortened",
    Subject.subagent_task: "the tasks of its subagents",
    Subject.subagent_answer: "the answers of its subagents",
    Subject.conversation: "when a conversation starts, ends or is branched",
    Subject.background_task: "the background tasks",
    Subject.artifact: "the files the conversation made",
    Subject.file: "the file you open in it",
}
_CHANGES = {
    Power.answer: "Can answer in place of what gives",
    Power.add: "Can add to",
    Power.route: "Can choose",
    Power.again: "Can repeat",
    Power.compact: "Can change",
    Power.finish: "Can end",
    Power.follow_up: "Can start more of",
    Power.note: "Can add a note to",
    Power.check: "Can add a check to",
    Power.revise: "Can revise",
}
#: Where the data of these capabilities is, as the app names it too.
_CONTEXT_ENGINE = "the context engine (clio-core)"
#: The kinds of part whose own word would not read well here.
_PARTS = {PartKind.data: "a function its pages read", PartKind.mcp_server: "an MCP server"}


def _part(kind: PartKind) -> str:
    return _PARTS.get(kind) or f"a {kind.value.replace('_', ' ')}"


def card_text(card: Card) -> list[str]:
    """The card, one line of text for each of its lines, and the author's words."""

    by = f" by {card.author}" if card.author else ""
    rows = [f"{card.title or card.id}{by}"]
    said: list[str] = []
    for line in card.lines:
        if isinstance(line, BehaviorLine):
            words = ": ".join(filter(None, (line.title or line.name, line.description)))
            said.append(words)
        else:
            rows.append(f"  {_line(line)}")
    if card.confined and not any(
        isinstance(line, OnlineLine | SignInLine | IdentityLine)
        or (isinstance(line, UsesLine) and line.capability == Capability.live_connections)
        for line in card.lines
    ):
        if card.kind is PluginKind.plugin:
            rows.append("  Goes online nowhere")
    if card.description or said:
        rows.append("  What the author says it does:")
        rows += [f"    {text}" for text in filter(None, (card.description, *said))]
    return rows


def difference_text(difference: CardDifference) -> list[str]:
    """What changed on the card, one line of text for each line; empty when nothing did."""

    return [
        *(f"New: {_said(line)}" for line in difference.added),
        *(f"No longer: {_said(line)}" for line in difference.removed),
        *(
            f"Changed: {_said(line.before)}. Now: {_said(line.after)}"
            for line in difference.changed
        ),
    ]


def _said(line: CardLine) -> str:
    if not isinstance(line, BehaviorLine):
        return _line(line)
    facts = [
        f"at {line.point.value}",
        *(["may " + ", ".join(power.value for power in line.powers)] if line.powers else []),
        *([f"for {', '.join(line.tools)}"] if line.tools else []),
        *([f"for {line.tool_pattern}"] if line.tool_pattern else []),
        *([f"in {', '.join(line.purposes)}"] if line.purposes else []),
        *(["stops the work when it fails"] if line.fail_closed else []),
    ]
    return f"The behavior {_named(line.name, line.title)}, {'; '.join(facts)}"


def _of(tools: Iterable[str], patterns: Iterable[str]) -> str:
    """Which tools a line is about, when it is not about every one."""

    named = [*tools, *(f"those that match {pattern}" for pattern in patterns)]
    return f" ({', '.join(named)})" if named else ""


def _named(name: str, title: str) -> str:
    return f"{title} ({name})" if title and title != name else name


def _line(line: CardLine) -> str:
    match line:
        case SeesLine():
            return f"Can see {_SUBJECTS[line.subject]}{_of(line.tools, line.tool_patterns)}"
        case ChangesLine():
            when = ""
            if line.shows is not None:
                when = (
                    " before you see them"
                    if line.shows is Shows.after
                    else " after you have seen them"
                )
            can = _CHANGES.get(line.power, "Can change")
            return f"{can} {_SUBJECTS[line.subject]}{when}{_of(line.tools, line.tool_patterns)}"
        case StopsLine():
            can = "Can ask you about" if line.power is Power.ask else "Can stop"
            return f"{can} {_SUBJECTS[line.subject]}{_of(line.tools, line.tool_patterns)}"
        case OnlineLine():
            host = f"{line.host}:{line.port}" if line.port else line.host
            by = f", with its server {line.server}" if line.server else ""
            match line.place:
                case HostPlace.this_computer:
                    return f"Connects to a program on this computer: {host}{by}"
                case HostPlace.local_network:
                    return f"Connects to your own network: {host}{by}"
            return f"Goes online to {host}{by}"
        case RunsLine():
            what = f"every tool of its server {line.name}"
            if line.part is PartKind.tool:
                what = _named(line.name, line.title)
                what += f" of its server {line.server}" if line.server else ""
            if line.can_change is None:
                return f"Runs without asking {what}"
            can = "can change files" if line.can_change else "can only read"
            return f"Runs without asking {what}, which {can}"
        case ReplacesLine():
            return f"Runs {line.tool} in place of {line.replaced}"
        case StartsLine():
            what = "its server" if line.part is PartKind.mcp_server else "its behavior"
            return f"Starts the program `{' '.join(line.command)}` for {what} {line.name}"
        case HandsWorkLine():
            where = f"an agent at {line.host}" if line.host else "an agent at an address you choose"
            if line.launcher:
                where = f"an agent its own code starts ({line.launcher})"
            elif line.command:
                where = f"the program `{' '.join(line.command)}` on this computer"
            return f"Hands work to {where}: {_named(line.name, line.title)}"
        case SecretLine():
            where = f" with {line.host}" if line.host else f" with {line.holder}"
            return f"Uses your {line.name}{where}"
        case IdentityLine():
            what = {
                Identity.ssh_agent: "your SSH keys, from your SSH agent or ~/.ssh",
                Identity.kerberos: "your Kerberos ticket",
            }[line.identity]
            return f"Signs in to other machines as you with {what}: its server {line.holder}"
        case ConnectionLine():
            return f"Uses your saved connection {line.connection}"
        case SignInLine():
            what = (
                f"your saved connection {line.connection_title}"
                if line.connection
                else f"a secret you give it, {line.title or line.name}"
            )
            views = ". Its views read from there with it too" if line.views else ""
            return f"Uses {what}, on {', '.join(line.hosts)}{views}"
        case InstallsLine():
            return f"Installs {line.requirement}"
        case InstallsNpmLine():
            return f"Installs the npm package {line.package} {line.version}, and those it needs"
        case DownloadsLine():
            size = f", about {line.size_bytes / 1e6:.0f} MB" if line.size_bytes else ""
            return f"Downloads {line.runtime.value}{size}, the first time it is used here"
        case RequiresLine():
            source = f" from {line.marketplace}" if line.marketplace else ""
            wanted = " ".join(filter(None, (line.plugin, line.range)))
            return f"{'Holds' if line.member else 'Needs'} the plugin {wanted}{source}"
        case UsesLine(capability=Capability.live_connections):
            return (
                "Its pages can open live audio, video and data connections to any computer: no "
                "browser can limit where they go, so what a page shows and hears can be sent out"
            )
        case UsesLine(capability=Capability.microphone | Capability.camera):
            return f"Its pages can use your {line.capability.value}"
        case UsesLine(capability=Capability.answer):
            return "Its pages can read the agent's answers as they are written"
        case UsesLine(capability=Capability.thinking):
            return "Its pages can read the agent's visible thinking as it is written"
        case UsesLine(capability=Capability.send_messages):
            return "Its pages can send what you say to CLIO as your message, when you stop talking"
        case UsesLine(capability=Capability.save_changes):
            return "Its pages can save what you change in them without you pressing Save"
        case UsesLine(capability=Capability.records):
            return f"Keeps records of its own in {_CONTEXT_ENGINE}"
        case UsesLine(capability=Capability.context):
            return f"Reads and shortens what the agent has in view in {_CONTEXT_ENGINE}"
        case UsesLine(capability=Capability.calls):
            return f"Reads from {_CONTEXT_ENGINE} what the agent's tools did"
        case UsesLine(capability=Capability.artifacts):
            return (
                f"Reads and adds files of the conversation and their entries in {_CONTEXT_ENGINE}"
            )
        case UsesLine(capability=Capability.tasks):
            return f"Runs work in the background and records it in {_CONTEXT_ENGINE}"
        case UsesLine():
            return f"Uses {line.capability.value} of CLIO"
        case ViewLine():
            files = f" for {', '.join(line.files)}" if line.files else ""
            return f"Adds a {line.view.value}: {_named(line.name, line.title)}{files}"
        case NamesLine():
            files = f" in {', '.join(line.files)}" if line.files else ""
            return f"Adds to what @ can name: {_named(line.name, line.title)}{files}"
        case AddsLine():
            return f"Adds {_part(line.part)}: {_named(line.name, line.title)}"
        case OwnAccessLine():
            if line.part is None:
                return "Runs with your own access to this computer"
            what = f"{line.name}, {_part(line.part)}"
            return f"One part runs with your own access to this computer: {what}"
        case SharesSandboxLine():
            what = f"{line.name}, {_part(line.part)}"
            signs_in = "what it signs in with and " if line.signs_in else ""
            return (
                "One part shares the sandbox of the agent's commands, and can read what they "
                f"can: {what}. While it runs, they and other programs there can read {signs_in}"
                "what the plugin keeps in its data folder, sign-ins included"
            )
        case ProjectLine():
            return "In this project, from its files"
    raise TypeError(f"a line of the card has no sentence: {line!r}")


__all__ = ["card_text", "difference_text"]
