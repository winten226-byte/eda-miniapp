# -*- coding: utf-8 -*-
"""Сумісний facade для історичного модуля ``price_finder``.

Реальна реалізація рознесена по пакету :mod:`stores`.
"""
from __future__ import annotations

from query_normalize import normalize_query, search_variants

from stores import (
    ALIASES,
    SALE_CATEGORIES,
    STORES,
    Product,
    StorePartialError,
    find_products,
    is_relevant,
    resolve_location,
    resolve_stores,
    search_atb,
    search_cache_fresh,
    search_novus,
    search_sales,
    search_silpo,
    search_thrash,
    search_varus,
    search_velmart,
)
from stores.atb import ATB_SITE_FALLBACK_NOTE
from stores.search import main

__all__ = [
    "ALIASES", "ATB_SITE_FALLBACK_NOTE", "Product", "SALE_CATEGORIES",
    "STORES", "StorePartialError", "find_products", "is_relevant",
    "normalize_query", "resolve_location", "resolve_stores", "search_atb",
    "search_cache_fresh", "search_novus", "search_sales", "search_silpo",
    "search_thrash", "search_variants", "search_varus", "search_velmart",
]

if __name__ == "__main__":
    main()
