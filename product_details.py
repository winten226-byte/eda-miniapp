# -*- coding: utf-8 -*-
"""Детальна інформація про товар зі сторінки магазину.

Mini App відкриває картку товару в модальному вікні й дозавантажує опис,
склад і характеристики зі сторінки магазину. Щоб не робити зайвих запитів і
не навантажувати чужі сайти, відповіді кешуються в памʼяті, а розмір HTML
обмежений. Запити дозволені лише до відомих доменів магазинів (захист від
SSRF).
"""
from __future__ import annotations

import json
import re
import threading
import time
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from logging_config import get_logger

LOG = get_logger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

CACHE_TTL = 6 * 3600  # секунд
CACHE_MAX = 400
MAX_BYTES = 800_000
TIMEOUT = (6, 12)

ALLOWED_HOSTS = {
    "silpo.ua": "silpo",
    "www.silpo.ua": "silpo",
    "atbmarket.com": "atb",
    "www.atbmarket.com": "atb",
    "varus.ua": "varus",
    "www.varus.ua": "varus",
    "novus.ua": "novus",
    "www.novus.ua": "novus",
    "thrash.ua": "thrash",
    "www.thrash.ua": "thrash",
    "velmart.ua": "velmart",
    "www.velmart.ua": "velmart",
}

_LOCAL = threading.local()
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()
_HOST_SEMAPHORES: dict[str, threading.BoundedSemaphore] = {}
_HOST_LOCK = threading.Lock()


def _host_semaphore(url: str) -> threading.BoundedSemaphore:
    host = (urlparse(url).hostname or "").lower() or "unknown"
    with _HOST_LOCK:
        sem = _HOST_SEMAPHORES.get(host)
        if sem is None:
            sem = threading.BoundedSemaphore(2)
            _HOST_SEMAPHORES[host] = sem
        return sem


def _session() -> requests.Session:
    session = getattr(_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update(HEADERS)
        _LOCAL.session = session
    return session


def _clean(text: object) -> str:
    """Стиснути пробіли та прибрати невидимі символи."""
    value = re.sub(r"\s+", " ", str(text or ""))
    return value.strip(" \t\r\n\u00a0")


def _normalize_url(raw_url: str) -> str:
    url = str(raw_url or "").strip()
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return ""
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_HOSTS:
        return ""
    # Завжди https і без фрагмента — так ключ кеша стабільний.
    return parsed._replace(scheme="https", fragment="").geturl()


def _store_for(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return ALLOWED_HOSTS.get(host, "")


def _cache_get(url: str) -> dict | None:
    now = time.time()
    with _CACHE_LOCK:
        hit = _CACHE.get(url)
        if not hit:
            return None
        if now - hit[0] > CACHE_TTL:
            _CACHE.pop(url, None)
            return None
        return hit[1]


def _cache_set(url: str, payload: dict) -> None:
    with _CACHE_LOCK:
        if len(_CACHE) >= CACHE_MAX:
            # Найпростіше витіснення: прибираємо найстаріший запис.
            oldest = min(_CACHE.items(), key=lambda item: item[1][0], default=None)
            if oldest:
                _CACHE.pop(oldest[0], None)
        _CACHE[url] = (time.time(), payload)


def _fetch(url: str) -> str | None:
    owner = _store_for(url)
    if not owner:
        return None
    sem = _host_semaphore(url)
    acquired = sem.acquire(timeout=TIMEOUT[1])
    if not acquired:
        return None
    try:
        with _session().get(
            url, timeout=TIMEOUT, stream=True, allow_redirects=True
        ) as response:
            if response.status_code != 200:
                return None
            # Після редіректу перевіряємо, що не вийшли за межі магазину.
            if not _store_for(str(response.url or "")):
                return None
            content_type = str(response.headers.get("Content-Type") or "").lower()
            if content_type and not (
                content_type.startswith("text/html")
                or content_type.startswith("application/xhtml+xml")
            ):
                return None
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_content(16384):
                if not chunk:
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total >= MAX_BYTES:
                    break
            raw = b"".join(chunks)
            # Спочатку пробуємо UTF-8 (більшість українських магазинів).
            # Якщо не виходить — беремо кодування із заголовка або вгадуємо.
            candidates = ["utf-8", response.encoding]
            try:
                import chardet

                candidates.append(chardet.detect(raw).get("encoding"))
            except Exception:  # noqa: BLE001 — chardet необовʼязковий
                pass
            for encoding in candidates:
                if not encoding:
                    continue
                try:
                    return raw.decode(encoding)
                except (LookupError, UnicodeDecodeError):
                    continue
            return raw.decode("utf-8", "replace")
    except requests.RequestException as exc:
        LOG.warning(f"[details] Не вдалося завантажити {url}: {exc}")
        return None
    finally:
        sem.release()


def _json_ld_product(soup: BeautifulSoup) -> dict:
    for tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
        text = tag.string or tag.get_text() or ""
        if not text.strip():
            continue
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if not isinstance(item, dict):
                continue
            if item.get("@type") == "Product":
                return item
            graph = item.get("@graph")
            if isinstance(graph, list):
                for node in graph:
                    if isinstance(node, dict) and node.get("@type") == "Product":
                        return node
    return {}


def _json_ld_description(soup: BeautifulSoup) -> str:
    product = _json_ld_product(soup)
    text = _clean(product.get("description") or "")
    # У АТБ та інших магазинах JSON-LD часто містить SEO-текст із «➤».
    text = text.lstrip("➤► ").strip()
    if len(text) < 20 or "➤" in text:
        return ""
    return text


def _json_ld_image(soup: BeautifulSoup) -> str:
    product = _json_ld_product(soup)
    image = product.get("image")
    if isinstance(image, list) and image:
        image = image[0]
    if isinstance(image, dict):
        image = image.get("url")
    value = str(image or "").strip()
    if value.startswith("http://") or value.startswith("https://"):
        return value
    return ""


def _og_image(soup: BeautifulSoup) -> str:
    for key in ("og:image", "twitter:image"):
        tag = soup.find("meta", attrs={"property": key}) or soup.find(
            "meta", attrs={"name": key}
        )
        if tag and tag.get("content"):
            value = str(tag.get("content")).strip()
            if value.startswith("http://") or value.startswith("https://"):
                return value
    return _json_ld_image(soup)


def _parse_atb(soup: BeautifulSoup) -> tuple[str, str, list[dict]]:
    description = ""
    desc_node = soup.select_one(".product-characteristics__desc")
    if desc_node:
        paragraph = desc_node.find("p")
        description = _clean(
            paragraph.get_text(" ", strip=True)
            if paragraph
            else desc_node.get_text(" ", strip=True)
        )

    ingredients = ""
    composition = soup.select_one(".product-characteristics__composition")
    if composition:
        ingredients = _clean(composition.get_text(" ", strip=True))

    characteristics: list[dict] = []
    seen: set[str] = set()
    for item in soup.select(".product-characteristics__item"):
        name_el = item.select_one(".product-characteristics__name")
        value_el = item.select_one(".product-characteristics__value")
        if not name_el or not value_el:
            continue
        name = _clean(name_el.get_text(" ", strip=True))
        value = _clean(value_el.get_text(" ", strip=True))
        if not name or not value or name.lower() in seen:
            continue
        seen.add(name.lower())
        characteristics.append({"name": name, "value": value})
    return description, ingredients, characteristics


def _parse_varus(soup: BeautifulSoup) -> tuple[str, str, list[dict]]:
    description = ""
    desc_node = soup.select_one(".m-product-description__text")
    if desc_node:
        description = _clean(desc_node.get_text(" ", strip=True))

    ingredients = ""
    characteristics: list[dict] = []
    seen: set[str] = set()
    for row in soup.select(".m-product-characteristics__row"):
        name_el = row.select_one(".m-product-characteristics__name")
        value_el = row.select_one(".m-product-characteristics__value")
        if not name_el or not value_el:
            continue
        name = _clean(name_el.get_text(" ", strip=True))
        value = _clean(value_el.get_text(" ", strip=True))
        if not name or not value:
            continue
        if "склад" in name.lower() and not ingredients:
            ingredients = value
            continue
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        characteristics.append({"name": name, "value": value})
    return description, ingredients, characteristics


def _ingredients_fallback(soup: BeautifulSoup) -> str:
    for selector in (
        '[class*="composition"]',
        '[class*="ingredient"]',
        '[class*="sostav"]',
    ):
        node = soup.select_one(selector)
        if not node:
            continue
        text = _clean(node.get_text(" ", strip=True))
        if 3 <= len(text) <= 1000:
            return text
    return ""


def _characteristics_fallback(soup: BeautifulSoup) -> list[dict]:
    characteristics: list[dict] = []
    seen: set[str] = set()

    def add(name: str, value: str) -> None:
        name = _clean(name)
        value = _clean(value)
        if not name or not value or name.lower() in seen:
            return
        seen.add(name.lower())
        characteristics.append({"name": name, "value": value})

    # Обмежуємо пошук блоками, схожими на характеристики товару, щоб не
    # витягнути випадкову таблицю верстки.
    containers = soup.select(
        ".product-characteristics, .product-properties, .product-features, "
        '[class*="characteristic"], [class*="specification"], '
        '[class*="product-info"], [class*="product_details"], [class*="properties"]'
    )
    for container in containers:
        for row in container.select("tr"):
            cells = row.find_all(["th", "td"])
            if len(cells) >= 2:
                add(
                    cells[0].get_text(" ", strip=True),
                    cells[1].get_text(" ", strip=True),
                )
        for dl in container.find_all("dl"):
            for term in dl.find_all("dt"):
                value = term.find_next_sibling("dd")
                if value:
                    add(
                        term.get_text(" ", strip=True),
                        value.get_text(" ", strip=True),
                    )
        for item in container.select(
            '[class*="characteristics-item"], [class*="characteristic__item"]'
        ):
            name_el = item.select_one('[class*="name"]')
            value_el = item.select_one('[class*="value"]')
            if name_el and value_el:
                add(
                    name_el.get_text(" ", strip=True),
                    value_el.get_text(" ", strip=True),
                )

    return characteristics


def _parse(html: str, store: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    if store == "atb":
        description, ingredients, characteristics = _parse_atb(soup)
    elif store == "varus":
        description, ingredients, characteristics = _parse_varus(soup)
    else:
        description, ingredients, characteristics = "", "", []

    if not description:
        description = _json_ld_description(soup)
    if not ingredients:
        ingredients = _ingredients_fallback(soup)
    if not characteristics:
        characteristics = _characteristics_fallback(soup)

    return {
        "description": description[:4000],
        "ingredients": ingredients[:2000],
        "characteristics": characteristics[:30],
        "image": _og_image(soup),
    }


def get_product_details(raw_url: str) -> dict:
    """Отримати опис/склад/характеристики товару за посиланням магазину.

    Повертає словник з ``ok`` та непорожніми полями. Порожні поля клієнт
    просто не показує.
    """
    url = _normalize_url(raw_url)
    if not url:
        return {"ok": False, "error": "bad_url"}
    store = _store_for(url)
    if not store:
        return {"ok": False, "error": "bad_host"}

    cached = _cache_get(url)
    if cached is not None:
        payload = dict(cached)
        payload["cached"] = True
        return payload

    html = _fetch(url)
    if not html:
        return {"ok": False, "error": "fetch_failed", "url": url}

    details = _parse(html, store)
    details.update({"ok": True, "url": url, "store": store})
    _cache_set(url, details)
    return dict(details)


