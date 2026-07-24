"""Загрузка переменных окружения из .env."""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-opus-4-8").strip()
STORAGE_PATH = os.getenv("STORAGE_PATH", "data.json").strip()

# Сколько тем сторис отправлять в одном вызове Claude API.
# Батчинг 6–8 тем сохраняет качество и не раздувает вывод.
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "7"))


def validate() -> None:
    """Проверяет, что обязательные переменные окружения заданы."""
    missing = []
    if not TELEGRAM_BOT_TOKEN:
        missing.append("TELEGRAM_BOT_TOKEN")
    if not ANTHROPIC_API_KEY:
        missing.append("ANTHROPIC_API_KEY")
    if missing:
        raise RuntimeError(
            "Не заданы переменные окружения: "
            + ", ".join(missing)
            + ". Скопируйте .env.example в .env и заполните значения."
        )
