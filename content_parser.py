"""Разбор контент-плана и вычленение тем сторис.

Поддерживаемые форматы: .xlsx, .csv, .docx, .txt

Логика вычленения сторис:
  * xlsx/csv — ищем колонку с заголовком вроде «тип», «формат», «площадка»,
    «рубрика» и берём строки, где значение содержит «сторис»
    (регистронезависимо). Если такой колонки нет — проверяем всю строку.
  * docx — ищем заголовок (heading) с текстом вроде «Сторис» и забираем
    список/абзацы под ним до следующего заголовка.
  * txt — каждая непустая строка это отдельная тема.
"""
from __future__ import annotations

import csv
import os
import re

from docx import Document
from openpyxl import load_workbook

# Ключевое слово, по которому распознаём сторис (рус. «сторис/сториз» и англ. «stories»).
STORIES_RE = re.compile(r"стори[сз]|stories", re.IGNORECASE)

# Ячейка-метка целой строки/колонки сторис: начинается со слова «Stories»/«Сторис».
# Якорь в начале, чтобы не путать с темами вроде «подводка к сторис».
STORIES_LABEL_RE = re.compile(r"^\s*(stories|сторис|сториз)\b", re.IGNORECASE)

# Заголовки колонок, в которых может лежать тип/формат контента.
TYPE_HEADERS = ("тип", "формат", "площадк", "рубрик", "вид", "категор")

# Служебные значения ячеек, которые темой не являются.
_NOISE_RE = re.compile(r"^(https?://|www\.)", re.IGNORECASE)

# Дата в разных форматах: 06.07.2026, 2026-07-06, 2026-07-06 00:00:00 и т.п.
_DATE_RE = re.compile(r"^\d{1,4}[./-]\d{1,2}[./-]\d{1,4}([ T]\d{1,2}:\d{2}(:\d{2})?)?$")

# Слова-заголовки/служебные подписи, которые сами по себе темой не являются.
_HEADER_WORDS = {
    "статус", "status", "stories", "сторис", "сториз", "тема", "темы",
    "дата", "date", "№", "no", "n", "#", "формат", "день", "дни",
}


def _has_letter(text: str) -> bool:
    return any(ch.isalpha() for ch in text)


def _looks_like_theme(cell: str) -> bool:
    """Похоже ли значение ячейки на реальную тему сторис (а не на номер,
    дату, ссылку или служебную подпись вроде «СТАТУС»/«Дата»)."""
    cell = cell.strip()
    if not cell or _NOISE_RE.match(cell):
        return False
    if not _has_letter(cell):          # чистые числа, «№», пунктуация
        return False
    if _DATE_RE.match(cell):           # даты
        return False
    if cell.lower() in _HEADER_WORDS:  # служебные заголовки
        return False
    return True


class ParseError(Exception):
    """Ошибка разбора файла контент-плана."""


def parse(path: str, filename: str) -> list[str]:
    """Возвращает список тем сторис из файла.

    Бросает ParseError при проблемах чтения. Пустой список означает,
    что сторис в файле не найдены.
    """
    ext = os.path.splitext(filename)[1].lower()
    try:
        if ext == ".xlsx":
            return _parse_xlsx(path)
        if ext == ".csv":
            return _parse_csv(path)
        if ext == ".docx":
            return _parse_docx(path)
        if ext in (".txt", ".text"):
            return _parse_txt(path)
    except ParseError:
        raise
    except Exception as exc:  # noqa: BLE001 — оборачиваем любую ошибку парсинга
        raise ParseError(f"Не удалось прочитать файл: {exc}") from exc

    raise ParseError(
        f"Формат «{ext or 'без расширения'}» не поддерживается. "
        "Пришлите .xlsx, .csv, .docx или .txt."
    )


# --------------------------- вспомогательное ---------------------------

def _clean(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _is_stories(text: str) -> bool:
    return bool(STORIES_RE.search(text))


def _find_type_column(headers: list[str]) -> int:
    """Индекс колонки с типом/форматом, либо -1."""
    for i, h in enumerate(headers):
        low = h.lower()
        if any(key in low for key in TYPE_HEADERS):
            return i
    return -1


def _row_theme(row: list[str], type_col: int) -> str:
    """Выбирает текст темы из строки: самую длинную непустую ячейку,
    исключая колонку типа (там обычно просто слово «сторис»)."""
    candidates = [
        cell for i, cell in enumerate(row)
        if cell and i != type_col
    ]
    if not candidates:
        candidates = [c for c in row if c]
    return max(candidates, key=len) if candidates else ""


def _is_noise(cell: str) -> bool:
    """Ячейки, которые не являются темой (ссылки-референсы и т.п.)."""
    return bool(_NOISE_RE.match(cell))


def _extract_calendar(rows: list[list[str]]) -> list[str]:
    """Календарный/матричный формат: слева метка «Stories», а темы разложены
    по колонкам-дням вправо. Берём ячейки строки после метки как отдельные темы."""
    themes: list[str] = []
    for row in rows:
        if not row:
            continue
        if STORIES_LABEL_RE.match(row[0]):
            for cell in row[1:]:
                if _looks_like_theme(cell):
                    themes.append(cell.strip())
    return themes


def _extract_vertical(rows: list[list[str]]) -> list[str]:
    """Вертикальный список: заголовок «Stories» сверху, а темы идут вниз
    по колонке под ним (рядом номер, дата, статус). Собираем тему из каждой
    строки ниже заголовка, отбрасывая номера, даты и колонку статуса."""
    header_idx = None
    for i, row in enumerate(rows):
        if any(STORIES_LABEL_RE.match(c) for c in row):
            header_idx = i
            break
    if header_idx is None:
        return []

    header = rows[header_idx]
    # Колонки статуса исключаем, чтобы не принять «Выложен»/«не сделан» за тему.
    status_cols = {
        j for j, c in enumerate(header) if re.search(r"статус|status", c, re.IGNORECASE)
    }

    themes: list[str] = []
    for row in rows[header_idx + 1:]:
        candidates = [
            c.strip() for j, c in enumerate(row)
            if j not in status_cols and _looks_like_theme(c)
        ]
        if candidates:
            themes.append(max(candidates, key=len))
    return themes


def _rows_to_themes(rows: list[list[str]]) -> list[str]:
    """Общая логика для табличных форматов (xlsx/csv)."""
    rows = [r for r in rows if any(cell for cell in r)]
    if not rows:
        return []

    # 1) Календарь: метка «Stories» слева, темы по колонкам-дням справа.
    calendar = _extract_calendar(rows)
    if calendar:
        return _dedup(calendar)

    # 2) Вертикальный список: заголовок «Stories» сверху, темы в колонке ниже.
    vertical = _extract_vertical(rows)
    if vertical:
        return _dedup(vertical)

    headers = rows[0]
    type_col = _find_type_column(headers)
    themes: list[str] = []

    if type_col >= 0:
        # Есть колонка типа — берём строки, где в ней встречается «сторис».
        for row in rows[1:]:
            cell = row[type_col] if type_col < len(row) else ""
            if _is_stories(cell):
                theme = _row_theme(row, type_col)
                if theme:
                    themes.append(theme)
    else:
        # Колонки типа нет — проверяем строку целиком.
        for row in rows[1:] if len(rows) > 1 else rows:
            joined = " ".join(row)
            if _is_stories(joined):
                theme = _row_theme(row, -1)
                # Убираем само слово «сторис» из темы, если оно единственный маркер.
                if theme:
                    themes.append(theme)

    return _dedup(themes)


def _dedup(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for it in items:
        it = it.strip()
        key = it.lower()
        if it and key not in seen:
            seen.add(key)
            result.append(it)
    return result


# --------------------------- парсеры форматов ---------------------------

def _parse_xlsx(path: str) -> list[str]:
    wb = load_workbook(path, read_only=True, data_only=True)
    rows: list[list[str]] = []
    # Собираем строки со всех листов.
    for ws in wb.worksheets:
        for excel_row in ws.iter_rows(values_only=True):
            rows.append([_clean(c) for c in excel_row])
    wb.close()
    return _rows_to_themes(rows)


def _parse_csv(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(f, dialect)
        rows = [[_clean(c) for c in row] for row in reader]
    return _rows_to_themes(rows)


def _parse_docx(path: str) -> list[str]:
    doc = Document(path)
    themes: list[str] = []
    capturing = False

    for para in doc.paragraphs:
        text = para.text.strip()
        style = (para.style.name or "").lower() if para.style else ""
        is_heading = style.startswith("heading") or style.startswith("заголовок") or style == "title"

        if is_heading:
            if _is_stories(text):
                # Нашли заголовок раздела сторис — начинаем собирать.
                capturing = True
            elif capturing:
                # Начался следующий раздел — прекращаем.
                capturing = False
            continue

        if capturing and text:
            # Убираем маркеры списков в начале строки.
            cleaned = re.sub(r"^[\-•–—*\d\.\)]+\s*", "", text).strip()
            if cleaned:
                themes.append(cleaned)

    # Также заглядываем в таблицы документа (частый формат контент-планов).
    if not themes:
        table_rows: list[list[str]] = []
        for table in doc.tables:
            for row in table.rows:
                table_rows.append([_clean(c.text) for c in row.cells])
        if table_rows:
            themes = _rows_to_themes(table_rows)

    return _dedup(themes)


def _parse_txt(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8-sig") as f:
        lines = f.readlines()
    themes = []
    for line in lines:
        cleaned = re.sub(r"^[\-•–—*\d\.\)]+\s*", "", line.strip()).strip()
        if cleaned:
            themes.append(cleaned)
    return _dedup(themes)
