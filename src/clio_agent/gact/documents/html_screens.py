"""Pictures of a whole HTML page as a screen shows it, for the agent's look at a report.

A page is read by scrolling, so one screen of it says little and its print says what paper would
show. The page is laid out as wide as a desktop's window or a phone's, scrolled through once so
that what appears on the way is there, and pictured from its top to its end in pieces. A piece is
:data:`PIECE_PX` high: a model reads a picture of up to about 1,568 pixels on its longer side as it
is and a larger one made smaller, in which a page's text is soon too small to read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = ["DESKTOP_PX", "NARROWEST_PX", "WIDEST_PX", "Screens"]

#: The width of a page in a desktop's window, and the limits of another one.
DESKTOP_PX = 1280
NARROWEST_PX, WIDEST_PX = 320, 1920
#: The height of one picture, and how much of the one before it repeats, so that no line is only
#: ever seen cut in two.
PIECE_PX = 1500
OVERLAP_PX = 60
#: The height of the window, by which a page sizes what fills the screen.
_WINDOW_PX = 900
#: No more pictures are taken of one page: this is about 115,000 pixels of it.
_MOST = 80
_SETTLE_MS = 400

_THROUGH = """async ([step, most]) => {
  for (let at = 0; at < Math.min(document.documentElement.scrollHeight, most); at += step) {
    window.scrollTo(0, at);
    await new Promise((done) => setTimeout(done, 40));
  }
  window.scrollTo(0, 0);
}"""
_MEASURE = """() => {
  const root = document.documentElement;
  const inner = [];
  for (const it of document.body ? document.body.querySelectorAll('*') : []) {
    if (it.clientHeight < 80 || it.scrollHeight < it.clientHeight + 40) continue;
    if (!/auto|scroll/.test(getComputedStyle(it).overflowY)) continue;
    inner.push([it.tagName.toLowerCase() + (it.id ? '#' + it.id : ''), it.clientHeight,
      it.scrollHeight]);
  }
  return {
    width: Math.max(root.scrollWidth, document.body ? document.body.scrollWidth : 0),
    height: Math.max(root.scrollHeight, document.body ? document.body.scrollHeight : 0),
    inner,
  };
}"""


@dataclass
class Screens:
    """The pictures of one page.

    Attributes:
        folder: Where they are written.
        width: How wide the page is laid out, in CSS pixels.
        pictures: The pictures, from the top of the page to its end.
        height: How high the page is at that width.
        notes: What of the page is not in them, or does not fit its width.
    """

    folder: Path
    width: int = DESKTOP_PX
    pictures: list[Path] = field(default_factory=list)
    height: int = 0
    notes: list[str] = field(default_factory=list)

    async def take(self, page: Any) -> None:
        """Load ``page`` again in a window of this width and picture all of it."""
        await page.set_viewport_size({"width": self.width, "height": _WINDOW_PX})
        await page.reload(wait_until="load")
        step = PIECE_PX - OVERLAP_PX
        await page.evaluate(_THROUGH, [_WINDOW_PX, _MOST * step])
        await page.wait_for_timeout(_SETTLE_MS)
        found = await page.evaluate(_MEASURE)
        self.height = max(1, int(found["height"]))
        for number in range(_MOST):
            top = number * step
            high = min(PIECE_PX, self.height - top)
            picture = self.folder / f"screen-{number + 1:04d}.png"
            await page.screenshot(
                path=str(picture),
                full_page=True,
                animations="disabled",
                clip={"x": 0, "y": top, "width": self.width, "height": high},
            )
            self.pictures.append(picture)
            if top + high >= self.height:
                break
        else:
            self.notes.append(
                f"The page is {self.height} pixels high; the pictures end at {top + high}."
            )
        if int(found["width"]) > self.width:
            self.notes.append(
                f"The page is {found['width']} pixels wide in a window of {self.width}: what is "
                "beyond the right edge is reached by scrolling sideways and is not in the pictures."
            )
        self.notes += [
            f"{name} scrolls inside the page: the pictures have {shown} of its {whole} pixels."
            for name, shown, whole in found["inner"][:5]
        ]

    def answer(self) -> dict[str, Any]:
        """What a render keeps of them."""
        return {
            "pictures": [str(path) for path in self.pictures],
            "screen": {
                "width": self.width,
                "page_height": self.height,
                "picture_height": PIECE_PX,
                "overlap": OVERLAP_PX,
            },
            "notes": self.notes,
        }
