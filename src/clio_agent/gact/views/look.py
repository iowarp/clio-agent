"""CLIO's look as the variables a page reads, for a page the server shows itself.

In the app a page gets them from the app's own style (``mcp-app-host-styles.ts`` of gact-tui, whose
names these are). Here they come from the theme the app published last
(:mod:`clio_agent.runtime.theme_tokens`). What is not named here has its value in ``view-kit.css``.
"""

from __future__ import annotations

from typing import Literal

from clio_agent.gact.views.protocol import Theme
from clio_agent.runtime.theme_tokens import read_theme_snapshot

__all__ = ["theme_of"]

#: The variable of a page, and CLIO's token it is.
_TOKENS = {
    "--color-background-primary": "background",
    "--color-background-secondary": "card",
    "--color-background-tertiary": "muted",
    "--color-text-primary": "foreground",
    "--color-text-secondary": "muted-foreground",
    "--color-text-tertiary": "faint",
    "--color-text-info": "info-foreground",
    "--color-text-danger": "destructive-foreground",
    "--color-text-success": "success-foreground",
    "--color-text-warning": "warning-foreground",
    "--color-border-primary": "border",
    "--color-border-secondary": "input",
    "--color-border-info": "info",
    "--color-border-danger": "destructive",
    "--color-border-success": "success",
    "--color-border-warning": "warning",
    "--color-ring-primary": "ring",
}
_FONTS = {"--font-sans": "typeface-ui", "--font-mono": "typeface-mono"}


def theme_of(mode: Literal["light", "dark"]) -> Theme:
    """CLIO's light or dark look."""

    held = read_theme_snapshot()["variants"][mode]
    found = {name: held["tokens"].get(token, "") for name, token in _TOKENS.items()}
    found |= {name: held["fonts"].get(font, "") for name, font in _FONTS.items()}
    # The theme's own tokens, for the view kit's React parts (``view-kit-react.css``).
    for group in ("tokens", "fonts", "length"):
        found |= {f"--clio-{token}": value for token, value in held[group].items()}
    return Theme(mode=mode, variables={name: value for name, value in found.items() if value})
