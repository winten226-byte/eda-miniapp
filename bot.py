# -*- coding: utf-8 -*-
"""Запуск Telegram-бота Mini App «Де дешевше?».

Обробники команд і відгуків знаходяться у ``bot_handlers.py``.

Змінні оточення:
    BOT_TOKEN   — токен від @BotFather (або файл bot_token.txt)
    WEBAPP_URL  — HTTPS-посилання на Mini App (інакше береться з tunnel_url.txt);
                  /seturl зберігає перевизначення у webapp_url.txt, /reseturl — скасовує його
    ADMIN_IDS   — Telegram ID адміністраторів через кому (для /stats і відгуків)
    DATABASE_URL — PostgreSQL для спільних даних web і worker (рекомендовано)
    SQLITE_PATH  — шлях до локальної SQLite (за замовчуванням eda.db)
    STATS_FILE   — старий stats.json для одноразового автоімпорту
    HISTORY_ENABLED — ``0`` вимикає фоновий збір історії цін
    HISTORY_INTERVAL_HOURS — інтервал збору в годинах (типово 6)
    HISTORY_INITIAL_DELAY_SECONDS — затримка першого збору (типово 90)
    HISTORY_QUERIES — свої запити для історії через кому
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher

from bot_handlers import register_handlers
from price_history import PriceHistory, history_loop
from stats_store import StatsStore, parse_admin_ids

HERE = Path(__file__).resolve().parent
OVERRIDE_URL_FILE = HERE / "webapp_url.txt"  # створюється командою /seturl
URL_FILE = HERE / "tunnel_url.txt"
TOKEN_FILE = HERE / "bot_token.txt"  # не комітиться в git

logging.basicConfig(level=logging.INFO)


# ---------- Допоміжні функції ----------

def get_token() -> str:
    """Спочатку змінна оточення (Render), потім локальний bot_token.txt."""
    token = (os.getenv("BOT_TOKEN") or "").strip()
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
    env_url = _valid_url(os.getenv("WEBAPP_URL") or "")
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


# ---------- Запуск ----------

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
    history = PriceHistory()
    bot = Bot(token=token)
    dp = Dispatcher()
    register_handlers(
        dp,
        get_url=get_webapp_url,
        save_url=save_webapp_url,
        reset_url=reset_webapp_url,
        stats=stats,
        history=history,
        bot=bot,
    )

    history_task: asyncio.Task | None = None
    enabled = (os.getenv("HISTORY_ENABLED") or "1").strip().lower()
    if enabled not in ("0", "false", "no", "off"):
        history_task = asyncio.create_task(history_loop(history))

    admins = ", ".join(str(item) for item in sorted(stats.admin_ids)) or "не налаштовано"
    print(f"Бот запущено. Адміністратори: {admins}", flush=True)
    try:
        await dp.start_polling(bot)
    finally:
        if history_task is not None:
            history_task.cancel()
            try:
                await history_task
            except asyncio.CancelledError:
                pass


if __name__ == "__main__":
    asyncio.run(main())
