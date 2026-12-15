from __future__ import annotations

"""Адаптер пошуку Velmart."""
from concurrent.futures import ThreadPoolExecutor, as_completed

from logging_config import get_logger

import math

from .core import VELMART_API_URL, VELMART_PAGE_SIZE, _cached, _chunks, get, make_product

LOG = get_logger(__name__)


def _velmart_meta(ids: list[Any]) -> dict[str, dict]:
    """╨Ч╨╛╨▒╤А╨░╨╢╨╡╨╜╨╜╤П ╨Т╨╡╨╗╨╝╨░╤А╤В╨░ ╤Ф ╨╗╨╕╤И╨╡ ╤Г WP REST (acf.external_image_url)."""
    clean_ids = [str(i) for i in ids if i]
    if not clean_ids:
        return {}

    def fetch_chunk(chunk: list[str]) -> list[dict]:
        try:
            resp = get(
                "https://velmart.ua/wp-json/wp/v2/product",
                params={
                    "include": ",".join(chunk),
                    "per_page": len(chunk),
                    "_fields": "id,acf",
                },
                headers={"Accept": "application/json"},
                timeout=8,
            )
            data = resp.json()
        except Exception:  # noqa: BLE001 тАФ ╨▒╨╡╨╖ ╨╖╨╛╨▒╤А╨░╨╢╨╡╨╜╨╜╤П ╤В╨╛╨▓╨░╤А ╤Г╤Б╨╡ ╨╛╨┤╨╜╨╛ ╨┐╨╛╨║╨░╨╢╨╡╨╝╨╛
            return []
        return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []

    def load() -> dict[str, dict]:
        result: dict[str, dict] = {}
        chunks = list(_chunks(clean_ids, 100))
        with ThreadPoolExecutor(max_workers=min(2, len(chunks))) as executor:
            for rows in executor.map(fetch_chunk, chunks):
                for row in rows:
                    result[str(row.get("id"))] = row.get("acf") or {}
        return result

    return _cached(("velmart_meta", tuple(clean_ids)), load)


def _velmart_fetch_page(query: str, page: int, page_size: int):
    return get(
        VELMART_API_URL,
        params={"search": query, "per_page": page_size, "page": page},
    )


def search_velmart(query: str, limit: int, location: dict | None = None) -> list[Product]:
    if limit <= 0:
        return []
    page_size = min(VELMART_PAGE_SIZE, max(20, int(limit)))
    first = _velmart_fetch_page(query, 1, page_size)
    first_data = first.json()
    raw_items = (
        [item for item in first_data if isinstance(item, dict)]
        if isinstance(first_data, list)
        else []
    )

    # X-WP-Total тАФ ╤В╨╛╤З╨╜╨░ ╨║╤Ц╨╗╤М╨║╤Ц╤Б╤В╤М ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╨╖╨░ ╨╖╨░╨┐╨╕╤В╨╛╨╝, ╤В╨╛╨╢ ╨╜╨╡ ╨╖╨░╨╗╨╡╨╢╨╕╨╝╨╛ ╨▓╤Ц╨┤
    # ╤В╨╛╨│╨╛, ╤З╨╕ ╤Б╤В╨╛╤А╤Ц╨╜╨║╨░ ╨▓╨╕╨╣╤И╨╗╨░ ╨║╨╛╤А╨╛╤В╤И╨╛╤О ╨╖╨░ per_page.
    total: Optional[int] = None
    try:
        total_header = first.headers.get("X-WP-Total")
        if total_header is not None:
            total = int(total_header)
    except (TypeError, ValueError):
        total = None

    if total is not None:
        pages_needed = max(1, math.ceil(min(total, limit) / page_size))
    else:
        pages_needed = max(1, math.ceil(limit / page_size))
    pages = list(range(2, pages_needed + 1))
    if pages:
        responses: dict[int, Any] = {}
        with ThreadPoolExecutor(max_workers=min(2, len(pages))) as executor:
            futures = {
                executor.submit(_velmart_fetch_page, query, page, page_size): page
                for page in pages
            }
            for future in as_completed(futures):
                page = futures[future]
                try:
                    responses[page] = future.result()
                except Exception:  # noqa: BLE001 тАФ ╨┐╤А╨╛╨┐╤Г╤Б╨║╨░╤Ф╨╝╨╛ ╨╗╨╕╤И╨╡ ╤Ж╤О ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г
                    responses[page] = None
        for page in pages:
            resp = responses.get(page)
            if resp is None:
                continue
            data = resp.json()
            if not isinstance(data, list) or not data:
                break
            raw_items.extend(item for item in data if isinstance(item, dict))
            if len(raw_items) >= limit:
                break

    raw_items = raw_items[:limit]
    meta = _velmart_meta([item.get("id") for item in raw_items])
    products: list[Product] = []
    for item in raw_items:
        if item.get("is_in_stock") is False:
            continue
        prices = item.get("prices") or {}
        if not prices.get("price"):
            continue
        divisor = 10 ** int(prices.get("currency_minor_unit", 2))
        acf = meta.get(str(item.get("id"))) or {}
        images = item.get("images") or []
        image = acf.get("external_image_url") or ""
        if not image and isinstance(images, list) and images and isinstance(images[0], dict):
            image = images[0].get("src") or ""

        product = make_product(
            "╨Т╨╡╨╗╨╝╨░╤А╤В",
            item.get("name", ""),
            float(prices["price"]) / divisor,
            item.get("permalink", ""),
            item.get("name", ""),
            float(prices["regular_price"]) / divisor if prices.get("regular_price") else None,
            image=image,
            on_sale=bool(item.get("on_sale") or acf.get("promo_start") or acf.get("promo_end")),
        )
        if product:
            products.append(product)
    return products[:limit]
