# -*- coding: utf-8 -*-
"""Сумісний facade модуля ``storage``.

Реалізація рознесена по пакету :mod:`storage`.
"""
from __future__ import annotations

from storage import (
    DEFAULT_SQLITE_PATH,
    EVENT_COUNTERS,
    HERE,
    USER_COUNTERS,
    Database,
    _num,
    chunks,
    iso_now,
    parse_iso,
    utcnow,
)

__all__ = [
    "DEFAULT_SQLITE_PATH", "EVENT_COUNTERS", "HERE", "USER_COUNTERS",
    "Database", "_num", "chunks", "iso_now", "parse_iso", "utcnow",
]
