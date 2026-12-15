"""Тести обраного та логіки сповіщень про зниження ціни."""
from __future__ import annotations

from favorites import FavoriteStore, alert_decision, favorite_row


PRODUCT = {
    "store": "varus",
    "name": "Молоко 1л",
    "url": "https://shop.varus.ua/p/123?utm_source=test",
    "price": 10.0,
    "old_price": 12.0,
    "weight": "1 л",
}

OTHER_PRODUCT = {
    "store": "atb",
    "name": "Хліб",
    "url": "https://www.atbmarket.com/product/456",
    "price": 5.0,
}


def test_favorite_row_builds_stable_key() -> None:
    row = favorite_row(PRODUCT)
    assert row is not None
    assert row["product_key"]
    assert row["name"] == "Молоко 1л"
    assert row["price"] == 10.0
    assert row["discount_percent"] == 16.7


def test_favorite_lifecycle_uses_temporary_database(temp_db) -> None:
    store = FavoriteStore(db=temp_db)
    key = store.add("42", PRODUCT)

    assert key == favorite_row(PRODUCT)["product_key"]
    assert store.keys("42") == [key]
    assert store.count("42") == 1

    items = store.list("42")
    assert len(items) == 1
    assert items[0]["history_key"] == key
    assert items[0]["is_favorite"] is True
    assert items[0]["name"] == "Молоко 1л"

    # Ліміт перевіряємо на тому саму користувачеві, не змінюючи глобальний стан.
    assert store.add("42", OTHER_PRODUCT, limit=1) == ""

    assert store.set_alert("42", key, mode="target", target_price=9.0) is True
    meta = store.keys_meta("42")
    assert meta[key]["alert_mode"] == "target"
    assert meta[key]["target_price"] == 9.0

    assert store.remove("42", key) is True
    assert store.keys("42") == []
    assert store.count("42") == 0

    assert store.add("42", PRODUCT) == key
    assert store.clear("42") == 1
    assert store.count("42") == 0


def test_alert_decision_respects_mode_and_repeat_protection() -> None:
    assert alert_decision(
        {"price": 10.0, "alert_mode": "any"},
        {"price": 8.0},
    ) == {"mode": "any", "drop": 2.0, "drop_percent": 20.0}

    assert (
        alert_decision(
            {"price": 10.0, "alert_mode": "any", "last_notified_price": 8.0},
            {"price": 8.0},
        )
        is None
    )

    assert (
        alert_decision(
            {"price": 10.0, "alert_mode": "target", "target_price": 9.0},
            {"price": 9.5},
        )
        is None
    )

    assert alert_decision(
        {"price": 10.0, "alert_mode": "percent", "alert_percent": 15.0},
        {"price": 8.0},
    ) == {"mode": "percent", "drop": 2.0, "drop_percent": 20.0, "need": 15.0}
