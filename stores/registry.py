from __future__ import annotations

"""Реестр адаптерів магазинів і аліаси."""
from typing import Callable

from .core import Product
from .atb import search_atb
from .novus import search_novus
from .silpo import search_silpo
from .thrash import search_thrash
from .varus import search_varus
from .velmart import search_velmart


StoreFunc = Callable[[str, int, dict | None], list[Product]]


STORES: dict[str, tuple[str, StoreFunc]] = {
    "silpo": ("Сільпо", search_silpo),
    "atb": ("АТБ", search_atb),
    "varus": ("Варус", search_varus),
    "novus": ("Новус", search_novus),
    "thrash": ("Траш", search_thrash),
    "velmart": ("Велмарт", search_velmart),
}


ALIASES = {
    "сільпо": "silpo",
    "сильпо": "silpo",
    "атб": "atb",
    "варус": "varus",
    "новус": "novus",
    "траш": "thrash",
    "велмарт": "velmart",
    "вел-март": "velmart",
}


def resolve_stores(value: str) -> list[str]:
    if not value or value.strip().lower() in {"all", "усі", "всі"}:
        return list(STORES)

    result: list[str] = []
    for raw in value.split(","):
        key = raw.strip().lower()
        key = ALIASES.get(key, key)
        if key in STORES and key not in result:
            result.append(key)
        elif key:
            raise SystemExit(f"Невідомий магазин: {raw!r}. Доступні: {', '.join(STORES)}")
    return result
