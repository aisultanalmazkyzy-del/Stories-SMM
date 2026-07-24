"""Telegram-бот для SMM-агентства: контент-план → ТЗ на сторис.

Сценарий: создал проект → задал брендкит → прислал план → получил ТЗ.
Работает через polling: python3 bot.py
"""
from __future__ import annotations

import logging
import os
import re
import tempfile

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import config
import content_parser
from storage import Storage
from tz_generator import GenerationError, TZGenerator
from tz_writer import build_docx

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Состояния мастера брендкита.
BK_COLORS, BK_FONTS, BK_LOGO, BK_TONE = range(4)

# Состояние ручного ввода тем.
MANUAL_INPUT = 100

# Состояние ввода названия нового проекта (через кнопку меню).
NEWPROJ_NAME = 200

storage = Storage(config.STORAGE_PATH)
generator = TZGenerator()

# --------------------------- кнопки нижнего меню ---------------------------

BTN_PROJECTS = "📁 Мои проекты"
BTN_NEW = "➕ Новый проект"
BTN_BRANDKIT = "🎨 Брендкит"
BTN_MANUAL = "✍️ Ввести темы"
BTN_HELP = "❓ Помощь"


def main_keyboard() -> ReplyKeyboardMarkup:
    """Постоянное нижнее меню бота."""
    return ReplyKeyboardMarkup(
        [
            [BTN_PROJECTS, BTN_NEW],
            [BTN_BRANDKIT, BTN_MANUAL],
            [BTN_HELP],
        ],
        resize_keyboard=True,
    )


def projects_inline_keyboard(chat_id: int) -> InlineKeyboardMarkup:
    """Инлайн-кнопки со списком проектов: активный отмечен ✅.
    В callback_data кладём индекс проекта (короче и безопаснее длинных названий)."""
    projects = storage.list_projects(chat_id)
    active = storage.get_active_project(chat_id)
    rows = [
        [InlineKeyboardButton(
            ("✅ " if p == active else "▫️ ") + p,
            callback_data=f"use:{i}",
        )]
        for i, p in enumerate(projects)
    ]
    # Кнопка создания нового проекта прямо под списком.
    rows.append([InlineKeyboardButton("➕ Новый проект", callback_data="newproj")])
    return InlineKeyboardMarkup(rows)

HELP_TEXT = (
    "Я собираю техническое задание на сторис из вашего контент-плана.\n\n"
    "<b>Как пользоваться (кнопки меню внизу):</b>\n"
    "1. «➕ Новый проект» — создать проект\n"
    "2. «🎨 Брендкит» — задать цвета, шрифт, логотип, тон\n"
    "3. Пришлите файл контент-плана (.xlsx, .csv, .docx или .txt) — "
    "я вычленю сторис и верну готовое ТЗ в .docx.\n\n"
    "<b>Кнопки меню:</b>\n"
    "📁 Мои проекты — список и переключение между проектами\n"
    "➕ Новый проект — создать проект\n"
    "🎨 Брендкит — брендкит активного проекта\n"
    "✍️ Ввести темы — прислать темы сторис текстом\n"
    "❓ Помощь — эта справка\n\n"
    "<i>Команды тоже работают: /newproject, /projects, /useproject, "
    "/brandkit, /manual, /cancel</i>"
)


# --------------------------- базовые команды ---------------------------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Привет! " + HELP_TEXT, parse_mode="HTML", reply_markup=main_keyboard()
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        HELP_TEXT, parse_mode="HTML", reply_markup=main_keyboard()
    )


async def new_project(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    name = " ".join(context.args).strip()
    if not name:
        await update.message.reply_text("Укажите название: /newproject KISB Bank")
        return
    created = storage.create_project(chat_id, name)
    if created:
        await update.message.reply_text(
            f"Проект «{name}» создан и стал активным.\n"
            "Теперь задайте брендкит: /brandkit"
        )
    else:
        await update.message.reply_text(
            f"Проект «{name}» уже существует — сделал его активным."
        )


async def list_projects(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Показывает проекты инлайн-кнопками. Тап по проекту — переключение."""
    chat_id = update.effective_chat.id
    projects = storage.list_projects(chat_id)
    if not projects:
        await update.message.reply_text(
            "У вас пока нет проектов. Нажмите «➕ Новый проект», чтобы создать первый.",
            reply_markup=main_keyboard(),
        )
        return
    active = storage.get_active_project(chat_id)
    await update.message.reply_text(
        f"Ваши проекты (активный отмечен ✅):\nСейчас активен: «{active}».\n\n"
        "Нажмите на проект, чтобы переключиться:",
        reply_markup=projects_inline_keyboard(chat_id),
    )


async def on_project_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обработка нажатия инлайн-кнопки проекта (переключение активного)."""
    query = update.callback_query
    await query.answer()
    chat_id = query.message.chat.id
    data = query.data or ""

    if data == "newproj":
        await query.message.reply_text(
            "Введите название нового проекта одним сообщением:"
        )
        # Помечаем ожидание названия — примет обработчик текста ниже.
        context.user_data["awaiting_new_project"] = True
        return

    if data.startswith("use:"):
        try:
            index = int(data.split(":", 1)[1])
        except ValueError:
            return
        projects = storage.list_projects(chat_id)
        if index < 0 or index >= len(projects):
            await query.answer("Проект не найден", show_alert=True)
            return
        name = projects[index]
        storage.set_active_project(chat_id, name)
        active = storage.get_active_project(chat_id)
        # Обновляем то же сообщение: новая отметка ✅ и подпись.
        await query.edit_message_text(
            f"Ваши проекты (активный отмечен ✅):\nСейчас активен: «{active}».\n\n"
            "Нажмите на проект, чтобы переключиться:",
            reply_markup=projects_inline_keyboard(chat_id),
        )


async def use_project(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    name = " ".join(context.args).strip()
    if not name:
        await update.message.reply_text("Укажите название: /useproject KISB Bank")
        return
    if storage.set_active_project(chat_id, name):
        await update.message.reply_text(
            f"Активный проект: «{name}».", reply_markup=main_keyboard()
        )
    else:
        await update.message.reply_text(
            f"Проект «{name}» не найден. Список: /projects"
        )


# --------------------------- мастер брендкита ---------------------------

async def brandkit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    chat_id = update.effective_chat.id
    active = storage.get_active_project(chat_id)
    if not active:
        await update.message.reply_text(
            "Сначала создайте проект — нажмите «➕ Новый проект».",
            reply_markup=main_keyboard(),
        )
        return ConversationHandler.END
    context.user_data["brandkit"] = {}
    await update.message.reply_text(
        f"Настраиваем брендкит проекта «{active}».\n\n"
        "📄 Пришлите PDF-брендбук — я сам извлеку цвета, шрифты, логотип и тон.\n\n"
        "Или заполним вручную:\n"
        "1/4. Опишите цветовую гамму (например: тёмно-синий #1B2A4A, золотой #C8A24B, белый).\n"
        "Отправьте «-», чтобы пропустить. /cancel — выйти."
    )
    return BK_COLORS


# Ограничение на размер PDF (Anthropic принимает PDF до 32 МБ на запрос).
MAX_PDF_BYTES = 32 * 1024 * 1024


async def brandkit_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Извлекает брендкит из присланного PDF-брендбука и сохраняет его."""
    chat_id = update.effective_chat.id
    document = update.message.document

    if document.file_size and document.file_size > MAX_PDF_BYTES:
        await update.message.reply_text(
            "PDF слишком большой (максимум 32 МБ). Пришлите файл поменьше "
            "или заполните брендкит вручную — напишите цветовую гамму (шаг 1/4)."
        )
        return BK_COLORS

    await update.message.reply_text("Читаю брендбук, это займёт несколько секунд…")
    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)

    tmp_path = None
    try:
        file = await document.get_file()
        fd, tmp_path = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        await file.download_to_drive(tmp_path)
        with open(tmp_path, "rb") as f:
            pdf_bytes = f.read()
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка скачивания PDF брендбука")
        await update.message.reply_text(
            "Не удалось загрузить файл. Попробуйте ещё раз или заполните брендкит вручную."
        )
        return BK_COLORS
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    try:
        brandkit = await generator.extract_brandkit(pdf_bytes)
    except GenerationError as exc:
        logger.warning("Ошибка извлечения брендкита из PDF: %s", exc)
        await update.message.reply_text(
            f"⚠️ Не удалось прочитать брендкит из PDF: {exc}\n"
            "Попробуйте другой файл или заполните вручную — напишите цветовую гамму (шаг 1/4)."
        )
        return BK_COLORS
    except Exception:  # noqa: BLE001
        logger.exception("Непредвиденная ошибка чтения PDF")
        await update.message.reply_text(
            "⚠️ Непредвиденная ошибка при чтении PDF. Заполните брендкит вручную (шаг 1/4)."
        )
        return BK_COLORS

    saved = storage.set_brandkit(chat_id, brandkit)
    context.user_data.pop("brandkit", None)
    if not saved:
        await update.message.reply_text(
            "Не удалось сохранить: активный проект не найден. Создайте его: «➕ Новый проект».",
            reply_markup=main_keyboard(),
        )
        return ConversationHandler.END

    summary = (
        "Брендкит из PDF сохранён ✅\n\n"
        f"🎨 Цвета: {brandkit['colors'] or '—'}\n"
        f"🔤 Шрифт: {brandkit['fonts'] or '—'}\n"
        f"🖼 Логотип: {brandkit['logo'] or '—'}\n"
        f"🗣 Тон: {brandkit['tone'] or '—'}\n\n"
        "Что-то не так — запустите «🎨 Брендкит» ещё раз (можно заполнить вручную)."
    )
    await update.message.reply_text(summary, reply_markup=main_keyboard())
    return ConversationHandler.END


async def brandkit_colors(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["brandkit"]["colors"] = _value(update)
    await update.message.reply_text("2/4. Какой шрифт использовать (название/начертания)?")
    return BK_FONTS


async def brandkit_fonts(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["brandkit"]["fonts"] = _value(update)
    await update.message.reply_text("3/4. Где располагать логотип (например: правый верхний угол)?")
    return BK_LOGO


async def brandkit_logo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["brandkit"]["logo"] = _value(update)
    await update.message.reply_text("4/4. Опишите тон коммуникации/слоган бренда.")
    return BK_TONE


async def brandkit_tone(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["brandkit"]["tone"] = _value(update)
    chat_id = update.effective_chat.id
    saved = storage.set_brandkit(chat_id, context.user_data["brandkit"])
    context.user_data.pop("brandkit", None)
    if saved:
        await update.message.reply_text(
            "Брендкит сохранён ✅\n"
            "Теперь пришлите файл контент-плана или используйте /manual."
        )
    else:
        await update.message.reply_text(
            "Не удалось сохранить: активный проект не найден. Создайте его: /newproject"
        )
    return ConversationHandler.END


def _value(update: Update) -> str:
    text = (update.message.text or "").strip()
    return "" if text == "-" else text


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("brandkit", None)
    await update.message.reply_text("Диалог отменён.")
    return ConversationHandler.END


# --------------------------- ручной ввод тем ---------------------------

async def manual_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    chat_id = update.effective_chat.id
    if not _ensure_ready(chat_id):
        await update.message.reply_text(_not_ready_text(chat_id))
        return ConversationHandler.END
    await update.message.reply_text(
        "Пришлите темы сторис текстом — по одной теме на строку. /cancel — выйти."
    )
    return MANUAL_INPUT


async def manual_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    chat_id = update.effective_chat.id
    themes = [
        line.strip() for line in (update.message.text or "").splitlines() if line.strip()
    ]
    if not themes:
        await update.message.reply_text("Не вижу тем. Пришлите по одной теме на строку.")
        return MANUAL_INPUT
    await _produce_tz(update, context, chat_id, themes)
    return ConversationHandler.END


# --------------------------- обработка файла ---------------------------

async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if not _ensure_ready(chat_id):
        await update.message.reply_text(_not_ready_text(chat_id))
        return

    document = update.message.document
    filename = document.file_name or "file"

    # Скачиваем во временный файл.
    tmp_path = None
    try:
        file = await document.get_file()
        suffix = os.path.splitext(filename)[1] or ".bin"
        fd, tmp_path = tempfile.mkstemp(suffix=suffix)
        os.close(fd)
        await file.download_to_drive(tmp_path)

        try:
            themes = content_parser.parse(tmp_path, filename)
        except content_parser.ParseError as exc:
            await update.message.reply_text(f"⚠️ {exc}")
            return
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка при скачивании/разборе файла")
        await update.message.reply_text(
            "Не удалось обработать файл. Проверьте формат и попробуйте снова."
        )
        return
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)

    if not themes:
        await update.message.reply_text(
            "Не нашёл в файле раздел сторис 🤔\n"
            "Проверьте, что в контент-плане есть отметка «сторис», "
            "или пришлите темы вручную: /manual"
        )
        return

    await _produce_tz(update, context, chat_id, themes)


# --------------------------- общая генерация ТЗ ---------------------------

async def _produce_tz(update, context, chat_id: int, themes: list[str]) -> None:
    project = storage.get_active_project(chat_id)
    brandkit = storage.get_brandkit(chat_id) or {}

    await update.message.reply_text(
        f"Нашёл тем сторис: {len(themes)}. Генерирую ТЗ, это займёт немного времени…"
    )
    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_DOCUMENT)

    try:
        tz_list = await generator.generate(themes, brandkit)
    except GenerationError as exc:
        logger.warning("Ошибка генерации: %s", exc)
        await update.message.reply_text(
            f"⚠️ Не удалось сгенерировать ТЗ: {exc}\nПопробуйте ещё раз чуть позже."
        )
        return
    except Exception:  # noqa: BLE001
        logger.exception("Непредвиденная ошибка генерации")
        await update.message.reply_text(
            "⚠️ Непредвиденная ошибка при генерации. Попробуйте ещё раз позже."
        )
        return

    if not tz_list:
        await update.message.reply_text("Модель вернула пустой результат. Попробуйте снова.")
        return

    try:
        buffer = build_docx(project, tz_list, brandkit)
    except Exception:  # noqa: BLE001
        logger.exception("Ошибка сборки .docx")
        await update.message.reply_text("⚠️ Не удалось собрать документ.")
        return

    safe_project = "".join(c for c in project if c.isalnum() or c in " _-").strip() or "project"
    await update.message.reply_document(
        document=buffer,
        filename=f"TZ_stories_{safe_project}.docx",
        caption=f"Готово! ТЗ на {len(tz_list)} сторис для «{project}».",
    )


# --------------------------- вспомогательные ---------------------------

def _ensure_ready(chat_id: int) -> bool:
    """Есть активный проект — можно работать."""
    return storage.get_active_project(chat_id) is not None


def _not_ready_text(chat_id: int) -> str:
    if not storage.get_active_project(chat_id):
        return (
            "Сначала создайте проект и задайте брендкит:\n"
            "1. Нажмите «➕ Новый проект»\n"
            "2. Нажмите «🎨 Брендкит»"
        )
    return "Задайте брендкит: нажмите «🎨 Брендкит»."


MENU_BUTTONS = {BTN_PROJECTS, BTN_NEW, BTN_BRANDKIT, BTN_MANUAL, BTN_HELP}


async def _create_project_and_show(update: Update, context: ContextTypes.DEFAULT_TYPE, name: str) -> None:
    """Создаёт проект по названию и показывает обновлённый список проектов."""
    chat_id = update.effective_chat.id
    name = name.strip()
    if not name:
        await update.message.reply_text("Пустое название. Попробуйте ещё раз: «➕ Новый проект».")
        return
    created = storage.create_project(chat_id, name)
    msg = (
        f"Проект «{name}» создан и стал активным. Теперь задайте брендкит: «🎨 Брендкит»."
        if created
        else f"Проект «{name}» уже был — сделал его активным."
    )
    await update.message.reply_text(msg, reply_markup=main_keyboard())
    await update.message.reply_text(
        "Ваши проекты (активный отмечен ✅):",
        reply_markup=projects_inline_keyboard(chat_id),
    )


async def menu_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Маршрутизация текста вне диалогов: кнопки нижнего меню и ввод названия проекта."""
    text = (update.message.text or "").strip()

    # Ожидаем название нового проекта — и это не нажатие кнопки меню.
    if context.user_data.get("awaiting_new_project"):
        if text not in MENU_BUTTONS:
            context.user_data.pop("awaiting_new_project", None)
            await _create_project_and_show(update, context, text)
            return
        # Пользователь передумал и нажал кнопку — сбрасываем ожидание.
        context.user_data.pop("awaiting_new_project", None)

    if text == BTN_PROJECTS:
        await list_projects(update, context)
        return
    if text == BTN_NEW:
        context.user_data["awaiting_new_project"] = True
        await update.message.reply_text("Введите название нового проекта одним сообщением:")
        return
    if text == BTN_HELP:
        await help_cmd(update, context)
        return

    # Прочий текст.
    await update.message.reply_text(
        "Пришлите файл контент-плана или выберите действие в меню ниже.",
        reply_markup=main_keyboard(),
    )


# --------------------------- запуск ---------------------------

def main() -> None:
    config.validate()

    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()

    btn = lambda label: filters.Regex(f"^{re.escape(label)}$")

    # Мастер брендкита (запуск командой /brandkit или кнопкой «🎨 Брендкит»).
    brandkit_conv = ConversationHandler(
        entry_points=[
            CommandHandler("brandkit", brandkit_start),
            MessageHandler(btn(BTN_BRANDKIT), brandkit_start),
        ],
        states={
            BK_COLORS: [
                MessageHandler(filters.Document.PDF, brandkit_pdf),
                MessageHandler(filters.TEXT & ~filters.COMMAND, brandkit_colors),
            ],
            BK_FONTS: [MessageHandler(filters.TEXT & ~filters.COMMAND, brandkit_fonts)],
            BK_LOGO: [MessageHandler(filters.TEXT & ~filters.COMMAND, brandkit_logo)],
            BK_TONE: [MessageHandler(filters.TEXT & ~filters.COMMAND, brandkit_tone)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    # Ручной ввод тем (командой /manual или кнопкой «✍️ Ввести темы»).
    manual_conv = ConversationHandler(
        entry_points=[
            CommandHandler("manual", manual_start),
            MessageHandler(btn(BTN_MANUAL), manual_start),
        ],
        states={
            MANUAL_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, manual_input)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("newproject", new_project))
    app.add_handler(CommandHandler("projects", list_projects))
    app.add_handler(CommandHandler("useproject", use_project))
    app.add_handler(brandkit_conv)
    app.add_handler(manual_conv)
    # Нажатия инлайн-кнопок проектов (переключение / создание).
    app.add_handler(CallbackQueryHandler(on_project_button, pattern=r"^(use:\d+|newproj)$"))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    # Роутер нижнего меню и ввода названия проекта (должен идти последним среди текста).
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, menu_router))

    logger.info("Бот запущен (polling). Модель: %s", config.ANTHROPIC_MODEL)
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
