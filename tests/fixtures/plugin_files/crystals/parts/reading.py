"""Tools in a module of the plugin's own, with the decorator under another name."""

import pymatgen

from clio import Action, Callers
from clio import tool as agent_tool


@agent_tool(
    read_only=True,
    permission=Action.allow,
    callers=Callers.direct,
    timeout=20,
    replaces="workspace.fs_read_file",
)
def read_structure(path: str) -> dict:
    """Reads a structure."""
    return pymatgen.read(path)


@agent_tool
def bond_lengths(path: str) -> list[float]:
    """Lists the bond lengths of a structure."""
    return []
