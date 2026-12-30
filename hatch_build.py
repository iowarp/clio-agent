"""Put the documents helper into the wheel, and refuse to build one without it.

The helper is a Node.js program with its fonts, built from ``tools/document-helper``. It is part
of CLIO, so the wheel and the source archive carry the build, as ``clio_agent/_document_helper``
and ``tools/document-helper/dist``. An editable install has the checkout itself and needs none.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BUILD = "tools/document-helper/dist"
PACKAGED = "clio_agent/_document_helper"


class DocumentHelperHook(BuildHookInterface):
    """Adds the built helper to the wheel and to the source archive."""

    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        """Check the build and name its folder for the archive that is being made."""
        if version == "editable":
            return
        build = Path(self.root) / BUILD
        self._check(build)
        target = PACKAGED if self.target_name == "wheel" else BUILD
        build_data["force_include"][str(build)] = target

    def _check(self, build: Path) -> None:
        described = build / "document-helper.json"
        program = build / "document-helper.mjs"
        parts = (described, program, build / "fonts/pack.json", build / "licenses/LICENSES.txt")
        if missing := [part for part in parts if not part.is_file()]:
            raise RuntimeError(
                f"The documents helper is not built: {missing[0]} is missing. CLIO is not "
                "packaged without it. Run `npm ci --ignore-scripts` and `node build.mjs` in "
                f"{build.parent} first."
            )
        named = json.loads(described.read_text(encoding="utf-8"))["sha256"]
        if hashlib.sha256(program.read_bytes()).hexdigest() != named:
            raise RuntimeError(f"{program} is not the program {described.name} names: build again.")
