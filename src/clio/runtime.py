"""``Runtime``: the programs CLIO installs for a plugin's tools, and :class:`Platform`."""

from __future__ import annotations

from enum import StrEnum


class Runtime(StrEnum):
    """A program CLIO installs, for ``runtimes`` on a plugin's class.

    CLIO downloads it, pinned and checked, when a conversation with the plugin opens, and a
    tool that needs it waits until it is there.
    """

    #: The browser CLIO drives.
    chromium = "chromium"
    #: Makes PDFs from LaTeX.
    tectonic = "tectonic"
    #: Reads, makes and converts documents.
    documents = "documents"
    #: Searches files.
    ripgrep = "ripgrep"
    #: The ``gh`` program.
    github_cli = "github_cli"


class Platform(StrEnum):
    """A system a plugin runs on, for ``platforms`` on its class."""

    linux = "linux"
    #: macOS.
    darwin = "darwin"
    windows = "windows"


__all__ = ["Platform", "Runtime"]
