from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import secrets
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


logging.basicConfig(
    format="%(asctime)s | %(name)s | %(levelname)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()

# Telegram Bot API file upload limit is 50 MB; keep a little margin.
MAX_VIDEO_BYTES = 49 * 1024 * 1024
MAX_URL_LENGTH = 2048
DOWNLOAD_TOKEN_TTL = 60 * 60

BUTTON_DOWNLOAD = "⬇️ cкачать видео"
BUTTON_HELP = "ℹ️ информация"

MAIN_KEYBOARD = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(BUTTON_DOWNLOAD)],
        [KeyboardButton(BUTTON_HELP)],
    ],
    resize_keyboard=True,
    is_persistent=True,
    input_field_placeholder="отправь ссылку TikTok или YouTube",
)


class VideoTooLargeError(Exception):
    pass


def clean_url(value: str) -> str:
    return value.strip().rstrip(".,!?)]}\"'")[:MAX_URL_LENGTH]


def _hostname(url: str) -> str:
    try:
        return (urlparse(clean_url(url)).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_tiktok_url(url: str) -> bool:
    parsed = urlparse(clean_url(url))
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"}:
        return False
    return host == "tiktok.com" or host.endswith(".tiktok.com")


def is_youtube_url(url: str) -> bool:
    parsed = urlparse(clean_url(url))
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"}:
        return False
    return (
        host == "youtu.be"
        or host.endswith(".youtu.be")
        or host == "youtube.com"
        or host.endswith(".youtube.com")
    )


def is_supported_video_url(url: str) -> bool:
    value = clean_url(url)
    if is_tiktok_url(value):
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
        return (
            "/video/" in parsed.path
            or parsed.path.startswith("/t/")
            or host in {"vm.tiktok.com", "vt.tiktok.com"}
        )
    if is_youtube_url(value):
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
        if host == "youtu.be" or host.endswith(".youtu.be"):
            return bool(parsed.path.strip("/"))
        return (
            (parsed.path == "/watch" and bool(parsed.query))
            or parsed.path.startswith(("/shorts/", "/live/", "/embed/", "/v/"))
        )
    return False


def platform_name(url: str) -> str:
    return "TikTok" if is_tiktok_url(url) else "YouTube"


def find_video_link(text: str) -> str | None:
    # Handles a plain URL and a URL surrounded by punctuation or text.
    for match in re.findall(r"https?://[^\s<>]+", text, flags=re.IGNORECASE):
        candidate = clean_url(match)
        if is_supported_video_url(candidate):
            return candidate
    return None


def extract_author_from_url(url: str) -> str:
    match = re.search(r"tiktok\.com/@([^/?]+)", url, re.IGNORECASE)
    return f"@{match.group(1)}" if match else "автор недоступен"


def format_video_metadata(author: str, url: str, description: str) -> str:
    author_text = (author or "автор недоступен").strip()
    description_text = re.sub(r"\s+", " ", description or "описание недоступно.").strip()
    if not description_text:
        description_text = "описание недоступно."

    prefix = (
        f"автор видео: {author_text}\n"
        f"ссылка на видео: {url}\n"
        "описание видео: "
    )
    available = max(0, 1024 - len(prefix))
    if len(description_text) > available:
        description_text = description_text[: max(0, available - 1)].rstrip() + "…"
    return prefix + description_text


def metadata_from_info(info: dict, url: str) -> tuple[str, str]:
    if is_tiktok_url(url):
        uploader_id = str(info.get("uploader_id") or "").strip()
        if uploader_id:
            author = uploader_id if uploader_id.startswith("@") else f"@{uploader_id}"
        else:
            author = str(
                info.get("uploader") or info.get("creator") or info.get("channel") or ""
            ).strip() or extract_author_from_url(url)
    else:
        author = str(
            info.get("uploader")
            or info.get("channel")
            or info.get("creator")
            or info.get("artist")
            or info.get("uploader_id")
            or "Автор недоступен"
        ).strip()

    description = str(
        info.get("description") or info.get("title") or "описание недоступно."
    ).strip()
    return author, description


def fetch_video_metadata(url: str) -> tuple[str, str]:
    options = {
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 20,
        "noplaylist": True,
        "no_check_certificates": False,
    }
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        raise DownloadError("не удалось получить данные о видео")
    return metadata_from_info(info, url)


def download_video(url: str, download_dir: str) -> tuple[str, str | None, str, str]:
    """Download an accessible single video without account cookies or DRM workarounds."""
    output_template = str(Path(download_dir) / "%(id)s.%(ext)s")
    options = {
        # Prefer a single MP4 file to avoid requiring FFmpeg to merge streams.
        "format": "best[ext=mp4]/best",
        "outtmpl": output_template,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "retries": 2,
        "socket_timeout": 30,
        "max_filesize": MAX_VIDEO_BYTES,
        "restrictfilenames": True,
        "ignoreerrors": False,
        "overwrites": True,
    }

    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        if not info:
            raise DownloadError("платформа не вернула данные о видео")

        title = str(info.get("title") or f"видео из {platform_name(url)}")[:150]
        thumbnail = info.get("thumbnail")
        author, description = metadata_from_info(info, url)

        candidates: list[Path] = []
        for requested in info.get("requested_downloads") or []:
            filepath = requested.get("filepath") or requested.get("filename")
            if filepath:
                candidates.append(Path(filepath))
        try:
            candidates.append(Path(ydl.prepare_filename(info)))
        except Exception:
            pass
        if info.get("_filename"):
            candidates.append(Path(info["_filename"]))
        for file_path in Path(download_dir).iterdir():
            if file_path.is_file() and file_path.suffix.lower() in {
                ".mp4", ".mov", ".webm", ".mkv"
            }:
                candidates.append(file_path)

        existing = list(dict.fromkeys(path for path in candidates if path.is_file()))
        if not existing:
            raise DownloadError("после загрузки видеофайл не найден")
        file_path = max(existing, key=lambda path: path.stat().st_size)
        if file_path.stat().st_size > MAX_VIDEO_BYTES:
            raise VideoTooLargeError
        return str(file_path), thumbnail, author, description


def save_download_token(context: ContextTypes.DEFAULT_TYPE, url: str) -> str:
    tokens: dict[str, dict[str, object]] = context.application.bot_data.setdefault(
        "download_tokens", {}
    )
    now = time.time()
    for key in [
        key for key, value in tokens.items()
        if now - float(value.get("created", 0)) > DOWNLOAD_TOKEN_TTL
    ]:
        tokens.pop(key, None)

    token = secrets.token_urlsafe(8).replace("-", "a").replace("_", "b")
    tokens[token] = {"url": url, "created": now}
    return token


async def get_bot_username(context: ContextTypes.DEFAULT_TYPE) -> str:
    username = context.application.bot_data.get("bot_username")
    if not username:
        me = await context.bot.get_me()
        username = me.username
        context.application.bot_data["bot_username"] = username
    if not username:
        raise RuntimeError("не удалось определить username бота")
    return str(username)


async def make_download_keyboard(
    context: ContextTypes.DEFAULT_TYPE, url: str
) -> InlineKeyboardMarkup:
    token = save_download_token(context, url)
    username = await get_bot_username(context)
    private_url = f"https://t.me/{username}?start=dl_{token}"
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("▶️ открыть видео", url=url)],
            [InlineKeyboardButton("⬇️ скачать в личном чате", url=private_url)],
        ]
    )


async def post_init(application: Application) -> None:
    me = await application.bot.get_me()
    application.bot_data["bot_username"] = me.username
    logger.info("Бот запущен как @%s", me.username)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return

    context.user_data.pop("awaiting_video_url", None)
    await message.reply_text(
        "скачиваю доступные видео из TikTok и YouTube.\n\n"
        "нажми «⬇️ Скачать видео» и отправь ссылку или просто пришли ссылку сюда.\n"
        "после загрузки я отправлю видео с автором, ссылкой и описанием.",
        reply_markup=MAIN_KEYBOARD,
    )

    # Inline links open a private chat with a short-lived download token.
    if context.args and context.args[0].startswith("dl_"):
        token = context.args[0][3:]
        tokens = context.application.bot_data.get("download_tokens", {})
        saved = tokens.pop(token, None)
        if not saved or time.time() - float(saved.get("created", 0)) > DOWNLOAD_TOKEN_TTL:
            await message.reply_text("ссылка для скачивания устарела. Отправь исходную ссылку ещё раз.")
            return
        url = str(saved.get("url", ""))
        if not is_supported_video_url(url):
            await message.reply_text("эта ссылка больше не поддерживается.")
            return
        await download_and_send_video(message, context, url)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(
        "бот создан @cobblejohn\n\n"
        "• /download - бот попросит ссылку.\n"
        "• /download ССЫЛКА - сразу начнёт загрузку.\n"
        "• можно просто отправить ссылку TikTok или YouTube в личный чат.\n"
        "• в любом чате можно вызвать бота через @fumya_bot и вставить ссылку; для отправки файла открой личный чат по кнопке.\n"
        "• /cancel - отменить ожидание ссылки.\n\n"
        "загрузка работает только для доступных роликов.\n"
        "размер файла ограничен примерно 49 МБ.",
        reply_markup=MAIN_KEYBOARD,
    )


async def download_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    link = find_video_link(" ".join(context.args))
    if not link:
        context.user_data["awaiting_video_url"] = True
        await message.reply_text("отправь ссылку на отдельное видео из TikTok или YouTube.")
        return
    await download_and_send_video(message, context, link)


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("awaiting_video_url", None)
    if update.effective_message is not None:
        await update.effective_message.reply_text("ожидание ссылки отменено.", reply_markup=MAIN_KEYBOARD)


async def inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.inline_query
    if query is None:
        return

    url = find_video_link(query.query.strip())
    if not url:
        result = InlineQueryResultArticle(
            id="paste-video-url",
            title="отправить видео через бота",
            description="вставь ссылку TikTok или YouTube.",
            input_message_content=InputTextMessageContent(
                "чтобы скачать видео, открой личный чат с ботом и отправь ссылку TikTok или YouTube."
            ),
        )
        await query.answer([result], cache_time=2, is_personal=True)
        return

    try:
        author, description = await asyncio.to_thread(fetch_video_metadata, url)
    except Exception as exc:
        logger.info("не удалось получить метаданные inline-ссылки: %s", exc)
        author = extract_author_from_url(url) if is_tiktok_url(url) else "автор недоступен"
        description = "описание будет добавлено после загрузки в личном чате с ботом."

    keyboard = await make_download_keyboard(context, url)
    content = format_video_metadata(author, url, description)
    result = InlineQueryResultArticle(
        id=hashlib.sha1(url.encode("utf-8")).hexdigest()[:32],
        title=f"ссылка на видео ({platform_name(url)})",
        description="нажми, чтобы отправить информацию о видео и кнопку скачивания.",
        input_message_content=InputTextMessageContent(content),
        reply_markup=keyboard,
        url=url,
    )
    await query.answer([result], cache_time=2, is_personal=True)


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not message.text:
        return
    text = message.text.strip()

    if text == BUTTON_DOWNLOAD:
        context.user_data["awaiting_video_url"] = True
        await message.reply_text("пришли ссылку на видео TikTok или YouTube - начну загрузку.")
        return
    if text == BUTTON_HELP:
        await help_command(update, context)
        return

    if context.user_data.get("awaiting_video_url"):
        url = find_video_link(text)
        if not url:
            await message.reply_text("не нашел поддерживаемую ссылку. Нужна ссылка на отдельное видео TikTok или YouTube.")
            return
        context.user_data.pop("awaiting_video_url", None)
        await download_and_send_video(message, context, url)
        return

    url = find_video_link(text)
    if url:
        await download_and_send_video(message, context, url)


async def download_and_send_video(
    message, context: ContextTypes.DEFAULT_TYPE, url: str
) -> None:
    status = await message.reply_text(f"⏬ скачиваю видео из {platform_name(url)}…")
    try:
        with tempfile.TemporaryDirectory(prefix="video_bot_") as download_dir:
            file_path, thumbnail, author, description = await asyncio.to_thread(
                download_video, url, download_dir
            )
            caption = format_video_metadata(author, url, description)

            if thumbnail:
                try:
                    await message.reply_photo(
                        photo=thumbnail,
                        caption="🖼 превью видео",
                        read_timeout=45,
                        write_timeout=45,
                    )
                except Exception as preview_error:
                    logger.info("не удалось отправить превью: %s", preview_error)

            with open(file_path, "rb") as video_file:
                if Path(file_path).suffix.lower() == ".mp4":
                    await message.reply_video(
                        video=video_file,
                        caption=caption,
                        supports_streaming=True,
                        read_timeout=180,
                        write_timeout=180,
                        connect_timeout=30,
                        pool_timeout=30,
                    )
                else:
                    await message.reply_document(
                        document=video_file,
                        caption=caption,
                        read_timeout=180,
                        write_timeout=180,
                        connect_timeout=30,
                        pool_timeout=30,
                    )
        await status.delete()
    except VideoTooLargeError:
        await status.edit_text("видео больше лимита отправки Telegram (примерно 49 МБ).")
    except DownloadError as exc:
        logger.warning("не удалось скачать видео: %s", exc)
        await status.edit_text(
            "не удалось получить видео. Возможно, ссылка неверная, ролик удалён, приватный, "
            "ограничен по региону или недоступен для загрузки."
        )
    except Exception:
        logger.exception("ошибка при скачивании или отправке видео")
        await status.edit_text("возникла ошибка при загрузке или отправке. Проверь ссылку и попробуй позже.")


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit(
            "не найден BOT_TOKEN. Создай .env на основе .env.example и укажи токен от @BotFather."
        )

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .build()
    )
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("download", download_command))
    application.add_handler(CommandHandler("cancel", cancel_command))
    application.add_handler(InlineQueryHandler(inline_query))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))

    logger.info("бот запускается")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
