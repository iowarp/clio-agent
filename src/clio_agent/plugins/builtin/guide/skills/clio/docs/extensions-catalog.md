---
title: "Plugin marketplaces"
description: "Browse, install, update, and manage scientific plugins and third-party marketplaces in CLIO."
source: https://clio.iowarp.ai/docs/extensions-catalog/
---

# Plugin marketplaces

Browse, install, update, and manage scientific plugins and third-party marketplaces in CLIO.

A **marketplace** is a catalog of CLIO plugins (and compatible Claude Code plugins) hosted in a Git repository or registry URL. CLIO ships with the official scientific marketplace preconfigured so you can install domain capabilities with one click.

![Settings Extensions Discover catalog showing scientific plugins grouped by domain including ParaView, ASE, Avogadro, Burette, and FDMNES](plugin-asset://guide/captures/extensions-catalog-100.webp)
*Browse and install scientific plugins by domain under Settings → Extensions and connectors → Discover.*

![CLIO offering a suggested plugin inline in the conversation with a one-click install card](plugin-asset://guide/captures/plugins-discover-marimo-50.webp)
*CLIO can also suggest and offer a matching plugin inline when a conversation needs it.*

## Browse and install plugins

1. Open **Settings → Plugins & marketplaces** (or run `clio-agent plugin list` from the CLI).
2. Browse available plugins by domain — data formats (HDF5, NetCDF, FITS), scientific computing (ParaView, Quantum, KiCad, DFT/chemistry), literature, and orchestration.
3. Choose **Install** to add the plugin to your user store, or enable it specifically for the current workspace.

## Add or manage marketplaces

You can register your lab's own Git repository as a private or public marketplace:

- **In the UI:** Open **Settings → Plugins & marketplaces → Marketplaces**, click **Add marketplace**, and enter the repository URL or local path.
- **From the CLI:**
  ```bash
  clio-agent plugin install https://github.com/your-lab/clio-plugins
  clio-agent plugin trust clio-plugins
  clio-agent plugin update clio-plugins
  ```

## Trust and updates

No code of a plugin runs before you accept it. CLIO shows a card of what the plugin can see, change, stop and reach, and an update that changes code waits for a new yes while the version you trusted goes on. [Trust and safety](docs/plugins/trust.md) explains the card.

## Next steps

- [Plugins and connectors](docs/plugins-and-connectors.md): Configure plugins, specialist agents, and MCP servers.
- [Share a plugin](docs/plugins/share.md): Export a plugin of yours, and publish it in a marketplace.
