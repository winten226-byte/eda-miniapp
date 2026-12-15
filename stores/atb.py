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
    """АТБ іноді повертає товари списками списків (алкоголь, пиво тощо)."""
    if isinstance(raw, dict):
        return [raw]
    if isinstance(raw, (list, tuple)):
        flat: list[dict] = []
        for item in raw:
            flat.extend(_flatten_atb_items(item))
        return flat
    return []


def _jsonld_atb_price(text: str) -> tuple[Optional[float], Optional[float]]:
    """Ціна товару з JSON-LD Product на сторінці АТБ."""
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
    """Стара (перекреслена) ціна з блоку product-price__bottom."""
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
    """Позначка часу кінця поточних діб за Києвом (Europe/Kyiv)."""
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
    """Ціна зі сторінки товару АТБ для конкретного магазину.

    Сайт визначає магазин за cookie nstore_id — без неї віддає ціну
    магазину за замовчуванням, яка може відрізнятися від найближчого.
    """
    if not url or _atb_site_blocked():
        return None, None
    shop_id = str(store_id or "").strip()
    # Cookie ставимо лише для числового id, щоб не передавати сміття.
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
                    # JSON-LD приходить у перших ~7 КБ. Блок старої ціни лежить
                    # ~470 КБ нижче, тож стару ціну беремо з API (вона теж
                    # прив'язана до магазину); тут лише пробуємо, якщо раптом є.
                    return price, _atb_page_old_price(text)
                if len(buf) >= ATB_SITE_MAX_BYTES:
                    break
    except requests.RequestException:
        _atb_site_trip_breaker()
    return None, None


def _enrich_atb_from_site(product: Product, store_id: Optional[str]) -> None:
    """Підміняє ціну АТБ на ціну зі сторінки товару; інакше ставить нотатку."""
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
        # Сайт недоступний/заблокований — лишаємо ціну з API. Нотатку показуємо
        # лише для акційних товарів: для товарів без знижки вона не потрібна.
        has_discount = bool(product.old_price and product.old_price > product.price)
        product.price_note = ATB_SITE_FALLBACK_NOTE if has_discount else ""


def _enrich_atb_products(products: list[Product], store_id: Optional[str]) -> None:
    """Уточнюємо ціни з сайту, але не чекаємо на сотні сторінок товарів.

    Резервний шлях (API Multisearch) повертає ціни вже для обраного магазину,
    тож для решти товарів лишаємо ціну з API й лише позначаємо можливу різницю.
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
                except Exception:  # noqa: BLE001 — товар лишиться з ціною API
                    pass
    finally:
        for future in pending:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

    if pending:
        LOG.info(
            f"[search] АТБ: уточнено {len(subset) - len(pending)}/"
            f"{len(subset)} цін за {ATB_ENRICH_BUDGET:.1f}s",
        )
    mark_note([futures[future] for future in pending])
    mark_note(rest)


def _atb_abs_url(href: str) -> str:
    """Абсолютне посилання на товар АТБ (у розмітці воно відносне)."""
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
    """Розбирає сторінку пошуку АТБ у список товарів.

    Повертає (товари, кількість карток у розмітці) — кількість потрібна, щоб
    зрозуміти, чи сторінка була останньою.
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

        # У картці може бути два блоки ціни: ціна за кг та ціна за штуку.
        # Показується лише один (без атрибута hidden) — його й беремо.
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
        price_unit = "кг" if unit_text == "/кг" else "шт"
        # Для вагових (ціна за кг) вагу з назви не вигадуємо.
        weight = "" if price_unit == "кг" else extract_weight(name)

        product = make_product(
            "АТБ",
            name,
            price,
            url,
            weight,
            old_price,
            price_unit=price_unit,
            explicit_weighted=(price_unit == "кг"),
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
    # Ціна на сторінці пошуку залежить від обраного магазину (cookie).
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
    """Пошук АТБ не завершився, але частину товарів уже вдалося зібрати."""

    def __init__(self, products: list[Product], reason: str):
        super().__init__(reason)
        self.products = products


def _search_atb_site(
    query: str, limit: int, store_id: Optional[str]
) -> list[Product]:
    """Повний пошук АТБ через сторінку /sch (усі сторінки, паралельно).

    Якщо не вдалося завантажити якусь сторінку до кінця каталогу, кидає
    ``_AtbIncomplete`` із уже зібраними товарами: виклик перейде на резервний
    API й об'єднає результати, щоб не віддавати неповний список як повний.
    """
    if limit <= 0:
        return []
    page_size = ATB_SEARCH_PAGE_SIZE
    # +3 сторінки запасу: сторінки бувають коротшими за 34, тож рівно
    # limit/34 може не вистачити, щоб добрати limit товарів.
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
                except Exception:  # noqa: BLE001 — сторінку повторимо нижче
                    failed_pages.add(p)

        # Остання сторінка АТБ не завжди коротша за 34: буває 34, 31 і ще 5
        # товарів на наступній. Тому кінець — це саме порожня сторінка, а не
        # «менше за розмір». Зайвий порожній запит дешевший за втрачені товари.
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

    # Помилки сторінок після реального кінця каталогу нічого не гублять.
    relevant_failures = {
        p for p in failed_pages if end_page is None or p < end_page
    }
    # Повторюємо недоступні сторінки кілька разів — без обрізання за часом.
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
                except Exception:  # noqa: BLE001 — спробуємо ще
                    continue
                # Сторінка відповіла (навіть порожня — це вже кінець каталогу).
                collect(result)
                relevant_failures.discard(p)
        if len(products) >= limit:
            break

    if relevant_failures and len(products) < limit:
        raise _AtbIncomplete(
            products[:limit],
            "АТБ: не вдалося завантажити всі сторінки пошуку",
        )
    return products[:limit]


def _merge_atb_products(
    primary: list[Product], secondary: list[Product]
) -> list[Product]:
    """Об'єднує сторінковий пошук і API АТБ без дублів.

    Сторінка товару має точнішу ціну для обраного магазину, тому товари з
    ``primary`` мають пріоритет над тими самими позиціями з ``secondary``.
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
    except Exception as exc:  # noqa: BLE001 — сайт може відповісти не так, як очікуємо
        site_error = exc
    if site_error is None and site_products:
        return site_products

    # Сайт не дав повного списку (або не дав нічого). Додаємо резервний API
    # пошуку й об'єднуємо: краще більше товарів, ніж тихо втратити частину.
    api_products = _search_atb_api(query, limit, location)
    if site_products:
        merged = _merge_atb_products(site_products, api_products)
    else:
        merged = api_products
    if site_error is None:
        return merged
    if not merged:
        raise site_error
    # Частину сторінок так і не вдалося дістати: віддаємо все зібране й чесно
    # попереджаємо, що список неповний.
    raise StorePartialError(
        merged, "частину товарів не вдалося завантажити"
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
        # Кожен магазин АТБ має власний location у пошуку — ціни відрізняються.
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
            raw_weighted = params_data.get("Ваговий") or params_data.get("Весовой")
            explicit_weighted: Optional[bool] = None
            if isinstance(raw_weighted, str):
                explicit_weighted = raw_weighted.strip().lower() in ("так", "yes", "true", "1")

            product = make_product(
                "АТБ",
                item.get("name", ""),
                item.get("price"),
                (item.get("url") or "").split("?")[0],
                item.get("name", ""),
                item.get("oldprice"),
                price_unit="кг" if explicit_weighted else "шт",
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
    # Первинне джерело для АТБ — ціна зі сторінки товару для того ж магазину,
    # що й у API. Резерв — ціна з API (з нотаткою лише для акційних товарів).
    atb_store_id = str(atb_shop.get("id") or "").strip() or None
    _enrich_atb_products(products, atb_store_id)
    return products
