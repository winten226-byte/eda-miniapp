# -*- coding: utf-8 -*-
"""Единая настройка логирования проекта.

Все модули используют ``get_logger(__name__)`` вместо разрозненных print.
В логах маскируются токен бота и DSN базы данных.
"""
from __future__ import annotations

import logging
import re
import sys
from typing import Any, Iterable

import config

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_CONFIGURED = False


class SecretRedactingFilter(logging.Filter):
    """Удаляет известные секреты из сообщений и аргументов лога."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redact(str(record.msg))
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: self._redact_value(v) for k, v in record.args.items()}
            else:
                record.args = tuple(self._redact_value(arg) for arg in record.args)
        return True

    @staticmethod
    def _redact_value(value: Any) -> Any:
        return value if isinstance(value, (int, float, bool)) else str(value)

    @staticmethod
    def _redact(text: str) -> str:
        secrets: Iterable[str] = (
            config.env_bot_token(),
            config.env_database_url(),
        )
        redacted = text
        for secret in secrets:
            if len(secret) >= 8:
                redacted = redacted.replace(secret, "***REDACTED***")
        # Bot API URL может содержать токен даже если он не в окружении.
        redacted = re.sub(
            r"(https://api\.telegram\.org/bot)[^/\s]+",
            r"\1***REDACTED***",
            redacted,
        )
        return redacted


def configure_logging(level: int = logging.INFO) -> None:
    """Идемпотентно настроить root logger (stdout, с маскировкой секретов)."""
    global _CONFIGURED
    if _CONFIGURED:
        return
    # На Windows консоль часто cp1251: Ukrainian messages otherwise crash
    # the logging handler. UTF-8 is safe for CLI JSON output as well.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError):
            pass
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(SecretRedactingFilter())
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Вернуть именованный logger, configuring root при первом использовании."""
    configure_logging()
    return logging.getLogger(name)
