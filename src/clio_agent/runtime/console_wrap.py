"""Undo the fixed-width wrapping a console host applies to captured error text."""

from __future__ import annotations

#: Narrowest console width PowerShell wraps its error records at (80 columns, less one).
_MIN_WRAP = 79


def unwrapped(text: str) -> str:
    """``text`` with PowerShell's console wrapping undone.

    Windows PowerShell without a console formats an error record to a fixed width (119
    columns), so a long path breaks mid-name onto the next line and no denial line holds
    it whole. Every line cut at the stream's widest length is joined with the next.
    """
    lines = text.splitlines()
    width = max((len(line) for line in lines), default=0)
    if width < _MIN_WRAP:
        return text
    out: list[str] = []
    joining = False
    for line in lines:
        if joining:
            out[-1] += line.lstrip() if out[-1].endswith(" ") else line
        else:
            out.append(line)
        joining = len(line) == width
    return "\n".join(out)
