from __future__ import annotations

"""Обране та сповіщення для карток товарів."""
from favorites import FAVORITE_LIMIT
from price_history import product_key

from logging_config import get_logger

from .state import FAVORITES, HISTORY

LOG = get_logger(__name__)


def attach_insights(products: list[dict]) -> list[dict]:
    """Додати історію цін до товарів перед рендером або JSON-відповіддю."""
    if products:
        HISTORY.stats_for_products(products)
    return products


def favorite_payload(product: dict) -> dict:
    """Дані товару, які Mini App надсилає в обране."""
    return {
        "store": product.get("store") or "",
        "name": product.get("name") or "",
        "url": product.get("url") or "",
        "price": product.get("price") or 0,
        "old_price": product.get("old_price"),
        "unit_price": product.get("unit_price"),
        "unit_label": product.get("unit_label") or "",
        "price_unit": product.get("price_unit") or "шт",
        "image": product.get("image") or "",
        "weight": product.get("weight") or "",
        "sale_type": product.get("sale_type") or "packed",
        "form": product.get("form") or "свіжий",
        "on_sale": bool(product.get("on_sale")),
        "discount_percent": product.get("discount_percent") or 0,
        "price_note": product.get("price_note") or "",
    }


def favorite_key(product: dict) -> str:
    key = str(product.get("history_key") or product.get("product_key") or "")
    if key:
        return key
    return product_key(
        product.get("store"),
        product.get("url"),
        product.get("name"),
    )


def favorite_products(user_id: str, limit: int = FAVORITE_LIMIT) -> list[dict]:
    """Товари з обраного, готові до рендеру карток."""
    if not user_id:
        return []
    items = FAVORITES.list(user_id, limit)
    attach_insights(items)
    return items


def mark_favorite_products(products: list[dict], user_id: str) -> None:
    """Позначити товари з пошуку/акцій, які вже є в обраному."""
    if not products or not user_id:
        return
    meta = FAVORITES.keys_meta(user_id)
    if not meta:
        return
    for product in products:
        item = meta.get(favorite_key(product))
        if not item:
            continue
        product["is_favorite"] = True
        product["alert_mode"] = item.get("alert_mode") or "any"
        product["target_price"] = item.get("target_price")
        product["alert_percent"] = item.get("alert_percent") or 0
