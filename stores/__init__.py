"""Адаптери магазинів і spawn-оркестрація пошуку.

Root-модуль ``price_finder`` лишається сумісним facade-ом.
"""
from .atb import search_atb
from .core import Product, StorePartialError
from .location import resolve_location
from .novus import search_novus
from .registry import ALIASES, STORES, resolve_stores
from .search import (
    SALE_CATEGORIES,
    find_products,
    is_relevant,
    search_cache_fresh,
    search_sales,
)
from .silpo import search_silpo
from .thrash import search_thrash
from .varus import search_varus
from .velmart import search_velmart

__all__ = [
    "ALIASES", "Product", "SALE_CATEGORIES", "STORES", "StorePartialError",
    "find_products", "is_relevant", "resolve_location", "resolve_stores",
    "search_atb", "search_cache_fresh", "search_novus", "search_sales",
    "search_silpo", "search_thrash", "search_varus", "search_velmart",
]
