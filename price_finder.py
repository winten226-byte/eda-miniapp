# -*- coding: utf-8 -*-
"""
Пошук найвигідніших продуктів в українських супермаркетах.
Магазини: Сільпо, АТБ, Варус, Новус, Траш, Велмарт.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

import requests
from bs4 import BeautifulSoup

from query_normalize import normalize_query, search_variants
from search_cache import get_search_cache

# Мережеві запити мають жорсткі таймаути: (connect, read). Без цього один
# повільний магазин міг тримати відповідь десятки секунд.
TIMEOUT = (4, 10)
# Один спільний семафор обмежує кількість одночасних HTTP-запитів до сайтів.
# Вкладені пули потоків більше не розганяють навантаження безконтрольно.
# Трохи більше слотів, ніж раніше, щоб повний паралельний збір не простоював.
_HTTP_SEMAPHORE = threading.BoundedSemaphore(16)
# Поріг лише для евристики «повторити іншим варіантом запиту», коли не знайдено
# жодного товару. Пошук по мережах не обрізається за часом: кожен магазин
# доводить свій список до кінця, а швидкість дають паралельність і кеш.
SEARCH_BUDGET = 25.0
MAX_STORE_WORKERS = 6
# Результат із помилками мереж кешуємо лише на короткий час, щоб наступний
# запит міг добрати товари, але не смикав сайти на кожне відкриття.
PARTIAL_CACHE_SECONDS = 180.0
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8",
}

_LOCAL = threading.local()
_CACHE: dict[tuple, tuple[str, Any]] = {}
_CACHE_LOCK = threading.Lock()


def _session() -> requests.Session:
    """Одна сесія на потік — повторне використання TCP-з'єднань прискорює пошук."""
    session = getattr(_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        session.headers.update(HEADERS)
        _LOCAL.session = session
    return session


def _kyiv_day() -> str:
    """Поточна доба за Києвом — межа життя всіх кешів."""
    now = datetime.now(timezone.utc)
    if ZoneInfo is not None:
        try:
            return now.astimezone(ZoneInfo("Europe/Kyiv")).date().isoformat()
        except Exception:  # pragma: no cover — Windows без tzdata
            pass
    return now.date().isoformat()


def _cached(key: tuple, producer: Callable[[], Any]) -> Any:
    """Кеш метаданих (відділення, міста, ціни) до київської півночі."""
    day = _kyiv_day()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and hit[0] == day:
            return hit[1]
    value = producer()
    with _CACHE_LOCK:
        _CACHE[key] = (day, value)
    return value


ATB_MS_ID, ATB_MS_KEY = "11280", "8a3d26adf4277edad53bff5b966f445c"
# Варус періодично змінює apiKey у своєму фронтенді; застарілий ключ віддає
# 404 на api.multisearch.io, через що пошук хибно показував «не вдалося
# завантажити список товарів». Працюючий ключ беремо з конфігу сайту й
# кешуємо до кінця доби (див. _varus_multisearch_key).
VARUS_MS_ID = "12138"
VARUS_MS_KEY = "177bd4f7593c0ab03369b1890606a63a"
VARUS_SHOP_ID, VARUS_REGION_ID = 1, 1
# Варус віддає понад 300 ID на широкі запити (сир, молоко), тож на повний
# пошук забираємо всі доступні позиції. Це стеля безпеки, а не ціль: зазвичай
# multisearch вичерпується раніше (сир ~1000, ковбаса ~330).
VARUS_FULL_LIMIT = 2000
# Менші запити (наприклад, інлайн-пошук на 5 товарів) не варто роздувати.
VARUS_FULL_THRESHOLD = 100
# Посторінковий збір ID: API віддає до 50 за раз і знає точну кількість
# збігів (`total`), тож качаємо рівно стільки сторінок, скільки є, паралельно.
# 8 воркерів дають ~2 с на весь список без 429; ретраї з паузою — на випадок
# тимчасового обмеження частоти.
VARUS_ID_PAGE_SIZE = 50
VARUS_ID_WORKERS = 8
VARUS_ID_TIMEOUT = (3, 6)
VARUS_ID_RETRIES = 3
VARUS_CHUNK_SIZE = 100
VARUS_CHUNK_WORKERS = 5
VARUS_CHUNK_RETRIES = 2
# Стеля безпеки проти «нескінченного» каталогу: стільки сирих ID максимум.
VARUS_SCAN_CEILING = 8000
SILPO_BRANCH = "1edb6b53-596c-6d06-b5f0-b5ff7ea46636"
SILPO_BRANCHES_URL = "https://sf-ecom-api.silpo.ua/v1/uk/branches"
SILPO_IMG_BASE = "https://images.silpo.ua/v2/products/300x300/webp/"

# Центр Києва — використовується, якщо користувач не вказав геолокацію.
KYIV_CENTER = (50.4501, 30.5234)

# Ендпоінти, через які сайти віддають список магазинів/найближчий магазин.
ATB_STORES_URL = "https://www.atbmarket.com/site/getstoresgeo"
ATB_HOME_URL = "https://www.atbmarket.com/"

# Повний пошук АТБ: сторінка /sch віддає по 34 товари з уже порахованою
# ціною для обраного магазину (cookie nstore_id) — саме та ціна, що й у
# JSON-LD сторінки товару. Тому не треба добивати ціну окремими запитами.
ATB_SEARCH_URL = "https://www.atbmarket.com/sch"
ATB_SEARCH_PAGE_SIZE = 34
# Сторінки важкі (HTML ~750 КБ), тож 4 паралельні — межа без блокувань сайту;
# усе одно швидше за послідовний обхід.
ATB_SEARCH_WORKERS = 4
ATB_SEARCH_BATCH = 4
# Скільки разів повторюємо сторінку, що не відповіла. Пошук не обрізається за
# часом: або завантажуємо всі сторінки, або чесно попереджаємо, що частину
# не вдалося дістати (і додаємо резервний API), щоб жоден товар не загубився.
ATB_PAGE_RETRIES = 3
ATB_PAGE_TIMEOUT = (3, 6)
# Резервний шлях (API + сторінки товарів) не має «зависати»: уточнюємо ціну
# лише для перших N товарів і з обмеженням часу, решту віддаємо з API.
ATB_ENRICH_LIMIT = 24
ATB_ENRICH_BUDGET = 2.5

# --- Точні ціни АТБ зі сторінок товарів (первинне джерело для АТБ) ---
# Сторінка товару віддає реальну ціну полиці у JSON-LD (лежить у перших ~7 КБ).
# Ціна залежить від магазину: сайт бере його з cookie nstore_id, тому кеш
# прив'язаний до пари (URL, id магазину).
# Кеш живе до кінця поточних діб за Києвом, щоб не смикати сайт повторно.
# Значення: (expires_ts, price, old_price).
_ATB_SITE_CACHE: dict[
    tuple[str, str], tuple[float, Optional[float], Optional[float]]
] = {}
_ATB_SITE_CACHE_LOCK = threading.Lock()
# Запобіжник: якщо сайт почав блокувати (403/429/502/таймаути), не довбаємо
# його певний час і одразу віддаємо резервну ціну з API.
_ATB_SITE_BLOCKED_UNTIL = 0.0
_ATB_SITE_BLOCK_LOCK = threading.Lock()
ATB_SITE_CONNECT_TIMEOUT = 5.0
ATB_SITE_READ_TIMEOUT = 8.0
ATB_SITE_MAX_BYTES = 200_000  # JSON-LD ціна приходить у перших ~7 КБ
ATB_SITE_BLOCK_SECONDS = 600  # 10 хвилин «тиші» після збою
ATB_SITE_WORKERS = 2
ATB_SITE_FALLBACK_NOTE = (
    "Ціна із застосунку АТБ — на полиці може бути вищою (до +10%)"
)
VARUS_SHOPS_URL = (
    "https://varus.ua/api/catalog/vue_storefront_catalog_2/tms_shop/_search"
)
NOVUS_SHOPS_URL = "https://novus.ua/api/popup/shops"
NOVUS_HOME_URL = "https://novus.ua/"


@dataclass
class Product:
    store: str
    name: str
    price: float
    url: str
    weight: str = ""
    old_price: Optional[float] = None
    amount_kg: Optional[float] = None
    amount_l: Optional[float] = None
    price_unit: str = "шт"
    sale_type: str = "packed"
    form: str = "свіжий"
    image: str = ""
    on_sale: bool = False
    sale_channel: str = "онлайн"
    # Пояснення про джерело ціни (напр. ціна із застосунку мережі).
    price_note: str = ""

    @property
    def unit_price(self) -> tuple[Optional[float], str]:
        if self.price_unit == "кг" and self.amount_l is None:
            return self.price, "грн/кг"
        if self.amount_l:
            return self.price / self.amount_l, "грн/л"
        if self.amount_kg:
            return self.price / self.amount_kg, "грн/кг"
        return None, ""

    @property
    def discount_percent(self) -> float:
        if not self.old_price or self.old_price <= self.price:
            return 0.0
        return round((self.old_price - self.price) / self.old_price * 100, 1)

    def to_dict(self) -> dict:
        data = asdict(self)
        up, label = self.unit_price
        data["unit_price"] = round(up, 2) if up is not None else None
        data["unit_label"] = label
        data["discount_percent"] = self.discount_percent
        data["on_sale"] = bool(self.on_sale or self.discount_percent)
        return data


def _request(method: str, url: str, **kwargs) -> requests.Response:
    kwargs.setdefault("timeout", TIMEOUT)
    kwargs.setdefault("headers", HEADERS)
    last_error: Optional[Exception] = None
    for attempt in range(2):
        try:
            with _HTTP_SEMAPHORE:
                resp = _session().request(method, url, **kwargs)
            resp.raise_for_status()
            return resp
        except requests.RequestException as exc:
            last_error = exc
            # HTTP-помилки (4xx) повторювати марно — лише мережеві збої
            if attempt == 0 and not isinstance(exc, requests.HTTPError):
                time.sleep(0.25)
            elif isinstance(exc, requests.HTTPError):
                break
    raise last_error  # type: ignore[misc]


def get(url: str, **kwargs) -> requests.Response:
    return _request("GET", url, **kwargs)


def post(url: str, **kwargs) -> requests.Response:
    return _request("POST", url, **kwargs)


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Відстань між координатами у кілометрах (гаверсинус)."""
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def get_silpo_branches() -> list[dict]:
    """Список відділень Сільпо з координатами (кеш до київської півночі)."""

    def load() -> list[dict]:
        resp = get(
            SILPO_BRANCHES_URL,
            headers={**HEADERS, "Accept": "application/json"},
        )
        rows = resp.json().get("items", [])
        branches: list[dict] = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("branchId"):
                continue
            try:
                lat = float(row["latitude"])
                lon = float(row["longitude"])
            except (KeyError, TypeError, ValueError):
                continue
            branches.append(
                {
                    "branch_id": str(row["branchId"]),
                    "city": str(row.get("cityFull") or ""),
                    "address": str(row.get("addressFull") or ""),
                    "latitude": lat,
                    "longitude": lon,
                    # У частини відділень немає онлайн-каталогу (порожні /products).
                    # hasPickup — ознака того, що каталог цього відділення є.
                    "has_pickup": bool(row.get("hasPickup")),
                }
            )
        return branches

    return _cached(("silpo_branches",), load)


def nearest_silpo_branches(lat: float, lon: float, count: int = 3) -> list[dict]:
    """Кілька найближчих відділень Сільпо, відсортованих за відстанню."""
    branches = get_silpo_branches()
    if not branches:
        return []
    # Відділення без hasPickup часто мають порожній каталог товарів.
    candidates = [item for item in branches if item.get("has_pickup")] or branches
    nearest = sorted(
        candidates,
        key=lambda item: distance_km(lat, lon, item["latitude"], item["longitude"]),
    )[: max(1, count)]
    result: list[dict] = []
    for branch in nearest:
        item = dict(branch)
        item["distance_km"] = round(
            distance_km(lat, lon, branch["latitude"], branch["longitude"]), 1
        )
        result.append(item)
    return result


def nearest_silpo_branch(lat: float, lon: float) -> dict | None:
    """Найближче до точки відділення Сільпо (сумісний варіант)."""
    branches = nearest_silpo_branches(lat, lon, 1)
    return branches[0] if branches else None


def find_silpo_branch_by_address(text: str) -> dict | None:
    """Грубий пошук відділення за введеним текстом адреси/району."""
    words = [w for w in re.findall(r"[^\W\d_]+", str(text).lower(), re.UNICODE) if len(w) >= 3]
    if not words:
        return None
    branches = get_silpo_branches()
    candidates = [item for item in branches if item.get("has_pickup")] or branches
    best: tuple[int, dict] | None = None
    for branch in candidates:
        haystack = f"{branch['city']} {branch['address']}".lower()
        score = sum(1 for word in words if word in haystack)
        if score and (best is None or score > best[0]):
            best = (score, branch)
    return best[1] if best else None


def _nearest_item(items: list[dict], lat: float, lon: float) -> dict | None:
    """Один найближчий магазин зі списку координат."""
    if not items:
        return None
    nearest = min(items, key=lambda item: distance_km(lat, lon, item["latitude"], item["longitude"]))
    result = dict(nearest)
    result["distance_km"] = round(
        distance_km(lat, lon, nearest["latitude"], nearest["longitude"]), 1
    )
    return result


def get_atb_cities() -> list[dict]:
    """Міста АТБ з координатами — потрібні, щоб вибрати cityid за гео."""

    def load() -> list[dict]:
        resp = get(ATB_HOME_URL)
        cities: list[dict] = []
        for option in re.findall(r"<option\b[^>]*>", resp.text):
            city_id = re.search(r'data-cityid="(\d+)"', option)
            coord = re.search(r'data-coord="([^"]+)"', option)
            if not (city_id and coord):
                continue
            nums = re.findall(r"-?\d+(?:\.\d+)?", coord.group(1))
            if len(nums) < 2:
                continue
            try:
                lat, lon = float(nums[0]), float(nums[1])
            except ValueError:
                continue
            cities.append({"id": city_id.group(1), "latitude": lat, "longitude": lon})
        return cities

    return _cached(("atb_cities",), load)


def get_atb_nearby_stores(lat: float, lon: float, count: int = 1) -> list[dict]:
    """Магазини АТБ поблизу точки: id магазина саме той, що треба в location."""

    def load() -> list[dict]:
        cities = get_atb_cities()
        # На межі міст найближче за координатами місто може повернути порожній
        # список, тому пробуємо кілька найближчих cityid по черзі.
        candidates = sorted(
            cities,
            key=lambda city: distance_km(lat, lon, city["latitude"], city["longitude"]),
        )
        # Бот орієнтований на Київ: спершу пробуємо саме його cityid.
        if distance_km(lat, lon, *KYIV_CENTER) <= 60:
            candidates.sort(key=lambda city: city["id"] != "395")
        candidates = candidates[:5] or [{"id": "395"}]
        headers = {
            **HEADERS,
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": ATB_HOME_URL,
        }
        for city in candidates:
            try:
                resp = post(
                    ATB_STORES_URL,
                    data={
                        "geoloc": f"{lat},{lon}",
                        "cityid": city["id"],
                        "delivery": "1",
                        "delivery_service": "ipost",
                    },
                    headers=headers,
                )
                payload = resp.json()
            except Exception as exc:  # noqa: BLE001 — пробуємо наступне місто
                print(f"[atb] cityid {city['id']}: {exc}", flush=True)
                continue
            if str(payload.get("res")) not in {"1", "True"} or not payload.get("coordinates"):
                continue
            addresses = {
                option.get("value", ""): option.get_text(" ", strip=True)
                for option in BeautifulSoup(
                    payload.get("optselect") or "", "html.parser"
                ).find_all("option")
            }
            stores: list[dict] = []
            for row in payload["coordinates"]:
                store_id = str(row.get("id") or "").strip()
                try:
                    store_lat, store_lon = float(row["lat"]), float(row["lng"])
                except (KeyError, TypeError, ValueError):
                    continue
                if not store_id:
                    continue
                try:
                    distance = round(float(row.get("dist")) / 1000, 1)
                except (TypeError, ValueError):
                    distance = round(distance_km(lat, lon, store_lat, store_lon), 1)
                stores.append(
                    {
                        "id": store_id,
                        "address": addresses.get(store_id, ""),
                        "latitude": store_lat,
                        "longitude": store_lon,
                        "distance_km": distance,
                    }
                )
            if stores:
                stores.sort(key=lambda item: item["distance_km"])
                return stores[: max(1, count)]
        return []

    return _cached(("atb_nearby", round(lat, 2), round(lon, 2), count), load)


def get_varus_shops() -> list[dict]:
    """Список магазинів Варуса з Elasticsearch сайту (кешується)."""

    def load() -> list[dict]:
        resp = post(
            VARUS_SHOPS_URL,
            json={"size": 250, "query": {"match_all": {}}},
            headers={
                **HEADERS,
                "Accept": "application/json, text/plain, */*",
                "Content-Type": "application/json",
                "Origin": "https://varus.ua",
                "Referer": "https://varus.ua/",
            },
        )
        hits = (resp.json().get("hits") or {}).get("hits") or []
        shops: list[dict] = []
        for hit in hits:
            source = hit.get("_source") or {}
            if str(source.get("status")) in {"0", "False"}:
                continue
            if source.get("is_enabled") is False or source.get("upload_to_web") is False:
                continue
            shop_id = str(source.get("id") or hit.get("_id") or "").strip()
            try:
                shop_lat, shop_lon = float(source["lat"]), float(source["long"])
            except (KeyError, TypeError, ValueError):
                continue
            if not shop_id:
                continue
            shops.append(
                {
                    "id": shop_id,
                    "name": str(source.get("name") or ""),
                    "address": str(source.get("address") or ""),
                    "latitude": shop_lat,
                    "longitude": shop_lon,
                }
            )
        return shops

    return _cached(("varus_shops",), load)


def get_novus_cities() -> list[dict]:
    """Міста Новуса з ID, які приймає API списку магазинів."""

    def load() -> list[dict]:
        resp = get(NOVUS_HOME_URL)
        match = re.search(
            r'"cityList"\s*:\s*(\{.*?\})\s*,\s*"shopList"', resp.text, re.DOTALL
        )
        if not match:
            return [{"id": "1", "name": "Київ"}]
        try:
            items = json.loads(match.group(1)).get("items") or []
        except (ValueError, AttributeError):
            return [{"id": "1", "name": "Київ"}]
        cities = [
            {"id": str(item.get("entity_id")), "name": str(item.get("name") or "")}
            for item in items
            if item.get("entity_id")
        ]
        return cities or [{"id": "1", "name": "Київ"}]

    return _cached(("novus_cities",), load)


def get_novus_shops(lat: float | None = None, lon: float | None = None) -> list[dict]:
    """Магазини Новуса з координатами.

    Поблизу Києва запитуємо тільки `cityId=1`, бо це основна аудиторія
    бота й перший холодний запит інакше триває надто довго.
    """

    kyiv_only = (
        lat is not None
        and lon is not None
        and distance_km(lat, lon, *KYIV_CENTER) <= 60
    )

    def load() -> list[dict]:
        def fetch(city: dict) -> list[dict]:
            try:
                resp = post(
                    NOVUS_SHOPS_URL,
                    data={"cityId": city["id"]},
                    headers={
                        **HEADERS,
                        "Accept": "application/json",
                        "X-Requested-With": "XMLHttpRequest",
                        "Referer": NOVUS_HOME_URL,
                    },
                )
                payload = resp.json()
                if payload.get("errors"):
                    return []
                rows = (payload.get("data") or {}).values()
            except Exception as exc:  # noqa: BLE001 — одне місто не блокує інші
                print(f"[novus] Не вдалося отримати магазини {city.get('name')}: {exc}", flush=True)
                return []
            city_shops: list[dict] = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                try:
                    shop_lat, shop_lon = float(row["lat"]), float(row["lng"])
                except (KeyError, TypeError, ValueError):
                    continue
                shop_id = str(row.get("entity_id") or "").strip()
                if not shop_id:
                    continue
                city_shops.append(
                    {
                        "id": shop_id,
                        "name": str(row.get("name") or ""),
                        "address": str(row.get("address") or city.get("name") or ""),
                        "city": str(city.get("name") or ""),
                        "latitude": shop_lat,
                        "longitude": shop_lon,
                    }
                )
            return city_shops

        cities = (
            [{"id": "1", "name": "Київ"}]
            if kyiv_only
            else get_novus_cities()
        )
        with ThreadPoolExecutor(max_workers=4) as executor:
            groups = list(executor.map(fetch, cities))
        shops: list[dict] = []
        seen: set[str] = set()
        for group in groups:
            for shop in group:
                if shop["id"] in seen:
                    continue
                seen.add(shop["id"])
                shops.append(shop)
        return shops

    return _cached(("novus_shops", "kyiv" if kyiv_only else "all"), load)


def resolve_location(
    lat: float | str | None = None,
    lon: float | str | None = None,
    address: str = "",
) -> dict:
    """Привести гео/адресу до координат і найближчого відділення."""
    address = str(address or "").strip()[:200]
    try:
        lat_f = float(lat) if lat not in (None, "") else None
        lon_f = float(lon) if lon not in (None, "") else None
    except (TypeError, ValueError):
        lat_f = lon_f = None

    source = "geo" if lat_f is not None and lon_f is not None else ""
    if source != "geo":
        branch = find_silpo_branch_by_address(address) if address else None
        if branch:
            lat_f, lon_f = branch["latitude"], branch["longitude"]
            source = "address"
        else:
            lat_f, lon_f = KYIV_CENTER
            source = "center"

    branches = nearest_silpo_branches(lat_f, lon_f, 3)
    result: dict[str, Any] = {
        "lat": lat_f,
        "lon": lon_f,
        "address": address,
        "source": source,
        "branch": branches[0] if branches else None,
        "branches": branches,
    }
    # Для кожної мережі вибираємо найближчий магазин саме за її даними.
    def nearest_from(getter: Callable[[], list[dict]]) -> dict | None:
        shops = getter()
        return _nearest_item(shops, lat_f, lon_f) if shops else None

    for key, finder in (
        ("atb", lambda: (get_atb_nearby_stores(lat_f, lon_f, 1) or [None])[0]),
        ("varus", lambda: nearest_from(get_varus_shops)),
        (
            "novus",
            lambda: nearest_from(lambda: get_novus_shops(lat_f, lon_f)),
        ),
    ):
        try:
            result[key] = finder()
        except Exception as exc:  # noqa: BLE001 — локація однієї мережі не блокує пошук
            print(f"[{key}] Не вдалося вибрати найближчий магазин: {exc}", flush=True)
            result[key] = None
    return result


AMOUNT_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*(кг|kg|г|гр|g|л|l|мл|ml)\b",
    re.IGNORECASE,
)

WEIGHT_WORDS = (
    "ваговий", "вагова", "вагове", "вагові", "на вагу", "по вазі",
    "весовой", "весовая", "весовое", "на развес",
)

PACKED_WORDS = ("фасований", "фасована", "фасоване", "штучний", "штучна", "шт")

FORM_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("сушений", ("сушен", "сушон", "в'ялен", "вялен", "дегідрат", "сухий", "суха ", "сухе ")),
    ("солений", ("солон", "засол", "бочков", "розсіл", "рассол")),
    ("маринований", ("маринован", "пікант", "posolsk", "посольск")),
    ("консервований", ("консерв", "стериліз", "ск/б", "ск/банк", "з/б", "у відрі", "у ведрі", "пл/відро", "п/відро")),
    ("квашений", ("квашен", "ferment")),
    ("швидкозаморожений", ("швидкозаморож", "frozen", "морожен")),
    ("свіжий", ("свіж", "тепличн", "салатн", "українськ", "грунтов", "свіжо")),
)


def extract_weight(text: str) -> str:
    match = AMOUNT_RE.search(text or "")
    if not match:
        return ""
    value = match.group(1).replace(",", ".")
    unit = match.group(2).lower()
    if unit in ("кг", "kg"):
        return f"{value} кг"
    if unit in ("г", "гр", "g"):
        return f"{value} г"
    if unit in ("л", "l"):
        return f"{value} л"
    return f"{value} мл"


def parse_amount(text: str) -> tuple[Optional[float], Optional[float]]:
    if not text:
        return None, None
    text = str(text).replace(",", ".").replace("\u00a0", " ").strip()

    kg: Optional[float] = None
    litres: Optional[float] = None

    match = re.search(r"(\d+(?:\.\d+)?)\s*(кг|kg)\b", text, re.IGNORECASE)
    if match:
        kg = float(match.group(1))
    else:
        match = re.search(r"(\d+(?:\.\d+)?)\s*(г|гр|g)\b", text, re.IGNORECASE)
        if match:
            kg = float(match.group(1)) / 1000.0

    match = re.search(r"(\d+(?:\.\d+)?)\s*(л|l)\b", text, re.IGNORECASE)
    if match:
        litres = float(match.group(1))
    else:
        match = re.search(r"(\d+(?:\.\d+)?)\s*(мл|ml)\b", text, re.IGNORECASE)
        if match:
            litres = float(match.group(1)) / 1000.0

    return kg, litres


def detect_form(text: str) -> str:
    lowered = " " + str(text or "").lower().replace("\u00a0", " ") + " "
    for label, words in FORM_RULES:
        if any(word in lowered for word in words):
            return label
    return "свіжий"


def detect_sale_type(
    name: str,
    url: str = "",
    *,
    explicit_weighted: Optional[bool] = None,
    price_unit: str = "шт",
    amount_kg: Optional[float] = None,
    weight_text: str = "",
) -> str:
    if explicit_weighted is True:
        return "weighted"
    if price_unit == "кг":
        return "weighted"
    haystack = f"{name} {url} {weight_text}".lower()
    if any(word in haystack for word in WEIGHT_WORDS):
        return "weighted"
    if re.search(r"\b1[-\s]?gat\b|\b1gat\b|\b1-gatunok\b", haystack):
        return "weighted"
    if explicit_weighted is False:
        return "piece" if amount_kg is None else "packed"
    if re.search(r"[-«\s]1[-\s]?гат(унок)?\b|\b1-й\s+гат", haystack):
        return "weighted"
    if any(word in haystack for word in PACKED_WORDS):
        return "packed"
    if amount_kg is None and not weight_text:
        return "piece"
    return "packed"


def make_product(
    store: str,
    name: str,
    price,
    url: str,
    weight: str = "",
    old_price=None,
    *,
    price_unit: str = "шт",
    explicit_weighted: Optional[bool] = None,
    form: Optional[str] = None,
    image: str = "",
    on_sale: bool = False,
    sale_channel: str = "онлайн",
) -> Optional[Product]:
    try:
        price_f = float(price)
    except (TypeError, ValueError):
        return None
    if price_f <= 0:
        return None

    clean_name = " ".join(str(name).split())
    weight_text = str(weight or "").strip()
    if weight_text == clean_name:
        # Деякі API не мають окремого поля ваги й передають назву товару.
        # Тоді вагу беремо з назви, але ніколи не дублюємо саму назву.
        weight_text = extract_weight(clean_name)
    elif not weight_text or len(weight_text) > 20:
        weight_text = extract_weight(clean_name) or weight_text

    kg, litres = parse_amount(weight_text or clean_name)

    old_f: Optional[float] = None
    try:
        if old_price is not None:
            old_f = float(old_price)
            if old_f <= price_f:
                old_f = None
    except (TypeError, ValueError):
        old_f = None

    sale_type = detect_sale_type(
        clean_name,
        url,
        explicit_weighted=explicit_weighted,
        price_unit=price_unit,
        amount_kg=kg,
        weight_text=weight_text,
    )
    if sale_type == "weighted":
        price_unit = "кг"
    effective_unit = "кг" if price_unit == "кг" else "шт"

    return Product(
        store=store,
        name=clean_name,
        price=price_f,
        url=url,
        weight=weight_text,
        old_price=old_f,
        amount_kg=kg,
        amount_l=litres,
        price_unit=effective_unit,
        sale_type=sale_type,
        form=form or detect_form(clean_name),
        image=str(image or "").strip(),
        on_sale=bool(on_sale or old_f is not None),
        sale_channel=sale_channel or "онлайн",
    )


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    size = max(1, size)
    return [items[i : i + size] for i in range(0, len(items), size)]


def search_silpo(
    query: str,
    limit: int,
    branch_id: str | None = None,
    location: dict | None = None,
) -> list[Product]:
    """Ціни конкретного відділення; без branch_id — типове відділення.

    API віддає загальну кількість (`total`) і підтримує `offset`, тому
    забираємо всі сторінки, а не лише перші `limit` товарів.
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
        weighted = bool(item.get("weighted")) or ratio in ("кг", "kg")
        if weighted:
            # Для вагових товарів `price`/`oldPrice` — ціна за кілограм,
            # а `displayPrice` — за 100 г. Показуємо ціну за 1 кг, щоб
            # знижка й ціна за одиницю не розходилися з іншими мережами.
            weight_text = "1 кг"
            price_unit = "кг"
        else:
            weight_text = str(
                item.get("displayRatio") or item.get("ratio") or ""
            ).strip()
            price_unit = "шт"
        product = make_product(
            "Сільпо",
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
            # Це ціни онлайн-каталогу конкретного відділення, не ціна на полиці.
            sale_channel="онлайн",
        )
        if product:
            products.append(product)
    return products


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


def _to_float(value) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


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
        print(
            f"[search] АТБ: уточнено {len(subset) - len(pending)}/"
            f"{len(subset)} цін за {ATB_ENRICH_BUDGET:.1f}s",
            flush=True,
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


class StorePartialError(Exception):
    """Мережа віддала лише частину товарів; решту завантажити не вдалося."""

    def __init__(self, products: list[Product], message: str):
        super().__init__(message)
        self.products = products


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
            print(f"[varus] Не вдалося оновити apiKey: {exc}", flush=True)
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


NOVUS_SEARCH_URL = "https://novus.ua/catalogsearch/result/"
NOVUS_GRAPHQL_URL = "https://novus.ua/graphql"
# Сайт віддає максимум 48 товарів на сторінку; більше значення скидає до 12.
NOVUS_PAGE_SIZE = 48
NOVUS_FETCH_WORKERS = 3


def _novus_gql_total(query: str) -> Optional[int]:
    """Швидко дізнаємось загальну кількість товарів через GraphQL.

    GraphQL повертає інші (застарілі) фінальні ціни, тому беремо звідти лише
    лічильник, а ціни — зі звичайної сторінки пошуку.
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
    except Exception:  # noqa: BLE001 — без лічильника працює старий шлях
        return None
    return None


def _novus_fetch_page(query: str, page: int, shop_id: str):
    params = {"q": query, "product_list_limit": NOVUS_PAGE_SIZE}
    if page > 1:
        params["p"] = str(page)
    # Магазин сайт бере з cookie novus_shop — ціни/наявність залежать від нього.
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
    match = re.search(r"\bз\s+(\d+)", text) or re.search(r"(\d+)\s+елемент", text)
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
            "Новус",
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
            except Exception:  # noqa: BLE001 — пропускаємо лише цю сторінку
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
        # Лічильник недоступний: беремо першу сторінку й дивимось toolbar.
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
                "Траш",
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


def _velmart_meta(ids: list[Any]) -> dict[str, dict]:
    """Зображення Велмарта є лише у WP REST (acf.external_image_url)."""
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
        except Exception:  # noqa: BLE001 — без зображення товар усе одно покажемо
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


VELMART_API_URL = "https://velmart.ua/wp-json/wc/store/products"
VELMART_PAGE_SIZE = 100  # максимум WooCommerce Store API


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

    # X-WP-Total — точна кількість товарів за запитом, тож не залежимо від
    # того, чи сторінка вийшла коротшою за per_page.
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
                except Exception:  # noqa: BLE001 — пропускаємо лише цю сторінку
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
            "Велмарт",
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


StoreFunc = Callable[[str, int, dict | None], list[Product]]

STORES: dict[str, tuple[str, StoreFunc]] = {
    "silpo": ("Сільпо", search_silpo),
    "atb": ("АТБ", search_atb),
    "varus": ("Варус", search_varus),
    "novus": ("Новус", search_novus),
    "thrash": ("Траш", search_thrash),
    "velmart": ("Велмарт", search_velmart),
}

ALIASES = {
    "сільпо": "silpo",
    "сильпо": "silpo",
    "атб": "atb",
    "варус": "varus",
    "новус": "novus",
    "траш": "thrash",
    "велмарт": "velmart",
    "вел-март": "velmart",
}


def resolve_stores(value: str) -> list[str]:
    if not value or value.strip().lower() in {"all", "усі", "всі"}:
        return list(STORES)

    result: list[str] = []
    for raw in value.split(","):
        key = raw.strip().lower()
        key = ALIASES.get(key, key)
        if key in STORES and key not in result:
            result.append(key)
        elif key:
            raise SystemExit(f"Невідомий магазин: {raw!r}. Доступні: {', '.join(STORES)}")
    return result


def split_words(text: str) -> list[str]:
    text = str(text).lower()
    for char in ("'", "\u2019", "\u2018", "\u02bc", "`"):
        text = text.replace(char, "")
    return re.findall(r"[^\W\d_]+", text, re.UNICODE)


def same_stem(word: str, other: str) -> bool:
    if not word or not other:
        return False
    if word.startswith("ог") and other.startswith("ог"):
        return True
    if word.startswith("сир") and other.startswith("сир"):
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


# Очевидно не продуктові товари, які пошук магазину інколи домішує до їжі.
# Якщо користувач сам шукає цю категорію — нічого не відкидаємо.
NON_FOOD_MARKERS = (
    "мило",
    "шампунь",
    "крем для",
    "гель для",
    "засіб для",
    "пральний порошок",
    "зубна паста",
    "дезодорант",
    "туалетний папір",
    "серветки",
    "пакети для",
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
    """Стабільний рядок локації для ключа кешу (без координат)."""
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
    # limit і режим фільтрації згортаємо в «магазини», щоб маленький
    # інлайн-пошук не витісняв повний результат на 300 товарів.
    scope = f"{stores}|limit={int(limit)}|filter={filter_mode}"
    # v4: Варус змінив multisearch apiKey; старі часткові добові записи v3
    # ще можуть містити хибне «не вдалося завантажити список товарів».
    return f"v4|{query}|{_location_cache_key(location)}|{scope}"


def search_cache_fresh(
    query: str,
    store_keys: Optional[list[str]] = None,
    limit: int = 300,
    *,
    filter_mode: str = "auto",
    location: dict | None = None,
) -> bool:
    """Чи має цей запит свіжий результат у денному кеші (без пошуку)."""
    normalized = normalize_query(query) or str(query or "").strip()
    if not normalized:
        return False
    keys = sorted(set(store_keys or STORES))
    key = _search_cache_key(
        normalized, keys, max(1, int(limit)), filter_mode, location
    )
    try:
        return get_search_cache().is_fresh(key)
    except Exception:  # noqa: BLE001 — прогрів не має ламатися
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
    """Повний пошук по мережах без кешу (викликається лише на MISS)."""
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

    # Часткові результати передаємо разом із попередженням, а не мовчки.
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
                            except Exception:  # noqa: BLE001 — решта відділень має працювати
                                continue
                    products = [product for part in parts for product in part]
            else:
                # Варус має більше товарів, ніж типовий ліміт на магазин, тож
                # на повний пошук добираємо всі доступні ID до безпечної стелі.
                store_limit = limit
                if key == "varus" and limit >= VARUS_FULL_THRESHOLD:
                    store_limit = max(limit, VARUS_FULL_LIMIT)
                products = STORES[key][1](query, store_limit, loc)
        except StorePartialError as exc:
            elapsed = time.monotonic() - started
            store_errors[key] = str(exc)
            print(
                f"[search] {store_name} {query!r}: частково {len(exc.products)} "
                f"за {elapsed:.1f}s — {exc}",
                flush=True,
            )
            return exc.products
        except Exception as exc:
            elapsed = time.monotonic() - started
            print(
                f"[search] {store_name} {query!r}: помилка за {elapsed:.1f}s — "
                f"{type(exc).__name__}: {exc}",
                flush=True,
            )
            raise
        elapsed = time.monotonic() - started
        print(
            f"[search] {store_name} {query!r}: {len(products)} за {elapsed:.1f}s",
            flush=True,
        )
        return products

    executor = ThreadPoolExecutor(
        max_workers=max(1, min(MAX_STORE_WORKERS, len(store_keys)))
    )
    futures = {executor.submit(load_store, key): key for key in store_keys}
    # Чекаємо всі магазини до кінця: краще довший, але повний результат, ніж
    # обрізати пошук за часом і втратити товари. Швидкість дають паралельність
    # та кеш, а не штучний дедлайн.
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

    # Деякі мережі (Траш) мають кілька карток-дублів на один товар із різними
    # цінами. Схлопуємо однакові назва+вага в один товар і беремо найнижчу
    # ціну, щоб у списку не було «однакових» позицій із різними цінами.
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
        # «auto» довіряє пошуку магазину й не відкидає товари, де ключове
        # слово стоїть не першим (рослинні напої, згущене молоко тощо).
        # Прибираємо лише очевидно не продуктові позиції.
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
        # Російський/невдалий варіант іноді не знаходиться в каталозі мережі.
        # Тоді пробуємо очищений оригінал, але лише поки не вичерпано бюджет.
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
            # Частковий результат (мережа не відповіла) не «залипає» до півночі:
            # через кілька хвилин запит повториться й добратиме дані.
            payload["soft_until"] = time.time() + PARTIAL_CACHE_SECONDS
        return payload

    key = _search_cache_key(
        normalized, store_keys, safe_limit, filter_mode, location
    )
    payload = get_search_cache().get_or_compute(key, produce, label=normalized)
    return _deserialize_search(payload)



SALE_CATEGORIES: dict[str, tuple[str, str]] = {
    "all": ("Всі товари", "продукт"),
    "dairy": ("Молочні продукти", "молоко"),
    "meat": ("М'ясо та птиця", "м'ясо"),
    "bakery": ("Хліб та випічка", "хліб"),
    "fruits": ("Фрукти", "яблука"),
    "vegetables": ("Овочі", "помідори"),
    "drinks": ("Напої", "сік"),
    "sweets": ("Солодке", "цукерки"),
    "alcohol": ("Алкоголь", "алкоголь"),
}


def search_sales(
    category: str,
    store_keys: Optional[list[str]] = None,
    limit: int = 20,
    *,
    location: dict | None = None,
) -> tuple[list[Product], list[tuple[str, str]]]:
    """Товари за акцією у вибраній категорії."""
    _, query = SALE_CATEGORIES.get(category, SALE_CATEGORIES["all"])
    products, errors = find_products(
        query or "продукт", store_keys, limit, filter_mode="all", location=location
    )
    sales = [p for p in products if p.on_sale or p.old_price]
    sales.sort(key=lambda p: (-p.discount_percent, p.price))
    return sales, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Пошук продуктів у супермаркетах")
    parser.add_argument("query", nargs="+")
    parser.add_argument("--stores", default="all")
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    q = " ".join(args.query).strip()
    found, errs = find_products(q, resolve_stores(args.stores), max(1, args.limit))
    if args.json:
        print(json.dumps([p.to_dict() for p in found], ensure_ascii=False, indent=2))
    else:
        for idx, item in enumerate(found[:20], 1):
            up, lbl = item.unit_price
            up_str = f" ({up:.2f} {lbl})" if up else ""
            print(f"{idx}. [{item.store}] {item.name} — {item.price:.2f} грн{up_str}")
        if errs:
            print("Помилки:", errs)