"""Пакет Telegram-бота.

Root-модулі ``bot.py`` і ``bot_handlers.py`` лишаються сумісними facade-ами.
"""
from logging_config import get_logger

from .constants import (
    ALERTS_I18N,
    BTN,
    FEEDBACK_CATEGORIES,
    FEEDBACK_PAGE_SIZE,
    INFO_TEXT,
    START_CAPTION,
    START_IMAGE,
    START_IMAGE_URL,
)
from .formatting import (
    format_alerts,
    format_feedbacks,
    format_history,
    format_summary,
    user_label,
)
from .handlers import register_handlers, save_feedback
from .keyboards import (
    _btn,
    _btn_texts,
    build_cancel_kb,
    build_inline_kb,
    build_reply_kb,
    feedbacks_keyboard,
)
from .main import (
    _valid_url,
    get_token,
    get_webapp_url,
    main,
    reset_webapp_url,
    save_webapp_url,
)
from .paths import HERE, OVERRIDE_URL_FILE, TOKEN_FILE, URL_FILE
from .states import Feedback

LOG = get_logger("bot")

__all__ = [
    "ALERTS_I18N", "BTN", "FEEDBACK_CATEGORIES", "FEEDBACK_PAGE_SIZE",
    "Feedback", "HERE", "INFO_TEXT", "LOG", "OVERRIDE_URL_FILE",
    "START_CAPTION", "START_IMAGE", "START_IMAGE_URL", "TOKEN_FILE", "URL_FILE",
    "_btn", "_btn_texts", "_valid_url", "build_cancel_kb", "build_inline_kb",
    "build_reply_kb", "feedbacks_keyboard", "format_alerts", "format_feedbacks",
    "format_history", "format_summary", "get_token", "get_webapp_url",
    "main", "register_handlers", "reset_webapp_url", "save_feedback",
    "save_webapp_url", "user_label",
]
