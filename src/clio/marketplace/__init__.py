"""Plugins and agents by name: what a script imports to compose an agent.

:mod:`clio.marketplace.default` is CLIO's default marketplace::

    from clio.marketplace.default import ScienceAgent, hdf5, pandas

    class Reader(ScienceAgent):
        '''Reads HDF5 files and reports what they hold.'''

        plugins = [hdf5, pandas]

:class:`Marketplace` names any other: a git repository, or a folder on this machine.
"""

from typing import TYPE_CHECKING

from clio.marketplace.objects import MarketplacePlugin, PluginInput, SubagentRef, ToolRef

if TYPE_CHECKING:
    from clio.marketplace.sources import Marketplace, MarketplaceNotInstalled

__all__ = [
    "Marketplace",
    "MarketplaceNotInstalled",
    "MarketplacePlugin",
    "PluginInput",
    "SubagentRef",
    "ToolRef",
]


def _load(name: str) -> object:
    """What installs a marketplace needs a server: it is imported on first use."""

    if name in ("Marketplace", "MarketplaceNotInstalled"):
        from clio.marketplace import sources  # noqa: PLC0415

        return getattr(sources, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if not TYPE_CHECKING:  # or a type checker would accept any name of this module
    __getattr__ = _load
