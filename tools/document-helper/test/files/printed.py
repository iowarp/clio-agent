"""The small files behind patches 26 to 32: ``python printed.py``, with what ``make.py`` needs."""

import io
import re
import zipfile
from pathlib import Path

import docx
import openpyxl
from openpyxl.drawing.image import Image as SheetImage
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
from PIL import Image
from pptx import Presentation
from pptx.chart.data import XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_CONNECTOR
from pptx.oxml import parse_xml
from pptx.util import Inches, Pt

HERE = Path(__file__).parent
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A14 = "http://schemas.microsoft.com/office/drawing/2010/main"
MATH = "http://schemas.openxmlformats.org/officeDocument/2006/math"
CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"
SVG_PART = "http://schemas.microsoft.com/office/drawing/2016/SVG/main"
ICON = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96"><style>.dark{fill:#00A050}'
    '</style><path class="dark" d="M8 8H88V88H8Z"/></svg>'
)


def _png() -> io.BytesIO:
    data = io.BytesIO()
    Image.new("RGB", (96, 96), "red").save(data, "PNG")
    data.seek(0)
    return data


def svg_alone(path: Path) -> None:
    """Makes the one picture of a package an SVG, with no PNG beside it, as Inkscape saves it."""
    with zipfile.ZipFile(path) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as package:
        for name, data in parts.items():
            text = data.decode() if name.endswith((".xml", ".rels")) else ""
            if name.endswith(".png"):
                name, data = f"{name[:-4]}.svg", ICON.encode()
            elif name == "[Content_Types].xml":
                kind = '<Default Extension="svg" ContentType="image/svg+xml"/>'
                data = text.replace("<Override", f"{kind}<Override", 1).encode()
            elif name.endswith(".rels"):
                data = text.replace(".png", ".svg").encode()
            elif "blip " in text:
                data = re.sub(
                    r'<a:blip [^>]*r:embed="(\w+)"[^>]*(?:/>|></a:blip>|>.*?</a:blip>)',
                    rf'<a:blip xmlns:a="{A}"><a:extLst><a:ext uri="{{96DAC541-7B7A-43D3-8B79-37D633B846F1}}">'
                    rf'<asvg:svgBlip xmlns:asvg="{SVG_PART}" xmlns:r="{R}" r:embed="\1"/></a:ext></a:extLst></a:blip>',
                    text,
                    flags=re.S,
                ).encode()
            package.writestr(name, data)


def icons() -> None:
    """A letter and a sheet with one picture each, which is an SVG alone."""
    letter = docx.Document()
    letter.add_picture(_png())
    letter.save(HERE / "icon.docx")
    book = openpyxl.Workbook()
    book.active.add_image(SheetImage(_png()), "B2")
    book.save(HERE / "icon.xlsx")
    for name in ("icon.docx", "icon.xlsx"):
        svg_alone(HERE / name)


def _text(slide, xml: str, top: float, width: float = 6, body: str = "") -> None:
    """A text box in Liberation Sans with paragraphs of DrawingML."""
    frame = slide.shapes.add_textbox(Inches(1), Inches(top), Inches(width), Inches(1)).text_frame
    frame.word_wrap = True
    element = frame._txBody
    for child in list(element)[1:]:
        element.remove(child)
    space = f'xmlns:a="{A}" xmlns:a14="{A14}" xmlns:m="{MATH}"'
    for child in parse_xml(f"<a:x {space}>{body or '<a:lstStyle/>'}{xml}</a:x>"):
        element.append(child)


def _run(text: str, size: int = 18, extra: str = "") -> str:
    face = '<a:latin typeface="Liberation Sans"/>'
    return f'<a:r><a:rPr lang="en-US" sz="{size}00">{extra}{face}</a:rPr><a:t>{text}</a:t></a:r>'


def _equation_run(text: str, colour: str) -> str:
    fill = f'<a:solidFill><a:srgbClr val="{colour}"/></a:solidFill>'
    return f'<m:r><a:rPr sz="2800">{fill}</a:rPr><m:t>{text}</m:t></m:r>'


def talk() -> None:
    """Three slides: text, a chart with a trendline, and lines beside a table."""
    deck = Presentation()
    blank = deck.slide_layouts[6]

    slide = deck.slides.add_slide(blank)
    equation = _equation_run("a", "FF0000") + _equation_run("b", "00A050")
    _text(
        slide,
        '<a:p><a14:m><m:oMathPara><m:oMath><m:d><m:dPr><m:begChr m:val="["/><m:endChr m:val="]"/>'
        f"</m:dPr><m:e>{equation}</m:e></m:d></m:oMath></m:oMathPara></a14:m></a:p>",
        0.5,
    )
    words = (
        "Every word of this paragraph is set between the two edges of its box, as in a book. " * 2
    )
    _text(slide, f'<a:p><a:pPr algn="just"/>{_run(words)}</a:p>', 2)
    link = slide.shapes.add_textbox(Inches(1), Inches(4), Inches(6), Inches(1)).text_frame
    run = link.paragraphs[0].add_run()
    run.text, run.font.size = "Linked words", Pt(40)
    run.font.color.rgb = RGBColor(0, 0, 255)
    run.hyperlink.address = "https://example.org/"

    slide = deck.slides.add_slide(blank)
    data = XyChartData()
    series = data.add_series("Measured")
    for x in range(1, 7):
        series.add_data_point(x, x * x + 2)
    frame = slide.shapes.add_chart(
        XL_CHART_TYPE.XY_SCATTER, Inches(1), Inches(1), Inches(7), Inches(5), data
    )
    chart = frame.chart._chartSpace
    line = parse_xml(
        f'<c:trendline xmlns:c="{CHART}" xmlns:a="{A}"><c:spPr><a:ln w="12700"><a:solidFill>'
        '<a:srgbClr val="FF0000"/></a:solidFill></a:ln></c:spPr><c:trendlineType val="poly"/>'
        '<c:order val="2"/><c:dispRSqr val="1"/><c:dispEq val="1"/><c:trendlineLbl><c:txPr>'
        '<a:bodyPr/><a:p><a:pPr><a:defRPr sz="1800"><a:solidFill><a:srgbClr val="FF0000"/>'
        "</a:solidFill></a:defRPr></a:pPr></a:p></c:txPr></c:trendlineLbl></c:trendline>"
    )
    chart.xpath("//c:ser/c:xVal")[0].addprevious(line)

    slide = deck.slides.add_slide(blank)
    thin = slide.shapes.add_connector(
        MSO_CONNECTOR.STRAIGHT, Inches(1), Inches(1), Inches(8), Inches(1)
    )
    thin.line.width, thin.line.color.rgb = Pt(0.5), RGBColor(255, 0, 0)
    thin.line._get_or_add_ln().append(parse_xml(f'<a:tailEnd xmlns:a="{A}" type="triangle"/>'))
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(0.6)).table
    table.cell(0, 0).text, table.cell(1, 0).text = "First row", "Second row"
    empty = table.cell(0, 1).text_frame.paragraphs[0]._p
    empty.append(parse_xml(f'<a:endParaRPr xmlns:a="{A}" lang="en-US" sz="4800"/>'))
    deck.save(HERE / "talk.pptx")


def sheet() -> None:
    """A red picture on a column that prints, and a green one on a column that is hidden."""
    book = openpyxl.Workbook()
    page = book.active
    page["A1"], page["F20"] = "First", "Last"
    for colour, place in (("red", "B2"), ("lime", "D2")):
        data = io.BytesIO()
        Image.new("RGB", (60, 60), colour).save(data, "PNG")
        picture = SheetImage(data)
        column = "ABCD".index(place[0])
        start = AnchorMarker(col=column, row=1)
        end = AnchorMarker(col=column + 1, row=5)
        picture.anchor = TwoCellAnchor("twoCell", start, end)
        page.add_image(picture)
    page.column_dimensions["D"].hidden = True
    book.save(HERE / "hidden.xlsx")


if __name__ == "__main__":
    icons()
    talk()
    sheet()
