"""The older formats with a bit of everything in them: ``everything.doc``, ``.rtf``, ``.odt``, ``.xls``,
``.ods``, ``.ppt`` and ``.odp``. LibreOffice writes them from files made here.

What is in them is what a conversion can lose: tracked changes, a comment on some words, a form field,
a table of contents, conditional formats, drop-down lists, filters, speaker notes and transitions.
``refused.doc`` is ``report.doc`` with a tracked change, and the reader of those refuses its tables.
"""

from pathlib import Path

import docx
import openpyxl
from docx.oxml import parse_xml
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, NamedStyle, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation
from pptx import Presentation
from pptx.util import Inches

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
#: What each is saved as, by LibreOffice's names.
FORMATS = {
    "everything.docx": ("doc", "rtf", "odt"),
    "refused.docx": ("doc",),
    "everything.xlsx": ("xls", "ods"),
    "everything.pptx": ("ppt", "odp"),
}


MADE = 'w:author="Ana" w:date="2026-12-01T10:00:00Z"'
DELETED = f'<w:del {W} w:id="902" {MADE}><w:r><w:delText>DELETED </w:delText></w:r></w:del>'


def _field(paragraph, instruction, result, data=""):
    for xml in (
        f'<w:fldChar w:fldCharType="begin">{data}</w:fldChar>',
        f'<w:instrText xml:space="preserve"> {instruction} </w:instrText>',
        '<w:fldChar w:fldCharType="separate"/>',
        f"<w:t>{result}</w:t>",
        '<w:fldChar w:fldCharType="end"/>',
    ):
        paragraph._p.append(parse_xml(f"<w:r {W}>{xml}</w:r>"))


def _text(path):
    file = docx.Document()
    _field(file.add_paragraph(), 'TOC \\o "1-3" \\h', "Method 1")
    file.add_heading("Method", 1)
    paragraph = file.add_paragraph("These words have a comment.")
    file.add_comment(paragraph.runs, "Please check this", author="Ana", initials="A")
    paragraph = file.add_paragraph("Kept. ")
    for xml in (
        f'<w:ins {W} w:id="901" {MADE}><w:r><w:t>INSERTED </w:t></w:r></w:ins>',
        DELETED,
    ):
        paragraph._p.append(parse_xml(xml))
    _field(
        file.add_paragraph("Name: "),
        "FORMTEXT",
        "type here",
        '<w:ffData><w:name w:val="Name1"/><w:enabled/><w:calcOnExit w:val="0"/>'
        '<w:textInput><w:default w:val="type here"/></w:textInput></w:ffData>',
    )
    file.core_properties.title, file.core_properties.author = "Everything", "Ana"
    file.save(path)


def _refused(path):
    file = docx.Document(Path(__file__).with_name("report.docx"))
    file.paragraphs[1]._p.append(parse_xml(DELETED))
    file.save(path)


def _workbook(path):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Data"
    sheet.append(["Name", "Value", "Twice"])
    for row in range(2, 8):
        sheet.append([f"row{row}", row * 10, f"=B{row}*2"])
    sheet["A10"] = CellRichText("plain ", TextBlock(InlineFont(b=True, color="FFFF0000"), "red"))
    book.add_named_style(NamedStyle("Mine", font=Font(bold=True, color="FF00AA00")))
    sheet["A11"] = "named"
    sheet["A11"].style = "Mine"
    pink = PatternFill("solid", bgColor="FFFFC7CE")
    sheet.conditional_formatting.add(
        "B2:B7", CellIsRule(operator="greaterThan", formula=["40"], fill=pink)
    )
    choices = DataValidation(type="list", formula1='"a,b,c"')
    sheet.add_data_validation(choices)
    choices.add("D2")
    sheet.auto_filter.ref = "A1:C7"
    book.save(path)


def _deck(path):
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[1])
    slide.shapes.title.text = "Title words"
    slide.placeholders[1].text = "First point"
    slide.notes_slide.notes_text_frame.text = "SPEAKER NOTES HERE"
    slide = deck.slides.add_slide(deck.slide_layouts[5])
    slide.shapes.title.text = "Links"
    box = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(3), Inches(1))
    run = box.text_frame.paragraphs[0].add_run()
    run.text, run.hyperlink.address = "a link", "https://example.org/"
    fade = (
        '<p:transition xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        "<p:fade/></p:transition>"
    )
    slide._element.append(parse_xml(fade))
    deck.core_properties.title, deck.core_properties.author = "Everything", "Ana"
    deck.save(path)


def everything(folder: Path) -> None:
    """Write the modern files the old ones are saved from, into ``folder``."""
    _text(folder / "everything.docx")
    _refused(folder / "refused.docx")
    _workbook(folder / "everything.xlsx")
    _deck(folder / "everything.pptx")
