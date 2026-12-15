from __future__ import annotations

"""Адаптер пошуку АТБ (HTML + API + уточнення цін)."""
import json
import re
import threading
import time
import uuid
import math
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
from concurrent.futures import ThreadPoolExecutor, as_completed, wait

import requests
from bs4 import BeautifulSoup

from logging_config import get_logger

from .core import (
    ATB_ENRICH_BUDGET,
    ATB_ENRICH_LIMIT,
    ATB_MS_ID,
    ATB_MS_KEY,
    ATB_PAGE_RETRIES,
    ATB_PAGE_TIMEOUT,
    ATB_SEARCH_BATCH,
    ATB_SEARCH_PAGE_SIZE,
    ATB_SEARCH_URL,
    ATB_SEARCH_WORKERS,
    ATB_SITE_BLOCK_SECONDS,
    ATB_SITE_CONNECT_TIMEOUT,
    ATB_SITE_FALLBACK_NOTE,
    ATB_SITE_MAX_BYTES,
    ATB_SITE_READ_TIMEOUT,
    ATB_SITE_WORKERS,
    HEADERS,
    TIMEOUT,
    StorePartialError,
    _session,
    _to_float,
    extract_weight,
    get,
    make_product,
)

LOG = get_logger(__name__)

_ATB_SITE_CACHE: dict[tuple[str, str], tuple[float, Optional[float], Optional[float]]] = {}
_ATB_SITE_CACHE_LOCK = threading.Lock()
_ATB_SITE_BLOCKED_UNTIL = 0.0
_ATB_SITE_BLOCK_LOCK = threading.Lock()


def _flatten_atb_items(raw) -> list[dict]:
    """╨Р╨в╨С ╤Ц╨╜╨╛╨┤╤Ц ╨┐╨╛╨▓╨╡╤А╤В╨░╤Ф ╤В╨╛╨▓╨░╤А╨╕ ╤Б╨┐╨╕╤Б╨║╨░╨╝╨╕ ╤Б╨┐╨╕╤Б╨║╤Ц╨▓ (╨░╨╗╨║╨╛╨│╨╛╨╗╤М, ╨┐╨╕╨▓╨╛ ╤В╨╛╤Й╨╛)."""
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, (list, tuple)):
        flat: list[dict] = []
        for item in raw:
            flat.extend(_flatten_atb_items(item))
        return flat
    return []


def _jsonld_atb_price(text: str) -> tuple[Optional[float], Optional[float]]:
    """╨ж╤Ц╨╜╨░ ╤В╨╛╨▓╨░╤А╤Г ╨╖ JSON-LD Product ╨╜╨░ ╤Б╤В╨╛╤А╤Ц╨╜╤Ж╤Ц ╨Р╨в╨С."""
    for match in re.finditer(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        text,
        re.S | re.I,
    ):
        raw = match.group(1).strip()
        try:
            data = json.loads(raw)
        except Exception:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if str(node.get("@type", "")).lower() != "product":
                continue
            offers = node.get("offers")
            if isinstance(offers, list):
                offers = offers[0] if offers else None
            if not isinstance(offers, dict):
                continue
            price = _to_float(offers.get("price") or offers.get("lowPrice"))
            if price and price > 0:
                return price, None
    return None, None


def _atb_page_old_price(text: str) -> Optional[float]:
    """╨б╤В╨░╤А╨░ (╨┐╨╡╤А╨╡╨║╤А╨╡╤Б╨╗╨╡╨╜╨░) ╤Ж╤Ц╨╜╨░ ╨╖ ╨▒╨╗╨╛╨║╤Г product-price__bottom."""
    match = re.search(
        r"product-price__bottom[^>]*>.*?<span>\s*(\d+)\s*\.\s*"
        r"<span[^>]*>\s*(\d+)\s*</span>",
        text,
        re.S | re.I,
    )
    if match:
        return _to_float(f"{match.group(1)}.{match.group(2)}")
    return None


def _atb_site_expiry_ts() -> float:
    """╨Я╨╛╨╖╨╜╨░╤З╨║╨░ ╤З╨░╤Б╤Г ╨║╤Ц╨╜╤Ж╤П ╨┐╨╛╤В╨╛╤З╨╜╨╕╤Е ╨┤╤Ц╨▒ ╨╖╨░ ╨Ъ╨╕╤Ф╨▓╨╛╨╝ (Europe/Kyiv)."""
    now = datetime.now(timezone.utc)
    local = now
    if ZoneInfo is not None:
        try:
            local = now.astimezone(ZoneInfo("Europe/Kyiv"))
        except Exception:
            local = now
    end_local = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return end_local.timestamp()


def _atb_site_cache_key(url: str, store_id: Optional[str]) -> tuple[str, str]:
    return url, str(store_id or "").strip()


def _atb_site_cached(
    url: str, store_id: Optional[str]
) -> tuple[bool, Optional[float], Optional[float]]:
    now = time.time()
    key = _atb_site_cache_key(url, store_id)
    with _ATB_SITE_CACHE_LOCK:
        hit = _ATB_SITE_CACHE.get(key)
        if hit and now < hit[0]:
            return True, hit[1], hit[2]
        if hit:
            _ATB_SITE_CACHE.pop(key, None)
    return False, None, None


def _atb_site_store(
    url: str, store_id: Optional[str], price: float, old: Optional[float]
) -> None:
    key = _atb_site_cache_key(url, store_id)
    with _ATB_SITE_CACHE_LOCK:
        _ATB_SITE_CACHE[key] = (_atb_site_expiry_ts(), float(price), old)


def _atb_site_trip_breaker() -> None:
    global _ATB_SITE_BLOCKED_UNTIL
    with _ATB_SITE_BLOCK_LOCK:
        _ATB_SITE_BLOCKED_UNTIL = time.time() + ATB_SITE_BLOCK_SECONDS


def _atb_site_blocked() -> bool:
    return time.time() < _ATB_SITE_BLOCKED_UNTIL


def _atb_site_fetch_price(
    url: str, store_id: Optional[str] = None
) -> tuple[Optional[float], Optional[float]]:
    """╨ж╤Ц╨╜╨░ ╨╖╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╤В╨╛╨▓╨░╤А╤Г ╨Р╨в╨С ╨┤╨╗╤П ╨║╨╛╨╜╨║╤А╨╡╤В╨╜╨╛╨│╨╛ ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г.

    ╨б╨░╨╣╤В ╨▓╨╕╨╖╨╜╨░╤З╨░╤Ф ╨╝╨░╨│╨░╨╖╨╕╨╜ ╨╖╨░ cookie nstore_id тАФ ╨▒╨╡╨╖ ╨╜╨╡╤Ч ╨▓╤Ц╨┤╨┤╨░╤Ф ╤Ж╤Ц╨╜╤Г
    ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г ╨╖╨░ ╨╖╨░╨╝╨╛╨▓╤З╤Г╨▓╨░╨╜╨╜╤П╨╝, ╤П╨║╨░ ╨╝╨╛╨╢╨╡ ╨▓╤Ц╨┤╤А╤Ц╨╖╨╜╤П╤В╨╕╤Б╤П ╨▓╤Ц╨┤ ╨╜╨░╨╣╨▒╨╗╨╕╨╢╤З╨╛╨│╨╛.
    """
    if not url or _atb_site_blocked():
        return None, None
    shop_id = str(store_id or "").strip()
    # Cookie ╤Б╤В╨░╨▓╨╕╨╝╨╛ ╨╗╨╕╤И╨╡ ╨┤╨╗╤П ╤З╨╕╤Б╨╗╨╛╨▓╨╛╨│╨╛ id, ╤Й╨╛╨▒ ╨╜╨╡ ╨┐╨╡╤А╨╡╨┤╨░╨▓╨░╤В╨╕ ╤Б╨╝╤Ц╤В╤В╤П.
    cookies = {"nstore_id": shop_id} if shop_id.isdigit() else None
    try:
        with _session().get(
            url,
            headers={
                **HEADERS,
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
                ),
            },
            cookies=cookies,
            timeout=(ATB_SITE_CONNECT_TIMEOUT, ATB_SITE_READ_TIMEOUT),
            stream=True,
        ) as resp:
            if resp.status_code in (403, 429, 502, 503, 504):
                _atb_site_trip_breaker()
                return None, None
            if resp.status_code != 200:
                return None, None
            buf = b""
            for chunk in resp.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                buf += chunk
                text = buf.decode("utf-8", "ignore")
                price, _ = _jsonld_atb_price(text)
                if price is not None:
                    # JSON-LD ╨┐╤А╨╕╤Е╨╛╨┤╨╕╤В╤М ╤Г ╨┐╨╡╤А╤И╨╕╤Е ~7 ╨Ъ╨С. ╨С╨╗╨╛╨║ ╤Б╤В╨░╤А╨╛╤Ч ╤Ж╤Ц╨╜╨╕ ╨╗╨╡╨╢╨╕╤В╤М
                    # ~470 ╨Ъ╨С ╨╜╨╕╨╢╤З╨╡, ╤В╨╛╨╢ ╤Б╤В╨░╤А╤Г ╤Ж╤Ц╨╜╤Г ╨▒╨╡╤А╨╡╨╝╨╛ ╨╖ API (╨▓╨╛╨╜╨░ ╤В╨╡╨╢
                    # ╨┐╤А╨╕╨▓'╤П╨╖╨░╨╜╨░ ╨┤╨╛ ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г); ╤В╤Г╤В ╨╗╨╕╤И╨╡ ╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛, ╤П╨║╤Й╨╛ ╤А╨░╨┐╤В╨╛╨╝ ╤Ф.
                    return price, _atb_page_old_price(text)
                if len(buf) >= ATB_SITE_MAX_BYTES:
                    break
    except requests.RequestException:
        _atb_site_trip_breaker()
    return None, None


def _enrich_atb_from_site(product: Product, store_id: Optional[str]) -> None:
    """╨Я╤Ц╨┤╨╝╤Ц╨╜╤П╤Ф ╤Ж╤Ц╨╜╤Г ╨Р╨в╨С ╨╜╨░ ╤Ж╤Ц╨╜╤Г ╨╖╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╤В╨╛╨▓╨░╤А╤Г; ╤Ц╨╜╨░╨║╤И╨╡ ╤Б╤В╨░╨▓╨╕╤В╤М ╨╜╨╛╤В╨░╤В╨║╤Г."""
    cached, price, old = _atb_site_cached(product.url, store_id)
    if not cached:
        price, old = _atb_site_fetch_price(product.url, store_id)
        if price is not None:
            _atb_site_store(product.url, store_id, price, old)
    if price is not None and price > 0:
        new_price = float(price)
        new_old = old if (old is not None and old > new_price) else product.old_price
        if new_old is not None and new_old <= new_price:
            new_old = None
        product.price = new_price
        product.old_price = new_old
        product.on_sale = bool(new_old)
        product.price_note = ""
    else:
        # ╨б╨░╨╣╤В ╨╜╨╡╨┤╨╛╤Б╤В╤Г╨┐╨╜╨╕╨╣/╨╖╨░╨▒╨╗╨╛╨║╨╛╨▓╨░╨╜╨╕╨╣ тАФ ╨╗╨╕╤И╨░╤Ф╨╝╨╛ ╤Ж╤Ц╨╜╤Г ╨╖ API. ╨Э╨╛╤В╨░╤В╨║╤Г ╨┐╨╛╨║╨░╨╖╤Г╤Ф╨╝╨╛
        # ╨╗╨╕╤И╨╡ ╨┤╨╗╤П ╨░╨║╤Ж╤Ц╨╣╨╜╨╕╤Е ╤В╨╛╨▓╨░╤А╤Ц╨▓: ╨┤╨╗╤П ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╨▒╨╡╨╖ ╨╖╨╜╨╕╨╢╨║╨╕ ╨▓╨╛╨╜╨░ ╨╜╨╡ ╨┐╨╛╤В╤А╤Ц╨▒╨╜╨░.
        has_discount = bool(product.old_price and product.old_price > product.price)
        product.price_note = ATB_SITE_FALLBACK_NOTE if has_discount else ""


def _enrich_atb_products(products: list[Product], store_id: Optional[str]) -> None:
    """╨г╤В╨╛╤З╨╜╤О╤Ф╨╝╨╛ ╤Ж╤Ц╨╜╨╕ ╨╖ ╤Б╨░╨╣╤В╤Г, ╨░╨╗╨╡ ╨╜╨╡ ╤З╨╡╨║╨░╤Ф╨╝╨╛ ╨╜╨░ ╤Б╨╛╤В╨╜╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨╛╨║ ╤В╨╛╨▓╨░╤А╤Ц╨▓.

    ╨а╨╡╨╖╨╡╤А╨▓╨╜╨╕╨╣ ╤И╨╗╤П╤Е (API Multisearch) ╨┐╨╛╨▓╨╡╤А╤В╨░╤Ф ╤Ж╤Ц╨╜╨╕ ╨▓╨╢╨╡ ╨┤╨╗╤П ╨╛╨▒╤А╨░╨╜╨╛╨│╨╛ ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г,
    ╤В╨╛╨╢ ╨┤╨╗╤П ╤А╨╡╤И╤В╨╕ ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╨╗╨╕╤И╨░╤Ф╨╝╨╛ ╤Ж╤Ц╨╜╤Г ╨╖ API ╨╣ ╨╗╨╕╤И╨╡ ╨┐╨╛╨╖╨╜╨░╤З╨░╤Ф╨╝╨╛ ╨╝╨╛╨╢╨╗╨╕╨▓╤Г ╤А╤Ц╨╖╨╜╨╕╤Ж╤О.
    """
    if not products:
        return

    def mark_note(items: list[Product]) -> None:
        for product in items:
            if product.price_note:
                continue
            has_discount = bool(product.old_price and product.old_price > product.price)
            product.price_note = ATB_SITE_FALLBACK_NOTE if has_discount else ""

    if _atb_site_blocked():
        mark_note(products)
        return

    subset = products[:ATB_ENRICH_LIMIT]
    rest = products[ATB_ENRICH_LIMIT:]
    workers = max(1, min(ATB_SITE_WORKERS, len(subset)))
    executor = ThreadPoolExecutor(max_workers=workers)
    futures = {
        executor.submit(_enrich_atb_from_site, product, store_id): product
        for product in subset
    }
    pending = set(futures)
    deadline = time.monotonic() + ATB_ENRICH_BUDGET
    try:
        while pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            done, pending = wait(pending, timeout=remaining)
            for future in done:
                try:
                    future.result()
                except Exception:  # noqa: BLE001 тАФ ╤В╨╛╨▓╨░╤А ╨╗╨╕╤И╨╕╤В╤М╤Б╤П ╨╖ ╤Ж╤Ц╨╜╨╛╤О API
                    pass
    finally:
        for future in pending:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

    if pending:
        LOG.info(
            f"[search] ╨Р╨в╨С: ╤Г╤В╨╛╤З╨╜╨╡╨╜╨╛ {len(subset) - len(pending)}/"
            f"{len(subset)} ╤Ж╤Ц╨╜ ╨╖╨░ {ATB_ENRICH_BUDGET:.1f}s",
        )
    mark_note([futures[future] for future in pending])
    mark_note(rest)


def _atb_abs_url(href: str) -> str:
    """╨Р╨▒╤Б╨╛╨╗╤О╤В╨╜╨╡ ╨┐╨╛╤Б╨╕╨╗╨░╨╜╨╜╤П ╨╜╨░ ╤В╨╛╨▓╨░╤А ╨Р╨в╨С (╤Г ╤А╨╛╨╖╨╝╤Ц╤В╤Ж╤Ц ╨▓╨╛╨╜╨╛ ╨▓╤Ц╨┤╨╜╨╛╤Б╨╜╨╡)."""
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("http://") or href.startswith("https://"):
        return href
    if not href.startswith("/"):
        href = "/" + href
    return "https://www.atbmarket.com" + href


def _atb_card_image(card) -> str:
    img = card.select_one("img.catalog-item__img")
    if img is not None:
        src = img.get("src") or img.get("data-src") or ""
        if src:
            return src
    source = card.select_one("picture source")
    if source is not None:
        srcset = source.get("srcset") or ""
        if srcset:
            return srcset.split()[0]
    return ""


def _parse_atb_search_page(html: str) -> tuple[list[Product], int]:
    """╨а╨╛╨╖╨▒╨╕╤А╨░╤Ф ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г ╨┐╨╛╤И╤Г╨║╤Г ╨Р╨в╨С ╤Г ╤Б╨┐╨╕╤Б╨╛╨║ ╤В╨╛╨▓╨░╤А╤Ц╨▓.

    ╨Я╨╛╨▓╨╡╤А╤В╨░╤Ф (╤В╨╛╨▓╨░╤А╨╕, ╨║╤Ц╨╗╤М╨║╤Ц╤Б╤В╤М ╨║╨░╤А╤В╨╛╨║ ╤Г ╤А╨╛╨╖╨╝╤Ц╤В╤Ж╤Ц) тАФ ╨║╤Ц╨╗╤М╨║╤Ц╤Б╤В╤М ╨┐╨╛╤В╤А╤Ц╨▒╨╜╨░, ╤Й╨╛╨▒
    ╨╖╤А╨╛╨╖╤Г╨╝╤Ц╤В╨╕, ╤З╨╕ ╤Б╤В╨╛╤А╤Ц╨╜╨║╨░ ╨▒╤Г╨╗╨░ ╨╛╤Б╤В╨░╨╜╨╜╤М╨╛╤О.
    """
    soup = BeautifulSoup(html or "", "html.parser")
    cards = soup.select("article.catalog-item")
    products: list[Product] = []
    for card in cards:
        title = card.select_one(".catalog-item__title a")
        if title is None:
            continue
        name = title.get_text(" ", strip=True)
        url = _atb_abs_url(title.get("href") or "")
        if not name or not url:
            continue

        # ╨г ╨║╨░╤А╤В╤Ж╤Ц ╨╝╨╛╨╢╨╡ ╨▒╤Г╤В╨╕ ╨┤╨▓╨░ ╨▒╨╗╨╛╨║╨╕ ╤Ж╤Ц╨╜╨╕: ╤Ж╤Ц╨╜╨░ ╨╖╨░ ╨║╨│ ╤В╨░ ╤Ж╤Ц╨╜╨░ ╨╖╨░ ╤И╤В╤Г╨║╤Г.
        # ╨Я╨╛╨║╨░╨╖╤Г╤Ф╤В╤М╤Б╤П ╨╗╨╕╤И╨╡ ╨╛╨┤╨╕╨╜ (╨▒╨╡╨╖ ╨░╤В╤А╨╕╨▒╤Г╤В╨░ hidden) тАФ ╨╣╨╛╨│╨╛ ╨╣ ╨▒╨╡╤А╨╡╨╝╨╛.
        price_block = None
        for candidate in card.select(".catalog-item__product-price"):
            if not candidate.has_attr("hidden"):
                price_block = candidate
                break
        if price_block is None:
            continue

        top = price_block.select_one("data.product-price__top")
        price = _to_float(top.get("value")) if top is not None else None
        if price is None or price <= 0:
            continue
        bottom = price_block.select_one("data.product-price__bottom")
        old_price = _to_float(bottom.get("value")) if bottom is not None else None

        unit_el = price_block.select_one(".product-price__unit")
        unit_text = unit_el.get_text(strip=True) if unit_el is not None else ""
        price_unit = "╨║╨│" if unit_text == "/╨║╨│" else "╤И╤В"
        # ╨Ф╨╗╤П ╨▓╨░╨│╨╛╨▓╨╕╤Е (╤Ж╤Ц╨╜╨░ ╨╖╨░ ╨║╨│) ╨▓╨░╨│╤Г ╨╖ ╨╜╨░╨╖╨▓╨╕ ╨╜╨╡ ╨▓╨╕╨│╨░╨┤╤Г╤Ф╨╝╨╛.
        weight = "" if price_unit == "╨║╨│" else extract_weight(name)

        product = make_product(
            "╨Р╨в╨С",
            name,
            price,
            url,
            weight,
            old_price,
            price_unit=price_unit,
            explicit_weighted=(price_unit == "╨║╨│"),
            image=_atb_card_image(card),
            on_sale=old_price is not None,
        )
        if product:
            products.append(product)
    return products, len(cards)


def _atb_search_fetch_page(
    query: str, page: int, store_id: Optional[str]
) -> tuple[list[Product], int]:
    params = {"query": query}
    if page > 1:
        params["page"] = str(page)
    shop_id = str(store_id or "").strip()
    # ╨ж╤Ц╨╜╨░ ╨╜╨░ ╤Б╤В╨╛╤А╤Ц╨╜╤Ж╤Ц ╨┐╨╛╤И╤Г╨║╤Г ╨╖╨░╨╗╨╡╨╢╨╕╤В╤М ╨▓╤Ц╨┤ ╨╛╨▒╤А╨░╨╜╨╛╨│╨╛ ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г (cookie).
    cookies = {"nstore_id": shop_id} if shop_id.isdigit() else None
    resp = get(
        ATB_SEARCH_URL,
        params=params,
        headers={
            **HEADERS,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            ),
        },
        cookies=cookies,
        timeout=ATB_PAGE_TIMEOUT,
    )
    return _parse_atb_search_page(resp.text)


class _AtbIncomplete(Exception):
    """╨Я╨╛╤И╤Г╨║ ╨Р╨в╨С ╨╜╨╡ ╨╖╨░╨▓╨╡╤А╤И╨╕╨▓╤Б╤П, ╨░╨╗╨╡ ╤З╨░╤Б╤В╨╕╨╜╤Г ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╤Г╨╢╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╖╤Ц╨▒╤А╨░╤В╨╕."""

    def __init__(self, products: list[Product], reason: str):
        super().__init__(reason)
        self.products = products


def _search_atb_site(
    query: str, limit: int, store_id: Optional[str]
) -> list[Product]:
    """╨Я╨╛╨▓╨╜╨╕╨╣ ╨┐╨╛╤И╤Г╨║ ╨Р╨в╨С ╤З╨╡╤А╨╡╨╖ ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г /sch (╤Г╤Б╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕, ╨┐╨░╤А╨░╨╗╨╡╨╗╤М╨╜╨╛).

    ╨п╨║╤Й╨╛ ╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╖╨░╨▓╨░╨╜╤В╨░╨╢╨╕╤В╨╕ ╤П╨║╤Г╤Б╤М ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г ╨┤╨╛ ╨║╤Ц╨╜╤Ж╤П ╨║╨░╤В╨░╨╗╨╛╨│╤Г, ╨║╨╕╨┤╨░╤Ф
    ``_AtbIncomplete`` ╤Ц╨╖ ╤Г╨╢╨╡ ╨╖╤Ц╨▒╤А╨░╨╜╨╕╨╝╨╕ ╤В╨╛╨▓╨░╤А╨░╨╝╨╕: ╨▓╨╕╨║╨╗╨╕╨║ ╨┐╨╡╤А╨╡╨╣╨┤╨╡ ╨╜╨░ ╤А╨╡╨╖╨╡╤А╨▓╨╜╨╕╨╣
    API ╨╣ ╨╛╨▒'╤Ф╨┤╨╜╨░╤Ф ╤А╨╡╨╖╤Г╨╗╤М╤В╨░╤В╨╕, ╤Й╨╛╨▒ ╨╜╨╡ ╨▓╤Ц╨┤╨┤╨░╨▓╨░╤В╨╕ ╨╜╨╡╨┐╨╛╨▓╨╜╨╕╨╣ ╤Б╨┐╨╕╤Б╨╛╨║ ╤П╨║ ╨┐╨╛╨▓╨╜╨╕╨╣.
    """
    if limit <= 0:
        return []
    page_size = ATB_SEARCH_PAGE_SIZE
    # +3 ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╨╖╨░╨┐╨░╤Б╤Г: ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╨▒╤Г╨▓╨░╤О╤В╤М ╨║╨╛╤А╨╛╤В╤И╨╕╨╝╨╕ ╨╖╨░ 34, ╤В╨╛╨╢ ╤А╤Ц╨▓╨╜╨╛
    # limit/34 ╨╝╨╛╨╢╨╡ ╨╜╨╡ ╨▓╨╕╤Б╤В╨░╤З╨╕╤В╨╕, ╤Й╨╛╨▒ ╨┤╨╛╨▒╤А╨░╤В╨╕ limit ╤В╨╛╨▓╨░╤А╤Ц╨▓.
    max_pages = max(1, math.ceil(limit / page_size) + 3)
    products: list[Product] = []
    seen_urls: set[str] = set()

    def collect(batch: tuple[list[Product], int]) -> int:
        batch_products, card_count = batch
        for product in batch_products:
            if len(products) >= limit:
                break
            key = product.url or f"{product.name}|{product.weight}"
            if key in seen_urls:
                continue
            seen_urls.add(key)
            products.append(product)
        return card_count

    failed_pages: set[int] = set()
    end_page: Optional[int] = None
    page = 1
    while page <= max_pages and len(products) < limit:
        batch_end = min(page + ATB_SEARCH_BATCH, max_pages + 1)
        pages = list(range(page, batch_end))
        results: dict[int, tuple[list[Product], int]] = {}
        with ThreadPoolExecutor(
            max_workers=min(ATB_SEARCH_WORKERS, len(pages))
        ) as executor:
            futures = {
                executor.submit(_atb_search_fetch_page, query, p, store_id): p
                for p in pages
            }
            for future in as_completed(futures):
                p = futures[future]
                try:
                    results[p] = future.result()
                except Exception:  # noqa: BLE001 тАФ ╤Б╤В╨╛╤А╤Ц╨╜╨║╤Г ╨┐╨╛╨▓╤В╨╛╤А╨╕╨╝╨╛ ╨╜╨╕╨╢╤З╨╡
                    failed_pages.add(p)

        # ╨Ю╤Б╤В╨░╨╜╨╜╤П ╤Б╤В╨╛╤А╤Ц╨╜╨║╨░ ╨Р╨в╨С ╨╜╨╡ ╨╖╨░╨▓╨╢╨┤╨╕ ╨║╨╛╤А╨╛╤В╤И╨░ ╨╖╨░ 34: ╨▒╤Г╨▓╨░╤Ф 34, 31 ╤Ц ╤Й╨╡ 5
        # ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╨╜╨░ ╨╜╨░╤Б╤В╤Г╨┐╨╜╤Ц╨╣. ╨в╨╛╨╝╤Г ╨║╤Ц╨╜╨╡╤Ж╤М тАФ ╤Ж╨╡ ╤Б╨░╨╝╨╡ ╨┐╨╛╤А╨╛╨╢╨╜╤П ╤Б╤В╨╛╤А╤Ц╨╜╨║╨░, ╨░ ╨╜╨╡
        # ┬л╨╝╨╡╨╜╤И╨╡ ╨╖╨░ ╤А╨╛╨╖╨╝╤Ц╤А┬╗. ╨Ч╨░╨╣╨▓╨╕╨╣ ╨┐╨╛╤А╨╛╨╢╨╜╤Ц╨╣ ╨╖╨░╨┐╨╕╤В ╨┤╨╡╤И╨╡╨▓╤И╨╕╨╣ ╨╖╨░ ╨▓╤В╤А╨░╤З╨╡╨╜╤Ц ╤В╨╛╨▓╨░╤А╨╕.
        for p in pages:
            result = results.get(p)
            if result is None:
                continue
            if collect(result) <= 0:
                end_page = p
                break
            if len(products) >= limit:
                break
        if end_page is not None or len(products) >= limit:
            break
        page = batch_end

    # ╨Я╨╛╨╝╨╕╨╗╨║╨╕ ╤Б╤В╨╛╤А╤Ц╨╜╨╛╨║ ╨┐╤Ц╤Б╨╗╤П ╤А╨╡╨░╨╗╤М╨╜╨╛╨│╨╛ ╨║╤Ц╨╜╤Ж╤П ╨║╨░╤В╨░╨╗╨╛╨│╤Г ╨╜╤Ц╤З╨╛╨│╨╛ ╨╜╨╡ ╨│╤Г╨▒╨╗╤П╤В╤М.
    relevant_failures = {
        p for p in failed_pages if end_page is None or p < end_page
    }
    # ╨Я╨╛╨▓╤В╨╛╤А╤О╤Ф╨╝╨╛ ╨╜╨╡╨┤╨╛╤Б╤В╤Г╨┐╨╜╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╨║╤Ц╨╗╤М╨║╨░ ╤А╨░╨╖╤Ц╨▓ тАФ ╨▒╨╡╨╖ ╨╛╨▒╤А╤Ц╨╖╨░╨╜╨╜╤П ╨╖╨░ ╤З╨░╤Б╨╛╨╝.
    attempt = 0
    while relevant_failures and attempt < ATB_PAGE_RETRIES and len(products) < limit:
        attempt += 1
        retry_pages = sorted(relevant_failures)
        with ThreadPoolExecutor(
            max_workers=min(ATB_SEARCH_WORKERS, len(retry_pages))
        ) as executor:
            futures = {
                executor.submit(_atb_search_fetch_page, query, p, store_id): p
                for p in retry_pages
            }
            for future in as_completed(futures):
                p = futures[future]
                try:
                    result = future.result()
                except Exception:  # noqa: BLE001 тАФ ╤Б╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛ ╤Й╨╡
                    continue
                # ╨б╤В╨╛╤А╤Ц╨╜╨║╨░ ╨▓╤Ц╨┤╨┐╨╛╨▓╤Ц╨╗╨░ (╨╜╨░╨▓╤Ц╤В╤М ╨┐╨╛╤А╨╛╨╢╨╜╤П тАФ ╤Ж╨╡ ╨▓╨╢╨╡ ╨║╤Ц╨╜╨╡╤Ж╤М ╨║╨░╤В╨░╨╗╨╛╨│╤Г).
                collect(result)
                relevant_failures.discard(p)
        if len(products) >= limit:
            break

    if relevant_failures and len(products) < limit:
        raise _AtbIncomplete(
            products[:limit],
            "╨Р╨в╨С: ╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╖╨░╨▓╨░╨╜╤В╨░╨╢╨╕╤В╨╕ ╨▓╤Б╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╨┐╨╛╤И╤Г╨║╤Г",
        )
    return products[:limit]


def _merge_atb_products(
    primary: list[Product], secondary: list[Product]
) -> list[Product]:
    """╨Ю╨▒'╤Ф╨┤╨╜╤Г╤Ф ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╛╨▓╨╕╨╣ ╨┐╨╛╤И╤Г╨║ ╤Ц API ╨Р╨в╨С ╨▒╨╡╨╖ ╨┤╤Г╨▒╨╗╤Ц╨▓.

    ╨б╤В╨╛╤А╤Ц╨╜╨║╨░ ╤В╨╛╨▓╨░╤А╤Г ╨╝╨░╤Ф ╤В╨╛╤З╨╜╤Ц╤И╤Г ╤Ж╤Ц╨╜╤Г ╨┤╨╗╤П ╨╛╨▒╤А╨░╨╜╨╛╨│╨╛ ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г, ╤В╨╛╨╝╤Г ╤В╨╛╨▓╨░╤А╨╕ ╨╖
    ``primary`` ╨╝╨░╤О╤В╤М ╨┐╤А╤Ц╨╛╤А╨╕╤В╨╡╤В ╨╜╨░╨┤ ╤В╨╕╨╝╨╕ ╤Б╨░╨╝╨╕╨╝╨╕ ╨┐╨╛╨╖╨╕╤Ж╤Ц╤П╨╝╨╕ ╨╖ ``secondary``.
    """
    merged: list[Product] = []
    seen: set[str] = set()
    for product in [*primary, *secondary]:
        key = product.url or f"{product.name}|{product.weight}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(product)
    return merged


def search_atb(query: str, limit: int, location: dict | None = None) -> list[Product]:
    atb_shop = (location or {}).get("atb") or {}
    store_id = str(atb_shop.get("id") or "").strip() or None
    site_products: list[Product] = []
    site_error: Optional[Exception] = None
    try:
        site_products = _search_atb_site(query, limit, store_id)
    except _AtbIncomplete as exc:
        site_products = exc.products
        site_error = exc
    except Exception as exc:  # noqa: BLE001 тАФ ╤Б╨░╨╣╤В ╨╝╨╛╨╢╨╡ ╨▓╤Ц╨┤╨┐╨╛╨▓╤Ц╤Б╤В╨╕ ╨╜╨╡ ╤В╨░╨║, ╤П╨║ ╨╛╤З╤Ц╨║╤Г╤Ф╨╝╨╛
        site_error = exc
    if site_error is None and site_products:
        return site_products

    # ╨б╨░╨╣╤В ╨╜╨╡ ╨┤╨░╨▓ ╨┐╨╛╨▓╨╜╨╛╨│╨╛ ╤Б╨┐╨╕╤Б╨║╤Г (╨░╨▒╨╛ ╨╜╨╡ ╨┤╨░╨▓ ╨╜╤Ц╤З╨╛╨│╨╛). ╨Ф╨╛╨┤╨░╤Ф╨╝╨╛ ╤А╨╡╨╖╨╡╤А╨▓╨╜╨╕╨╣ API
    # ╨┐╨╛╤И╤Г╨║╤Г ╨╣ ╨╛╨▒'╤Ф╨┤╨╜╤Г╤Ф╨╝╨╛: ╨║╤А╨░╤Й╨╡ ╨▒╤Ц╨╗╤М╤И╨╡ ╤В╨╛╨▓╨░╤А╤Ц╨▓, ╨╜╤Ц╨╢ ╤В╨╕╤Е╨╛ ╨▓╤В╤А╨░╤В╨╕╤В╨╕ ╤З╨░╤Б╤В╨╕╨╜╤Г.
    api_products = _search_atb_api(query, limit, location)
    if site_products:
        merged = _merge_atb_products(site_products, api_products)
    else:
        merged = api_products
    if site_error is None:
        return merged
    if not merged:
        raise site_error
    # ╨з╨░╤Б╤В╨╕╨╜╤Г ╤Б╤В╨╛╤А╤Ц╨╜╨╛╨║ ╤В╨░╨║ ╤Ц ╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨┤╤Ц╤Б╤В╨░╤В╨╕: ╨▓╤Ц╨┤╨┤╨░╤Ф╨╝╨╛ ╨▓╤Б╨╡ ╨╖╤Ц╨▒╤А╨░╨╜╨╡ ╨╣ ╤З╨╡╤Б╨╜╨╛
    # ╨┐╨╛╨┐╨╡╤А╨╡╨┤╨╢╨░╤Ф╨╝╨╛, ╤Й╨╛ ╤Б╨┐╨╕╤Б╨╛╨║ ╨╜╨╡╨┐╨╛╨▓╨╜╨╕╨╣.
    raise StorePartialError(
        merged, "╤З╨░╤Б╤В╨╕╨╜╤Г ╤В╨╛╨▓╨░╤А╤Ц╨▓ ╨╜╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╖╨░╨▓╨░╨╜╤В╨░╨╢╨╕╤В╨╕"
    )


def _search_atb_api(
    query: str,
    limit: int,
    location: dict | None = None,
    *,
    timeout: tuple[float, float] = TIMEOUT,
) -> list[Product]:
    atb_shop = (location or {}).get("atb") or {}
    params = {
        "id": ATB_MS_ID,
        "key": ATB_MS_KEY,
        "lang": "uk",
        # ╨Ъ╨╛╨╢╨╡╨╜ ╨╝╨░╨│╨░╨╖╨╕╨╜ ╨Р╨в╨С ╨╝╨░╤Ф ╨▓╨╗╨░╤Б╨╜╨╕╨╣ location ╤Г ╨┐╨╛╤И╤Г╨║╤Г тАФ ╤Ж╤Ц╨╜╨╕ ╨▓╤Ц╨┤╤А╤Ц╨╖╨╜╤П╤О╤В╤М╤Б╤П.
        "location": str(atb_shop.get("id") or "1154"),
        "m": str(int(time.time() * 1000)),
        "q": uuid.uuid4().hex[:6],
        "query": query,
        "s": "mini",
        "uid": str(uuid.uuid4()),
    }
    resp = get(
        "https://api.multisearch.io/",
        params=params,
        headers={
            **HEADERS,
            "Accept": "application/json",
            "Origin": "https://www.atbmarket.com",
            "Referer": "https://www.atbmarket.com/",
        },
        timeout=timeout,
    )
    results = resp.json().get("results")
    if not isinstance(results, dict):
        return []

    products: list[Product] = []
    for group in results.get("item_groups") or []:
        if not isinstance(group, dict):
            continue
        for item in _flatten_atb_items(group.get("items", [])):
            if item.get("is_presence") is False:
                continue
            params_data = item.get("params_data")
            if not isinstance(params_data, dict):
                params_data = {}
            raw_weighted = params_data.get("╨Т╨░╨│╨╛╨▓╨╕╨╣") or params_data.get("╨Т╨╡╤Б╨╛╨▓╨╛╨╣")
            explicit_weighted: Optional[bool] = None
            if isinstance(raw_weighted, str):
                explicit_weighted = raw_weighted.strip().lower() in ("╤В╨░╨║", "yes", "true", "1")

            product = make_product(
                "╨Р╨в╨С",
                item.get("name", ""),
                item.get("price"),
                (item.get("url") or "").split("?")[0],
                item.get("name", ""),
                item.get("oldprice"),
                price_unit="╨║╨│" if explicit_weighted else "╤И╤В",
                explicit_weighted=explicit_weighted,
                image=item.get("picture") or "",
                on_sale=bool(item.get("oldprice")),
            )
            if product:
                products.append(product)
            if len(products) >= limit:
                break
        if len(products) >= limit:
            break
    # ╨Я╨╡╤А╨▓╨╕╨╜╨╜╨╡ ╨┤╨╢╨╡╤А╨╡╨╗╨╛ ╨┤╨╗╤П ╨Р╨в╨С тАФ ╤Ж╤Ц╨╜╨░ ╨╖╤Ц ╤Б╤В╨╛╤А╤Ц╨╜╨║╨╕ ╤В╨╛╨▓╨░╤А╤Г ╨┤╨╗╤П ╤В╨╛╨│╨╛ ╨╢ ╨╝╨░╨│╨░╨╖╨╕╨╜╤Г,
    # ╤Й╨╛ ╨╣ ╤Г API. ╨а╨╡╨╖╨╡╤А╨▓ тАФ ╤Ж╤Ц╨╜╨░ ╨╖ API (╨╖ ╨╜╨╛╤В╨░╤В╨║╨╛╤О ╨╗╨╕╤И╨╡ ╨┤╨╗╤П ╨░╨║╤Ж╤Ц╨╣╨╜╨╕╤Е ╤В╨╛╨▓╨░╤А╤Ц╨▓).
    atb_store_id = str(atb_shop.get("id") or "").strip() or None
    _enrich_atb_products(products, atb_store_id)
    return products
