#!/usr/bin/env python3
"""Write CLIO SVG masters from the workspace's live mark and bundled Newsreader face."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypedDict

REPO_ROOT = Path(__file__).resolve().parents[1]
BRAND = Path("branding/clio")
WEB = Path("external/gact-tui/web/src")
GEOMETRY = WEB / "components/clio/brand-mark/geometry.json"
NEWSREADER = WEB / "assets/fonts/newsreader/news-normal-500.woff2"

TEAL = "#00d4db"
COPPER = "#ee852f"
INK = "#1a1612"
IVORY = "#f0ece1"
# The product tile behind native app icons: the night ground of the CLIO logo artwork.
TILE = "#071119"


class Ring(TypedDict):
    d: str
    width: float


def _fmt(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def ring_paths(rings: list[Ring], mono: str | None = None) -> str:
    """The last layer is copper. Zero width denotes the filled ring with cutouts."""
    out = []
    for index, ring in enumerate(rings):
        colour = mono or (COPPER if index == len(rings) - 1 else TEAL)
        paint = (
            f'stroke="{colour}" stroke-width="{ring["width"]}"'
            if ring["width"]
            else f'fill="{colour}" fill-rule="evenodd"'
        )
        out.append(f'<path d="{ring["d"]}" {paint}/>')
    return "".join(out)


def mark_svg(paths: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48" '
        'role="img" aria-label="CLIO"><title>CLIO</title>'
        f'<g fill="none">{paths}</g></svg>\n'
    )


def tile_svg(paths: str) -> str:
    """Center the mark at 80% of the night tile, leaving a 10% canvas inset."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">'
        f'<rect x="102.4" y="102.4" width="819.2" height="819.2" rx="184.32" fill="{TILE}"/>'
        '<g fill="none" transform="translate(184.32 184.32) scale(13.65333)">'
        f"{paths}</g></svg>\n"
    )


def _glyph_paths(text: str, font_path: Path, tracking_em: float) -> tuple[str, float, float]:
    """SVG path data for `text` at 1 unit per em, baseline at y=0; returns (d, advance, cap)."""
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.ttLib import TTFont

    font = TTFont(str(font_path))
    upem = font["head"].unitsPerEm
    cmap = font.getBestCmap()
    glyphs = font.getGlyphSet()
    hmtx = font["hmtx"]
    cap = getattr(font["OS/2"], "sCapHeight", 0) / upem or 0.66
    x = 0.0
    parts = []
    for index, char in enumerate(text):
        name = cmap[ord(char)]
        pen = SVGPathPen(glyphs)
        # Font units, y up, to em units, y down.
        glyphs[name].draw(TransformPen(pen, (1 / upem, 0, 0, -1 / upem, x, 0)))
        parts.append(pen.getCommands())
        x += hmtx[name][0] / upem
        if index < len(text) - 1:
            x += tracking_em
    return " ".join(parts), x, cap


def lockup_svg(paths: str, text_colour: str, root: Path) -> str:
    """The mark followed by CLIO set in Newsreader."""
    box = 48
    d, advance, cap = _glyph_paths("CLIO", root / NEWSREADER, 0.06)
    em = box * 0.62 / cap
    gap = box * 0.32
    text_x = box + gap
    baseline = box / 2 + cap * em / 2
    width = text_x + advance * em
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_fmt(width)} {box}" '
        f'role="img" aria-label="CLIO"><title>CLIO</title>'
        f'<g fill="none">{paths}</g>'
        f'<path fill="{text_colour}" transform="translate({_fmt(text_x)} {_fmt(baseline)}) '
        f'scale({_fmt(em)})" d="{d}"/></svg>\n'
    )


def write_masters(root: Path = REPO_ROOT) -> None:
    brand = root / BRAND
    ui = brand / "ui-icons"
    ui.mkdir(parents=True, exist_ok=True)
    geometry = json.loads((root / GEOMETRY).read_text())
    full = ring_paths(geometry["full"])
    small = ring_paths(geometry["small"])
    for name in ("mark.svg", "logo.svg"):
        (brand / name).write_text(mark_svg(full))
    (brand / "mark-small.svg").write_text(mark_svg(small))
    (brand / "icon-tile.svg").write_text(tile_svg(full))
    (brand / "icon-tile-small.svg").write_text(tile_svg(small))
    (brand / "tray-template.svg").write_text(mark_svg(ring_paths(geometry["small"], "#000000")))
    (brand / "wordmark.svg").write_text(lockup_svg(full, INK, root))
    (brand / "wordmark-dark.svg").write_text(lockup_svg(full, IVORY, root))
    for name, colour in (
        ("currentColor", "currentColor"),
        ("black", "#000000"),
        ("white", "#ffffff"),
    ):
        (ui / f"clio-mark-{name}.svg").write_text(mark_svg(ring_paths(geometry["full"], colour)))
    print("Wrote CLIO SVG masters: mark, mark-small, icon tiles, lockups, one-colour ui-icons.")


if __name__ == "__main__":
    write_masters()
