from __future__ import annotations

"""Адаптер пошуку Thrash."""
import json

import requests

from logging_config import get_logger

from .core import HEADERS, TIMEOUT, make_product

LOG = get_logger(__name__)


def search_thrash(query: str, limit: int, location: dict | None = None) -> list[Product]:
    page_size = min(100, max(20, int(limit)))
    session = requests.Session()
    session.get("https://thrash.ua/", headers=HEADERS, timeout=TIMEOUT)

    products: list[Product] = []
    seen: set[object] = set()
    offset = 0
    total: Optional[int] = None
    while len(products) < limit:
        graphql = (
            "{search(query:%s,pagingInfo:{limit:%d,offset:%d})"
            "{paging{count items{id slug title price oldPrice weight available imageUrl}}}}"
            % (json.dumps(query, ensure_ascii=False), page_size, offset)
        )
        resp = session.post(
            "https://thrash.ua/graphql",
            json={"query": graphql},
            headers={
                **HEADERS,
                "Content-Type": "application/json",
                "Origin": "https://thrash.ua",
                "Referer": "https://thrash.ua/",
            },
        )
        search = (resp.json().get("data") or {}).get("search") or {}
        paging = search.get("paging") or {}
        items = paging.get("items") or []
        if not items:
            break
        page_count = paging.get("count")
        if isinstance(page_count, int) and page_count >= 0:
            total = page_count
        for item in items:
            if item.get("available") is False:
                continue
            key = item.get("id") or (item.get("title"), item.get("price"), item.get("weight"))
            if key in seen:
                continue
            seen.add(key)
            product = make_product(
                "╨в╤А╨░╤И",
                item.get("title", ""),
                item.get("price"),
                f"https://thrash.ua/{item.get('slug', '')}",
                item.get("weight") or "",
                item.get("oldPrice"),
                image=item.get("imageUrl") or "",
            )
            if product:
                products.append(product)
                if len(products) >= limit:
                    break
        offset += len(items)
        if total is not None and offset >= total:
            break
        if len(items) < page_size:
            break
    return products[:limit]
