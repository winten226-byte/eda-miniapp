"""Тести нормалізації пошукових запитів."""
from __future__ import annotations

import pytest

from query_normalize import normalize_query, search_variants


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  МОЛОКО!!  ", "молоко"),
        ("сир", "сир"),
        ("syr", "сир"),
        ("сыр", "сир"),
        ("яйца", "яйця"),
        ("rjd,fcf", "ковбаса"),
        ("pepsi", "pepsi"),
        ("молокооо", "молоко"),
        ("молоко 1%", "молоко 1%"),
        ("1л", "1л"),
        ("", ""),
    ],
)
def test_normalize_query_is_stable(raw: str, expected: str) -> None:
    assert normalize_query(raw) == expected
    # Повторна нормалізація не змінює вже канонічний запит.
    assert normalize_query(expected) == expected


def test_search_variants_keeps_cyrillic_original_as_fallback() -> None:
    assert search_variants("сыр") == ["сир", "сыр"]
    assert search_variants("яйца") == ["яйця", "яйца"]


def test_search_variants_has_single_canonical_value_for_latin_fixes() -> None:
    assert search_variants("syr") == ["сир"]
    assert search_variants("rjd,fcf") == ["ковбаса"]


def test_search_variants_is_empty_for_empty_query() -> None:
    assert search_variants("   ") == []
