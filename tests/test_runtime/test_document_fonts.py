"""The fonts one document is drawn with: the index of a computer's fonts and the choice."""

from __future__ import annotations

import os
import zipfile
from pathlib import Path

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTCollection, TTFont

from clio_agent.runtime.document_fonts import (
    font_folders,
    fonts_for,
    installed_fonts,
    read_pack,
)
from clio_agent.runtime.document_helper_contract import (
    DocumentHelperError,
    DocumentHelperReason,
    HelperFont,
)

HEBREW, KANA, HAN = 11, 49, 59


def font(family: str, *bits: int, bold: bool = False, local: str | None = None) -> TTFont:
    """A font of one empty glyph that says it has the scripts of ``bits``."""
    builder = FontBuilder(1000)
    builder.setupGlyphOrder([".notdef"])
    builder.setupCharacterMap({})
    builder.setupGlyf({".notdef": TTGlyphPen(None).glyph()})
    builder.setupHorizontalMetrics({".notdef": (500, 0)})
    builder.setupHorizontalHeader(ascent=800, descent=-200)
    name = {"en": family, "ja": local} if local else family
    builder.setupNameTable({"familyName": name, "styleName": "Bold" if bold else "Regular"})
    ranges = {
        f"ulUnicodeRange{word + 1}": sum(1 << bit % 32 for bit in bits if bit // 32 == word)
        for word in range(4)
    }
    builder.setupOS2(fsSelection=0x20 if bold else 0x40, **ranges)
    builder.setupPost()
    return builder.font


def docx(path: Path, body: str) -> Path:
    """A package with one part of WordprocessingML, and a theme that lists a font per script."""
    with zipfile.ZipFile(path, "w") as package:
        package.writestr("word/document.xml", body)
        package.writestr(
            "word/theme/theme1.xml",
            '<a:latin typeface="Calibri"/><a:font script="Jpan" typeface="ＭＳ ゴシック"/>',
        )
    return path


@pytest.fixture
def computer(tmp_path: Path) -> Path:
    """A folder of fonts with a subfolder, a collection, a damaged font and no font."""
    folder = tmp_path / "fonts"
    (folder / "more").mkdir(parents=True)
    font("Calibri").save(folder / "calibri.ttf")
    font("Calibri", bold=True).save(folder / "calibrib.ttf")
    font("David", HEBREW).save(folder / "more" / "david.TTF")
    collection = TTCollection()
    collection.fonts = [
        font("MS Gothic", KANA, HAN, local="ＭＳ ゴシック"),
        font("MS UI Gothic", KANA, HAN),
    ]
    collection.save(folder / "msgothic.ttc")
    (folder / "broken.ttf").write_bytes(b"\0\1\0\0\xff\xff")
    (folder / "readme.txt").write_text("no font")
    return folder


PACK = (HelperFont("Carlito", Path("/pack/Carlito-Regular.ttf")),)


def test_the_index_has_every_face_and_reads_a_font_once(computer: Path, tmp_path: Path) -> None:
    """Faces of a collection, names in two languages, and a changed font are in the index."""
    cache = tmp_path / "data" / "installed.json"
    first = installed_fonts([computer], cache)
    assert [(face.family, face.face, face.bold) for face in first] == [
        ("Calibri", 0, False),
        ("Calibri", 0, True),
        ("David", 0, False),
        ("MS Gothic", 0, False),
        ("MS UI Gothic", 1, False),
    ]
    assert first[3].names == ("MS Gothic", "ＭＳ ゴシック")
    assert first[3].scripts == {"kana", "han"}
    written = cache.stat().st_mtime_ns
    assert installed_fonts([computer], cache) == first
    assert cache.stat().st_mtime_ns == written
    font("Candara").save(computer / "calibri.ttf")
    os.utime(computer / "calibri.ttf", (1, 1))
    (computer / "msgothic.ttc").unlink()
    assert [face.family for face in installed_fonts([computer], cache)] == [
        "Candara",
        "Calibri",
        "David",
    ]
    cache.write_text("{")
    assert len(installed_fonts([computer], cache)) == 3


def test_a_document_gets_its_fonts_the_pack_and_the_fonts_of_its_scripts(
    computer: Path, tmp_path: Path
) -> None:
    """Named fonts are first, under the name the document has for them; other scripts stay out."""
    installed = installed_fonts([computer], tmp_path / "installed.json")

    def chosen(body: str) -> list[str]:
        source = docx(tmp_path / "file.docx", body)
        return [face.family for face in fonts_for(source, installed, PACK)]

    assert chosen("<w:t>Hello</w:t>") == ["Calibri", "Calibri", "Carlito"]
    assert chosen("<w:t>שלום</w:t>") == ["Calibri", "Calibri", "Carlito", "David"]
    assert chosen('<w:rFonts w:eastAsia="ＭＳ ゴシック"/>')[2] == "ＭＳ ゴシック"
    assert chosen("<w:t>&#x3042;</w:t>")[3:] == ["MS Gothic", "MS UI Gothic"]


def test_an_older_format_is_offered_every_font(computer: Path, tmp_path: Path) -> None:
    """Only the helper reads a .doc, even one that has a ZIP with its theme inside."""
    installed = installed_fonts([computer], tmp_path / "installed.json")
    source = tmp_path / "old.doc"
    package = docx(tmp_path / "theme.zip", "").read_bytes()
    source.write_bytes(b"\xd0\xcf\x11\xe0" * 128 + package)
    families = {face.family for face in fonts_for(source, installed, PACK)}
    assert {"Calibri", "David", "MS Gothic", "ＭＳ ゴシック", "MS UI Gothic", "Carlito"} == families


def test_a_missing_pack_is_said(tmp_path: Path) -> None:
    """The pack is part of the helper: without it the reason is that the helper is missing."""
    with pytest.raises(DocumentHelperError) as error:
        read_pack(tmp_path)
    assert error.value.reason is DocumentHelperReason.HELPER_MISSING


def test_the_folders_of_each_system_have_the_person_s_own_first() -> None:
    """Fonts installed for one person count as much as the system's."""
    home = Path("/home/ada")
    windows = font_folders("win32", {"LOCALAPPDATA": "C:/L", "WINDIR": "C:/Windows"}, home)
    assert windows[0] == Path("C:/L/Microsoft/Windows/Fonts")
    assert windows[-1] == Path("C:/Windows/Fonts")
    assert font_folders("darwin", {}, home)[0] == home / "Library/Fonts"
    linux = font_folders("linux", {"XDG_DATA_DIRS": "/opt/share"}, home)
    assert linux[0] == home / ".local/share/fonts"
    assert {Path("/opt/share/fonts"), Path("/usr/share/fonts")} <= set(linux)
