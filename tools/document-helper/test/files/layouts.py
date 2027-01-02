"""The small files behind patches 10 to 21, each with one thing Office lays out in its own way."""

import io
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from pathlib import Path

import docx
import openpyxl
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Inches as WordInches
from docx.shared import Pt as WordPt
from fontTools.feaLib.builder import addOpenTypeFeaturesFromString
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from metafiles import W as EMF_WIDTH
from metafiles import emf, rec
from openpyxl.chart import LineChart, Reference
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.styles import Alignment, Font
from openpyxl.workbook.defined_name import DefinedName
from PIL import Image
from pptx import Presentation
from pptx.opc.package import Part
from pptx.opc.packuri import PackURI
from pptx.util import Inches, Pt

HERE = Path(__file__).parent
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
SQUARE = "あい、。「」（）　\u0915"  # noqa: RUF001 - full-width marks are the point
JOINED = {"محد"[0]: "meem", "محد"[1]: "hah", "محد"[2]: "dal"}


def shapes_font() -> None:
    """A font of boxes: full-width marks a square wide, and Arabic letters that join when shaped.

    A letter on its own has room on both sides. Its joined forms, which only the ``init``,
    ``medi`` and ``fina`` features give, reach the neighbouring letter.
    """
    boxes = {".notdef": (100, 900), "space": None}
    advances = {".notdef": 1000, "space": 300}
    cmap = {0x20: "space"}
    for character in SQUARE:
        name = f"uni{ord(character):04X}"
        boxes[name] = None if character == "　" else (100, 500 if character in "、。」）" else 900)  # noqa: RUF001
        if character in "「（":  # noqa: RUF001
            boxes[name] = (500, 900)
        advances[name] = 1000
        cmap[ord(character)] = name
    for character, letter in JOINED.items():
        cmap[ord(character)] = letter
        for suffix, box in {
            "": (100, 500),
            ".init": (0, 500),
            ".medi": (0, 600),
            ".fina": (100, 600),
        }.items():
            boxes[letter + suffix] = box
            advances[letter + suffix] = 600
    glyphs = {}
    for name, box in boxes.items():
        pen = TTGlyphPen(None)
        if box:
            pen.moveTo((box[0], 0))
            for point in ((box[0], 600), (box[1], 600), (box[1], 0)):
                pen.lineTo(point)
            pen.closePath()
        glyphs[name] = pen.glyph()
    font = FontBuilder(1000, isTTF=True)
    font.setupGlyphOrder(list(boxes))
    font.setupCharacterMap(cmap)
    font.setupGlyf(glyphs)
    font.setupHorizontalMetrics(
        {name: (advances[name], (box or (0,))[0]) for name, box in boxes.items()}
    )
    font.setupHorizontalHeader(ascent=800, descent=-200)
    font.setupNameTable({"familyName": "Shape Test", "styleName": "Regular"})
    font.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    font.setupPost()
    letters = " ".join(JOINED.values())
    features = "languagesystem arab dflt;\n" + "\n".join(
        f"feature {form} {{ script arab; sub [{letters}] by "
        f"[{' '.join(f'{letter}.{form}' for letter in JOINED.values())}]; }} {form};"
        for form in ("init", "medi", "fina")
    )
    addOpenTypeFeaturesFromString(font.font, features)
    font.font["head"].created = font.font["head"].modified = 0
    font.font.recalcTimestamp = False
    font.save(HERE / "shapes.ttf")


def scripts() -> None:
    """An Arabic word, right-to-left and as complex script, Devanagari not so marked, and Japanese."""
    file = docx.Document()
    section = file.sections[0]
    # Ten and three fifths of a 20 pt square.
    section.page_width, section.left_margin, section.right_margin = (
        WordPt(212 + 72),
        WordPt(36),
        WordPt(36),
    )
    spacing = file.settings.element.find(qn("w:characterSpacingControl"))
    spacing.set(qn("w:val"), "compressPunctuation")

    def add(text: str, properties: str) -> None:
        file.add_paragraph()._p.append(
            parse_xml(
                f'<w:r {W}><w:rPr>{properties}</w:rPr><w:t xml:space="preserve">{text}</w:t></w:r>'
            )
        )

    fonts = '<w:rFonts w:ascii="{0}" w:hAnsi="{0}" w:eastAsia="{0}" w:cs="{0}"/>'
    shapes = fonts.format("Shape Test")
    add("محد", f'{shapes}<w:rtl/><w:sz w:val="80"/><w:szCs w:val="80"/>')
    add("محد", f'{shapes}<w:cs/><w:sz w:val="16"/><w:szCs w:val="48"/>')
    add("\u0915" * 3, f'{shapes}<w:sz w:val="16"/><w:szCs w:val="48"/>')
    square = f'{shapes}<w:sz w:val="40"/><w:lang w:eastAsia="ja-JP"/>'
    add("あああああ」（いいいい", square)  # noqa: RUF001 - full-width marks are the point
    file.save(HERE / "scripts.docx")


def grid() -> None:
    """Two lines of Devanagari in Mangal, on a grid of 15 points."""
    file = docx.Document()
    line = file.sections[0]._sectPr.find(qn("w:docGrid"))
    line.set(qn("w:type"), "lines")
    line.set(qn("w:linePitch"), "300")
    fonts = '<w:rFonts w:ascii="Mangal" w:hAnsi="Mangal" w:cs="Mangal"/><w:sz w:val="21"/>'
    file.add_paragraph()._p.append(
        parse_xml(
            f"<w:r {W}><w:rPr>{fonts}</w:rPr>"
            f"<w:t>{chr(0x0915) * 3}</w:t><w:br/><w:t>{chr(0x0915) * 3}</w:t></w:r>"
        )
    )
    file.save(HERE / "grid.docx")


def frames() -> None:
    """A shaded frame with a height of its own, and a line in Arial Black, which is a wide font."""
    file = docx.Document()
    frame = file.add_paragraph("Framed")
    frame._p.get_or_add_pPr().append(
        parse_xml(
            f'<w:framePr {W} w:w="4000" w:h="6000" w:hRule="exact" w:wrap="around" '
            'w:vAnchor="page" w:hAnchor="page" w:x="1000" w:y="1000"/>'
        )
    )
    frame._p.pPr.append(
        parse_xml(
            f'<w:pBdr {W}><w:top w:val="single" w:sz="4" w:space="1" w:color="0000C8"/></w:pBdr>'
        )
    )
    frame._p.pPr.append(parse_xml(f'<w:shd {W} w:val="clear" w:color="auto" w:fill="0000C8"/>'))
    file.save(HERE / "frames.docx")
    file = docx.Document()
    file.sections[0].left_margin = file.sections[0].right_margin = WordInches(2)
    # Longer than the line in Arial Black, and shorter in the bold face that stands in for it.
    run = file.add_paragraph().add_run("Wealth transfers and their economic")
    run.font.name, run.font.size = "Arial Black", WordPt(17)
    file.save(HERE / "widths.docx")


def sheets() -> None:
    """Columns in a font Windows lacks, a title across them, an axis from zero, and an .xls."""
    file = openpyxl.Workbook()
    file._fonts[0] = Font(name="P-AVGARD", size=6)
    sheet = file.active
    sheet["A1"], sheet["B1"] = "Left", "Right"
    sheet["A3"] = "Across all three of these columns, from its first letter"
    for cell in ("A3", "B3", "C3"):
        sheet[cell].alignment = Alignment(horizontal="centerContinuous")
    for column in "ABC":
        sheet.column_dimensions[column].width = 30
    file.save(HERE / "columns.xlsx")

    file = openpyxl.Workbook()
    sheet = file.active
    for index, value in enumerate((5.1e6, 5.6e6, 5.99e6)):
        sheet.append([f"p{index}", value])
    chart = LineChart()
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=3))
    chart.set_categories(Reference(sheet, min_col=1, min_row=1, max_row=3))
    chart.width, chart.height = 15, 9
    chart.y_axis.scaling.min = 0
    chart.x_axis.delete = chart.y_axis.delete = False
    chart.y_axis.number_format = "0.0"
    sheet.add_chart(chart, "A6")
    buffer = io.BytesIO()
    file.save(buffer)
    units = (
        '<dispUnits><builtInUnit val="millions"/><dispUnitsLbl><layout/></dispUnitsLbl></dispUnits>'
    )
    with (
        zipfile.ZipFile(buffer) as source,
        zipfile.ZipFile(HERE / "axis.xlsx", "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for part in source.namelist():
            data = source.read(part)
            if part == "xl/charts/chart1.xml":
                data = data.replace(b"</valAx>", units.encode() + b"</valAx>")
            target.writestr(part, data)

    # Two series that name no colour, and a value axis with a thick red line and its marks.
    file = openpyxl.Workbook()
    sheet = file.active
    for row in ([None, "One", "Two"], ["a", 2, 5], ["b", 4, 3], ["c", 6, 4]):
        sheet.append(row)
    chart = LineChart()
    chart.add_data(
        Reference(sheet, min_col=2, max_col=3, min_row=1, max_row=4), titles_from_data=True
    )
    chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=4))
    for series in chart.series:
        series.graphicalProperties = None
    chart.x_axis.delete = chart.y_axis.delete = False
    chart.y_axis.majorTickMark = "out"
    chart.y_axis.graphicalProperties = GraphicalProperties(
        ln=LineProperties(solidFill="FF0000", w=38100)
    )
    sheet.add_chart(chart, "A6")
    file.save(HERE / "marks.xlsx")

    file = openpyxl.Workbook()
    sheet = file.active
    for row in range(1, 6):
        sheet.append([f"Inside {row}", None, None, None, None, None, f"Outside {row}"])
    sheet.defined_names["_xlnm.Print_Area"] = DefinedName(
        "_xlnm.Print_Area", attr_text="Sheet!$A$1:$E$20"
    )
    picture = io.BytesIO()
    Image.new("RGB", (120, 40), (255, 255, 255)).save(picture, "PNG")
    picture.seek(0)
    sheet.add_image(openpyxl.drawing.image.Image(picture), "A8")
    buffer = io.BytesIO()
    file.save(buffer)
    box = (
        '<xdr:sp><xdr:nvSpPr><xdr:cNvPr id="2" name="Box"/><xdr:cNvSpPr txBox="1"/></xdr:nvSpPr>'
        '<xdr:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1905000" cy="381000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr><xdr:txBody><a:bodyPr/>'
        '<a:p><a:r><a:rPr sz="1400"/><a:t>Text in a box</a:t></a:r></a:p></xdr:txBody></xdr:sp>'
    )
    with tempfile.TemporaryDirectory() as folder:
        made = Path(folder) / "area.xlsx"
        with zipfile.ZipFile(buffer) as source, zipfile.ZipFile(made, "w") as target:
            for part in source.namelist():
                data = source.read(part)
                if part == "xl/drawings/drawing1.xml":
                    text = data.decode()
                    prefix = 'xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"'
                    text = re.sub(r"<(xdr:)?pic>.*</(xdr:)?pic>", box, text, flags=re.S)
                    if "xmlns:xdr" not in text:
                        text = re.sub(r"<wsDr ", f"<wsDr {prefix} ", text, count=1)
                    if "xmlns:a=" not in text:
                        text = text.replace(
                            "<xdr:sp>",
                            '<xdr:sp xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">',
                        )
                    data = text.encode()
                target.writestr(part, data)
        subprocess.run(
            [
                "soffice",
                f"-env:UserInstallation=file://{folder}/profile",
                "--headless",
                "--convert-to",
                "xls",
                "--outdir",
                folder,
                str(made),
            ],
            check=True,
        )
        shutil.copy(Path(folder) / "area.xls", HERE / "area.xls")


def glyph_text() -> bytes:
    """An EMF whose text is the glyph numbers of Arial, as Word saves the charts in its files."""
    font = struct.pack("<I", 1) + struct.pack("<i", -40) + b"\0" * 24
    font += "Arial".encode("utf-16-le").ljust(64, b"\0") + b"\0" * 248
    text = "Numbers"
    glyphs = struct.pack(f"<{len(text)}H", *(ord(letter) - 0x20 + 3 for letter in text))
    advances = struct.pack(f"<{len(text)}I", *[24] * len(text))
    start = 76
    padded = glyphs + b"\0" * (-len(glyphs) % 4)
    out = struct.pack("<4iIff", 0, 0, EMF_WIDTH - 1, 60, 1, 1.0, 1.0)
    out += struct.pack(
        "<2iIII4iI", 10, 10, len(text), start, 0x10, 0, 0, -1, -1, start + len(padded)
    )
    return emf([rec(82, font), rec(37, struct.pack("<I", 1)), rec(84, out + padded + advances)])


def slides() -> None:
    """An icon that is SVG alone, full-width spaces at a line's end, glyph numbers, a subscript."""
    file = Presentation()
    blank = file.slide_layouts[6]

    def picture(slide, name: str, kind: str, data: bytes):
        stand_in = io.BytesIO()
        Image.new("RGB", (4, 4), (255, 255, len(name))).save(stand_in, "PNG")
        stand_in.seek(0)
        shape = slide.shapes.add_picture(stand_in, Inches(2), Inches(2), Inches(5), Inches(3))
        part = Part(PackURI(f"/ppt/media/{name}"), kind, file.part.package, data)
        relation = slide.part.relate_to(
            part, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
        )
        blip = shape._element.blipFill.find(
            "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
        )
        embed = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
        slide.part.drop_rel(blip.get(embed))
        return blip, embed, relation

    icon = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><style>.dark{fill:#00A050}'
        '</style><path class="dark" d="M8 8H88V88H8Z"/></svg>'
    )
    blip, embed, relation = picture(
        file.slides.add_slide(blank), "icon.svg", "image/svg+xml", icon.encode()
    )
    del blip.attrib[embed]
    blip.append(
        parse_xml(
            '<a:extLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            '<a:ext uri="{96DAC541-7B7A-43D3-8B79-37D633B846F1}"><asvg:svgBlip '
            'xmlns:asvg="http://schemas.microsoft.com/office/drawing/2016/SVG/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
            f'r:embed="{relation}"/></a:ext></a:extLst>'
        )
    )

    slide = file.slides.add_slide(blank)
    frame = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(2)).text_frame
    frame.word_wrap = True
    frame.text = "あいあ" + "　" * 90
    frame.add_paragraph().text = "Next"
    for paragraph in frame.paragraphs:
        run = paragraph.runs[0]
        run.font.size, run.font.name = Pt(18), "Liberation Sans"
        properties = run._r.get_or_add_rPr()
        properties.set("lang", "ja-JP")
        properties.set("altLang", "en-US")
        properties.append(
            parse_xml(
                '<a:ea xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'typeface="Shape Test"/>'
            )
        )

    blip, embed, relation = picture(
        file.slides.add_slide(blank), "numbers.emf", "image/x-emf", glyph_text()
    )
    blip.set(embed, relation)

    slide = file.slides.add_slide(blank)
    frame = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame
    run = (
        '<m:r><m:rPr><m:nor/></m:rPr><a:rPr lang="en-US" sz="3200"{0}>'
        '<a:latin typeface="Liberation Sans"/></a:rPr><m:t>{1}</m:t></m:r>'
    )
    frame.paragraphs[0]._p.append(
        parse_xml(
            '<a14:m xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"><m:oMath>'
            + run.format("", "R")
            + run.format(' baseline="-25000"', "S")
            + "</m:oMath></a14:m>"
        )
    )
    file.save(HERE / "layouts.pptx")


def layouts() -> None:
    """All of them."""
    for make in (shapes_font, scripts, grid, frames, sheets, slides):
        make()
