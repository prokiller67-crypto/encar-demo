"""Build the final IVR report from its published Markdown source."""
from pathlib import Path
import html
import json
import re

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_COLOR_INDEX
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.shared import Cm, Pt, RGBColor


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT
OUT.mkdir(parents=True, exist_ok=True)
source = (ROOT / "final_report.md").read_text()
assert "SOURCE_COMMIT_SHA" not in source
assert "[\u0414\u041e\u041f\u041e\u041b\u041d\u0418\u0422\u042c " not in source
report_date = "3 ноября 2026 года"
doc = Document()
section = doc.sections[0]
# A4 matches the official HSE title-page reference, inspected before authoring.
section.page_width = Cm(21)
section.page_height = Cm(29.7)
section.top_margin = section.bottom_margin = Cm(2)
section.left_margin = section.right_margin = Cm(2)
section.header_distance = section.footer_distance = Cm(0.8)
section.different_first_page_header_footer = True


def font(style, size=14, bold=False):
    style.font.name = "Times New Roman"
    style.font.size = Pt(size)
    style.font.bold = bold
    style.font.color.rgb = RGBColor(0, 0, 0)
    rpr = style.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.insert(0, fonts)
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn("w:" + key), "Times New Roman")
    for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        fonts.attrib.pop(qn("w:" + key), None)


for name in ("Normal", "Title", "Subtitle", "Heading 1", "Heading 2", "Header", "Footer"):
    style = doc.styles[name]
    font(style, bold=name in ("Title", "Heading 1", "Heading 2"))
    fmt = style.paragraph_format
    fmt.line_spacing = 1.5
    fmt.space_after = Pt(6)
    fmt.space_before = Pt(0)
    fmt.widow_control = True
    fmt.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    if name in ("Heading 1", "Heading 2"):
        fmt.space_before = Pt(12)
        fmt.keep_with_next = True
        fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
    for node in list(style.element.xpath("./w:pPr/w:pBdr")):
        node.getparent().remove(node)

doc.styles["Normal"].paragraph_format.first_line_indent = Cm(1.25)
doc.styles["Title"].paragraph_format.keep_with_next = True

header = section.header.paragraphs[0]
header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
header.add_run(f"Итоговый отчёт · {report_date}").italic = True
footer = section.footer.paragraphs[0]
footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
field = OxmlElement("w:fldSimple")
field.set(qn("w:instr"), "PAGE")
footer._p.append(field)


def cover(text, before=0, after=0, align=WD_ALIGN_PARAGRAPH.CENTER, style="Normal"):
    p = doc.add_paragraph(style=style)
    p.alignment = align
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.space_before = Pt(before)
    p.paragraph_format.space_after = Pt(after)
    p.add_run(text)
    return p


cover("Национальный исследовательский университет\n«Высшая школа экономики»")
cover("Лицей", after=55)
cover("Индивидуальная выпускная работа", after=12)
title = source.splitlines()[0].removeprefix("# ")
cover(title, after=18, style="Title")
cover(f"Итоговый отчёт о проекте\nОт {report_date}", after=36)
cover("Выполнил\nНижевясов Никита Сергеевич\n11И7", align=WD_ALIGN_PARAGRAPH.RIGHT, after=72)
cover("Москва 2026")
doc.add_page_break()


def add_text(p, text):
    for token in re.split(r"(https?://[^\s]+)", text):
        if token.startswith(("https://", "http://")):
            url = token.rstrip(".,;")
            trailing = token[len(url):]
            link = OxmlElement("w:hyperlink")
            link.set(qn("r:id"), p.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
            run = OxmlElement("w:r")
            pr = OxmlElement("w:rPr")
            color = OxmlElement("w:color")
            color.set(qn("w:val"), "000000")
            pr.append(color)
            run.append(pr)
            t = OxmlElement("w:t")
            t.text = url
            run.append(t)
            link.append(run)
            p._p.append(link)
            if trailing:
                p.add_run(trailing)
        else:
            p.add_run(token)


started = False
for block in source.split("\n\n"):
    if block.startswith("## "):
        started = True
    if not started:
        continue
    text = block.strip()
    if text.startswith("### "):
        doc.add_heading(text[4:], level=2)
    elif text.startswith("## "):
        p = doc.add_heading(text[3:], level=1)
        if text == "## Источники и материалы проверки":
            p.paragraph_format.page_break_before = True
    else:
        p = doc.add_paragraph()
        add_text(p, text.replace("\n", " "))
        if text.startswith("[ДОПОЛНИТЬ "):
            p.paragraph_format.first_line_indent = Cm(0)
            for run in p.runs:
                run.font.highlight_color = WD_COLOR_INDEX.YELLOW
        if re.match(r"\[\d+\]", text):
            p.paragraph_format.first_line_indent = Cm(0)
            p.paragraph_format.keep_together = True

doc.core_properties.title = title
doc.core_properties.subject = "Final project report"
doc.core_properties.author = "Нижевясов Никита Сергеевич"
doc.core_properties.keywords = "ИВР, Encar, final"
doc.core_properties.comments = "Final report with documented research formats and product limitations."
output = OUT / "nizhevyasov_ivr_report.docx"
doc.save(output)


print(json.dumps({"docx": str(output), "bytes": output.stat().st_size, "paragraphs": len(doc.paragraphs)}, indent=2))
