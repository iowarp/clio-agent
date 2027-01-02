"""The npm packages a plugin states in ``npm_requirements``: a name and one exact version.

Written ``name@version`` as npm writes it, ``"katex@0.16.11"`` or ``"@codemirror/view@6.34.1"``.
A range is refused: a plugin's page was made against one version, and the lock CLIO keeps beside
the plugin says what that version brings along.
"""

from __future__ import annotations

import re
from typing import NamedTuple

__all__ = ["NpmPackage", "parse_npm"]

_NAME = re.compile(r"(?:@[a-z0-9~-][a-z0-9._~-]*/)?[a-z0-9~-][a-z0-9._~-]*")
_NUMBER = r"(?:0|[1-9]\d*)"
_VERSION = re.compile(rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")


class NpmPackage(NamedTuple):
    """One package and the version of it a plugin uses."""

    name: str
    version: str

    def __str__(self) -> str:
        """It as an author writes it."""

        return f"{self.name}@{self.version}"


def parse_npm(text: str) -> NpmPackage:
    """Read ``name@version``.

    Raises:
        ValueError: It is not that; the message ends the sentence "X ...".
    """

    text = text.strip()
    at = text.rfind("@")
    name, version = (text[:at], text[at + 1 :]) if at > 0 else (text, "")
    if not _NAME.fullmatch(name) or len(name) > 214:
        raise ValueError("does not name a package of the npm registry")
    if not version:
        raise ValueError("has no version")
    if not _VERSION.fullmatch(version):
        raise ValueError(f"does not have one exact version: {version!r}")
    return NpmPackage(name, version)
