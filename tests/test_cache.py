"""Тести спільного денного кешу пошуку."""
from __future__ import annotations

import time

import pytest

import search_cache


@pytest.fixture
def cache_db(temp_db, monkeypatch: pytest.MonkeyPatch):
    """Підключити кеш до тимчасової БД замість робочої."""
    monkeypatch.setattr(search_cache, "_DB_PROVIDER", lambda: temp_db)
    return temp_db


def test_get_or_compute_reuses_memory_and_database(cache_db) -> None:
    calls: list[int] = []

    def producer() -> dict:
        calls.append(1)
        return {"products": [{"name": "молоко"}], "errors": []}

    cache = search_cache.SearchCache()
    first = cache.get_or_compute("test:milk", producer, label="milk")

    assert first == {"products": [{"name": "молоко"}], "errors": []}
    assert calls == [1]
    assert cache.is_fresh("test:milk") is True

    # Другий виклик того самого процесу не рахує результат повторно.
    assert cache.get_or_compute("test:milk", producer, label="milk") == first
    assert calls == [1]

    # Новий процес (новий шар пам'яті) читає той самий запис із БД.
    restarted = search_cache.SearchCache()
    assert restarted.get_or_compute("test:milk", producer, label="milk") == first
    assert calls == [1]
    assert restarted.is_fresh("test:milk") is True


def test_soft_expired_entry_is_recomputed(cache_db) -> None:
    key = "test:soft-expired"
    day = search_cache.kyiv_date()
    cache_db.set_search_cache(
        key,
        day,
        search_cache._encode({"value": "stale", "soft_until": time.time() - 1}),
    )

    calls: list[int] = []

    def producer() -> dict:
        calls.append(1)
        return {"value": "fresh"}

    cache = search_cache.SearchCache()
    assert cache.get_or_compute(key, producer) == {"value": "fresh"}
    assert calls == [1]
    assert cache.is_fresh(key) is True


def test_kyiv_date_has_iso_format() -> None:
    day = search_cache.kyiv_date()
    assert len(day) == 10
    assert day[4] == "-" and day[7] == "-"
