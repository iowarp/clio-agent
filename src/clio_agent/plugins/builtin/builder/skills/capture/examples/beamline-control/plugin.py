"""A skill for a service the person has saved a connection to. ``plugin.json`` names it."""

from clio import Plugin, Skill


class BeamlineControl(Plugin):
    """Reads the beamline's status through the lab's saved connection."""

    skills = [
        Skill.text(
            "beamline-status",
            "Read the beamline's current status (shutter, energy, ring current). Use when the "
            "person asks whether the beamline is ready or what it is doing now.",
            """
1. Call the `beamline_` tools to read the shutter state, the energy and the ring current.
2. Say whether the beamline is ready for the run the person plans, and what is not.
""",
        )
    ]
