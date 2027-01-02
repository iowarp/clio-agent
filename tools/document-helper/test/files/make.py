"""Makes the test files again: ``python make.py`` in a folder with python-docx, python-pptx,
openpyxl, Pillow and fontTools, and LibreOffice (``soffice``) for the formats those do not write.

The files are kept in Git, so neither the build nor the tests run this. Some are not made here but
taken from the test files of ooxml-core (Apache-2.0), most of them saved by Microsoft Office:
``macros.xlsm``, ``slicers.xlsx``, ``timeline.xlsx`` and the four ``password.*``.
"""

import io
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import docx
import openpyxl
from docx.enum.section import WD_SECTION
from docx.oxml import parse_xml
from layouts import layouts
from lxml import etree
from metafiles import CASES
from old import FORMATS, everything
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.worksheet.pagebreak import Break
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

HERE = Path(__file__).parent
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def shaded(cell, pattern, colour, fill):
    cell._tc.get_or_add_tcPr().append(
        parse_xml(f'<w:shd {W} w:val="{pattern}" w:color="{colour}" w:fill="{fill}"/>')
    )


def report():
    """Two sections, the first ending in a table; .odt, .rtf and .doc are this file converted."""
    file = docx.Document()
    file.styles["Normal"].font.name = "Liberation Sans"
    file.add_paragraph("Quarterly report")
    table = file.add_table(2, 2)
    table.style = "Table Grid"
    for index, text in enumerate(["Region", "Sales", "North", "4711"]):
        table.cell(index // 2, index % 2).text = text
    shaded(table.cell(0, 0), "clear", "auto", "FFCC00")
    file.add_section(WD_SECTION.NEW_PAGE)
    file.add_paragraph("Second page")
    file.save(HERE / "report.docx")


def shading():
    """Black lines on white in one cell, and black alone in the other."""
    file = docx.Document()
    table = file.add_table(1, 2)
    shaded(table.cell(0, 0), "horzStripe", "000000", "FFFFFF")
    shaded(table.cell(0, 1), "solid", "000000", "FFFFFF")
    for cell in table.rows[0].cells:
        cell.text = "\n\n\n"
    file.save(HERE / "shading.docx")


def book():
    """Two pages by a page break, a chart, and formulas nothing has calculated yet."""
    file = openpyxl.Workbook()
    sheet = file.active
    sheet.title = "Data"
    for row in [["Region", "Sales"], ["North", 3], ["South", 5], ["East", 2]]:
        sheet.append(row)
    sheet["A6"], sheet["B6"] = "Total", "=SUM(B2:B4)"
    sheet["A7"], sheet["B7"] = "Mean", "=ROUND(AVERAGE(B2:B4),2)"
    sheet["A8"], sheet["B8"] = "Best", "=INDEX(A2:A4,MATCH(MAX(B2:B4),B2:B4,0))"
    sheet["A40"] = "Second page"
    sheet.row_breaks.append(Break(id=39))
    chart = BarChart()
    chart.title = "Sales by region"
    chart.width, chart.height = 11, 7
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=4), titles_from_data=True)
    chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=4))
    sheet.add_chart(chart, "A12")
    sheet.oddFooter.center.text = "Page &P of &N"
    file.save(HERE / "book.xlsx")
    (HERE / "book.csv").write_text("Region,Sales\nNorth,3\nSouth,5\n", encoding="utf-8")


def deck():
    """A table, a shape with a colour of its own, a chart and a picture."""
    file = Presentation()
    slide = file.slides.add_slide(file.slide_layouts[5])
    slide.shapes.title.text = "Quarterly slides"
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(1)).table
    for index, text in enumerate(["Region", "Sales", "North", "4711"]):
        table.cell(index // 2, index % 2).text = text
    slide = file.slides.add_slide(file.slide_layouts[6])
    shape = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(1), Inches(1), Inches(3), Inches(2))
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor(0, 160, 80)
    data = CategoryChartData()
    data.categories = ["a", "b", "c"]
    data.add_series("Visits", (1, 2, 3))
    slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5), Inches(1), Inches(4), Inches(3), data
    )
    picture = io.BytesIO()
    Image.new("RGB", (40, 40), (230, 0, 230)).save(picture, "PNG")
    picture.seek(0)
    slide.shapes.add_picture(picture, Inches(1), Inches(4), Inches(2))
    outline = slide.shapes.build_freeform(Inches(4), Inches(5))
    outline.add_line_segments([(Inches(6), Inches(5)), (Inches(6), Inches(7))])
    outline = outline.convert_to_shape()
    outline.fill.solid()
    outline.fill.fore_color.rgb = RGBColor(0, 0, 200)
    file.save(HERE / "deck.pptx")


def tints():
    """Table cells painted with a quarter of black, which a .ppt keeps as a transparency."""
    file = Presentation()
    slide = file.slides.add_slide(file.slide_layouts[6])
    table = slide.shapes.add_table(1, 1, Inches(1), Inches(1), Inches(8), Inches(4)).table
    table.cell(0, 0)._tc.get_or_add_tcPr().append(
        etree.fromstring(
            f'<a:solidFill xmlns:a="{A}"><a:srgbClr val="000000"><a:alpha val="25000"/>'
            "</a:srgbClr></a:solidFill>"
        )
    )
    file.save(HERE / "tints.pptx")


def characters():
    """A character of a script Liberation Sans lacks in a table, a chart and a title."""
    file = Presentation()
    slide = file.slides.add_slide(file.slide_layouts[5])
    slide.shapes.title.text = "Title \u6c49 here"
    table = slide.shapes.add_table(1, 2, Inches(1), Inches(2), Inches(6), Inches(1)).table
    table.cell(0, 0).text, table.cell(0, 1).text = "Cell \u5b57 one", "Cell two"
    file.save(HERE / "characters.pptx")
    book = openpyxl.Workbook()
    sheet = book.active
    for row in [["Region", "Sales \u6c49"], ["North", 3], ["South", 5]]:
        sheet.append(row)
    chart = BarChart()
    chart.title = "Chart \u5b57 title"
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=3))
    sheet.add_chart(chart, "A6")
    book.save(HERE / "characters.xlsx")
    text = docx.Document()
    text.add_paragraph("Words \u6c49 around")
    text.save(HERE / "characters.docx")


def fitted():
    """A title in a box its line spacing does not fit, and three sizes of text in a table cell."""
    file = Presentation()
    slide = file.slides.add_slide(file.slide_layouts[5])
    title = slide.shapes.title
    title.left, title.top, title.width, title.height = (Inches(size) for size in (1, 1, 8, 0.4))
    title.text = "Quarterly results"
    title.text_frame.paragraphs[0].line_spacing = Pt(40)
    slide = file.slides.add_slide(file.slide_layouts[6])
    table = slide.shapes.add_table(2, 1, Inches(1), Inches(1), Inches(4), Inches(0.8)).table
    paragraph = table.cell(0, 0).text_frame.paragraphs[0]
    for text, size, colour in (
        ("Big ", 32, "0000C8"),
        ("small ", 8, "00A050"),
        ("mid", 16, "C80000"),
    ):
        run = paragraph.add_run()
        run.text = text
        run.font.size = Pt(size)
        run.font.color.rgb = RGBColor.from_string(colour)
    table.cell(1, 0).text = "Next row"
    file.save(HERE / "fitted.pptx")


def charts():
    """What a chart leaves to its defaults: markers, the title of one series, axis titles, colours."""
    file = openpyxl.Workbook()
    sheet = file.active
    for row in [["", "Visitors", "South"], ["a", 3, 4], ["b", 5, 2], ["c", 2, 6]]:
        sheet.append(row)

    def add(chart, at, last):
        chart.width, chart.height = 15, 7
        chart.add_data(
            Reference(sheet, min_col=2, max_col=last, min_row=1, max_row=4), titles_from_data=True
        )
        chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=4))
        sheet.add_chart(chart, at)

    lines = LineChart()
    lines.x_axis.title, lines.y_axis.title = "Across title", "Upward title"
    add(lines, "A8", 3)
    add(BarChart(), "A24", 2)
    file.save(HERE / "charts.xlsx")

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    data = CategoryChartData()
    data.categories = ["a", "b", "c"]
    data.add_series("Visitors", (3, 5, 2))
    for index, kind in enumerate((XL_CHART_TYPE.LINE_MARKERS, XL_CHART_TYPE.COLUMN_CLUSTERED)):
        chart = slide.shapes.add_chart(
            kind, Inches(0.2 + 4.9 * index), Inches(1), Inches(4.7), Inches(4), data
        ).chart
        chart.category_axis.has_title = chart.value_axis.has_title = True
        chart.category_axis.axis_title.text_frame.text = "Across title"
        chart.value_axis.axis_title.text_frame.text = "Upward title"
        if index:
            # A pattern of green lines on white.
            chart.plots[0].series[0].format.fill.patterned()
            fill = chart.plots[0].series[0].format.fill
            fill.fore_color.rgb, fill.back_color.rgb = RGBColor(0, 160, 0), RGBColor(255, 255, 255)
    deck.save(HERE / "charts.pptx")


def glow():
    """A shape and a picture with a wide red glow and nothing else that is red."""
    effect = (
        f'<a:effectLst xmlns:a="{A}"><a:glow rad="400000"><a:srgbClr val="FF0000"/></a:glow>'
        "</a:effectLst>"
    )
    file = Presentation()
    slide = file.slides.add_slide(file.slide_layouts[6])
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(1), Inches(2), Inches(2), Inches(2))
    shape.fill.solid()
    shape.fill.fore_color.rgb = RGBColor(255, 255, 255)
    picture = io.BytesIO()
    Image.new("RGB", (40, 40), (255, 255, 255)).save(picture, "PNG")
    picture.seek(0)
    image = slide.shapes.add_picture(picture, Inches(6), Inches(2), Inches(2))
    for element in (shape, image):
        properties = element._element.spPr
        properties.append(etree.fromstring(effect))
    file.save(HERE / "glow.pptx")


def metafiles():
    """One slide for each way a metafile is transparent, on yellow."""
    file = Presentation()
    names = [name for name in CASES if name != "dib32"]
    for index in range(len(names)):
        slide = file.slides.add_slide(file.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = RGBColor(255, 255, 153)
        stand_in = io.BytesIO()
        Image.new("RGB", (4, 4), (index, 0, 0)).save(stand_in, "PNG")
        stand_in.seek(0)
        slide.shapes.add_picture(stand_in, Inches(2), Inches(2), Inches(5), Inches(3))
    buffer = io.BytesIO()
    file.save(buffer)
    source = zipfile.ZipFile(buffer)
    with zipfile.ZipFile(HERE / "metafiles.pptx", "w", zipfile.ZIP_DEFLATED) as target:
        for part in source.namelist():
            data = source.read(part)
            if match := re.fullmatch(r"ppt/media/image(\d+)\.png", part):
                part, data = part[:-4] + ".emf", CASES[names[int(match[1]) - 1]]
            elif part.endswith(".rels"):
                data = re.sub(rb"(image\d+)\.png", rb"\1.emf", data)
            elif part == "[Content_Types].xml":
                data = data.replace(
                    b'Extension="png" ContentType="image/png"',
                    b'Extension="emf" ContentType="image/x-emf"',
                )
            target.writestr(part, data)


def converted():
    """The older and the OpenDocument formats, by LibreOffice."""
    with tempfile.TemporaryDirectory() as folder:
        everything(Path(folder))
        for name, formats in {
            "report.docx": ("odt", "rtf", "doc"),
            "book.xlsx": ("ods", "xls"),
            "deck.pptx": ("odp", "ppt"),
            "tints.pptx": ("ppt",),
            **FORMATS,
        }.items():
            for extension in formats:
                subprocess.run(
                    [
                        "soffice",
                        f"-env:UserInstallation=file://{folder}/profile",
                        "--headless",
                        "--convert-to",
                        extension,
                        "--outdir",
                        folder,
                        str(Path(folder if name in FORMATS else HERE) / name),
                    ],
                    check=True,
                )
                made = Path(name).with_suffix(f".{extension}").name
                shutil.copy(Path(folder) / made, HERE / made)


if __name__ == "__main__":
    for make in (
        report,
        shading,
        book,
        deck,
        tints,
        characters,
        fitted,
        charts,
        glow,
        metafiles,
        layouts,
        converted,
    ):
        make()
