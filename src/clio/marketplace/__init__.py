"""Plugins and agents by name: what a script imports to compose an agent.

:mod:`clio.marketplace.default` is CLIO's default marketplace::

    from clio.marketplace.default import ScienceAgent, hdf5, pandas

    class Reader(ScienceAgent):
        '''Reads HDF5 files and reports what they hold.'''

        plugins = [hdf5, pandas]

:class:`Marketplace` names any other: a git repository, or a folder on this machine.
"""

from clio.marketplace.objects import MarketplacePlugin, PluginInput, SubagentRef, ToolRef
from clio.marketplace.sources import Marketplace, MarketplaceNotInstalled

__all__ = [
    "Marketplace",
    "MarketplaceNotInstalled",
    "MarketplacePlugin",
    "PluginInput",
    "SubagentRef",
    "ToolRef",
]
