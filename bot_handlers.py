# -*- coding: utf-8 -*-
"""Сумісний facade обробників Telegram-бота.

Реалізація рознесена по пакету :mod:`bot`.
"""
from __future__ import annotations

from bot import (
    ALERTS_I18N,
    BTN,
    FEEDBACK_CATEGORIES,
    FEEDBACK_PAGE_SIZE,
    INFO_TEXT,
    LOG,
    START_CAPTION,
    START_IMAGE,
    START_IMAGE_URL,
    Feedback,
    _btn,
    _btn_texts,
    build_cancel_kb,
    build_inline_kb,
    build_reply_kb,
    feedbacks_keyboard,
    format_alerts,
    format_feedbacks,
    format_history,
    format_summary,
    register_handlers,
    save_feedback,
    user_label,
)

__all__ = [
    "ALERTS_I18N", "BTN", "FEEDBACK_CATEGORIES", "FEEDBACK_PAGE_SIZE",
    "Feedback", "INFO_TEXT", "LOG", "START_CAPTION", "START_IMAGE",
    "START_IMAGE_URL", "_btn", "_btn_texts", "build_cancel_kb",
    "build_inline_kb", "build_reply_kb", "feedbacks_keyboard",
    "format_alerts", "format_feedbacks", "format_history", "format_summary",
    "register_handlers", "save_feedback", "user_label",
]
