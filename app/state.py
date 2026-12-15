from __future__ import annotations

"""Спільні сервіси й стан процесу Mini App."""
import threading
import time

from favorites import FavoriteStore
from price_history import PriceHistory
from search_cache import configure_db as configure_search_cache_db
from stats_store import StatsStore, parse_admin_ids

from logging_config import get_logger

from .constants import FEEDBACK_MAX, FEEDBACK_WINDOW, USER_SEARCH_QUIET_SECONDS

LOG = get_logger(__name__)


_feedback_hits: dict[str, list[float]] = {}


_feedback_lock = threading.Lock()


_user_search_lock = threading.Lock()


_last_user_search_at = 0.0


def note_user_search() -> None:
    global _last_user_search_at
    with _user_search_lock:
        _last_user_search_at = time.monotonic()


def user_search_recent() -> bool:
    with _user_search_lock:
        return (time.monotonic() - _last_user_search_at) < USER_SEARCH_QUIET_SECONDS


STORE = StatsStore(admin_ids=parse_admin_ids())

# Спільний кеш пошуку пише в ту саму БД, що й статистика (або працює лише
# в пам'яті, якщо БД тимчасово недоступна).
configure_search_cache_db(STORE.get_db)


HISTORY = PriceHistory()


FAVORITES = FavoriteStore()


def feedback_allowed(address: str) -> bool:
    """Пропускає не більше FEEDBACK_MAX відгуків за FEEDBACK_WINDOW секунд."""
    now = time.time()
    key = address or "unknown"
    with _feedback_lock:
        # Періодичний GC: IP-ключі не мають накопичуватися безкінечно.
        if len(_feedback_hits) > 5000:
            stale = [
                hit_key
                for hit_key, hit_stamps in _feedback_hits.items()
                if not hit_stamps or now - hit_stamps[-1] >= FEEDBACK_WINDOW
            ]
            for hit_key in stale:
                _feedback_hits.pop(hit_key, None)
            if len(_feedback_hits) > 5000:
                _feedback_hits.clear()

        stamps = [
            stamp
            for stamp in _feedback_hits.get(key, [])
            if now - stamp < FEEDBACK_WINDOW
        ]
        if len(stamps) >= FEEDBACK_MAX:
            if stamps:
                _feedback_hits[key] = stamps
            else:
                _feedback_hits.pop(key, None)
            return False
        stamps.append(now)
        _feedback_hits[key] = stamps
        return True
