"""The tool of the crystals plugin, beside its class."""

from clio import tool


@tool(read_only=True)
def bond_lengths(file: str) -> list[float]:
    """The bond lengths in a structure."""
    return [float(len(file))]
