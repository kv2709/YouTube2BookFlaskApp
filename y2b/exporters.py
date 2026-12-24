"""Генерация книг в FB2 и PDF.

Порт src/lib/y2b/exporters.ts (исходник — core/exporters.py).
Файлы не пишутся на диск, а возвращаются как данные
(строка FB2 / байты PDF) для отдачи браузеру.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from fpdf import FPDF

PROGRAM_USED = (
    "YouTube2Book v3.6 — вайб-кодинг Qwen 3.7Plus "
    "по идее и под руководством Юрия Киреева, 2026"
)

_FONTS_DIR = Path(__file__).resolve().parent.parent / "fonts"


def _escape_xml(s: str) -> str:
    return escape(s, {'"': "&quot;", "'": "&apos;"})


def build_fb2(paragraphs: list[str], title: str, lang: str) -> str:
    today = date.today()
    date_value = today.isoformat()
    date_human = today.strftime("%d.%m.%Y")

    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<FictionBook xmlns="http://www.gribuser.ru/xml/fictionbook/2.0" '
        'xmlns:l="http://www.w3.org/1999/xlink">',
        "<description>",
        "  <title-info>",
        "    <genre>nonfiction</genre>",
        f"    <book-title>{_escape_xml(title)}</book-title>",
        f"    <lang>{_escape_xml(lang)}</lang>",
        f'    <date value="{date_value}">{date_human}</date>',
        "  </title-info>",
        "  <document-info>",
        "    <author><nickname>YouTube Transcript</nickname></author>",
        f'    <date value="{date_value}">{date_human}</date>',
        f"    <program-used>{_escape_xml(PROGRAM_USED)}</program-used>",
        "  </document-info>",
        "</description>",
        "<body>",
        f"<title><p>📖 {_escape_xml(title)}</p></title>",
    ]

    section_len = 15
    for i in range(0, len(paragraphs), section_len):
        section = paragraphs[i:i + section_len]
        idx = i // section_len + 1
        parts.append("<section>")
        parts.append(f"  <title><p>Часть {idx}</p></title>")
        for para in section:
            parts.append(f"  <p>{_escape_xml(para)}</p>")
        parts.append("</section>")

    parts.append("</body>")
    parts.append("</FictionBook>")
    return "\n".join(parts)


def _load_fonts(pdf: FPDF) -> None:
    regular = _FONTS_DIR / "DejaVuSans.ttf"
    bold = _FONTS_DIR / "DejaVuSans-Bold.ttf"
    if not regular.is_file() or not bold.is_file():
        raise RuntimeError("Не удалось загрузить шрифты для PDF (папка fonts).")
    pdf.add_font("DejaVu", "", str(regular))
    pdf.add_font("DejaVu", "B", str(bold))


def build_pdf(paragraphs: list[str], title: str) -> bytes:
    pdf = FPDF(orientation="P", unit="pt", format=(595.28, 841.89))  # A4
    pdf.set_title(title)
    pdf.set_producer(PROGRAM_USED)
    pdf.set_auto_page_break(auto=True, margin=40)
    pdf.set_margins(40, 40, 40)
    pdf.add_page()

    _load_fonts(pdf)
    regular, bold = ("DejaVu", ""), ("DejaVu", "B")

    page_width = pdf.w
    margin = 40
    content_width = page_width - margin * 2

    # Заголовок: 18pt, полужирный, по центру
    pdf.set_font(bold[0], bold[1], 18)
    pdf.set_text_color(26, 26, 26)
    pdf.multi_cell(content_width, 24, text=title, align="C")
    pdf.ln(10)

    # Абзацы: 12pt
    pdf.set_font(regular[0], regular[1], 12)
    pdf.set_text_color(38, 38, 38)
    for para in paragraphs:
        pdf.multi_cell(content_width, 16, text=para)
        pdf.ln(3)

    return bytes(pdf.output())
