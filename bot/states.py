from __future__ import annotations

"""Стани FSM Telegram-бота."""
from aiogram.fsm.state import State, StatesGroup

class Feedback(StatesGroup):
    """Стан очікування тексту відгуку."""

    text = State()
