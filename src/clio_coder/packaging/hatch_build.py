"""Put the modules of ``clio-coder`` and ``clio_tls`` into its wheel.

The project's folder is the package ``clio_coder`` itself. CLIO's own wheel carries ``clio_tls``
too, so its one source is beside this folder (``src/clio_tls``). The source archive holds a
copy, and a wheel built from the archive takes it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PACKAGE = "clio_tls"


class SharedPackageHook(BuildHookInterface):
    """Names the files of the wheel, and refuses to build without the shared package."""

    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Name what the archive that is being made gets besides its configured files."""
        root = Path(self.root)
        places = (root / PACKAGE, root.parent / PACKAGE)
        found = next((place for place in places if (place / "__init__.py").is_file()), None)
        if found is None:
            raise RuntimeError(
                f"{PACKAGE} is in neither {places[0]} nor {places[1]}. Build clio-coder from its "
                "source archive or from a checkout of clio-agent."
            )
        files = {file: f"{PACKAGE}/{file.name}" for file in sorted(found.glob("*.py"))}
        if self.target_name == "wheel":
            files |= {file: f"clio_coder/{file.name}" for file in sorted(root.glob("*.py"))}
        build_data["force_include"].update({str(file): name for file, name in files.items()})
