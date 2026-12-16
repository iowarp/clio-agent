#!/usr/bin/env python3
"""Regenerate CLIO branding with `uv run --with brotli python -m scripts.gen_brand_assets`."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageOps

from scripts.gen_brand_masters import BRAND, REPO_ROOT, TILE, write_masters
from scripts.gen_installer_art import write_art

# Compatibility exports remain available at their existing paths. Only these
# product assets are regenerated; screenshots are not inputs.
MARK_EXPORTS = {
    "branding/clio/mark.png": 2048,
    "branding/logo_cropeed.png": 1024,
    "docs/images/logo-small.png": 1024,
    "site/src/assets/brand/clio-mark.png": 1024,
    "site/public/favicon.png": 256,
}
ICON_FILES = {32: "32x32.png", 128: "128x128.png", 256: "128x128@2x.png", 1024: "icon.png"}
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
# The lockup is wide; these are widths.
WORDMARK_EXPORTS = {
    "branding/clio/wordmark.png": 2048,
    "branding/logo.png": 1024,
    "docs/images/logo-large.png": 1024,
}
MARK_COPIES = ("site/src/assets/brand/clio-mark.svg", "site/public/favicon.svg")
# The website's 24-36px slots draw the small geometry.
SMALL_MARK_COPIES = (
    "site/src/assets/brand/clio-mark-small.svg",
    "site/public/clio-mark-small.svg",
)

RENDER_SVG = """
const fs = require('node:fs');
const sharp = require('sharp');
const jobs = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  for (const [source, pixels, output] of jobs) {
    const { width } = await sharp(source).metadata();
    await sharp(source, { density: 72 * pixels / width }).png().toFile(output);
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""


def _render(root: Path, sources: set[tuple[str, int]]) -> dict[tuple[str, int], Image.Image]:
    """Rasterise each master and size once, then downsample with alpha-aware Lanczos."""
    images = {}
    with TemporaryDirectory(dir=root) as scratch:
        jobs = {
            (name, width): (str(root / BRAND / name), 3 * width, f"{scratch}/{name}-{width}.png")
            for name, width in sources
        }
        subprocess.run(
            ["node", "-e", RENDER_SVG],
            input=json.dumps(list(jobs.values())),
            text=True,
            cwd=root / "site",
            check=True,
        )
        for key, (_, _, file) in jobs.items():
            with Image.open(file) as image:
                images[key] = image.resize(
                    (key[1], round(image.height / 3)), Image.Resampling.LANCZOS
                )
    return images


def write_web_icons(icons: Path, tile: Image.Image) -> None:
    """Browsers apply their own corner masks, so extend the night ground to the edges."""
    square = Image.new("RGB", tile.size, TILE)
    square.paste(tile, mask=tile.getchannel("A"))
    for size in (180, 192, 512):
        name = "apple-touch-icon.png" if size == 180 else f"icon-{size}.png"
        square.resize((size, size), Image.Resampling.LANCZOS).save(icons / name)


def generate_assets(root: Path = REPO_ROOT) -> None:
    """Refresh masters, website, UI, native icons, installer art and legacy exports."""
    write_masters(root)
    exports = {
        **{path: ("mark.svg", width) for path, width in MARK_EXPORTS.items()},
        **{path: ("wordmark.svg", width) for path, width in WORDMARK_EXPORTS.items()},
        "branding/clio/tray-template.png": ("tray-template.svg", 44),
    }
    tiles = {
        size: ("icon-tile-small.svg" if size <= 32 else "icon-tile.svg", size)
        for size in set(ICO_SIZES).union(ICON_FILES)
    }
    images = _render(root, set(exports.values()).union(tiles.values()))
    for relative, key in exports.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        images[key].save(path)

    icons = root / BRAND / "icons"
    icons.mkdir(exist_ok=True)
    for size, filename in ICON_FILES.items():
        images[tiles[size]].save(icons / filename)
    frames = [images[tiles[size]] for size in ICO_SIZES]
    frames[-1].save(
        icons / "icon.ico",
        sizes=[(size, size) for size in ICO_SIZES],
        append_images=frames[:-1],
    )
    images[tiles[1024]].save(icons / "icon.icns", append_images=frames)
    write_web_icons(icons, images[tiles[1024]])
    for relative in MARK_COPIES:
        shutil.copyfile(root / BRAND / "mark.svg", root / relative)
    for relative in SMALL_MARK_COPIES:
        shutil.copyfile(root / BRAND / "mark-small.svg", root / relative)
    banner = ImageOps.pad(images["wordmark.svg", 2048], (2172, 724), color=(0, 0, 0, 0))
    banner.save(root / "docs/images/banner.png")
    write_art(root / BRAND / "installer", root / BRAND / "mark.png")
    print("Regenerated CLIO SVG copies, PNG exports, native icons and installer art.")


if __name__ == "__main__":
    generate_assets()
