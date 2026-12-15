from __future__ import annotations

"""Клавіатури Telegram-бота."""
from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    WebAppInfo,
)

from .constants import BTN, FEEDBACK_PAGE_SIZE

def _btn(lang: str, key: str) -> str:
    return BTN.get(lang, BTN["uk"]).get(key) or BTN["uk"][key]


def _btn_texts(key: str) -> list[str]:
    return [v[key] for v in BTN.values() if key in v]


def build_inline_kb(url: str, lang: str = "uk") -> InlineKeyboardMarkup:
    """Інлайн-кнопки під повідомленням із картинкою."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=_btn(lang, "open"), web_app=WebAppInfo(url=url))],
            [InlineKeyboardButton(text=_btn(lang, "leave_feedback"), callback_data="feedback")],
        ]
    )


def build_reply_kb(url: str = "", lang: str = "uk") -> ReplyKeyboardMarkup:
    """Постійні кнопки під полем вводу."""
    rows: list[list[KeyboardButton]] = [
        [KeyboardButton(text=_btn(lang, "info")), KeyboardButton(text=_btn(lang, "feedback"))],
        [KeyboardButton(text=_btn(lang, "location"), request_location=True)],
    ]
    if url:
        rows.append([KeyboardButton(text=_btn(lang, "open"), web_app=WebAppInfo(url=url))])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def build_cancel_kb(lang: str = "uk") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=_btn(lang, "cancel"))]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def feedbacks_keyboard(page: int, total: int) -> InlineKeyboardMarkup:
    """Кнопки листування відгуків: page=1 — найновіші."""
    buttons: list[InlineKeyboardButton] = []
    if page > 1:
        buttons.append(
            InlineKeyboardButton(
                text="⬅️ Новіші", callback_data=f"fbpage:{page - 1}"
            )
        )
    if page * FEEDBACK_PAGE_SIZE < total:
        buttons.append(
            InlineKeyboardButton(
                text="Старіші ➡️", callback_data=f"fbpage:{page + 1}"
            )
        )
    return InlineKeyboardMarkup(inline_keyboard=[buttons] if buttons else [])
