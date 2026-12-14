# -*- coding: utf-8 -*-
"""Облік користувачів, подій і відгуків.

Дані зберігаються в SQLite локально або в PostgreSQL, якщо задано
``DATABASE_URL``. Старий ``stats.json`` імпортується автоматично один раз.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from storage import Database, EVENT_COUNTERS, iso_now, parse_iso, utcnow

HERE = Path(__file__).resolve().parent

# Адміністратори за замовчуванням (додаються до ADMIN_IDS з оточення).
DEFAULT_ADMIN_IDS: set[int] = set()

__all__ = [
    "DEFAULT_ADMIN_IDS",
    "EVENT_COUNTERS",
    "StatsStore",
    "iso_now",
    "parse_admin_ids",
    "parse_iso",
    "utcnow",
]


def parse_admin_ids(raw: str | None = None) -> set[int]:
    """Розбирає ADMIN_IDS: ``123, 456`` або ``123;456``."""
    if raw is None:
        raw = os.getenv("ADMIN_IDS", "")
    ids: set[int] = set(DEFAULT_ADMIN_IDS)
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            ids.add(int(part))
    return ids


DEFAULT_USER_SETTINGS = {
    "user_id": "",
    "language": "uk",
    "preferred_stores": [],
    "preferred_category": "dairy",
    "alerts_enabled": True,
}


def _clean_user_id(value: object) -> str:
    """Нормалізувати user_id: порожні/службові значення не пишемо в БД."""
    uid = str(value or "").strip()
    if not uid or uid.lower() in {"none", "unknown", "null"}:
        return ""
    return uid


class StatsStore:
    """Фасад над базою даних.

    Навмисно не підключається до БД у конструкторі: якщо база тимчасово
    недоступна, бот і пошук цін мають продовжувати працювати. Підключення
    створюється ліниво і повторюється раз на 30 секунд.
    """

    def __init__(
        self,
        path: Path | None = None,
        admin_ids: set[int] | None = None,
        db: Database | None = None,
    ):
        if path is None:
            raw_path = (os.getenv("STATS_FILE") or "").strip()
            path = Path(raw_path) if raw_path else HERE / "stats.json"
        self.path = Path(path)
        self.admin_ids = parse_admin_ids() if admin_ids is None else admin_ids
        self._db = db
        self._lock = threading.Lock()
        self._failed_at = 0.0

    def _get_db(self) -> Database | None:
        if self._db is not None:
            return self._db
        now = time.time()
        if now - self._failed_at < 30:
            return None
        with self._lock:
            if self._db is not None:
                return self._db
            if time.time() - self._failed_at < 30:
                return None
            try:
                db = Database()
                db.import_legacy(self.path)
                self._db = db
                return db
            except Exception as exc:  # noqa: BLE001 — бот не має падати через БД
                self._failed_at = time.time()
                print(f"[db] Сховище недоступне: {exc}", flush=True)
                return None

    def get_db(self) -> Database | None:
        """Публічний доступ до сховища для інших модулів (кеш пошуку)."""
        return self._get_db()

    def _disable_db(self, exc: Exception) -> None:
        """Тимчасово відключити БД після помилки, щоб не гальмувати запити."""
        print(f"[db] Відключаю сховище після помилки: {exc}", flush=True)
        with self._lock:
            self._db = None
            self._failed_at = time.time()

    @staticmethod
    def _user_fields(user: SimpleNamespace | None) -> dict:
        if user is None:
            return {"username": "", "name": "Невідомий"}
        return {
            "username": getattr(user, "username", None) or "",
            "name": getattr(user, "full_name", None)
            or getattr(user, "first_name", None)
            or "Невідомий",
        }

    def touch(self, user: SimpleNamespace | None, event: str = "message") -> None:
        """Зарахувати активність користувача (наприклад, ``start`` чи ``app``)."""
        try:
            uid = _clean_user_id(getattr(user, "id", None))
            if not uid:
                return
            db = self._get_db()
            if db is None:
                return
            fields = self._user_fields(user)
            db.touch_user(
                uid,
                fields["username"],
                fields["name"],
                event,
            )
        except Exception as exc:  # noqa: BLE001 — аналітика не блокує бота
            print(f"[db] Не вдалося записати подію {event}: {exc}", flush=True)

    def touch_identity(
        self,
        user_id: str,
        username: str = "",
        name: str = "",
        event: str = "message",
    ) -> None:
        """Зарахувати подію для користувача, підтвердженого Telegram."""
        try:
            uid = _clean_user_id(user_id)
            if not uid:
                return
            db = self._get_db()
            if db is None:
                return
            db.touch_user(uid, username, name, event)
        except Exception as exc:  # noqa: BLE001
            print(f"[db] Не вдалося записати подію {event}: {exc}", flush=True)

    def set_location(
        self,
        user: SimpleNamespace | None,
        lat: float,
        lon: float,
        address: str = "",
    ) -> None:
        """Зберегти геолокацію/адресу користувача."""
        try:
            uid = _clean_user_id(getattr(user, "id", None))
            if not uid:
                return
            db = self._get_db()
            if db is None:
                return
            fields = self._user_fields(user)
            db.set_location(
                uid,
                fields["username"],
                fields["name"],
                lat,
                lon,
                address,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[db] Не вдалося зберегти геолокацію: {exc}", flush=True)

    def add_feedback(
        self,
        user: SimpleNamespace | None = None,
        category: str = "other",
        text: str = "",
        *,
        user_id: str | None = None,
        username: str | None = None,
        name: str | None = None,
        source: str = "bot",
        verified: bool = True,
    ) -> int:
        """Зберегти відгук і повернути його номер (0, якщо БД недоступна)."""
        if user_id is None:
            user_id = str(getattr(user, "id", "") or "") or None
        if username is None:
            username = getattr(user, "username", None) or ""
        if name is None:
            name = self._user_fields(user)["name"] if user is not None else ""
        try:
            db = self._get_db()
            if db is None:
                return 0
            return db.add_feedback(
                user_id=user_id,
                username=username,
                name=name,
                category=category,
                text=text,
                source=source,
                verified=bool(verified and user_id),
            )
        except Exception as exc:  # noqa: BLE001 — відгук ще надішлемо адміну
            print(f"[db] Не вдалося зберегти відгук: {exc}", flush=True)
            return 0

    def summary(self) -> dict:
        """Повернути зріз статистики для адмінської команди."""
        try:
            db = self._get_db()
            if db is not None:
                return db.summary()
        except Exception as exc:  # noqa: BLE001
            print(f"[db] Не вдалося отримати статистику: {exc}", flush=True)
        return {
            "total_users": 0,
            "new_24h": 0,
            "new_7d": 0,
            "active_24h": 0,
            "starts": 0,
            "opens": 0,
            "feedbacks": 0,
            "saved_feedbacks": 0,
            "recent_users": [],
        }

    def feedback_total(self) -> int:
        try:
            db = self._get_db()
            if db is not None:
                return db.feedback_total()
        except Exception as exc:  # noqa: BLE001
            print(f"[db] Не вдалося порахувати відгуки: {exc}", flush=True)
        return 0

    def recent_feedbacks(self, limit: int = 10, page: int = 1) -> list[dict]:
        """Повертає сторінку відгуків: page=1 — найновіші."""
        try:
            db = self._get_db()
            if db is not None:
                return db.recent_feedbacks(limit, page)
        except Exception as exc:  # noqa: BLE001
            print(f"[db] Не вдалося прочитати відгуки: {exc}", flush=True)
        return []

    def record_referral(self, referrer_id: str, referred_id: str) -> bool:
        db = self._get_db()
        if db is None:
            return False
        try:
            return db.record_referral(referrer_id, referred_id)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)
            return False

    def referral_count(self, referrer_id: str) -> int:
        db = self._get_db()
        if db is None:
            return 0
        try:
            return db.referral_count(referrer_id)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)
            return 0

    def get_user_settings(self, user_id: str) -> dict:
        uid = _clean_user_id(user_id) or str(user_id or "").strip()
        defaults = {**DEFAULT_USER_SETTINGS, "user_id": uid}
        db = self._get_db()
        if db is None:
            return defaults
        try:
            return db.get_user_settings(user_id)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)
            return defaults

    def set_user_settings(self, user_id: str, **kwargs) -> dict:
        uid = _clean_user_id(user_id) or str(user_id or "").strip()
        defaults = {
            **DEFAULT_USER_SETTINGS,
            "user_id": uid,
            "language": kwargs.get("language", "uk"),
            "preferred_stores": kwargs.get("preferred_stores", []),
            "preferred_category": kwargs.get("preferred_category", "dairy"),
            "alerts_enabled": kwargs.get("alerts_enabled", True),
        }
        db = self._get_db()
        if db is None:
            return defaults
        try:
            return db.set_user_settings(user_id, **kwargs)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)
            return defaults

    def get_search_cache(self, cache_key: str) -> dict | None:
        db = self._get_db()
        if db is None:
            return None
        try:
            return db.get_search_cache(cache_key)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)
            return None

    def set_search_cache(
        self, cache_key: str, kyiv_date: str, payload: str
    ) -> None:
        db = self._get_db()
        if db is None:
            return
        try:
            db.set_search_cache(cache_key, kyiv_date, payload)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)

    def delete_search_cache_before(self, kyiv_date: str) -> int:
        db = self._get_db()
        if db is None:
            return 0
        try:
            return db.delete_search_cache_before(kyiv_date)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)
            return 0

    def record_search_query(self, query: str) -> None:
        db = self._get_db()
        if db is None:
            return
        try:
            db.record_search_query(query)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)

    def top_search_queries(self, limit: int = 10) -> list[dict]:
        db = self._get_db()
        if db is None:
            return []
        try:
            return db.top_search_queries(limit)
        except Exception as exc:  # noqa: BLE001
            self._disable_db(exc)
            return []

