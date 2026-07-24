"""Генерация технического задания на сторис через Claude API.

Для каждой темы модель выбирает подходящий формат сторис и расписывает
последовательность слайдов с учётом брендкита проекта. Запросы батчатся
по несколько тем за вызов, ответ приходит строго в JSON (structured outputs),
чтобы результат было легко разложить по докам.
"""
from __future__ import annotations

import base64
import json

import anthropic

import config

# Схема брендкита для извлечения из PDF-брендбука.
_BRANDKIT_SCHEMA = {
    "type": "object",
    "properties": {
        "colors": {"type": "string", "description": "цветовая гамма: названия и HEX-коды, если есть"},
        "fonts": {"type": "string", "description": "шрифты: названия и начертания"},
        "logo": {"type": "string", "description": "правила расположения логотипа"},
        "tone": {"type": "string", "description": "тон коммуникации и/или слоган"},
    },
    "required": ["colors", "fonts", "logo", "tone"],
    "additionalProperties": False,
}

_BRANDKIT_PROMPT = (
    "Это брендбук/гайдлайн проекта. Извлеки из него брендкит и заполни поля:\n"
    "- colors: цветовая гамма (названия цветов и HEX-коды, если указаны);\n"
    "- fonts: шрифты (названия и начертания);\n"
    "- logo: правила расположения логотипа;\n"
    "- tone: тон коммуникации и/или слоган.\n"
    "Отвечай по-русски, кратко и по делу. Если чего-то в документе нет — напиши «не указано»."
)

# Схема JSON-ответа. Structured outputs гарантируют, что модель вернёт
# ровно эту структуру — без markdown-обёртки и лишнего текста.
_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "theme": {"type": "string"},
                    "format": {
                        "type": "string",
                        "description": "обычный слайд / опрос / вопрос / слайдер / квиз / обратный отсчёт",
                    },
                    "slides": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "number": {"type": "integer"},
                                "visual": {
                                    "type": "string",
                                    "description": "что снять/использовать визуально на слайде",
                                },
                                "text": {
                                    "type": "string",
                                    "description": "точный текст/подпись на слайде",
                                },
                                "interactive": {
                                    "type": "string",
                                    "description": "элемент интерактива или '—', если формат его не предполагает",
                                },
                            },
                            "required": ["number", "visual", "text", "interactive"],
                            "additionalProperties": False,
                        },
                    },
                    "brandkit": {
                        "type": "object",
                        "properties": {
                            "background": {"type": "string", "description": "какой цвет фона"},
                            "font": {"type": "string", "description": "какой шрифт"},
                            "logo": {"type": "string", "description": "где логотип"},
                        },
                        "required": ["background", "font", "logo"],
                        "additionalProperties": False,
                    },
                },
                "required": ["theme", "format", "slides", "brandkit"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

_SYSTEM = (
    "Ты — старший SMM-продюсер агентства. Тебе дают темы сторис и брендкит проекта. "
    "Для каждой темы ты составляешь техническое задание дизайнеру: подбираешь "
    "подходящий формат сторис по смыслу темы (обычный слайд, опрос, вопрос, слайдер, "
    "квиз, обратный отсчёт), расписываешь последовательность слайдов (что снять/"
    "использовать визуально, точный текст/подпись, элемент интерактива), и в каждом "
    "ТЗ ссылаешься на брендкит: какой цвет фона, какой шрифт, где расположить логотип. "
    "Тон текстов на слайдах должен соответствовать тону коммуникации бренда. "
    "Пиши по-русски, конкретно и практично."
)


class GenerationError(Exception):
    """Ошибка вызова Claude API."""


def _brandkit_block(brandkit: dict[str, str]) -> str:
    return (
        "Брендкит проекта:\n"
        f"- Цветовая гамма: {brandkit.get('colors') or 'не задана'}\n"
        f"- Шрифт: {brandkit.get('fonts') or 'не задан'}\n"
        f"- Расположение логотипа: {brandkit.get('logo') or 'не задано'}\n"
        f"- Тон коммуникации/слоган: {brandkit.get('tone') or 'не задан'}"
    )


def _build_prompt(themes: list[str], brandkit: dict[str, str]) -> str:
    numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(themes))
    return (
        f"{_brandkit_block(brandkit)}\n\n"
        f"Темы сторис ({len(themes)} шт.):\n{numbered}\n\n"
        f"Составь ТЗ на КАЖДУЮ тему. Верни объект с массивом results, в котором "
        f"РОВНО {len(themes)} элементов — по одному на каждую тему, в том же порядке. "
        "Не объединяй и не пропускай темы. Поле theme дублируй дословно из списка выше. "
        "Обычно 3–5 слайдов на историю."
    )


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _placeholder(theme: str) -> dict:
    """Запасное ТЗ, чтобы тема не выпала из документа, если модель её не вернула."""
    return {
        "theme": theme,
        "format": "обычный слайд",
        "slides": [
            {
                "number": 1,
                "visual": "—",
                "text": "Не удалось сгенерировать ТЗ автоматически, задайте вручную.",
                "interactive": "—",
            }
        ],
        "brandkit": {"background": "", "font": "", "logo": ""},
    }


class TZGenerator:
    """Обёртка над Claude API для генерации ТЗ по темам сторис."""

    def __init__(self) -> None:
        self._client = anthropic.AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY)
        self._model = config.ANTHROPIC_MODEL

    async def extract_brandkit(self, pdf_bytes: bytes) -> dict[str, str]:
        """Извлекает брендкит из PDF-брендбука (Claude читает PDF вместе с графикой).

        Возвращает словарь {colors, fonts, logo, tone}."""
        b64 = base64.standard_b64encode(pdf_bytes).decode("ascii")
        content = [
            {
                "type": "document",
                "source": {
                    "type": "base64",
                    "media_type": "application/pdf",
                    "data": b64,
                },
            },
            {"type": "text", "text": _BRANDKIT_PROMPT},
        ]
        try:
            async with self._client.messages.stream(
                model=self._model,
                max_tokens=4000,
                output_config={"format": {"type": "json_schema", "schema": _BRANDKIT_SCHEMA}},
                messages=[{"role": "user", "content": content}],
            ) as stream:
                message = await stream.get_final_message()
        except anthropic.APIError as exc:
            raise GenerationError(f"Ошибка Claude API при чтении PDF: {exc}") from exc

        text = next((b.text for b in message.content if b.type == "text"), "")
        if not text:
            raise GenerationError("Пустой ответ модели при чтении PDF.")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GenerationError(f"Не удалось разобрать данные брендкита: {exc}") from exc

        return {
            "colors": data.get("colors", ""),
            "fonts": data.get("fonts", ""),
            "logo": data.get("logo", ""),
            "tone": data.get("tone", ""),
        }

    async def generate(self, themes: list[str], brandkit: dict[str, str]) -> list[dict]:
        """Генерирует ТЗ для всех тем, батчируя запросы по BATCH_SIZE.

        Гарантирует по одному ТЗ на каждую тему: если модель в батче вернула
        меньше элементов, недостающие темы догенерируются поштучно."""
        final: dict[int, dict] = {}

        for start in range(0, len(themes), config.BATCH_SIZE):
            batch = themes[start:start + config.BATCH_SIZE]
            results = await self._call(batch, brandkit)
            self._assign(batch, start, results, final)

        # Догенерируем темы, которые модель пропустила или объединила.
        for i, theme in enumerate(themes):
            if i not in final:
                single = await self._call([theme], brandkit)
                final[i] = single[0] if single else _placeholder(theme)

        return [final[i] for i in range(len(themes))]

    @staticmethod
    def _assign(batch: list[str], offset: int, results: list[dict], final: dict[int, dict]) -> None:
        """Сопоставляет результаты батча с темами. По порядку, если количество
        совпало; иначе по совпадению поля theme, чтобы не перепутать местами."""
        if len(results) == len(batch):
            for j, tz in enumerate(results):
                final[offset + j] = tz
            return
        # Количество не совпало — матчим по тексту темы.
        by_theme = {_norm(r.get("theme", "")): r for r in results}
        for j, theme in enumerate(batch):
            match = by_theme.get(_norm(theme))
            if match is not None:
                final[offset + j] = match

    async def _call(self, themes: list[str], brandkit: dict[str, str]) -> list[dict]:
        prompt = _build_prompt(themes, brandkit)
        try:
            # Стримим, чтобы длинный вывод не упирался в HTTP-таймаут SDK.
            async with self._client.messages.stream(
                model=self._model,
                max_tokens=32000,
                thinking={"type": "adaptive"},
                system=_SYSTEM,
                output_config={"format": {"type": "json_schema", "schema": _SCHEMA}},
                messages=[{"role": "user", "content": prompt}],
            ) as stream:
                message = await stream.get_final_message()
        except anthropic.APIError as exc:
            raise GenerationError(f"Ошибка Claude API: {exc}") from exc

        text = next((b.text for b in message.content if b.type == "text"), "")
        if not text:
            raise GenerationError("Пустой ответ модели.")

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise GenerationError(f"Не удалось разобрать JSON ответа: {exc}") from exc

        return data.get("results", [])
