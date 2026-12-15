# -*- coding: utf-8 -*-
"""Централизованная конфигурация проекта.

Все переменные окружения читаются только здесь. Функции читают окружение при
каждом вызове: это сохраняет текущее поведение (env можно изменить между
вызовами), а dataclass ``Settings`` удобен для инспекции/тестов.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Settings:
    """Снимок настроек окружения."""

    bot_token: str
    webapp_url: str
    admin_ids: str
    database_url: str
    sqlite_path: str
    stats_file: str
    port: str
    history_enabled: str
    history_interval_hours: str
    history_initial_delay_seconds: str
    history_queries: str
    alerts_enabled: str
    alerts_interval_hours: str
    alerts_initial_delay_seconds: str
    alerts_max_per_run: str

    @classmethod
    def from_env(cls) -> "Settings":
        """Считать текущее окружение."""
        return cls(
            bot_token=env_bot_token(),
            webapp_url=env_webapp_url(),
            admin_ids=env_admin_ids(),
            database_url=env_database_url(),
            sqlite_path=env_sqlite_path(),
            stats_file=env_stats_file(),
            port=env_port(),
            history_enabled=env_history_enabled(),
            history_interval_hours=env_history_interval_hours(),
            history_initial_delay_seconds=env_history_initial_delay_seconds(),
            history_queries=env_history_queries(),
            alerts_enabled=env_alerts_enabled(),
            alerts_interval_hours=env_alerts_interval_hours(),
            alerts_initial_delay_seconds=env_alerts_initial_delay_seconds(),
            alerts_max_per_run=env_alerts_max_per_run(),
        )

    def to_dict(self) -> dict[str, Any]:
        """Представление в виде словаря (без секретов не логируется)."""
        return asdict(self)


def getenv(name: str, default: str = "") -> str:
    """Единая точка чтения переменной окружения."""
    return os.getenv(name, default)


def env_bot_token() -> str:
    """Токен Telegram-бота из окружения."""
    return (getenv("BOT_TOKEN") or "").strip()


def env_webapp_url() -> str:
    """PUBLIC URL Mini App из окружения."""
    return (getenv("WEBAPP_URL") or "").strip()


def env_admin_ids() -> str:
    """Строка ADMIN_IDS из окружения."""
    return getenv("ADMIN_IDS", "")


def env_database_url() -> str:
    """Строка подключения PostgreSQL."""
    return (getenv("DATABASE_URL", "") or "").strip()


def env_sqlite_path() -> str:
    """Путь к SQLite (fallback, если нет DATABASE_URL)."""
    return (getenv("SQLITE_PATH") or "").strip()


def env_stats_file() -> str:
    """Путь к legacy stats.json."""
    return (getenv("STATS_FILE") or "").strip()


def env_port() -> str:
    """Порт веб-сервера."""
    return getenv("PORT")


def env_history_enabled() -> str:
    """Флаг фоновой истории цен."""
    return (getenv("HISTORY_ENABLED") or "1").strip().lower()


def env_history_interval_hours() -> str:
    """Интервал history_loop в часах."""
    return (getenv("HISTORY_INTERVAL_HOURS") or "").strip()


def env_history_initial_delay_seconds() -> str:
    """Начальная задержка history_loop в секундах."""
    return (getenv("HISTORY_INITIAL_DELAY_SECONDS") or "").strip()


def env_history_queries() -> str:
    """Дополнительные запросы history_loop через запятую."""
    return (getenv("HISTORY_QUERIES") or "").strip()


def env_alerts_enabled() -> str:
    """Флаг алертов обранного."""
    return (getenv("ALERTS_ENABLED") or "1").strip().lower()


def env_alerts_interval_hours() -> str:
    """Интервал alerts_loop в часах."""
    return (getenv("ALERTS_INTERVAL_HOURS") or "").strip()


def env_alerts_initial_delay_seconds() -> str:
    """Начальная задержка alerts_loop в секундах."""
    return (getenv("ALERTS_INITIAL_DELAY_SECONDS") or "").strip()


def env_alerts_max_per_run() -> str:
    """Лимит алертов за один запуск."""
    return (getenv("ALERTS_MAX_PER_RUN") or "").strip()


def token_file_path() -> Path:
    """Путь к локальному bot_token.txt."""
    return PROJECT_ROOT / "bot_token.txt"
