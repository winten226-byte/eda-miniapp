from __future__ import annotations

"""Адаптер пошуку Варус."""
import math
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from logging_config import get_logger

from .core import (
    StorePartialError,
    VARUS_CHUNK_RETRIES,
    VARUS_CHUNK_SIZE,
    VARUS_CHUNK_WORKERS,
    VARUS_ID_PAGE_SIZE,
    VARUS_ID_RETRIES,
    VARUS_ID_TIMEOUT,
    VARUS_ID_WORKERS,
    VARUS_MS_ID,
    VARUS_MS_KEY,
    VARUS_REGION_ID,
    VARUS_SCAN_CEILING,
    VARUS_SHOP_ID,
    _cached,
    _chunks,
    _to_float,
    get,
    make_product,
    post,
)

import re

from .core import HEADERS

LOG = get_logger(__name__)


def _format_weight(value) -> str:
    """Вага з числового поля API: грами або кілограми — у звичний текст."""
    if value is None or value == "":
        return ""
    if isinstance(value, str) and re.search(r"[^\W\d_]", value, re.UNICODE):
        # Уже текст із одиницями ("900 г", "1 кг") — лишаємо як є.
        return value.strip()
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return ""
    if amount <= 0:
        return ""
    # Варус віддає вагу в грамах (навіть для дрібниць на кшталт "7 г").
    if amount >= 1000 and abs(amount % 1000) < 1e-6:
        return f"{int(amount // 1000)} кг"
    return f"{amount:g} г"


def _varus_multisearch_key() -> str:
    """Актуальний apiKey Варуса з конфігу сайту (кешується до півночі).

    Якщо сайт тимчасово недоступний — лишаємося на останньому відомому ключі.
    """
    def load() -> str:
        try:
            resp = get(
                "https://varus.ua/",
                headers={**HEADERS, "Accept": "text/html"},
                timeout=VARUS_ID_TIMEOUT,
            )
            match = re.search(
                r'"multisearch"\s*:\s*\{[^}]*?"apiKey"\s*:\s*"([0-9a-f]{32})"',
                resp.text,
            )
            if match:
                return match.group(1)
        except Exception as exc:  # noqa: BLE001 — працюємо з резервним ключем
            LOG.warning(f"[varus] Не вдалося оновити apiKey: {exc}")
        return VARUS_MS_KEY

    return str(_cached(("varus_multisearch_key",), load) or VARUS_MS_KEY)


def _varus_fetch_ids_page(
    query: str, offset: int, page_size: int
) -> tuple[list[str], Optional[int]]:
    """Одна сторінка ID Варуса: (ID, загальна кількість збігів або None)."""
    resp = get(
        "https://api.multisearch.io/",
        params={
            "id": VARUS_MS_ID,
            "key": _varus_multisearch_key(),
            "query": query,
            "lang": "uk",
            "categories": "0",
            "limit": str(page_size),
            "offset": str(offset),
            "uid": str(uuid.uuid4()),
        },
        headers={
            **HEADERS,
            "Accept": "application/json",
            "Origin": "https://varus.ua",
            "Referer": "https://varus.ua/",
        },
        timeout=VARUS_ID_TIMEOUT,
    )
    payload = resp.json()
    ids = list((payload.get("results") or {}).get("ids") or [])
    total = payload.get("total")
    try:
        total_int = int(total) if total is not None else None
    except (TypeError, ValueError):
        total_int = None
    return ids, total_int


def _varus_ids_page_safe(
    query: str, offset: int, page_size: int
) -> Optional[tuple[list[str], Optional[int]]]:
    """Сторінка ID з ретраями: 429 і мережеві збої не мають губити товари."""
    for attempt in range(VARUS_ID_RETRIES):
        try:
            return _varus_fetch_ids_page(query, offset, page_size)
        except Exception as exc:  # noqa: BLE001 — спробуємо ще раз
            is_429 = "429" in str(exc)
            if attempt + 1 >= VARUS_ID_RETRIES:
                return None
            time.sleep((1.0 if is_429 else 0.3) * (attempt + 1))
    return None


def _varus_search_ids(
    query: str, limit: int
) -> tuple[list[str], bool, Optional[int]]:
    """Повний список ID Варуса без ранньої зупинки.

    ``total`` з API каже точну кількість збігів — тягнемо рівно стільки
    сторінок (до ``limit``), паралельно. Повертає (ID, чи були збої, total).
    """
    page_size = VARUS_ID_PAGE_SIZE
    first = _varus_ids_page_safe(query, 0, page_size)
    if first is None:
        return [], True, None
    first_ids, total = first
    ids: list[str] = []
    seen: set[str] = set()

    def add_page(page_ids: list[str]) -> None:
        for raw_id in page_ids:
            product_id = str(raw_id).split("_")[0]
            if product_id.isdigit() and product_id not in seen:
                seen.add(product_id)
                ids.append(product_id)

    add_page(first_ids)
    if not first_ids:
        # Порожня перша сторінка — або справді нуль збігів, або тимчасова
        # відповідь. Якщо API каже, що збіги є, не здаємось і гортаємо далі.
        if not total:
            return [], False, total

    # Скільки сторінок реально існує: від total, але не більше за limit і
    # стелю безпеки. Раніше зупинялись на першій «порожній» пачці — через це
    # могли загубити товари, що йшли далі після сторінки з дублями.
    wanted = limit
    if total is not None and total > 0:
        wanted = min(wanted, total)
    wanted = min(wanted, VARUS_SCAN_CEILING)
    page_count = max(1, math.ceil(wanted / page_size))
    pages = list(range(1, page_count))
    failed = False
    if pages:
        with ThreadPoolExecutor(
            max_workers=min(VARUS_ID_WORKERS, len(pages))
        ) as executor:
            results = list(
                executor.map(
                    lambda p: _varus_ids_page_safe(query, p * page_size, page_size),
                    pages,
                )
            )
        for result in results:
            if result is None:
                failed = True
                continue
            page_ids, _ = result
            # Порожню сторінку просто пропускаємо, а не обриваємо обхід:
            # окрема тимчасова відповідь не має ховати решту каталогу.
            if page_ids:
                add_page(page_ids)
            if len(ids) >= limit:
                break
    return ids[:limit], failed, total


def _varus_fetch_chunk(ids: list[str], shop_id: int) -> list[Optional[dict]]:
    fields = (
        "id sku name urlKey weight "
        "regionalPriceInfo{price specialPrice promoPrice} "
        "availability{inStock available}"
    )
    parts = [
        f'p{i}: product(id:"{pid}", shopId:{shop_id}, '
        f"regionId:{VARUS_REGION_ID}){{{fields}}}"
        for i, pid in enumerate(ids)
    ]
    resp = post(
        "https://varus.ua/api/graphql/catalog",
        json={"query": "{" + " ".join(parts) + "}"},
        headers={
            **HEADERS,
            "Content-Type": "application/json",
            "Origin": "https://varus.ua",
            "Referer": "https://varus.ua/",
        },
    )
    data = resp.json().get("data") or {}
    return [data.get(f"p{i}") for i in range(len(ids))]


def _varus_fetch_chunk_safe(
    ids: list[str], shop_id: int
) -> Optional[list[Optional[dict]]]:
    """GraphQL-чанк з ретраями; None означає, що ці товари дістати не вдалося."""
    for attempt in range(VARUS_CHUNK_RETRIES + 1):
        try:
            return _varus_fetch_chunk(ids, shop_id)
        except Exception:  # noqa: BLE001 — спробуємо ще раз
            if attempt >= VARUS_CHUNK_RETRIES:
                return None
            time.sleep(0.4 * (attempt + 1))
    return None


def search_varus(query: str, limit: int, location: dict | None = None) -> list[Product]:
    varus_shop = (location or {}).get("varus") or {}
    try:
        shop_id = int(varus_shop.get("id") or VARUS_SHOP_ID)
    except (TypeError, ValueError):
        shop_id = VARUS_SHOP_ID

    ids, ids_failed, _total = _varus_search_ids(query, limit)
    if not ids:
        if ids_failed:
            raise StorePartialError([], "не вдалося завантажити список товарів")
        return []

    # GraphQL приймає багато товарів в одному запиті; 100 на запит швидше за 50
    # (менше round-trip'ів), а частини вантажимо паралельно (5 потоків).
    chunks = _chunks(ids, VARUS_CHUNK_SIZE)
    with ThreadPoolExecutor(
        max_workers=min(VARUS_CHUNK_WORKERS, len(chunks))
    ) as executor:
        groups = list(
            executor.map(lambda chunk: _varus_fetch_chunk_safe(chunk, shop_id), chunks)
        )

    products: list[Product] = []
    chunks_failed = 0
    for group in groups:
        if group is None:
            chunks_failed += 1
            continue
        for item in group:
            if not item:
                continue
            availability = item.get("availability") or {}
            if availability.get("available") is False and availability.get("inStock") is False:
                continue

            price_info = item.get("regionalPriceInfo") or {}
            special = _to_float(price_info.get("specialPrice")) or 0.0
            promo = _to_float(price_info.get("promoPrice")) or 0.0
            regular = _to_float(price_info.get("price")) or 0.0
            price = special or promo or regular
            old_price = regular if (special or promo) and regular > price else None

            product = make_product(
                "Варус",
                item.get("name", ""),
                price,
                f"https://varus.ua/{item.get('urlKey', '')}",
                _format_weight(item.get("weight")),
                old_price,
                image=f"https://varus.ua/img/product/670/670/{item.get('sku', '')}" if item.get("sku") else "",
            )
            if product:
                products.append(product)
                if len(products) >= limit:
                    break
        if len(products) >= limit:
            break

    # Якщо частину сторінок/чанків не вдалося дістати — не вдаємо, що список
    # повний: віддаємо зібране й попереджаємо (інакше товари тихо зникають).
    if (ids_failed or chunks_failed) and len(products) < limit:
        raise StorePartialError(
            products[:limit], "частину товарів не вдалося завантажити"
        )
    return products[:limit]
