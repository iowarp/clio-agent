"""Plugins and agents by name: what a script imports to compose an agent.

:mod:`clio.marketplace.default` is CLIO's default marketplace::

    from clio.marketplace.default import Science, hdf5, pandas

    class Reader(Science):
        '''Reads HDF5 files and reports what they hold.'''

        plugins = [hdf5, pandas]
"""

from clio.marketplace.objects import MarketplacePlugin, PluginInput, SubagentRef, ToolRef

__all__ = ["MarketplacePlugin", "PluginInput", "SubagentRef", "ToolRef"]
