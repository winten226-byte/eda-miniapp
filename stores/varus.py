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
    """╨Т╨░╨│╨░ ╨╖ ╤З╨╕╤Б╨╗╨╛╨▓╨╛╨│╨╛ ╨┐╨╛╨╗╤П API: ╨│╤А╨░╨╝╨╕ ╨░╨▒╨╛ ╨║╤Ц╨╗╨╛╨│╤А╨░╨╝╨╕ тАФ ╤Г ╨╖╨▓╨╕╤З╨╜╨╕╨╣ ╤В╨╡╨║╤Б╤В."""
    if value is None or value == "":
        return ""
    if isinstance(value, str) and re.search(r"[^\W\d_]", value, re.UNICODE):
        # ╨г╨╢╨╡ ╤В╨╡╨║╤Б╤В ╤Ц╨╖ ╨╛╨┤╨╕╨╜╨╕╤Ж╤П╨╝╨╕ ("900 ╨│", "1 ╨║╨│") тАФ ╨╗╨╕╤И╨░╤Ф╨╝╨╛ ╤П╨║ ╤Ф.
        return value.strip()
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return ""
    if amount <= 0:
        return ""
    # ╨Т╨░╤А╤Г╤Б ╨▓╤Ц╨┤╨┤╨░╤Ф ╨▓╨░╨│╤Г ╨▓ ╨│╤А╨░╨╝╨░╤Е (╨╜╨░╨▓╤Ц╤В╤М ╨┤╨╗╤П ╨┤╤А╤Ц╨▒╨╜╨╕╤Ж╤М ╨╜╨░ ╨║╤И╤В╨░╨╗╤В "7 ╨│").
    if amount >= 1000 and abs(amount % 1000) < 1e-6:
        return f"{int(amount // 1000)} ╨║╨│"
    return f"{amount:g} ╨│"


def _varus_multisearch_key() -> str:
    """╨Р╨║╤В╤Г╨░╨╗╤М╨╜╨╕╨╣ apiKey ╨Т╨░╤А╤Г╤Б╨░ ╨╖ ╨║╨╛╨╜╤Д╤Ц╨│╤Г ╤Б╨░╨╣╤В╤Г (╨║╨╡╤И╤Г╤Ф╤В╤М╤Б╤П ╨┤╨╛ ╨┐╤Ц╨▓╨╜╨╛╤З╤Ц).

    ╨п╨║╤Й╨╛ ╤Б╨░╨╣╤В ╤В╨╕╨╝╤З╨░╤Б╨╛╨▓╨╛ ╨╜╨╡╨┤╨╛╤Б╤В╤Г╨┐╨╜╨╕╨╣ тАФ ╨╗╨╕╤И╨░╤Ф╨╝╨╛╤Б╤П ╨╜╨░ ╨╛╤Б╤В╨░╨╜╨╜╤М╨╛╨╝╤Г ╨▓╤Ц╨┤╨╛╨╝╨╛╨╝╤Г ╨║╨╗╤О╤З╤Ц.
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
        except Exception as exc:  # noqa: BLE001 тАФ ╨┐╤А╨░╤Ж╤О╤Ф╨╝╨╛ ╨╖ ╤А╨╡╨╖╨╡╤А╨▓╨╜╨╕╨╝ ╨║╨╗╤О╤З╨╡╨╝
            LOG.warning(f"[varus] ╨Э╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╛╨╜╨╛╨▓╨╕╤В╨╕ apiKey: {exc}")
        return VARUS_MS_KEY

    return str(_cached(("varus_multisearch_key",), load) or VARUS_MS_KEY)


def _varus_fetch_ids_page(
    query: str, offset: int, page_size: int
) -> tuple[list[str], Optional[int]]:
    """╨Ю╨┤╨╜╨░ ╤Б╤В╨╛╤А╤Ц╨╜╨║╨░ ID ╨Т╨░╤А╤Г╤Б╨░: (ID, ╨╖╨░╨│╨░╨╗╤М╨╜╨░ ╨║╤Ц╨╗╤М╨║╤Ц╤Б╤В╤М ╨╖╨▒╤Ц╨│╤Ц╨▓ ╨░╨▒╨╛ None)."""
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
    """╨б╤В╨╛╤А╤Ц╨╜╨║╨░ ID ╨╖ ╤А╨╡╤В╤А╨░╤П╨╝╨╕: 429 ╤Ц ╨╝╨╡╤А╨╡╨╢╨╡╨▓╤Ц ╨╖╨▒╨╛╤Ч ╨╜╨╡ ╨╝╨░╤О╤В╤М ╨│╤Г╨▒╨╕╤В╨╕ ╤В╨╛╨▓╨░╤А╨╕."""
    for attempt in range(VARUS_ID_RETRIES):
        try:
            return _varus_fetch_ids_page(query, offset, page_size)
        except Exception as exc:  # noqa: BLE001 тАФ ╤Б╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛ ╤Й╨╡ ╤А╨░╨╖
            is_429 = "429" in str(exc)
            if attempt + 1 >= VARUS_ID_RETRIES:
                return None
            time.sleep((1.0 if is_429 else 0.3) * (attempt + 1))
    return None


def _varus_search_ids(
    query: str, limit: int
) -> tuple[list[str], bool, Optional[int]]:
    """╨Я╨╛╨▓╨╜╨╕╨╣ ╤Б╨┐╨╕╤Б╨╛╨║ ID ╨Т╨░╤А╤Г╤Б╨░ ╨▒╨╡╨╖ ╤А╨░╨╜╨╜╤М╨╛╤Ч ╨╖╤Г╨┐╨╕╨╜╨║╨╕.

    ``total`` ╨╖ API ╨║╨░╨╢╨╡ ╤В╨╛╤З╨╜╤Г ╨║╤Ц╨╗╤М╨║╤Ц╤Б╤В╤М ╨╖╨▒╤Ц╨│╤Ц╨▓ тАФ ╤В╤П╨│╨╜╨╡╨╝╨╛ ╤А╤Ц╨▓╨╜╨╛ ╤Б╤В╤Ц╨╗╤М╨║╨╕
    ╤Б╤В╨╛╤А╤Ц╨╜╨╛╨║ (╨┤╨╛ ``limit``), ╨┐╨░╤А╨░╨╗╨╡╨╗╤М╨╜╨╛. ╨Я╨╛╨▓╨╡╤А╤В╨░╤Ф (ID, ╤З╨╕ ╨▒╤Г╨╗╨╕ ╨╖╨▒╨╛╤Ч, total).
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
        # ╨Я╨╛╤А╨╛╨╢╨╜╤П ╨┐╨╡╤А╤И╨░ ╤Б╤В╨╛╤А╤Ц╨╜╨║╨░ тАФ ╨░╨▒╨╛ ╤Б╨┐╤А╨░╨▓╨┤╤Ц ╨╜╤Г╨╗╤М ╨╖╨▒╤Ц╨│╤Ц╨▓, ╨░╨▒╨╛ ╤В╨╕╨╝╤З╨░╤Б╨╛╨▓╨░
        # ╨▓╤Ц╨┤╨┐╨╛╨▓╤Ц╨┤╤М. ╨п╨║╤Й╨╛ API ╨║╨░╨╢╨╡, ╤Й╨╛ ╨╖╨▒╤Ц╨│╨╕ ╤Ф, ╨╜╨╡ ╨╖╨┤╨░╤Ф╨╝╨╛╤Б╤М ╤Ц ╨│╨╛╤А╤В╨░╤Ф╨╝╨╛ ╨┤╨░╨╗╤Ц.
        if not total:
            return [], False, total

    # ╨б╨║╤Ц╨╗╤М╨║╨╕ ╤Б╤В╨╛╤А╤Ц╨╜╨╛╨║ ╤А╨╡╨░╨╗╤М╨╜╨╛ ╤Ц╤Б╨╜╤Г╤Ф: ╨▓╤Ц╨┤ total, ╨░╨╗╨╡ ╨╜╨╡ ╨▒╤Ц╨╗╤М╤И╨╡ ╨╖╨░ limit ╤Ц
    # ╤Б╤В╨╡╨╗╤О ╨▒╨╡╨╖╨┐╨╡╨║╨╕. ╨а╨░╨╜╤Ц╤И╨╡ ╨╖╤Г╨┐╨╕╨╜╤П╨╗╨╕╤Б╤М ╨╜╨░ ╨┐╨╡╤А╤И╤Ц╨╣ ┬л╨┐╨╛╤А╨╛╨╢╨╜╤Ц╨╣┬╗ ╨┐╨░╤З╤Ж╤Ц тАФ ╤З╨╡╤А╨╡╨╖ ╤Ж╨╡
    # ╨╝╨╛╨│╨╗╨╕ ╨╖╨░╨│╤Г╨▒╨╕╤В╨╕ ╤В╨╛╨▓╨░╤А╨╕, ╤Й╨╛ ╨╣╤И╨╗╨╕ ╨┤╨░╨╗╤Ц ╨┐╤Ц╤Б╨╗╤П ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╨╖ ╨┤╤Г╨▒╨╗╤П╨╝╨╕.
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
            # ╨Я╨╛╤А╨╛╨╢╨╜╤О ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г ╨┐╤А╨╛╤Б╤В╨╛ ╨┐╤А╨╛╨┐╤Г╤Б╨║╨░╤Ф╨╝╨╛, ╨░ ╨╜╨╡ ╨╛╨▒╤А╨╕╨▓╨░╤Ф╨╝╨╛ ╨╛╨▒╤Е╤Ц╨┤:
            # ╨╛╨║╤А╨╡╨╝╨░ ╤В╨╕╨╝╤З╨░╤Б╨╛╨▓╨░ ╨▓╤Ц╨┤╨┐╨╛╨▓╤Ц╨┤╤М ╨╜╨╡ ╨╝╨░╤Ф ╤Е╨╛╨▓╨░╤В╨╕ ╤А╨╡╤И╤В╤Г ╨║╨░╤В╨░╨╗╨╛╨│╤Г.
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
    """GraphQL-╤З╨░╨╜╨║ ╨╖ ╤А╨╡╤В╤А╨░╤П╨╝╨╕; None ╨╛╨╖╨╜╨░╤З╨░╤Ф, ╤Й╨╛ ╤Ж╤Ц ╤В╨╛╨▓╨░╤А╨╕ ╨┤╤Ц╤Б╤В╨░╤В╨╕ ╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П."""
    for attempt in range(VARUS_CHUNK_RETRIES + 1):
        try:
            return _varus_fetch_chunk(ids, shop_id)
        except Exception:  # noqa: BLE001 тАФ ╤Б╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛ ╤Й╨╡ ╤А╨░╨╖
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
            raise StorePartialError([], "╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╖╨░╨▓╨░╨╜╤В╨░╨╢╨╕╤В╨╕ ╤Б╨┐╨╕╤Б╨╛╨║ ╤В╨╛╨▓╨░╤А╤Ц╨▓")
        return []

    # GraphQL ╨┐╤А╨╕╨╣╨╝╨░╤Ф ╨▒╨░╨│╨░╤В╨╛ ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╨▓ ╨╛╨┤╨╜╨╛╨╝╤Г ╨╖╨░╨┐╨╕╤В╤Ц; 100 ╨╜╨░ ╨╖╨░╨┐╨╕╤В ╤И╨▓╨╕╨┤╤И╨╡ ╨╖╨░ 50
    # (╨╝╨╡╨╜╤И╨╡ round-trip'╤Ц╨▓), ╨░ ╤З╨░╤Б╤В╨╕╨╜╨╕ ╨▓╨░╨╜╤В╨░╨╢╨╕╨╝╨╛ ╨┐╨░╤А╨░╨╗╨╡╨╗╤М╨╜╨╛ (5 ╨┐╨╛╤В╨╛╨║╤Ц╨▓).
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
                "╨Т╨░╤А╤Г╤Б",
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

    # ╨п╨║╤Й╨╛ ╤З╨░╤Б╤В╨╕╨╜╤Г ╤Б╤В╨╛╤А╤Ц╨╜╨╛╨║/╤З╨░╨╜╨║╤Ц╨▓ ╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨┤╤Ц╤Б╤В╨░╤В╨╕ тАФ ╨╜╨╡ ╨▓╨┤╨░╤Ф╨╝╨╛, ╤Й╨╛ ╤Б╨┐╨╕╤Б╨╛╨║
    # ╨┐╨╛╨▓╨╜╨╕╨╣: ╨▓╤Ц╨┤╨┤╨░╤Ф╨╝╨╛ ╨╖╤Ц╨▒╤А╨░╨╜╨╡ ╨╣ ╨┐╨╛╨┐╨╡╤А╨╡╨┤╨╢╨░╤Ф╨╝╨╛ (╤Ц╨╜╨░╨║╤И╨╡ ╤В╨╛╨▓╨░╤А╨╕ ╤В╨╕╤Е╨╛ ╨╖╨╜╨╕╨║╨░╤О╤В╤М).
    if (ids_failed or chunks_failed) and len(products) < limit:
        raise StorePartialError(
            products[:limit], "╤З╨░╤Б╤В╨╕╨╜╤Г ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╖╨░╨▓╨░╨╜╤В╨░╨╢╨╕╤В╨╕"
        )
    return products[:limit]
