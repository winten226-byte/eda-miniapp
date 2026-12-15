from __future__ import annotations

"""Адаптер пошуку Новус."""
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from bs4 import BeautifulSoup

from logging_config import get_logger

from .core import (
    HEADERS,
    NOVUS_FETCH_WORKERS,
    NOVUS_GRAPHQL_URL,
    NOVUS_PAGE_SIZE,
    NOVUS_SEARCH_URL,
    TIMEOUT,
    get,
    make_product,
    post,
)

LOG = get_logger(__name__)


def _novus_gql_total(query: str) -> Optional[int]:
    """╨и╨▓╨╕╨┤╨║╨╛ ╨┤╤Ц╨╖╨╜╨░╤Ф╨╝╨╛╤Б╤М ╨╖╨░╨│╨░╨╗╤М╨╜╤Г ╨║╤Ц╨╗╤М╨║╤Ц╤Б╤В╤М ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╤З╨╡╤А╨╡╨╖ GraphQL.

    GraphQL ╨┐╨╛╨▓╨╡╤А╤В╨░╤Ф ╤Ц╨╜╤И╤Ц (╨╖╨░╤Б╤В╨░╤А╤Ц╨╗╤Ц) ╤Д╤Ц╨╜╨░╨╗╤М╨╜╤Ц ╤Ж╤Ц╨╜╨╕, ╤В╨╛╨╝╤Г ╨▒╨╡╤А╨╡╨╝╨╛ ╨╖╨▓╤Ц╨┤╤В╨╕ ╨╗╨╕╤И╨╡
    ╨╗╤Ц╤З╨╕╨╗╤М╨╜╨╕╨║, ╨░ ╤Ж╤Ц╨╜╨╕ тАФ ╨╖╤Ц ╨╖╨▓╨╕╤З╨░╨╣╨╜╨╛╤Ч ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╨┐╨╛╤И╤Г╨║╤Г.
    """
    gql = "{products(search:%s,pageSize:1){total_count}}" % json.dumps(
        query, ensure_ascii=False
    )
    try:
        resp = post(
            NOVUS_GRAPHQL_URL,
            json={"query": gql},
            headers={
                **HEADERS,
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            timeout=8,
        )
        payload = resp.json().get("data") or {}
        total = (payload.get("products") or {}).get("total_count")
        if isinstance(total, int) and total >= 0:
            return total
    except Exception:  # noqa: BLE001 тАФ ╨▒╨╡╨╖ ╨╗╤Ц╤З╨╕╨╗╤М╨╜╨╕╨║╨░ ╨┐╤А╨░╤Ж╤О╤Ф ╤Б╤В╨░╤А╨╕╨╣ ╤И╨╗╤П╤Е
        return None
    return None


def _novus_fetch_page(query: str, page: int, shop_id: str):
    params = {"q": query, "product_list_limit": NOVUS_PAGE_SIZE}
    if page > 1:
        params["p"] = str(page)
    # ╨Ь╨░╨│╨░╨╖╨╕╨╜ ╤Б╨░╨╣╤В ╨▒╨╡╤А╨╡ ╨╖ cookie novus_shop тАФ ╤Ж╤Ц╨╜╨╕/╨╜╨░╤П╨▓╨╜╤Ц╤Б╤В╤М ╨╖╨░╨╗╨╡╨╢╨░╤В╤М ╨▓╤Ц╨┤ ╨╜╤М╨╛╨│╨╛.
    cookies = {"novus_shop": shop_id} if shop_id else None
    resp = get(
        NOVUS_SEARCH_URL,
        params=params,
        headers={**HEADERS, "Accept": "text/html"},
        cookies=cookies,
        timeout=TIMEOUT,
    )
    return BeautifulSoup(resp.text, "html.parser")


def _novus_total(soup) -> Optional[int]:
    amount = soup.select_one(".toolbar-amount")
    if amount is None:
        return None
    text = amount.get_text(" ", strip=True)
    match = re.search(r"\b╨╖\s+(\d+)", text) or re.search(r"(\d+)\s+╨╡╨╗╨╡╨╝╨╡╨╜╤В", text)
    if match:
        return int(match.group(1))
    return None


def _novus_parse_products(soup, limit: int) -> list[Product]:
    products: list[Product] = []
    for card in soup.select("li.product-item"):
        if len(products) >= limit:
            break
        name_el = card.select_one(".product-item-link")
        link_el = card.select_one("a.product-item-photo")
        price_el = card.select_one('[data-price-type="finalPrice"]')
        old_el = card.select_one('[data-price-type="oldPrice"]')
        if not (name_el and link_el and price_el):
            continue

        name = name_el.get_text(" ", strip=True)
        img_el = card.select_one("img.product-image-photo") or card.find("img")
        image = ""
        if img_el:
            image = img_el.get("src") or img_el.get("data-src") or img_el.get("data-original") or ""
        product = make_product(
            "╨Э╨╛╨▓╤Г╤Б",
            name,
            price_el.get("data-price-amount"),
            link_el.get("href", ""),
            "",
            old_el.get("data-price-amount") if old_el else None,
            image=image,
        )
        if product:
            products.append(product)
    return products


def _novus_fetch_pages(
    query: str, pages: list[int], shop_id: str
) -> dict[int, Any]:
    soups: dict[int, Any] = {}
    with ThreadPoolExecutor(max_workers=min(NOVUS_FETCH_WORKERS, len(pages))) as executor:
        futures = {
            executor.submit(_novus_fetch_page, query, page, shop_id): page
            for page in pages
        }
        for future in as_completed(futures):
            page = futures[future]
            try:
                soups[page] = future.result()
            except Exception:  # noqa: BLE001 тАФ ╨┐╤А╨╛╨┐╤Г╤Б╨║╨░╤Ф╨╝╨╛ ╨╗╨╕╤И╨╡ ╤Ж╤О ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г
                soups[page] = None
    return soups


def search_novus(query: str, limit: int, location: dict | None = None) -> list[Product]:
    novus_shop = (location or {}).get("novus") or {}
    shop_id = str(novus_shop.get("id") or "").strip()
    if limit <= 0:
        return []

    total = _novus_gql_total(query)
    if total == 0:
        return []

    page_count: Optional[int]
    if total is not None:
        page_count = max(1, math.ceil(min(total, limit) / NOVUS_PAGE_SIZE))
    else:
        # ╨Ы╤Ц╤З╨╕╨╗╤М╨╜╨╕╨║ ╨╜╨╡╨┤╨╛╤Б╤В╤Г╨┐╨╜╨╕╨╣: ╨▒╨╡╤А╨╡╨╝╨╛ ╨┐╨╡╤А╤И╤Г ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г ╨╣ ╨┤╨╕╨▓╨╕╨╝╨╛╤Б╤М toolbar.
        first = _novus_fetch_page(query, 1, shop_id)
        products = _novus_parse_products(first, limit)
        html_total = _novus_total(first)
        if html_total is not None:
            page_count = max(
                1, math.ceil(min(html_total, limit) / NOVUS_PAGE_SIZE)
            )
        else:
            page_count = max(1, math.ceil(limit / NOVUS_PAGE_SIZE))
        rest = list(range(2, page_count + 1))
        if rest:
            soups = _novus_fetch_pages(query, rest, shop_id)
            for page in rest:
                soup = soups.get(page)
                if soup is None:
                    continue
                batch = _novus_parse_products(soup, limit - len(products))
                if not batch:
                    break
                products.extend(batch)
                if len(products) >= limit:
                    break
        return products[:limit]

    pages = list(range(1, page_count + 1))
    soups = _novus_fetch_pages(query, pages, shop_id)
    products: list[Product] = []
    seen_urls: set[str] = set()
    for page in pages:
        soup = soups.get(page)
        if soup is None:
            continue
        batch = _novus_parse_products(soup, limit - len(products))
        for product in batch:
            key = product.url or f"{product.name}|{product.weight}"
            if key in seen_urls:
                continue
            seen_urls.add(key)
            products.append(product)
            if len(products) >= limit:
                break
        if len(products) >= limit:
            break
    return products[:limit]
