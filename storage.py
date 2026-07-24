"""JSON-хранилище проектов и брендкитов.

Структура файла:
{
  "<chat_id>": {
    "active_project": "KISB Bank",
    "projects": {
      "KISB Bank": {
        "brandkit": {"colors": "...", "fonts": "...", "logo": "...", "tone": "..."}
      }
    }
  }
}

Данные некритичны и нагрузка лёгкая, поэтому SQLite на старте не нужен.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from typing import Any, Optional

# Пустой брендкит по умолчанию.
EMPTY_BRANDKIT = {"colors": "", "fonts": "", "logo": "", "tone": ""}


class Storage:
    """Потокобезопасное JSON-хранилище проектов пользователей."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._data: dict[str, Any] = self._load()

    # ---------- низкоуровневые операции ----------

    def _load(self) -> dict[str, Any]:
        if not os.path.exists(self._path):
            return {}
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            # Повреждённый файл не должен ронять бота — начинаем с пустого.
            return {}

    def _save(self) -> None:
        # Атомарная запись: пишем во временный файл и переименовываем.
        directory = os.path.dirname(os.path.abspath(self._path))
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    def _user(self, chat_id: int) -> dict[str, Any]:
        key = str(chat_id)
        if key not in self._data:
            self._data[key] = {"active_project": None, "projects": {}}
        return self._data[key]

    # ---------- проекты ----------

    def create_project(self, chat_id: int, name: str) -> bool:
        """Создаёт проект и делает его активным. False, если уже существует."""
        name = name.strip()
        with self._lock:
            user = self._user(chat_id)
            if name in user["projects"]:
                # Проект уже есть — просто делаем активным.
                user["active_project"] = name
                self._save()
                return False
            user["projects"][name] = {"brandkit": dict(EMPTY_BRANDKIT)}
            user["active_project"] = name
            self._save()
            return True

    def list_projects(self, chat_id: int) -> list[str]:
        with self._lock:
            return list(self._user(chat_id)["projects"].keys())

    def get_active_project(self, chat_id: int) -> Optional[str]:
        with self._lock:
            return self._user(chat_id)["active_project"]

    def set_active_project(self, chat_id: int, name: str) -> bool:
        """Переключает активный проект. False, если проекта нет."""
        name = name.strip()
        with self._lock:
            user = self._user(chat_id)
            if name not in user["projects"]:
                return False
            user["active_project"] = name
            self._save()
            return True

    # ---------- брендкит ----------

    def get_brandkit(self, chat_id: int, project: Optional[str] = None) -> Optional[dict[str, str]]:
        """Возвращает брендкит проекта (по умолчанию активного). None, если проекта нет."""
        with self._lock:
            user = self._user(chat_id)
            project = project or user["active_project"]
            if not project or project not in user["projects"]:
                return None
            bk = user["projects"][project].get("brandkit", {})
            merged = dict(EMPTY_BRANDKIT)
            merged.update(bk)
            return merged

    def set_brandkit(self, chat_id: int, brandkit: dict[str, str], project: Optional[str] = None) -> bool:
        """Сохраняет брендкит в проект (по умолчанию активный). False, если проекта нет."""
        with self._lock:
            user = self._user(chat_id)
            project = project or user["active_project"]
            if not project or project not in user["projects"]:
                return False
            user["projects"][project]["brandkit"] = {
                "colors": brandkit.get("colors", ""),
                "fonts": brandkit.get("fonts", ""),
                "logo": brandkit.get("logo", ""),
                "tone": brandkit.get("tone", ""),
            }
            self._save()
            return True
