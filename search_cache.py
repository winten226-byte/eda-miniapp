# -*- coding: utf-8 -*-
"""Спільний денний кеш результатів пошуку.

Кеш живе до 00:00 за Києвом (``Europe/Kyiv``): записи з попередньої доби
вважаються застарілими й перераховуються. Швидкий шар — у пам'яті процесу,
повільний — у БД (SQLite/PostgreSQL), тому після перезапуску Render кеш не
зникає. Одночасні запити з однаковим ключем не дублюють парсинг: перший
рахує результат, решта чекають і отримують його ж із пам'яті.
"""
from __future__ import annotations

import base64
import json
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

try:  # На Linux/Render працює штатно; на Windows потрібен пакет tzdata.
    from zoneinfo import ZoneInfo

    _KYIV_TZ = ZoneInfo("Europe/Kyiv")
except Exception:  # pragma: no cover — запасний варіант без DST
    _KYIV_TZ = timezone(timedelta(hours=2))

__all__ = [
    "SearchCache",
    "configure_db",
    "get_search_cache",
    "kyiv_date",
]

_MISS = object()
_FALLBACK_DB = None
_FALLBACK_DB_LOCK = threading.Lock()
_DB_PROVIDER: Callable[[], Any | None] | None = None


def kyiv_date() -> str:
    """Поточна доба за Києвом у форматі ``YYYY-MM-DD``."""
    return datetime.now(_KYIV_TZ).date().isoformat()


def configure_db(provider: Callable[[], Any | None] | None) -> None:
    """Підключити спільне сховище (напр. ``StatsStore.get_db``).

    ``provider`` має повертати об'єкт ``storage.Database`` або ``None``.
    Без провайдера модуль ліниво створює власний ``Database``.
    """
    global _DB_PROVIDER
    _DB_PROVIDER = provider


def _db() -> Any | None:
    if _DB_PROVIDER is not None:
        try:
            return _DB_PROVIDER()
        except Exception as exc:  # noqa: BLE001 — кеш не має ламати пошук
            LOG.warning(f"[search-cache] БД недоступна: {exc}")
            return None

    global _FALLBACK_DB
    if _FALLBACK_DB is not None:
        return _FALLBACK_DB
    with _FALLBACK_DB_LOCK:
        if _FALLBACK_DB is None:
            try:
                from storage import Database

                _FALLBACK_DB = Database()
            except Exception as exc:  # noqa: BLE001
                LOG.warning(f"[search-cache] Не вдалося відкрити БД: {exc}")
                return None
    return _FALLBACK_DB


def _encode(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    packed = zlib.compress(raw, 6)
    return base64.b64encode(packed).decode("ascii")


def _decode(payload: str) -> Any:
    raw = zlib.decompress(base64.b64decode(payload.encode("ascii")))
    return json.loads(raw.decode("utf-8"))


def _soft_expired(value: Any) -> bool:
    """Чи прострочений «м'який» термін придатності запису.

    Повний результат живе до київської півночі, а частковий (із помилками
    мереж) — лише ``soft_until`` секунд, щоб наступний запит міг добрати дані.
    """
    if not isinstance(value, dict):
        return False
    try:
        until = float(value.get("soft_until") or 0)
    except (TypeError, ValueError):
        return False
    return until > 0 and time.time() >= until


class SearchCache:
    """Двошаровий кеш (пам'ять + БД) з добовою межею за Києвом."""

    def __init__(self, max_memory_entries: int = 64):
        self._memory: dict[str, tuple[str, Any]] = {}
        self._memory_lock = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._cleanup_guard = threading.Lock()
        self._last_cleanup_day = ""
        self._max_memory_entries = max(1, int(max_memory_entries))

    # ---------- Публічний API ----------

    def is_fresh(self, key: str) -> bool:
        """Чи є свіжий запис за поточну київську добу (без обчислення)."""
        day = kyiv_date()
        key = str(key)
        with self._memory_lock:
            hit = self._memory.get(key)
            if hit and hit[0] == day:
                return not _soft_expired(hit[1])
        row = self._db_get(key)
        if not row or str(row.get("kyiv_date") or "") != day:
            return False
        try:
            return not _soft_expired(_decode(str(row.get("payload") or "")))
        except Exception:  # noqa: BLE001 — зіпсований запис вважаємо несвіжим
            return False

    def get_or_compute(
        self,
        key: str,
        producer: Callable[[], Any],
        *,
        label: str = "",
    ) -> Any:
        day = kyiv_date()
        key = str(key)
        started = time.monotonic()

        value = self._memory_get(key, day)
        if value is not _MISS:
            self._log("HIT", label, started, "memory")
            return value

        row = self._db_get(key)
        if row:
            if str(row.get("kyiv_date") or "") == day:
                try:
                    value = _decode(str(row.get("payload") or ""))
                except Exception as exc:  # noqa: BLE001 — зіпсований запис перерахуємо
                    LOG.warning(f"[search-cache] Не вдалося прочитати запис: {exc}")
                else:
                    if _soft_expired(value):
                        self._log("EXPIRED", label, started, "db-soft")
                    else:
                        self._memory_put(key, day, value)
                        self._log("HIT", label, started, "db")
                        return value
            else:
                self._log("EXPIRED", label, started, "db")

        lock = self._lock_for(key)
        with lock:
            # Поки чекали на замок, інший потік міг усе порахувати.
            value = self._memory_get(key, day)
            if value is not _MISS:
                self._log("HIT", label, started, "shared")
                return value
            row = self._db_get(key)
            if row and str(row.get("kyiv_date") or "") == day:
                try:
                    value = _decode(str(row.get("payload") or ""))
                except Exception:
                    value = _MISS
                if value is not _MISS and _soft_expired(value):
                    self._log("EXPIRED", label, started, "db-soft")
                    value = _MISS
                if value is not _MISS:
                    self._memory_put(key, day, value)
                    self._log("HIT", label, started, "db-shared")
                    return value

            if row is None:
                self._log("MISS", label, started)
            compute_started = time.monotonic()
            value = producer()
            compute_elapsed = time.monotonic() - compute_started
            self._memory_put(key, day, value)
            self._db_set(key, day, value)
            self._log(
                "STORE",
                label,
                started,
                f"compute={compute_elapsed:.1f}s",
            )
            self._maybe_cleanup(day)
            return value

    # ---------- Пам'ять ----------

    def _memory_get(self, key: str, day: str) -> Any:
        with self._memory_lock:
            hit = self._memory.get(key)
            if hit and hit[0] == day and not _soft_expired(hit[1]):
                return hit[1]
            if hit:
                self._memory.pop(key, None)
        return _MISS

    def _memory_put(self, key: str, day: str, value: Any) -> None:
        with self._memory_lock:
            self._memory.pop(key, None)
            self._memory[key] = (day, value)
            while len(self._memory) > self._max_memory_entries:
                oldest = next(iter(self._memory))
                self._memory.pop(oldest, None)

    def _lock_for(self, key: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    # ---------- БД ----------

    def _db_get(self, key: str) -> dict | None:
        db = _db()
        if db is None:
            return None
        try:
            return db.get_search_cache(key)
        except Exception as exc:  # noqa: BLE001 — працюємо без БД
            LOG.warning(f"[search-cache] Помилка читання кешу: {exc}")
            return None

    def _db_set(self, key: str, day: str, value: Any) -> None:
        db = _db()
        if db is None:
            return
        try:
            db.set_search_cache(key, day, _encode(value))
        except Exception as exc:  # noqa: BLE001
            LOG.warning(f"[search-cache] Помилка запису кешу: {exc}")

    def _maybe_cleanup(self, day: str) -> None:
        with self._cleanup_guard:
            if self._last_cleanup_day == day:
                return
            self._last_cleanup_day = day
        db = _db()
        if db is None:
            return
        try:
            db.delete_search_cache_before(day)
        except Exception as exc:  # noqa: BLE001
            LOG.warning(f"[search-cache] Помилка очищення кешу: {exc}")

    # ---------- Логи ----------

    @staticmethod
    def _log(status: str, label: str, started: float, extra: str = "") -> None:
        elapsed = time.monotonic() - started
        name = f" {label!r}" if label else ""
        tail = f" {extra}" if extra else ""
        LOG.info(
            f"[search-cache] {status}{name} {elapsed:.2f}s{tail}",
        )


_CACHE = SearchCache()


def get_search_cache() -> SearchCache:
    return _CACHE

from logging_config import get_logger

LOG = get_logger(__name__)
