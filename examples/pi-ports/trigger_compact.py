"""Compacts at a size of your own, and on a command.

A port of pi's ``trigger-compact``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/trigger-compact.ts
"""

from clio import Capability, On, Plugin, PluginHost, Power, Setting, command, hook


@hook(On.step_end, title="Compact at my own size", may=[Power.compact])
async def watch_size(ev, host: PluginHost):
    """Compacts once the context has grown past the size in the settings."""
    above = ev.context.tokens > await host.settings.get("threshold")
    last = await host.records.tail("size")
    was_above = last[0].body["above"] if last else None
    if above != was_above:
        await host.records.append("size", {"above": above})
    if above and was_above is False:
        return hook.compact()


@command("trigger-compact", title="Compact the conversation now", arguments="[what to focus on]")
async def trigger(args: str, host: PluginHost):
    """Compacts the conversation now. What you write after it is what the summary is about."""
    await host.context.compact(args.strip())
    return command.note("The conversation was compacted.")


class TriggerCompact(Plugin):
    """Compacts the conversation when it passes a size you set, or when you ask."""

    hooks = [watch_size]
    commands = [trigger]
    settings = [Setting("threshold", "Compact above this many tokens", 100_000)]
    capabilities = [Capability.context, Capability.records, Capability.settings]
