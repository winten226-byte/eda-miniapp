from __future__ import annotations

"""Оркестрація пошуку, кеш і публічний API."""
import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import fields

from query_normalize import normalize_query, search_variants
from search_cache import get_search_cache

from logging_config import get_logger

from .core import (
    MAX_STORE_WORKERS,
    PARTIAL_CACHE_SECONDS,
    SEARCH_BUDGET,
    Product,
    StorePartialError,
)
from .registry import STORES
from .silpo import search_silpo
from .core import VARUS_FULL_LIMIT, VARUS_FULL_THRESHOLD

LOG = get_logger(__name__)


def split_words(text: str) -> list[str]:
    text = str(text).lower()
    for char in ("'", "\u2019", "\u2018", "\u02bc", "`"):
        text = text.replace(char, "")
    return re.findall(r"[^\W\d_]+", text, re.UNICODE)


def same_stem(word: str, other: str) -> bool:
    if not word or not other:
        return False
    if word.startswith("╨╛╨│") and other.startswith("╨╛╨│"):
        return True
    if word.startswith("╤Б╨╕╤А") and other.startswith("╤Б╨╕╤А"):
        return True
    common = 0
    for left, right in zip(word, other):
        if left != right:
            break
        common += 1
    required = 3 if min(len(word), len(other)) <= 4 else 4
    return common >= required


def is_relevant(name: str, query: str) -> bool:
    query_words = split_words(query)
    if not query_words:
        return True
    name_words = split_words(name)
    return bool(name_words) and same_stem(name_words[0], query_words[0])


def contains_query(name: str, query: str) -> bool:
    query_words = split_words(query)
    if not query_words:
        return False
    name_words = split_words(name)
    return all(
        any(same_stem(name_word, query_word) for name_word in name_words)
        for query_word in query_words
    )


NON_FOOD_MARKERS = (
    "╨╝╨╕╨╗╨╛",
    "╤И╨░╨╝╨┐╤Г╨╜╤М",
    "╨║╤А╨╡╨╝ ╨┤╨╗╤П",
    "╨│╨╡╨╗╤М ╨┤╨╗╤П",
    "╨╖╨░╤Б╤Ц╨▒ ╨┤╨╗╤П",
    "╨┐╤А╨░╨╗╤М╨╜╨╕╨╣ ╨┐╨╛╤А╨╛╤И╨╛╨║",
    "╨╖╤Г╨▒╨╜╨░ ╨┐╨░╤Б╤В╨░",
    "╨┤╨╡╨╖╨╛╨┤╨╛╤А╨░╨╜╤В",
    "╤В╤Г╨░╨╗╨╡╤В╨╜╨╕╨╣ ╨┐╨░╨┐╤Ц╤А",
    "╤Б╨╡╤А╨▓╨╡╤В╨║╨╕",
    "╨┐╨░╨║╨╡╤В╨╕ ╨┤╨╗╤П",
)


def looks_non_food(name: str, query: str) -> bool:
    lowered = str(name or "").lower()
    query_lowered = str(query or "").lower()
    for marker in NON_FOOD_MARKERS:
        if marker in lowered and marker not in query_lowered:
            return True
    return False


_PRODUCT_FIELDS = tuple(field.name for field in fields(Product))


def _location_cache_key(location: dict | None) -> str:
    """╨б╤В╨░╨▒╤Ц╨╗╤М╨╜╨╕╨╣ ╤А╤П╨┤╨╛╨║ ╨╗╨╛╨║╨░╤Ж╤Ц╤Ч ╨┤╨╗╤П ╨║╨╗╤О╤З╨░ ╨║╨╡╤И╤Г (╨▒╨╡╨╖ ╨║╨╛╨╛╤А╨┤╨╕╨╜╨░╤В)."""
    loc = location or {}
    branch_ids = [
        str(item["branch_id"])
        for item in (loc.get("branches") or [])
        if isinstance(item, dict) and item.get("branch_id")
    ]
    if not branch_ids:
        branch_info = loc.get("branch") or {}
        if branch_info.get("branch_id"):
            branch_ids = [str(branch_info["branch_id"])]
    return "|".join(
        (
            ",".join(branch_ids),
            str(((loc.get("atb") or {}).get("id")) or ""),
            str(((loc.get("varus") or {}).get("id")) or ""),
            str(((loc.get("novus") or {}).get("id")) or ""),
        )
    )


def _search_cache_key(
    query: str,
    store_keys: list[str],
    limit: int,
    filter_mode: str,
    location: dict | None,
) -> str:
    stores = ",".join(sorted(store_keys))
    # limit ╤Ц ╤А╨╡╨╢╨╕╨╝ ╤Д╤Ц╨╗╤М╤В╤А╨░╤Ж╤Ц╤Ч ╨╖╨│╨╛╤А╤В╨░╤Ф╨╝╨╛ ╨▓ ┬л╨╝╨░╨│╨░╨╖╨╕╨╜╨╕┬╗, ╤Й╨╛╨▒ ╨╝╨░╨╗╨╡╨╜╤М╨║╨╕╨╣
    # ╤Ц╨╜╨╗╨░╨╣╨╜-╨┐╨╛╤И╤Г╨║ ╨╜╨╡ ╨▓╨╕╤В╤Ц╤Б╨╜╤П╨▓ ╨┐╨╛╨▓╨╜╨╕╨╣ ╤А╨╡╨╖╤Г╨╗╤М╤В╨░╤В ╨╜╨░ 300 ╤В╨╛╨▓╨░╤А╤Ц╨▓.
    scope = f"{stores}|limit={int(limit)}|filter={filter_mode}"
    # v4: ╨Т╨░╤А╤Г╤Б ╨╖╨╝╤Ц╨╜╨╕╨▓ multisearch apiKey; ╤Б╤В╨░╤А╤Ц ╤З╨░╤Б╤В╨║╨╛╨▓╤Ц ╨┤╨╛╨▒╨╛╨▓╤Ц ╨╖╨░╨┐╨╕╤Б╨╕ v3
    # ╤Й╨╡ ╨╝╨╛╨╢╤Г╤В╤М ╨╝╤Ц╤Б╤В╨╕╤В╨╕ ╤Е╨╕╨▒╨╜╨╡ ┬л╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╖╨░╨▓╨░╨╜╤В╨░╨╢╨╕╤В╨╕ ╤Б╨┐╨╕╤Б╨╛╨║ ╤В╨╛╨▓╨░╤А╤Ц╨▓┬╗.
    return f"v4|{query}|{_location_cache_key(location)}|{scope}"


def search_cache_fresh(
    query: str,
    store_keys: Optional[list[str]] = None,
    limit: int = 300,
    *,
    filter_mode: str = "auto",
    location: dict | None = None,
) -> bool:
    """╨з╨╕ ╨╝╨░╤Ф ╤Ж╨╡╨╣ ╨╖╨░╨┐╨╕╤В ╤Б╨▓╤Ц╨╢╨╕╨╣ ╤А╨╡╨╖╤Г╨╗╤М╤В╨░╤В ╤Г ╨┤╨╡╨╜╨╜╨╛╨╝╤Г ╨║╨╡╤И╤Ц (╨▒╨╡╨╖ ╨┐╨╛╤И╤Г╨║╤Г)."""
    normalized = normalize_query(query) or str(query or "").strip()
    if not normalized:
        return False
    keys = sorted(set(store_keys or STORES))
    key = _search_cache_key(
        normalized, keys, max(1, int(limit)), filter_mode, location
    )
    try:
        return get_search_cache().is_fresh(key)
    except Exception:  # noqa: BLE001 тАФ ╨┐╤А╨╛╨│╤А╤Ц╨▓ ╨╜╨╡ ╨╝╨░╤Ф ╨╗╨░╨╝╨░╤В╨╕╤Б╤П
        return False


def _product_from_dict(data: dict) -> Product | None:
    payload = {name: data.get(name) for name in _PRODUCT_FIELDS if name in data}
    try:
        return Product(**payload)
    except (TypeError, ValueError):
        return None


def _serialize_search(
    products: list[Product], errors: list[tuple[str, str]]
) -> dict:
    return {
        "products": [product.to_dict() for product in products],
        "errors": [[str(store), str(message)] for store, message in errors],
    }


def _deserialize_search(payload: dict) -> tuple[list[Product], list[tuple[str, str]]]:
    products: list[Product] = []
    errors: list[tuple[str, str]] = []
    for item in payload.get("products") or []:
        if isinstance(item, dict):
            product = _product_from_dict(item)
            if product is not None:
                products.append(product)
    for item in payload.get("errors") or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            errors.append((str(item[0]), str(item[1])))
    return products, errors


def _find_products_uncached(
    query: str,
    store_keys: list[str],
    limit: int,
    filter_mode: str,
    location: dict | None,
) -> tuple[list[Product], list[tuple[str, str]]]:
    """╨Я╨╛╨▓╨╜╨╕╨╣ ╨┐╨╛╤И╤Г╨║ ╨┐╨╛ ╨╝╨╡╤А╨╡╨╢╨░╤Е ╨▒╨╡╨╖ ╨║╨╡╤И╤Г (╨▓╨╕╨║╨╗╨╕╨║╨░╤Ф╤В╤М╤Б╤П ╨╗╨╕╤И╨╡ ╨╜╨░ MISS)."""
    all_products: list[Product] = []
    errors: list[tuple[str, str]] = []
    loc = location or {}
    branch_ids = [
        item["branch_id"]
        for item in (loc.get("branches") or [])
        if isinstance(item, dict) and item.get("branch_id")
    ]
    if not branch_ids:
        branch_info = loc.get("branch") or {}
        if branch_info.get("branch_id"):
            branch_ids = [branch_info["branch_id"]]

    # ╨з╨░╤Б╤В╨║╨╛╨▓╤Ц ╤А╨╡╨╖╤Г╨╗╤М╤В╨░╤В╨╕ ╨┐╨╡╤А╨╡╨┤╨░╤Ф╨╝╨╛ ╤А╨░╨╖╨╛╨╝ ╤Ц╨╖ ╨┐╨╛╨┐╨╡╤А╨╡╨┤╨╢╨╡╨╜╨╜╤П╨╝, ╨░ ╨╜╨╡ ╨╝╨╛╨▓╤З╨║╨╕.
    store_errors: dict[str, str] = {}

    def load_store(key: str) -> list[Product]:
        store_name = STORES[key][0]
        started = time.monotonic()
        try:
            if key == "silpo":
                ids = branch_ids or [None]
                if len(ids) == 1:
                    products = search_silpo(query, limit, ids[0], loc)
                else:
                    parts: list[list[Product]] = []
                    with ThreadPoolExecutor(max_workers=min(2, len(ids))) as executor:
                        futures = [
                            executor.submit(search_silpo, query, limit, branch_id, loc)
                            for branch_id in ids
                        ]
                        for future in futures:
                            try:
                                parts.append(future.result())
                            except Exception:  # noqa: BLE001 тАФ ╤А╨╡╤И╤В╨░ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╤М ╨╝╨░╤Ф ╨┐╤А╨░╤Ж╤О╨▓╨░╤В╨╕
                                continue
                    products = [product for part in parts for product in part]
            else:
                # ╨Т╨░╤А╤Г╤Б ╨╝╨░╤Ф ╨▒╤Ц╨╗╤М╤И╨╡ ╤В╨╛╨▓╨░╤А╤Ц╨▓, ╨╜╤Ц╨╢ ╤В╨╕╨┐╨╛╨▓╨╕╨╣ ╨╗╤Ц╨╝╤Ц╤В ╨╜╨░ ╨╝╨░╨│╨░╨╖╨╕╨╜, ╤В╨╛╨╢
                # ╨╜╨░ ╨┐╨╛╨▓╨╜╨╕╨╣ ╨┐╨╛╤И╤Г╨║ ╨┤╨╛╨▒╨╕╤А╨░╤Ф╨╝╨╛ ╨▓╤Б╤Ц ╨┤╨╛╤Б╤В╤Г╨┐╨╜╤Ц ID ╨┤╨╛ ╨▒╨╡╨╖╨┐╨╡╤З╨╜╨╛╤Ч ╤Б╤В╨╡╨╗╤Ц.
                store_limit = limit
                if key == "varus" and limit >= VARUS_FULL_THRESHOLD:
                    store_limit = max(limit, VARUS_FULL_LIMIT)
                products = STORES[key][1](query, store_limit, loc)
        except StorePartialError as exc:
            elapsed = time.monotonic() - started
            store_errors[key] = str(exc)
            LOG.info(
                f"[search] {store_name} {query!r}: ╤З╨░╤Б╤В╨║╨╛╨▓╨╛ {len(exc.products)} "
                f"╨╖╨░ {elapsed:.1f}s тАФ {exc}",
            )
            return exc.products
        except Exception as exc:
            elapsed = time.monotonic() - started
            LOG.warning(
                f"[search] {store_name} {query!r}: ╨┐╨╛╨╝╨╕╨╗╨║╨░ ╨╖╨░ {elapsed:.1f}s тАФ "
                f"{type(exc).__name__}: {exc}",
            )
            raise
        elapsed = time.monotonic() - started
        LOG.info(
            f"[search] {store_name} {query!r}: {len(products)} ╨╖╨░ {elapsed:.1f}s",
        )
        return products

    executor = ThreadPoolExecutor(
        max_workers=max(1, min(MAX_STORE_WORKERS, len(store_keys)))
    )
    futures = {executor.submit(load_store, key): key for key in store_keys}
    # ╨з╨╡╨║╨░╤Ф╨╝╨╛ ╨▓╤Б╤Ц ╨╝╨░╨│╨░╨╖╨╕╨╜╨╕ ╨┤╨╛ ╨║╤Ц╨╜╤Ж╤П: ╨║╤А╨░╤Й╨╡ ╨┤╨╛╨▓╤И╨╕╨╣, ╨░╨╗╨╡ ╨┐╨╛╨▓╨╜╨╕╨╣ ╤А╨╡╨╖╤Г╨╗╤М╤В╨░╤В, ╨╜╤Ц╨╢
    # ╨╛╨▒╤А╤Ц╨╖╨░╤В╨╕ ╨┐╨╛╤И╤Г╨║ ╨╖╨░ ╤З╨░╤Б╨╛╨╝ ╤Ц ╨▓╤В╤А╨░╤В╨╕╤В╨╕ ╤В╨╛╨▓╨░╤А╨╕. ╨и╨▓╨╕╨┤╨║╤Ц╤Б╤В╤М ╨┤╨░╤О╤В╤М ╨┐╨░╤А╨░╨╗╨╡╨╗╤М╨╜╤Ц╤Б╤В╤М
    # ╤В╨░ ╨║╨╡╤И, ╨░ ╨╜╨╡ ╤И╤В╤Г╤З╨╜╨╕╨╣ ╨┤╨╡╨┤╨╗╨░╨╣╨╜.
    try:
        for future in as_completed(futures):
            key = futures[future]
            try:
                all_products.extend(future.result())
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    (STORES[key][0], f"{type(exc).__name__}: {exc}")
                )
            else:
                message = store_errors.pop(key, "")
                if message:
                    errors.append((STORES[key][0], message))
    finally:
        executor.shutdown(wait=True)

    # ╨Ф╨╡╤П╨║╤Ц ╨╝╨╡╤А╨╡╨╢╤Ц (╨в╤А╨░╤И) ╨╝╨░╤О╤В╤М ╨║╤Ц╨╗╤М╨║╨░ ╨║╨░╤А╤В╨╛╨║-╨┤╤Г╨▒╨╗╤Ц╨▓ ╨╜╨░ ╨╛╨┤╨╕╨╜ ╤В╨╛╨▓╨░╤А ╤Ц╨╖ ╤А╤Ц╨╖╨╜╨╕╨╝╨╕
    # ╤Ж╤Ц╨╜╨░╨╝╨╕. ╨б╤Е╨╗╨╛╨┐╤Г╤Ф╨╝╨╛ ╨╛╨┤╨╜╨░╨║╨╛╨▓╤Ц ╨╜╨░╨╖╨▓╨░+╨▓╨░╨│╨░ ╨▓ ╨╛╨┤╨╕╨╜ ╤В╨╛╨▓╨░╤А ╤Ц ╨▒╨╡╤А╨╡╨╝╨╛ ╨╜╨░╨╣╨╜╨╕╨╢╤З╤Г
    # ╤Ж╤Ц╨╜╤Г, ╤Й╨╛╨▒ ╤Г ╤Б╨┐╨╕╤Б╨║╤Г ╨╜╨╡ ╨▒╤Г╨╗╨╛ ┬л╨╛╨┤╨╜╨░╨║╨╛╨▓╨╕╤Е┬╗ ╨┐╨╛╨╖╨╕╤Ж╤Ц╨╣ ╤Ц╨╖ ╤А╤Ц╨╖╨╜╨╕╨╝╨╕ ╤Ж╤Ц╨╜╨░╨╝╨╕.
    by_content: dict[tuple[str, str, str], Product] = {}
    content_order: list[tuple[str, str, str]] = []
    for product in all_products:
        key = (product.store, product.name.lower(), product.weight.lower())
        existing = by_content.get(key)
        if existing is None:
            by_content[key] = product
            content_order.append(key)
        elif product.price < existing.price:
            by_content[key] = product

    unique: list[Product] = []
    seen_urls: set[tuple[str, str]] = set()
    for key in content_order:
        product = by_content[key]
        if product.url:
            url_key = (product.store, product.url)
            if url_key in seen_urls:
                continue
            seen_urls.add(url_key)
        unique.append(product)

    if filter_mode == "all":
        filtered = unique
    elif filter_mode == "strict":
        filtered = [p for p in unique if is_relevant(p.name, query)]
    else:
        # ┬лauto┬╗ ╨┤╨╛╨▓╤Ц╤А╤П╤Ф ╨┐╨╛╤И╤Г╨║╤Г ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г ╨╣ ╨╜╨╡ ╨▓╤Ц╨┤╨║╨╕╨┤╨░╤Ф ╤В╨╛╨▓╨░╤А╨╕, ╨┤╨╡ ╨║╨╗╤О╤З╨╛╨▓╨╡
        # ╤Б╨╗╨╛╨▓╨╛ ╤Б╤В╨╛╤Ч╤В╤М ╨╜╨╡ ╨┐╨╡╤А╤И╨╕╨╝ (╤А╨╛╤Б╨╗╨╕╨╜╨╜╤Ц ╨╜╨░╨┐╨╛╤Ч, ╨╖╨│╤Г╤Й╨╡╨╜╨╡ ╨╝╨╛╨╗╨╛╨║╨╛ ╤В╨╛╤Й╨╛).
        # ╨Я╤А╨╕╨▒╨╕╤А╨░╤Ф╨╝╨╛ ╨╗╨╕╤И╨╡ ╨╛╤З╨╡╨▓╨╕╨┤╨╜╨╛ ╨╜╨╡ ╨┐╤А╨╛╨┤╤Г╨║╤В╨╛╨▓╤Ц ╨┐╨╛╨╖╨╕╤Ж╤Ц╤Ч.
        filtered = [
            p for p in unique if not looks_non_food(p.name, query)
        ]
        if not filtered:
            filtered = unique

    filtered.sort(
        key=lambda p: (
            p.unit_price[0] is None,
            p.unit_price[0] if p.unit_price[0] is not None else 0.0,
            p.price,
        )
    )
    return filtered, errors


def find_products(
    query: str,
    store_keys: Optional[list[str]] = None,
    limit: int = 20,
    *,
    filter_mode: str = "auto",
    location: dict | None = None,
) -> tuple[list[Product], list[tuple[str, str]]]:
    store_keys = sorted(set(store_keys or STORES))
    safe_limit = max(1, int(limit))
    original = str(query or "").strip()
    normalized = normalize_query(original) or original

    def produce() -> dict:
        started = time.monotonic()
        products, errors = _find_products_uncached(
            normalized, store_keys, safe_limit, filter_mode, location
        )
        # ╨а╨╛╤Б╤Ц╨╣╤Б╤М╨║╨╕╨╣/╨╜╨╡╨▓╨┤╨░╨╗╨╕╨╣ ╨▓╨░╤А╤Ц╨░╨╜╤В ╤Ц╨╜╨╛╨┤╤Ц ╨╜╨╡ ╨╖╨╜╨░╤Е╨╛╨┤╨╕╤В╤М╤Б╤П ╨▓ ╨║╨░╤В╨░╨╗╨╛╨╖╤Ц ╨╝╨╡╤А╨╡╨╢╤Ц.
        # ╨в╨╛╨┤╤Ц ╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛ ╨╛╤З╨╕╤Й╨╡╨╜╨╕╨╣ ╨╛╤А╨╕╨│╤Ц╨╜╨░╨╗, ╨░╨╗╨╡ ╨╗╨╕╤И╨╡ ╨┐╨╛╨║╨╕ ╨╜╨╡ ╨▓╨╕╤З╨╡╤А╨┐╨░╨╜╨╛ ╨▒╤О╨┤╨╢╨╡╤В.
        if not products and time.monotonic() - started < SEARCH_BUDGET * 0.6:
            for variant in search_variants(original)[1:]:
                if not variant or variant == normalized:
                    continue
                extra, extra_errors = _find_products_uncached(
                    variant, store_keys, safe_limit, filter_mode, location
                )
                errors.extend(item for item in extra_errors if item not in errors)
                if extra:
                    products = extra
                    break
        payload = _serialize_search(products, errors)
        if errors:
            # ╨з╨░╤Б╤В╨║╨╛╨▓╨╕╨╣ ╤А╨╡╨╖╤Г╨╗╤М╤В╨░╤В (╨╝╨╡╤А╨╡╨╢╨░ ╨╜╨╡ ╨▓╤Ц╨┤╨┐╨╛╨▓╤Ц╨╗╨░) ╨╜╨╡ ┬л╨╖╨░╨╗╨╕╨┐╨░╤Ф┬╗ ╨┤╨╛ ╨┐╤Ц╨▓╨╜╨╛╤З╤Ц:
            # ╤З╨╡╤А╨╡╨╖ ╨║╤Ц╨╗╤М╨║╨░ ╤Е╨▓╨╕╨╗╨╕╨╜ ╨╖╨░╨┐╨╕╤В ╨┐╨╛╨▓╤В╨╛╤А╨╕╤В╤М╤Б╤П ╨╣ ╨┤╨╛╨▒╤А╨░╤В╨╕╨╝╨╡ ╨┤╨░╨╜╤Ц.
            payload["soft_until"] = time.time() + PARTIAL_CACHE_SECONDS
        return payload

    key = _search_cache_key(
        normalized, store_keys, safe_limit, filter_mode, location
    )
    payload = get_search_cache().get_or_compute(key, produce, label=normalized)
    return _deserialize_search(payload)


SALE_CATEGORIES: dict[str, tuple[str, str]] = {
    "all": ("╨Т╤Б╤Ц ╤В╨╛╨▓╨░╤А╨╕", "╨┐╤А╨╛╨┤╤Г╨║╤В"),
    "dairy": ("╨Ь╨╛╨╗╨╛╤З╨╜╤Ц ╨┐╤А╨╛╨┤╤Г╨║╤В╨╕", "╨╝╨╛╨╗╨╛╨║╨╛"),
    "meat": ("╨Ь'╤П╤Б╨╛ ╤В╨░ ╨┐╤В╨╕╤Ж╤П", "╨╝'╤П╤Б╨╛"),
    "bakery": ("╨е╨╗╤Ц╨▒ ╤В╨░ ╨▓╨╕╨┐╤Ц╤З╨║╨░", "╤Е╨╗╤Ц╨▒"),
    "fruits": ("╨д╤А╤Г╨║╤В╨╕", "╤П╨▒╨╗╤Г╨║╨░"),
    "vegetables": ("╨Ю╨▓╨╛╤З╤Ц", "╨┐╨╛╨╝╤Ц╨┤╨╛╤А╨╕"),
    "drinks": ("╨Э╨░╨┐╨╛╤Ч", "╤Б╤Ц╨║"),
    "sweets": ("╨б╨╛╨╗╨╛╨┤╨║╨╡", "╤Ж╤Г╨║╨╡╤А╨║╨╕"),
    "alcohol": ("╨Р╨╗╨║╨╛╨│╨╛╨╗╤М", "╨░╨╗╨║╨╛╨│╨╛╨╗╤М"),
}


def search_sales(
    category: str,
    store_keys: Optional[list[str]] = None,
    limit: int = 20,
    *,
    location: dict | None = None,
) -> tuple[list[Product], list[tuple[str, str]]]:
    """╨в╨╛╨▓╨░╤А╨╕ ╨╖╨░ ╨░╨║╤Ж╤Ц╤Ф╤О ╤Г ╨▓╨╕╨▒╤А╨░╨╜╤Ц╨╣ ╨║╨░╤В╨╡╨│╨╛╤А╤Ц╤Ч."""
    _, query = SALE_CATEGORIES.get(category, SALE_CATEGORIES["all"])
    products, errors = find_products(
        query or "╨┐╤А╨╛╨┤╤Г╨║╤В", store_keys, limit, filter_mode="all", location=location
    )
    sales = [p for p in products if p.on_sale or p.old_price]
    sales.sort(key=lambda p: (-p.discount_percent, p.price))
    return sales, errors


def main() -> None:
    parser = argparse.ArgumentParser(description="????? ????????????? ?????????")
    parser.add_argument("query", help="????????? ?????")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--store", action="append", default=None)
    args = parser.parse_args()
    products, errors = find_products(args.query, args.store, args.limit)
    print(json.dumps([p.to_dict() for p in products], ensure_ascii=False, indent=2))
    for idx, item in enumerate(products, 1):
        up = f" ?{item.old_price:.2f}" if item.old_price else ""
        print(f"{idx}. [{item.store}] {item.name} ? {item.price:.2f} ???{up}")
    if errors:
        print("???????:", errors)
