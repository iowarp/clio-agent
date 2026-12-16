# CLIO branding

The CLIO mark is a ring mark: three teal rings that open to the right, the
outer ones cut like a maze, around a copper core. It is the mark of every CLIO
app; products add a typographic descriptor rather than a separate logo. It
replaces every earlier CLIO mark.

## Sources

`source/` holds the reference artwork the masters were drawn from. Neither
file is used by a build.

| File | Origin | sha256 |
| --- | --- | --- |
| `source/clio-mark-reference.png` (584x641) | `clio-coder` `site/assets/brand/clio-mark.png` (from gact-tui `apps/design/assets/brand/clio-icon-lg.png`) | `b26bf639…8b75a` |
| `source/clio-logo-800.png` (800x800) | iowarp product logo set, `product-logos/clio-coder-logo-800.png` | `06e20033…74223` |

## Masters

Edit `external/gact-tui/web/src/components/clio/brand-mark/geometry.json` to
change the mark. The workspace and `scripts/gen_brand_masters.py` read the
same full and small paths. Do not hand-edit the generated SVGs.

| File | Use |
| --- | --- |
| `mark.svg` | Full-colour mark: teal `#00d4db`, copper `#ee852f`, transparent. Website and `logoImage`. `logo.svg` is a compatibility copy. |
| `mark-small.svg` | Simplified geometry without maze cuts for the workspace favicon and small slots. |
| `ui-icons/clio-mark-{currentColor,black,white}.svg` | One-colour mark. `currentColor` is `iconSvg`: line-icon slots such as the settings scope glyph. |
| `wordmark.svg` / `wordmark-dark.svg` | Lockup: the mark and CLIO set in Newsreader 500, converted to paths. Ink `#1a1612` for light grounds, ivory `#f0ece1` for dark. |
| `tray-template.svg` → `tray-template.png` (44px) | Black small mark on transparency: the macOS menu-bar `trayTemplate`. |
| `icon-tile.svg` / `icon-tile-small.svg` | Native app icon on the night tile `#071119`; frames up to 32px use the small tile. |
| `icons/apple-touch-icon.png`, `icons/icon-{192,512}.png` | Home screen and web manifest icons with opaque night backgrounds for browser masking. |

In the workspace, `brand.json`'s `"drawnMark": "clio"` draws the mark as live
SVG (`ClioLogo`) in the theme's teal (`--primary`) and copper
(`--brand-copper`); it turns while the product is busy and holds still under reduced
motion.

## Palette and type

Light: paper `#f3eee4`, ink `#1a1612`, deep teal `#0a666c`, deep copper
`#9a4812`. Dark: black `#000000`, ivory `#f0ece1`, signal teal `#00d4db`,
copper `#ee852f`. Headings and the voice are Newsreader; the interface is IBM
Plex Sans and IBM Plex Mono. The workspace tokens are in
`external/gact-tui/web/src/theme/themes.css`; the website's in
`site/src/styles/global.css` and `home.css`.

## Regenerating

From the clio-agent root, with the `external/gact-tui` checkout and the
site's locked dependencies (including Sharp) installed, run:

```sh
uv run --with brotli python -m scripts.gen_brand_assets
```

The generator writes the masters, then renders the PNG exports with Sharp and
writes the ICO (each frame rendered at its own size), ICNS and Windows installer
bitmaps with Pillow. It refreshes legacy PNG paths as well, so downstream
references cannot retain stale art. Published installers keep the assets they
were built with; regenerated native icons take effect in the next build.
