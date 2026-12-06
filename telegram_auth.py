# -*- coding: utf-8 -*-
"""Перевірка даних Telegram Mini App.

Дані з ``Telegram.WebApp.initData`` не можна довіряти, доки сервер не
перевірить підпис. Алгоритм описаний у документації Telegram:
https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

DEFAULT_MAX_AGE = 24 * 60 * 60  # доба


def validate_init_data(
    init_data: str,
    bot_token: str,
    *,
    max_age: int = DEFAULT_MAX_AGE,
) -> dict | None:
    """Повернути розібрані дані, якщо підпис правильний, інакше ``None``.

    Результат містить ``user`` (dict), ``auth_date`` (int) та ``raw`` (dict).
    """
    if not init_data or not bot_token:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=False)
    except ValueError:
        return None
    data = dict(pairs)
    received_hash = data.pop("hash", "")
    if not received_hash:
        return None

    data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(data.items()))
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256
    ).digest()
    calculated_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(calculated_hash, received_hash):
        return None

    try:
        auth_date = int(data.get("auth_date") or 0)
    except (TypeError, ValueError):
        return None
    if auth_date and max_age > 0 and time.time() - auth_date > max_age:
        return None

    user: dict = {}
    raw_user = data.get("user")
    if raw_user:
        try:
            parsed = json.loads(raw_user)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if isinstance(parsed, dict):
            user = parsed

    return {"user": user, "auth_date": auth_date, "raw": data}
