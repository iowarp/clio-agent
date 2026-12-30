"""What a lab wants CLIO to know and do: text the agent reads, and ways to start the work."""

from clio import (
    Capability,
    Effects,
    On,
    Plugin,
    PluginHost,
    Reminder,
    Setting,
    Skill,
    Subagent,
    command,
)


@command("check-run", title="Check a run", arguments="<run file>")
async def check_run(args: str, host: PluginHost):
    """Checks a beamline run before it is analysed."""
    if not args:
        return command.note("Say which run: /check-run run42.h5")
    frames = await host.settings.get("frames")
    return command.prompt(f"Load the check-a-run skill and check {args}. Expect {frames} frames.")


class LabChecks(Plugin):
    """How this lab checks a beamline run before analysis."""

    instructions = "Energies in this lab's files are in keV, even where an axis has no units."
    skills = [
        Skill.dir("skills/check-a-run"),
        Skill.text(
            "name-a-run",
            "How this lab names run files. Use when a run is saved or renamed.",
            "Write `<date>_<sample>_<number>.h5`, with the date as YYYYMMDD.",
        ),
    ]
    commands = [check_run]
    reminders = [
        Reminder("raw-data", On.turn_start, "raw/ holds the only copy of the instrument's files."),
    ]
    settings = [Setting("frames", "Frames in a run", 1800)]
    subagents = [
        Subagent(
            "units-reviewer",
            prompt="Find the unit of every quantity in the text you are given. Report each one "
            "that is missing or converted wrongly, with its line and the fix. Say so when all "
            "are consistent.",
            description="Checks the units of an analysis before it is reported. Give it the "
            "text and the data's unit conventions.",
            effects=Effects.read,
        )
    ]
    capabilities = [Capability.settings]
