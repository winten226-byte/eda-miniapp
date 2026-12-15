# -*- coding: utf-8 -*-
"""Сумісний entrypoint Telegram-бота.

Реалізація рознесена по пакету :mod:`bot`.
"""
from __future__ import annotations

import asyncio

from bot import (
    HERE,
    LOG,
    OVERRIDE_URL_FILE,
    TOKEN_FILE,
    URL_FILE,
    _valid_url,
    get_token,
    get_webapp_url,
    main,
    reset_webapp_url,
    save_webapp_url,
)

__all__ = [
    "HERE", "LOG", "OVERRIDE_URL_FILE", "TOKEN_FILE", "URL_FILE",
    "_valid_url", "get_token", "get_webapp_url", "main",
    "reset_webapp_url", "save_webapp_url",
]

if __name__ == "__main__":
    asyncio.run(main())
