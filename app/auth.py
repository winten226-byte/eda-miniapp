from __future__ import annotations

"""Авторизація Telegram Mini App і безпечна робота з URL."""
import threading
from pathlib import Path
from urllib.parse import urlsplit

import config
from telegram_auth import validate_init_data

from logging_config import get_logger

LOG = get_logger(__name__)

_bot_token_cache: str | None = None
_bot_token_lock = threading.Lock()


def _bot_token() -> str:
    """Токен бота: змінна оточення або локальний bot_token.txt (кешується)."""
    global _bot_token_cache
    if _bot_token_cache is not None:
        return _bot_token_cache
    with _bot_token_lock:
        if _bot_token_cache is not None:
            return _bot_token_cache
        token = config.env_bot_token()
        if not token:
            token_file = Path(__file__).resolve().parent / "bot_token.txt"
            try:
                if token_file.exists():
                    token = token_file.read_text(encoding="utf-8-sig").strip()
            except OSError as exc:
                LOG.warning(f"[feedback] Не вдалося прочитати bot_token.txt: {exc}")
        _bot_token_cache = token
        return token


def _safe_url(value: object) -> str:
    """Дозволяє лише http(s) URL з hostname (захист від javascript: XSS)."""
    url = str(value or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return ""
    host = (parts.hostname or "").strip()
    if not host:
        return ""
    return url


def _validated_identity(init_data: str) -> dict | None:
    """Розібрати ``initData`` і повернути дані користувача, якщо підпис валідний."""
    init_data = (init_data or "").strip()
    if not init_data:
        return None
    token = _bot_token()
    if not token:
        return None
    validated = validate_init_data(init_data, token)
    if not validated:
        return None
    user = validated.get("user") or {}
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return None
    name = " ".join(
        part
        for part in (user.get("first_name"), user.get("last_name"))
        if part
    ).strip()
    return {
        "user_id": user_id[:40],
        "username": str(user.get("username") or "")[:120],
        "name": (name or "Невідомий")[:120],
        "user": user,
    }
