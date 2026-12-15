from __future__ import annotations

"""Спільні типи, HTTP-помічники, кеш і нормалізація для адаптерів магазинів.

Бізнес-логіка парсерів не змінена: код перенесено з ``price_finder.py`` без rewrites.
"""
import math
import re
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]

import requests

from logging_config import get_logger

LOG = get_logger(__name__)


TIMEOUT = (4, 10)


_HTTP_SEMAPHORE = threading.BoundedSemaphore(16)


SEARCH_BUDGET = 25.0


MAX_STORE_WORKERS = 6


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


VARUS_MS_ID = "12138"


VARUS_MS_KEY = "177bd4f7593c0ab03369b1890606a63a"


VARUS_SHOP_ID, VARUS_REGION_ID = 1, 1


VARUS_FULL_LIMIT = 2000


VARUS_FULL_THRESHOLD = 100


VARUS_ID_PAGE_SIZE = 50


VARUS_ID_WORKERS = 8


VARUS_ID_TIMEOUT = (3, 6)


VARUS_ID_RETRIES = 3


VARUS_CHUNK_SIZE = 100


VARUS_CHUNK_WORKERS = 5


VARUS_CHUNK_RETRIES = 2


VARUS_SCAN_CEILING = 8000


SILPO_BRANCH = "1edb6b53-596c-6d06-b5f0-b5ff7ea46636"


SILPO_BRANCHES_URL = "https://sf-ecom-api.silpo.ua/v1/uk/branches"


SILPO_IMG_BASE = "https://images.silpo.ua/v2/products/300x300/webp/"


KYIV_CENTER = (50.4501, 30.5234)


ATB_STORES_URL = "https://www.atbmarket.com/site/getstoresgeo"


ATB_HOME_URL = "https://www.atbmarket.com/"


ATB_SEARCH_URL = "https://www.atbmarket.com/sch"


ATB_SEARCH_PAGE_SIZE = 34


ATB_SEARCH_WORKERS = 4


ATB_SEARCH_BATCH = 4


ATB_PAGE_RETRIES = 3


ATB_PAGE_TIMEOUT = (3, 6)


ATB_ENRICH_LIMIT = 24


ATB_ENRICH_BUDGET = 2.5


ATB_SITE_CONNECT_TIMEOUT = 5.0


ATB_SITE_READ_TIMEOUT = 8.0


ATB_SITE_MAX_BYTES = 200_000


ATB_SITE_BLOCK_SECONDS = 600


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
    raise last_error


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


def _to_float(value) -> Optional[float]:
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None


class StorePartialError(Exception):
    """Мережа віддала лише частину товарів; решту завантажити не вдалося."""

    def __init__(self, products: list[Product], message: str):
        super().__init__(message)
        self.products = products


NOVUS_SEARCH_URL = "https://novus.ua/catalogsearch/result/"


NOVUS_GRAPHQL_URL = "https://novus.ua/graphql"


NOVUS_PAGE_SIZE = 48


NOVUS_FETCH_WORKERS = 3


VELMART_API_URL = "https://velmart.ua/wp-json/wc/store/products"


VELMART_PAGE_SIZE = 100
