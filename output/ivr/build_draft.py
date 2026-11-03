"""Build the reviewable IVR draft and scenario title cards from project sources."""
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


ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "output" / "ivr"
OUT.mkdir(parents=True, exist_ok=True)
source = (ROOT / "docs/ivr-report-draft.md").read_text()
draft_date = "3 ноября 2026 года"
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
header.add_run(f"Черновик · {draft_date}").italic = True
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
cover(f"Итоговый отчёт о проекте\nЧерновик от {draft_date}", after=36)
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
doc.core_properties.subject = "Draft final project report"
doc.core_properties.author = "Нижевясов Никита Сергеевич"
doc.core_properties.keywords = "ИВР, Encar, draft"
doc.core_properties.comments = "Draft with explicitly marked sections requiring real participant and author evidence."
output = OUT / "nizhevyasov_ivr_report_draft.docx"
doc.save(output)

scenarios = re.findall(r"### \[ Сценарий (\d+) - (.+?) \]", (ROOT / "final_scripts.md").read_text())
assert [int(n) for n, _ in scenarios] == list(range(1, 14))
cards = [{"number": int(n), "title": title} for n, title in scenarios]
template = """<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Заставки сценариев Encar</title>
<style>html,body{margin:0;background:white;color:black;height:100%;font-family:Arial,sans-serif}main{height:100%;display:flex;align-items:center;justify-content:center;text-align:center}h1{font-size:clamp(32px,4vw,68px);line-height:1.3;font-weight:400;max-width:86vw;margin:0}h1 span{display:block}aside{position:fixed;bottom:16px;left:0;right:0;text-align:center;color:#666;font-size:16px}.hidden{display:none}</style>
<main><h1><span id="number"></span><span id="title"></span></h1></main>
<aside id="help">← → выбрать сцену · F полный экран · H скрыть подсказку · держать заставку 5 секунд</aside>
<script>
const cards=CARDS_DATA; let index=0;
function show(){document.querySelector('#number').textContent='Сценарий №'+cards[index].number;document.querySelector('#title').textContent=cards[index].title;}
document.addEventListener('keydown',async e=>{if(['ArrowRight','ArrowLeft',' '].includes(e.key)){e.preventDefault();index=(index+(e.key==='ArrowLeft'?-1:1)+cards.length)%cards.length;show();}if(e.code==='KeyH')document.querySelector('#help').classList.toggle('hidden');if(e.code==='KeyF'){if(!document.fullscreenElement)await document.documentElement.requestFullscreen();else await document.exitFullscreen();}});show();
</script></html>"""
(OUT / "video-title-cards.html").write_text(template.replace("CARDS_DATA", json.dumps(cards, ensure_ascii=False)))
print(json.dumps({"docx": str(output), "bytes": output.stat().st_size,
                  "paragraphs": len(doc.paragraphs), "placeholders": source.count("[ДОПОЛНИТЬ "),
                  "scenario_cards": len(cards)}, ensure_ascii=False, indent=2))
