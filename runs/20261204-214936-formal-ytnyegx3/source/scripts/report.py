"""Build the editable report from the exact batch that it cites."""

import argparse
import csv
import hashlib
import re
from statistics import median
import json
from pathlib import Path
import sys

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.shared import Inches, Pt, RGBColor

PROJECT = Path(__file__).resolve().parent.parent
OLD = PROJECT / "runs/20261119-015858-formal-1nchmx32"
PILOT = PROJECT / "runs/20261119-015658-pilot-3w3x0aa_"
FIRST_PILOT = PROJECT / "runs/diagnostics/20261119-015030-pilot-jc1dvrmf"
TITLE = "Nginx 静态文档服务的性能优化：网页预压缩与文件发送路径的实测比较"
GROUPS = {"baseline": "基线", "A": "A", "B": "B", "AB": "A+B"}
ZH_FONT, LATIN_FONT = "Hiragino Sans GB", "Arial"
INK, MUTED, NAVY = "18242E", "456071", "223F55"


def csv_rows(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def text_font(font, size, color=INK, bold=False):
    font.name = LATIN_FONT
    font.size = Pt(size)
    font.bold = bold
    font.color.rgb = RGBColor.from_string(color)


def style_font(style, size, color=INK, bold=False):
    text_font(style.font, size, color, bold)
    props = style.element.get_or_add_rPr()
    fonts = props.get_or_add_rFonts()
    for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        fonts.attrib.pop(qn(f"w:{key}"), None)
    fonts.set(qn("w:eastAsia"), ZH_FONT)


def style_setup(doc):
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin, section.bottom_margin = Inches(0.72), Inches(0.62)
    section.left_margin, section.right_margin = Inches(0.80), Inches(0.80)
    section.footer_distance = Inches(0.34)
    grid = section._sectPr.find(qn("w:docGrid"))
    if grid is not None:
        section._sectPr.remove(grid)
    st = doc.styles
    for name, size, color, bold, before, after, spacing in (
        ("Normal", 11.2, INK, False, 0, 8, 1.19),
        ("Title", 21, "000000", True, 0, 14, 1.10),
        ("Heading 1", 15, "000000", True, 12, 7, 1.13),
        ("Heading 2", 11.8, "000000", True, 9, 5, 1.13),
        ("Caption", 9.4, MUTED, False, 5, 5, 1.10),
    ):
        item = st[name]
        style_font(item, size, color, bold)
        layout = item.paragraph_format
        layout.space_before, layout.space_after = Pt(before), Pt(after)
        layout.line_spacing = Pt(18.5) if name == "Normal" else spacing
        layout.keep_together = True
        if name.startswith("Heading") or name == "Title":
            layout.keep_with_next = True
        border = item.element.xpath("./w:pPr/w:pBdr")
        if border:
            border[0].getparent().remove(border[0])
    for name, size, color, after in (
        ("Course", 10, MUTED, 8), ("Reference", 9.6, INK, 5),
        ("Table Text", 9.7, INK, 0), ("Footer Note", 8.7, MUTED, 0),
    ):
        item = st.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        item.base_style = st["Normal"]
        style_font(item, size, color)
        item.paragraph_format.space_after = Pt(after)
        item.paragraph_format.line_spacing = Pt(14) if name == "Reference" else 1.12
    footer = section.footer.paragraphs[0]
    footer.style = st["Footer Note"]
    footer.paragraph_format.tab_stops.add_tab_stop(Inches(6.9), WD_TAB_ALIGNMENT.RIGHT)
    footer.add_run("软件系统优化课程项目\t")
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), "PAGE")
    footer._p.append(fld)


def add_table(doc, headings, rows, widths, left_columns=()):
    table = doc.add_table(rows=0, cols=len(headings))
    table.alignment, table.autofit = WD_TABLE_ALIGNMENT.CENTER, False
    for col, width in zip(table.columns, widths):
        col.width = Inches(width)
    props = table._tbl.tblPr
    size = props.first_child_found_in("w:tblW")
    size.set(qn("w:type"), "dxa")
    size.set(qn("w:w"), str(round(sum(widths) * 1440)))
    edges = OxmlElement("w:tblBorders")
    for tag in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = OxmlElement(f"w:{tag}")
        for name, value in (("val", "single"), ("sz", "6"), ("color", "D9D9D9")):
            edge.set(qn(f"w:{name}"), value)
        edges.append(edge)
    props.append(edges)
    margins = OxmlElement("w:tblCellMar")
    for side, padding in (("top", "62"), ("bottom", "62"), ("left", "92"), ("right", "92")):
        margin = OxmlElement(f"w:{side}")
        margin.set(qn("w:w"), padding)
        margin.set(qn("w:type"), "dxa")
        margins.append(margin)
    props.append(margins)
    for index, values in enumerate([headings, *rows]):
        row = table.add_row()
        row_props = row._tr.get_or_add_trPr()
        row_props.append(OxmlElement("w:cantSplit"))
        if index == 0:
            row_props.append(OxmlElement("w:tblHeader"))
        for col, (cell, value, width) in enumerate(zip(row.cells, values, widths)):
            cell.width = Inches(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            shade = OxmlElement("w:shd")
            shade.set(qn("w:fill"), "294A62" if index == 0 else ("F2F6F8" if index % 2 == 0 else "FFFFFF"))
            cell._tc.get_or_add_tcPr().append(shade)
            para = cell.paragraphs[0]
            para.style = doc.styles["Table Text"]
            para.alignment = (WD_ALIGN_PARAGRAPH.LEFT if col in left_columns
                              else WD_ALIGN_PARAGRAPH.CENTER)
            lines = str(value).split("\n")
            for line_number, line in enumerate(lines):
                if line_number:
                    para.add_run().add_break()
                run = para.add_run(line)
                if index == 0:
                    text_font(run.font, 9.6, "FFFFFF", True)
                elif line_number:
                    text_font(run.font, 8.6, MUTED)
    return table


def caption(doc, value, after=False):
    p = doc.add_paragraph(value, "Caption")
    p.paragraph_format.keep_with_next = not after
    return p


def reference(doc, prefix, label, url=None):
    p = doc.add_paragraph(prefix, "Reference")
    if url is None:
        p.add_run(label)
        return
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), p.part.relate_to(url, RT.HYPERLINK, is_external=True))
    run = OxmlElement("w:r")
    formatting = OxmlElement("w:rPr")
    for tag, value in (("color", "1D527D"), ("u", "single")):
        node = OxmlElement(f"w:{tag}")
        node.set(qn("w:val"), value)
        formatting.append(node)
    run.append(formatting)
    word = OxmlElement("w:t")
    word.text = label
    run.append(word)
    link.append(run)
    p._p.append(link)

