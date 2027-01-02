"""The fonts the documents helper draws one file with.

A PDF has the page breaks of Microsoft Office only when its text has the widths of the fonts the
document names. Two sources give them:

- The **pack** beside the helper: Carlito, Caladea, Gelasio and the Liberation families, free
  fonts with the widths of Calibri, Cambria, Georgia, Arial, Times New Roman and Courier New. ``fonts.json`` in
  ``tools/document-helper`` pins them.
- The fonts **installed** on this computer. They decide for every script the pack has no letters
  of: a person who writes Hebrew has a font for it. A character that no font has is in the helper's
  answer (``missing_characters``), for the view to say.

:func:`fonts_for` chooses between them for one file. The helper then makes the last choice, since
only it knows every font of a loaded document, and opens no other file than the ones it uses.
"""

from __future__ import annotations

import json
import os
import re
import struct
import sys
import tempfile
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from html import unescape
from pathlib import Path
from typing import Any, BinaryIO

from clio_agent.paths import user_data_dir
from clio_agent.runtime.document_helper_contract import (
    DocumentHelperError,
    DocumentHelperReason,
    HelperFont,
)

FONT_SUFFIXES = frozenset({".ttf", ".otf", ".ttc", ".otc"})

#: Changes when what is kept of a font does, so that an older cache is read again.
_CACHE_VERSION = 1
#: A name or metrics table is a few kilobytes; a larger one is a damaged file.
_LARGEST_TABLE = 1024 * 1024
_MOST_FACES = 64
#: All the text of one part of a document is read, but no more than this of a damaged archive.
_LARGEST_PART = 256 * 1024 * 1024

#: The name of what is no letter but has no glyph in most text fonts.
SYMBOLS = "symbols"

#: A script, the bit a font sets when it has the script (OS/2 ``ulUnicodeRange``), and its letters.
_SCRIPTS: tuple[tuple[str, int, str], ...] = (
    ("armenian", 10, "\u0530-\u058f"),
    ("hebrew", 11, "\u0590-\u05ff\ufb1d-\ufb4f"),
    ("arabic", 13, "\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufefe"),
    ("devanagari", 15, "\u0900-\u097f"),
    ("bengali", 16, "\u0980-\u09ff"),
    ("gurmukhi", 17, "\u0a00-\u0a7f"),
    ("gujarati", 18, "\u0a80-\u0aff"),
    ("oriya", 19, "\u0b00-\u0b7f"),
    ("tamil", 20, "\u0b80-\u0bff"),
    ("telugu", 21, "\u0c00-\u0c7f"),
    ("kannada", 22, "\u0c80-\u0cff"),
    ("malayalam", 23, "\u0d00-\u0d7f"),
    ("thai", 24, "\u0e00-\u0e7f"),
    ("lao", 25, "\u0e80-\u0eff"),
    ("georgian", 26, "\u10a0-\u10ff"),
    ("kana", 49, "\u3040-\u30ff\u31f0-\u31ff"),
    ("hangul", 56, "\u1100-\u11ff\u3130-\u318f\uac00-\ud7af"),
    ("han", 59, "\u3000-\u303f\u3100-\u312f\u3400-\u9fff\uf900-\ufaff\uff00-\uffef"),
    ("tibetan", 70, "\u0f00-\u0fff"),
    ("syriac", 71, "\u0700-\u074f"),
    ("sinhala", 73, "\u0d80-\u0dff"),
    ("myanmar", 74, "\u1000-\u109f"),
    ("ethiopic", 75, "\u1200-\u139f"),
    ("khmer", 80, "\u1780-\u17ff"),
    ("mongolian", 81, "\u1800-\u18af"),
)
#: Operators, dingbats, other symbols and the letters of equations.
_SYMBOL_BITS = (38, 46, 47, 89)
_SYMBOL_LETTERS = (
    "\u2100-\u23ff\u2460-\u2bff\ue000-\uf8ff\U0001d400-\U0001d7ff\U0001f000-\U0001faff"
)
_LETTERS = {
    **{script: re.compile(f"[{letters}]") for script, _, letters in _SCRIPTS},
    SYMBOLS: re.compile(f"[{_SYMBOL_LETTERS}]"),
}
#: What a person calls a script, and a free font that has it, where its own name says neither.
_KNOWN_AS = {
    "han": ("Chinese", "Noto Sans CJK SC"),
    "kana": ("Japanese", "Noto Sans CJK JP"),
    "hangul": ("Korean", "Noto Sans CJK KR"),
    "tibetan": ("Tibetan", "Noto Serif Tibetan"),
    SYMBOLS: ("symbol", "Noto Sans Symbols 2"),
}
#: Fonts of pictures. Their characters are plain letters in the file, drawn as Unicode symbols.
_PICTURE_FONT = re.compile(r"symbol|webdings|wingdings( [23])?|zapf ?dingbats|mt extra|marlett")

#: A theme lists a font for every script there is, whatever the document is written in.
_THEME_FONTS = re.compile(r"<a:font\b[^>]*>")
_ATTRIBUTE = re.compile(r"""=\s*["']([^"'<>]{1,200})["']""")


@dataclass(frozen=True, slots=True)
class InstalledFace:
    """One face of a font file on this computer.

    Attributes:
        path: The font file.
        face: Which font of a collection; 0 for any other file.
        family: The family's English name, or the only one it has.
        names: Every name of the family, as some documents name a font in its own language.
        bold: Whether this is the bold face.
        italic: Whether this is the italic or oblique face.
        scripts: The scripts it says it has, of those :func:`scripts_of` finds.
    """

    path: Path
    face: int
    family: str
    names: tuple[str, ...]
    bold: bool
    italic: bool
    scripts: frozenset[str]

    def helper_font(self, name: str | None = None) -> HelperFont:
        """The face as the helper takes it, under the name a document has for it."""
        return HelperFont(name or self.family, self.path, self.bold, self.italic, self.face)


def pack_folder(program: Path) -> Path:
    """The folder of the font pack that ships beside ``document-helper.mjs``."""
    return program.parent / "fonts"


def read_pack(folder: Path) -> tuple[HelperFont, ...]:
    """The fonts of the pack.

    Raises:
        DocumentHelperError: The pack or a font of it is not there.
    """
    try:
        listed = json.loads((folder / "pack.json").read_text(encoding="utf-8"))["files"]
    except OSError as error:
        raise DocumentHelperError(
            DocumentHelperReason.HELPER_MISSING,
            f"The fonts of the documents helper are not installed at {folder}.",
        ) from error
    fonts = tuple(
        HelperFont(entry["family"], folder / entry["file"], entry["bold"], entry["italic"])
        for entry in listed
    )
    for font in fonts:
        if not font.path.is_file():
            raise DocumentHelperError(
                DocumentHelperReason.HELPER_MISSING,
                f"The font {font.path.name} of the documents helper is missing.",
            )
    return fonts


def font_folders(
    platform: str = sys.platform, env: Mapping[str, str] | None = None, home: Path | None = None
) -> tuple[Path, ...]:
    """The folders fonts are installed in, the person's own first.

    Args:
        platform: ``sys.platform`` of the system asked about.
        env: Its environment.
        home: The person's home folder.
    """
    env = os.environ if env is None else env
    home = home or Path.home()
    if platform == "win32":
        local = Path(env.get("LOCALAPPDATA") or home / "AppData" / "Local")
        windows = Path(env.get("WINDIR") or env.get("SystemRoot") or "C:/Windows")
        # Windows installs a font for one person here, and Office the ones it downloads there.
        return (
            local / "Microsoft/Windows/Fonts",
            local / "Microsoft/FontCache/4/CloudFonts",
            windows / "Fonts",
        )
    if platform == "darwin":
        office = (f"Microsoft {name}.app" for name in ("Word", "Excel", "PowerPoint"))
        return (
            home / "Library/Fonts",
            Path("/Library/Fonts"),
            Path("/System/Library/Fonts"),
            # The fonts macOS downloads when they are first used, most Asian ones among them.
            Path("/System/Library/AssetsV2"),
            *(Path("/Applications") / name / "Contents/Resources/DFonts" for name in office),
        )
    data = Path(env.get("XDG_DATA_HOME") or home / ".local/share")
    shared = (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    folders = [data / "fonts", home / ".fonts", *(Path(folder) / "fonts" for folder in shared)]
    folders += [Path("/usr/local/share/fonts"), Path("/usr/share/fonts")]
    return tuple(dict.fromkeys(folders))


def installed_fonts(
    folders: Sequence[Path] | None = None, cache: Path | None = None
) -> tuple[InstalledFace, ...]:
    """Every font face installed on this computer.

    A font file is read once. What it says is kept with its size and time in CLIO's data folder,
    so later calls only list the folders.

    Args:
        folders: Where to look; the folders of this system when not given.
        cache: The file to keep the index in.
    """
    cache = cache or user_data_dir() / "documents" / "installed-fonts.json"
    kept = _read_cache(cache)
    found: dict[str, dict[str, Any]] = {}
    for path in _font_files(font_folders() if folders is None else folders):
        name = str(path)
        try:
            status = path.stat()
        except OSError:
            continue  # Removed since the folder was listed.
        stamp = [status.st_size, status.st_mtime_ns]
        entry = kept.get(name)
        if entry is None or entry["stamp"] != stamp:
            entry = {"stamp": stamp, "faces": _read_faces(path)}
        found[name] = entry
    if found != kept:
        _write_cache(cache, found)
    return tuple(
        InstalledFace(
            path=Path(name),
            face=face["face"],
            family=face["family"],
            names=tuple(face["names"]),
            bold=face["bold"],
            italic=face["italic"],
            scripts=frozenset(face["scripts"]),
        )
        for name, entry in found.items()
        for face in entry["faces"]
    )


def fonts_for(
    source: Path, installed: Iterable[InstalledFace], pack: Sequence[HelperFont]
) -> tuple[HelperFont, ...]:
    """What the helper may draw one file with, the preferred first.

    The installed fonts the file names come first, then the pack, which stands in by width and by
    class for what is not installed, then the installed fonts that have a script or the symbols
    the file uses. A file of an older format is only read by the helper, so all fonts are offered.

    Args:
        source: The document, workbook or presentation.
        installed: The fonts of this computer.
        pack: The fonts that ship beside the helper.
    """
    installed = tuple(installed)
    text = _document_text(source)
    if text is None:
        named = [face.helper_font(name) for face in installed for name in face.names]
        return _once([*named, *pack])
    wanted = {
        _key(name): name.strip()
        for value in {*_ATTRIBUTE.findall(text)}
        for name in unescape(value).split(",")
    }
    scripts = scripts_of(text)
    if any(_PICTURE_FONT.fullmatch(name) for name in wanted):
        scripts |= {SYMBOLS}
    fonts = [
        face.helper_font(wanted[_key(name)])
        for face in installed
        for name in face.names
        if _key(name) in wanted
    ]
    # Unifont is made of dots: it is the last choice for a character nothing else has.
    by_script = sorted(
        (face for face in installed if face.scripts & scripts),
        key=lambda face: "unifont" in face.family.lower(),
    )
    return _once([*fonts, *pack, *(face.helper_font() for face in by_script)])


def scripts_of(text: str) -> frozenset[str]:
    """The scripts of a text that a Latin, Greek and Cyrillic font has no letters of."""
    return frozenset(script for script, letters in _LETTERS.items() if letters.search(text))


@dataclass(frozen=True, slots=True)
class MissingScript:
    """A script of a document that no font on this computer has, as a person is told of it.

    Attributes:
        script: What it is called, such as ``Chinese``; ``other`` for what is in none we know.
        characters: How many different characters of it were drawn as question marks.
        font: A free font that has it; empty for ``other``.
    """

    script: str
    characters: int
    font: str


def missing_scripts(characters: Iterable[str]) -> tuple[MissingScript, ...]:
    """The scripts of the characters a PDF lacks, the one with the most of them first."""
    counts: dict[tuple[str, str], int] = {}
    for character in characters:
        script = next((name for name, letters in _LETTERS.items() if letters.search(character)), "")
        known = (
            (script.capitalize(), f"Noto Sans {script.capitalize()}") if script else ("other", "")
        )
        named = _KNOWN_AS.get(script, known)
        counts[named] = counts.get(named, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: -item[1])
    return tuple(MissingScript(script, count, font) for (script, font), count in ordered)


def families_for(
    characters: Iterable[str], installed: Iterable[InstalledFace] | None = None
) -> tuple[str, ...]:
    """The installed font families that say they have a script of these characters.

    Nothing is read from the disk when there are no characters, or when they are of no script
    that a font names.
    """
    scripts = scripts_of("".join(characters))
    if not scripts:
        return ()
    faces = installed_fonts() if installed is None else installed
    return tuple(sorted({face.family for face in faces if face.scripts & scripts}))


def missing_note(characters: Sequence[str]) -> str:
    """One sentence for each script a PDF lacks, for whoever reads the result; else nothing."""
    return " ".join(
        f"No font on this computer has {found.characters} {found.script} character"
        f"{'' if found.characters == 1 else 's'} of this document: the PDF shows a question mark "
        "for each." + (f" {found.font} is a free font that has them." if found.font else "")
        for found in missing_scripts(characters)
    )


def _once(fonts: Iterable[HelperFont]) -> tuple[HelperFont, ...]:
    return tuple(dict.fromkeys(fonts))


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _document_text(source: Path) -> str | None:
    """The markup of a zipped document, or the text of a table; nothing for any other format."""
    if source.suffix.lower() == ".csv":
        data = source.read_bytes()
        try:
            return data.decode("utf-16" if data[:2] in {b"\xff\xfe", b"\xfe\xff"} else "utf-8")
        except UnicodeDecodeError:
            return None
    try:
        with source.open("rb") as file:
            if file.read(2) != b"PK":
                # A .doc or .ppt of a newer Office has a ZIP inside, with its theme alone.
                return None
        with zipfile.ZipFile(source) as package:
            parts = [
                package.open(part).read(_LARGEST_PART).decode("utf-8", "replace")
                for part in package.infolist()
                if part.filename.lower().endswith(".xml")
            ]
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError):
        # An older format, a file with a password, or a damaged one, which the helper reports.
        return None
    text = _THEME_FONTS.sub("", "\n".join(parts))
    # Letters some writers save as `&#x5D0;`.
    return unescape(text) if "&#" in text else text


def _font_files(folders: Sequence[Path]) -> list[Path]:
    return sorted(
        {
            path
            for folder in folders
            if folder.is_dir()
            for path in folder.rglob("*")
            if path.suffix.lower() in FONT_SUFFIXES
        }
    )


def _read_cache(cache: Path) -> dict[str, dict[str, Any]]:
    try:
        kept = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # Not made yet, or not whole: the fonts are read again.
    if not isinstance(kept, dict) or kept.get("version") != _CACHE_VERSION:
        return {}
    files: dict[str, dict[str, Any]] = kept["files"]
    return files


def _write_cache(cache: Path, files: dict[str, dict[str, Any]]) -> None:
    cache.parent.mkdir(parents=True, exist_ok=True)
    # Two conversions can index at once; each writes a whole file.
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=cache.parent, prefix=cache.name, delete=False
    ) as part:
        json.dump({"version": _CACHE_VERSION, "files": files}, part, ensure_ascii=False)
    os.replace(part.name, cache)


def _read_faces(path: Path) -> list[dict[str, Any]]:
    """What a font file says of its faces; none for a file that is no font or is damaged."""
    try:
        with path.open("rb") as file:
            head = file.read(12)
            starts: tuple[int, ...] = (0,)
            if head[:4] == b"ttcf":
                count = min(struct.unpack(">I", head[8:12])[0], _MOST_FACES)
                starts = struct.unpack(f">{count}I", file.read(4 * count))
            faces = [_read_face(file, start, index) for index, start in enumerate(starts)]
    except (OSError, struct.error, ValueError, IndexError):
        return []
    return [face for face in faces if face]


def _read_face(file: BinaryIO, start: int, index: int) -> dict[str, Any] | None:
    file.seek(start + 4)
    count = struct.unpack(">H", file.read(2))[0]
    file.seek(start + 12)
    directory = file.read(16 * count)
    tables = {}
    for at in range(0, len(directory), 16):
        tag, _, offset, length = struct.unpack_from(">4sIII", directory, at)
        tables[tag] = (offset, length)

    def table(tag: bytes) -> bytes:
        offset, length = tables.get(tag, (0, 0))
        file.seek(offset)
        return file.read(min(length, _LARGEST_TABLE))

    names = _family_names(table(b"name"))
    if not names:
        return None
    metrics = table(b"OS/2")
    bits = 0
    if len(metrics) >= 58:
        for word, value in enumerate(struct.unpack_from(">4I", metrics, 42)):
            bits |= value << (32 * word)
    if len(metrics) >= 64:
        selection = struct.unpack_from(">H", metrics, 62)[0]
        bold, italic = bool(selection & 0x20), bool(selection & 0x201)
    else:
        style = struct.unpack_from(">H", table(b"head"), 44)[0]
        bold, italic = bool(style & 1), bool(style & 2)
    scripts = [script for script, bit, _ in _SCRIPTS if bits >> bit & 1]
    if any(bits >> bit & 1 for bit in _SYMBOL_BITS):
        scripts.append(SYMBOLS)
    return {
        "face": index,
        "family": names[0],
        "names": names,
        "bold": bold,
        "italic": italic,
        "scripts": scripts,
    }


def _family_names(table: bytes) -> list[str]:
    """The names of a font's family (name 1), the English one first."""
    if len(table) < 6:
        return []
    count, storage = struct.unpack_from(">HH", table, 2)
    names: dict[str, int] = {}
    for at in range(count):
        platform, _, language, name, length, offset = struct.unpack_from(">6H", table, 6 + 12 * at)
        if name != 1:
            continue
        raw = table[storage + offset : storage + offset + length]
        if platform == 1:
            # A Macintosh name is only read where it is in the Roman encoding.
            text = raw.decode("mac-roman") if language == 0 else ""
        else:
            text = raw.decode("utf-16-be", "ignore")
        text = text.strip("\0 ")
        if text:
            rank = 0 if platform == 3 and language & 0x3FF == 9 else 1 if platform == 1 else 2
            names[text] = min(rank, names.get(text, rank))
    return sorted(names, key=lambda text: names[text])
