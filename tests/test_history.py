"""Тести історії цін і підказок без звернень до магазинів."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from price_history import PriceHistory, build_insight, normalize_url, product_key


STORE = "varus"
NAME = "Молоко 1л"
URL = "https://shop.varus.ua/p/123?utm_source=test"


def test_product_key_is_stable_and_ignores_tracking_params() -> None:
    first = product_key(STORE, URL, NAME)
    second = product_key(STORE, "https://shop.varus.ua/p/123", NAME + "!")
    assert first == second
    assert normalize_url(URL) == "https://shop.varus.ua/p/123"


def test_recorded_prices_produce_buy_insight(temp_db) -> None:
    history = PriceHistory(db=temp_db)
    key = product_key(STORE, URL, NAME)
    now = datetime.now(timezone.utc)
    old_at = (now - timedelta(days=3)).isoformat(timespec="seconds")
    recent_at = (now - timedelta(days=1)).isoformat(timespec="seconds")

    rows = [
        {
            "product_key": key,
            "store": STORE,
            "name": NAME,
            "url": URL,
            "price": 10.0,
        },
        {
            "product_key": key,
            "store": STORE,
            "name": NAME,
            "url": URL,
            "price": 8.0,
        },
    ]
    assert history.record_rows([rows[0]], captured_at=old_at) == 1
    assert history.record_rows([rows[1]], captured_at=recent_at) == 1

    stats = history.price_stats([key], days=90)[key]
    assert stats["count"] == 2
    assert stats["distinct_values"] == 2
    assert stats["min"] == 8.0
    assert stats["max"] == 10.0

    insight = build_insight(stats, current=8.0)
    assert insight is not None
    assert insight["verdict"] == "buy"
    assert insight["is_min"] is True
    assert insight["points"][0]["value"] == 10.0

    products = [
        {
            "store": STORE,
            "name": NAME,
            "url": URL,
            "price": 8.0,
        }
    ]
    enriched = history.stats_for_products(products)
    assert enriched[0]["history_key"] == key
    assert enriched[0]["insight"]["verdict"] == "buy"


def test_insight_requires_enough_history() -> None:
    assert build_insight(None) is None
    assert build_insight({"count": 1, "span_days": 3, "distinct_values": 2}) is None
    assert build_insight(
        {"count": 2, "span_days": 1, "distinct_values": 2},
        current=8.0,
    ) is None
