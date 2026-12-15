from __future__ import annotations

"""Запуск Telegram-бота: токен, URL Mini App і фонові цикли."""
import asyncio
import sys

from aiogram import Bot, Dispatcher

import config
from favorites import FavoriteStore, alerts_loop, env_alerts_enabled
from price_history import PriceHistory, history_loop
from search_cache import configure_db as configure_search_cache_db
from stats_store import StatsStore, parse_admin_ids

from logging_config import get_logger

from .handlers import register_handlers
from .paths import OVERRIDE_URL_FILE, TOKEN_FILE, URL_FILE

LOG = get_logger(__name__)

def get_token() -> str:
    """Спочатку змінна оточення (Render), потім локальний bot_token.txt."""
    token = config.env_bot_token()
    if token:
        return token
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text(encoding="utf-8-sig").strip()
    return ""


def _valid_url(value: str) -> str:
    value = value.strip().rstrip("/")
    return value if value.startswith("https://") else ""


def get_webapp_url() -> str:
    """Пріоритет: /seturl → WEBAPP_URL → tunnel_url.txt."""
    if OVERRIDE_URL_FILE.exists():
        override = _valid_url(OVERRIDE_URL_FILE.read_text(encoding="utf-8-sig"))
        if override:
            return override
    env_url = _valid_url(config.env_webapp_url())
    if env_url:
        return env_url
    if URL_FILE.exists():
        return _valid_url(URL_FILE.read_text(encoding="utf-8-sig"))
    return ""


def save_webapp_url(url: str) -> None:
    OVERRIDE_URL_FILE.write_text(url.strip().rstrip("/") + "\n", encoding="utf-8")


def reset_webapp_url() -> None:
    """Скасувати перевизначення /seturl."""
    try:
        OVERRIDE_URL_FILE.unlink()
    except FileNotFoundError:
        pass


async def main() -> None:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass

    token = get_token()
    if not token:
        raise RuntimeError(
            "Не знайдено токен бота. Варіанти:\n"
            "  1) задайте змінну оточення BOT_TOKEN;\n"
            "  2) створіть файл bot_token.txt у папці проєкту з токеном.\n"
            "Файл bot_token.txt додано до .gitignore."
        )

    stats = StatsStore(admin_ids=parse_admin_ids())
    configure_search_cache_db(stats.get_db)
    history = PriceHistory()
    favorites = FavoriteStore()
    bot = Bot(token=token)

    async def send_alert(user_id: str, text: str) -> bool:
        try:
            chat_id = int(str(user_id).strip())
        except (TypeError, ValueError):
            return False
        try:
            await bot.send_message(
                chat_id,
                text,
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
            return True
        except Exception as exc:  # noqa: BLE001 — один користувач не зупиняє цикл
            LOG.warning(f"[alerts] Не вдалося надіслати {chat_id}: {exc}")
            return False

    dp = Dispatcher()
    register_handlers(
        dp,
        get_url=get_webapp_url,
        save_url=save_webapp_url,
        reset_url=reset_webapp_url,
        stats=stats,
        history=history,
        favorites=favorites,
        bot=bot,
    )

    history_task: asyncio.Task | None = None
    alerts_task: asyncio.Task | None = None
    enabled = config.env_history_enabled()
    if enabled not in ("0", "false", "no", "off"):
        history_task = asyncio.create_task(
            history_loop(history, extra_queries=favorites.names_for_history)
        )
    if env_alerts_enabled():
        alerts_task = asyncio.create_task(alerts_loop(favorites, send_alert))

    admins = ", ".join(str(item) for item in sorted(stats.admin_ids)) or "не налаштовано"
    LOG.info(f"Бот запущено. Адміністратори: {admins}")
    try:
        await dp.start_polling(bot)
    finally:
        for task in (history_task, alerts_task):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
