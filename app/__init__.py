"""Пакет веб-застосунку Mini App.

Root-модуль ``app.py`` лишається тонким сумісним entrypoint.
"""
from .constants import (
    DEFAULT_RESULT_LIMIT,
    HOST,
    INITIAL_RESULT_CARDS,
    PAGE_SIZE,
    PORT,
)
from .routes import Handler
from .server import main
from .web_page import render_page

__all__ = [
    "DEFAULT_RESULT_LIMIT", "Handler", "HOST", "INITIAL_RESULT_CARDS",
    "PAGE_SIZE", "PORT", "main", "render_page",
]
