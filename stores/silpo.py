from __future__ import annotations

"""Адаптер пошуку Сільпо."""
from logging_config import get_logger

from .core import HEADERS, SILPO_BRANCH, SILPO_IMG_BASE, get, make_product

LOG = get_logger(__name__)


def search_silpo(
    query: str,
    limit: int,
    branch_id: str | None = None,
    location: dict | None = None,
) -> list[Product]:
    """╨ж╤Ц╨╜╨╕ ╨║╨╛╨╜╨║╤А╨╡╤В╨╜╨╛╨│╨╛ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П; ╨▒╨╡╨╖ branch_id тАФ ╤В╨╕╨┐╨╛╨▓╨╡ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П.

    API ╨▓╤Ц╨┤╨┤╨░╤Ф ╨╖╨░╨│╨░╨╗╤М╨╜╤Г ╨║╤Ц╨╗╤М╨║╤Ц╤Б╤В╤М (`total`) ╤Ц ╨┐╤Ц╨┤╤В╤А╨╕╨╝╤Г╤Ф `offset`, ╤В╨╛╨╝╤Г
    ╨╖╨░╨▒╨╕╤А╨░╤Ф╨╝╨╛ ╨▓╤Б╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕, ╨░ ╨╜╨╡ ╨╗╨╕╤И╨╡ ╨┐╨╡╤А╤И╤Ц `limit` ╤В╨╛╨▓╨░╤А╤Ц╨▓.
    """
    branch = (branch_id or SILPO_BRANCH).strip()
    url = f"https://sf-ecom-api.silpo.ua/v1/uk/branches/{branch}/products"
    page_size = min(100, max(20, int(limit)))
    items_by_key: dict[str, dict] = {}
    offset = 0
    total: Optional[int] = None
    while len(items_by_key) < limit:
        resp = get(
            url,
            params={
                "search": query,
                "limit": page_size,
                "offset": offset,
                "inStock": "true",
            },
            headers={**HEADERS, "Accept": "application/json"},
        )
        payload = resp.json()
        items = payload.get("items") or []
        if not isinstance(items, list) or not items:
            break
        page_total = payload.get("total")
        if isinstance(page_total, int) and page_total >= 0:
            total = page_total
        for item in items:
            if not isinstance(item, dict):
                continue
            key = str(item.get("slug") or item.get("id") or item.get("title") or "")
            if key and key not in items_by_key:
                items_by_key[key] = item
        offset += len(items)
        if total is not None and offset >= total:
            break
        if len(items) < page_size:
            break

    products: list[Product] = []
    for item in list(items_by_key.values())[:limit]:
        ratio = str(item.get("ratio") or "").lower()
        weighted = bool(item.get("weighted")) or ratio in ("╨║╨│", "kg")
        if weighted:
            # ╨Ф╨╗╤П ╨▓╨░╨│╨╛╨▓╨╕╤Е ╤В╨╛╨▓╨░╤А╤Ц╨▓ `price`/`oldPrice` тАФ ╤Ж╤Ц╨╜╨░ ╨╖╨░ ╨║╤Ц╨╗╨╛╨│╤А╨░╨╝,
            # ╨░ `displayPrice` тАФ ╨╖╨░ 100 ╨│. ╨Я╨╛╨║╨░╨╖╤Г╤Ф╨╝╨╛ ╤Ж╤Ц╨╜╤Г ╨╖╨░ 1 ╨║╨│, ╤Й╨╛╨▒
            # ╨╖╨╜╨╕╨╢╨║╨░ ╨╣ ╤Ж╤Ц╨╜╨░ ╨╖╨░ ╨╛╨┤╨╕╨╜╨╕╤Ж╤О ╨╜╨╡ ╤А╨╛╨╖╤Е╨╛╨┤╨╕╨╗╨╕╤Б╤П ╨╖ ╤Ц╨╜╤И╨╕╨╝╨╕ ╨╝╨╡╤А╨╡╨╢╨░╨╝╨╕.
            weight_text = "1 ╨║╨│"
            price_unit = "╨║╨│"
        else:
            weight_text = str(
                item.get("displayRatio") or item.get("ratio") or ""
            ).strip()
            price_unit = "╤И╤В"
        product = make_product(
            "╨б╤Ц╨╗╤М╨┐╨╛",
            item.get("title", ""),
            item.get("price"),
            f"https://silpo.ua/product/{item.get('slug', '')}",
            weight_text,
            item.get("oldPrice"),
            price_unit=price_unit,
            explicit_weighted=weighted,
            image=f"{SILPO_IMG_BASE}{item.get('icon', '')}" if item.get("icon") else "",
            on_sale=bool(
                item.get("oldPrice")
                or any(
                    isinstance(p, dict) and p.get("type") == "promo"
                    for p in (item.get("promotions") or [])
                )
            ),
            # ╨ж╨╡ ╤Ж╤Ц╨╜╨╕ ╨╛╨╜╨╗╨░╨╣╨╜-╨║╨░╤В╨░╨╗╨╛╨│╤Г ╨║╨╛╨╜╨║╤А╨╡╤В╨╜╨╛╨│╨╛ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П, ╨╜╨╡ ╤Ж╤Ц╨╜╨░ ╨╜╨░ ╨┐╨╛╨╗╨╕╤Ж╤Ц.
            sale_channel="╨╛╨╜╨╗╨░╨╣╨╜",
        )
        if product:
            products.append(product)
    return products
