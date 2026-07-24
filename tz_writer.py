"""Сборка итогового ТЗ в .docx.

Заголовок = тема сторис, подзаголовки = слайды. Каждый слайд содержит
визуал, текст/подпись, интерактив и отсылку к брендкиту.
"""
from __future__ import annotations

import io
from datetime import datetime

from docx import Document


def build_docx(project: str, tz_list: list[dict], brandkit: dict[str, str]) -> io.BytesIO:
    """Собирает .docx из списка ТЗ и возвращает поток байтов для отправки в чат."""
    doc = Document()

    doc.add_heading(f"Техническое задание на сторис — {project}", level=0)

    meta = doc.add_paragraph()
    meta.add_run(datetime.now().strftime("Сформировано: %d.%m.%Y %H:%M")).italic = True

    # Блок брендкита для контекста дизайнера.
    doc.add_heading("Брендкит проекта", level=1)
    _add_kv(doc, "Цветовая гамма", brandkit.get("colors"))
    _add_kv(doc, "Шрифт", brandkit.get("fonts"))
    _add_kv(doc, "Логотип", brandkit.get("logo"))
    _add_kv(doc, "Тон/слоган", brandkit.get("tone"))

    for i, tz in enumerate(tz_list, start=1):
        theme = tz.get("theme", f"Тема {i}")
        doc.add_heading(f"{i}. {theme}", level=1)

        fmt = tz.get("format", "")
        if fmt:
            p = doc.add_paragraph()
            p.add_run("Формат сторис: ").bold = True
            p.add_run(fmt)

        for slide in tz.get("slides", []):
            num = slide.get("number", "?")
            doc.add_heading(f"Слайд {num}", level=2)
            _add_kv(doc, "Визуал", slide.get("visual"))
            _add_kv(doc, "Текст/подпись", slide.get("text"))
            interactive = slide.get("interactive", "").strip()
            if interactive and interactive not in ("-", "—", "нет"):
                _add_kv(doc, "Интерактив", interactive)

        bk = tz.get("brandkit", {})
        if bk:
            doc.add_heading("Применение брендкита", level=2)
            _add_kv(doc, "Фон", bk.get("background"))
            _add_kv(doc, "Шрифт", bk.get("font"))
            _add_kv(doc, "Логотип", bk.get("logo"))

    buffer = io.BytesIO()
    doc.save(buffer)
    buffer.seek(0)
    return buffer


def _add_kv(doc: Document, key: str, value: str | None) -> None:
    """Добавляет абзац вида «Ключ: значение» с жирным ключом."""
    text = (value or "").strip()
    if not text:
        return
    p = doc.add_paragraph()
    run = p.add_run(f"{key}: ")
    run.bold = True
    p.add_run(text)
