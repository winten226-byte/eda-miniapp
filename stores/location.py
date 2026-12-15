from __future__ import annotations

"""Геолокація та вибір найближчого магазину."""
import json
import re
from concurrent.futures import ThreadPoolExecutor

from bs4 import BeautifulSoup

from logging_config import get_logger

from .core import (
    ATB_HOME_URL,
    HEADERS,
    ATB_STORES_URL,
    KYIV_CENTER,
    NOVUS_HOME_URL,
    NOVUS_SHOPS_URL,
    SILPO_BRANCHES_URL,
    VARUS_SHOPS_URL,
    _cached,
    _nearest_item,
    distance_km,
    get,
    post,
)

LOG = get_logger(__name__)


def get_silpo_branches() -> list[dict]:
    """╨б╨┐╨╕╤Б╨╛╨║ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╤М ╨б╤Ц╨╗╤М╨┐╨╛ ╨╖ ╨║╨╛╨╛╤А╨┤╨╕╨╜╨░╤В╨░╨╝╨╕ (╨║╨╡╤И ╨┤╨╛ ╨║╨╕╤Ч╨▓╤Б╤М╨║╨╛╤Ч ╨┐╤Ц╨▓╨╜╨╛╤З╤Ц)."""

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
                    # ╨г ╤З╨░╤Б╤В╨╕╨╜╨╕ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╤М ╨╜╨╡╨╝╨░╤Ф ╨╛╨╜╨╗╨░╨╣╨╜-╨║╨░╤В╨░╨╗╨╛╨│╤Г (╨┐╨╛╤А╨╛╨╢╨╜╤Ц /products).
                    # hasPickup тАФ ╨╛╨╖╨╜╨░╨║╨░ ╤В╨╛╨│╨╛, ╤Й╨╛ ╨║╨░╤В╨░╨╗╨╛╨│ ╤Ж╤М╨╛╨│╨╛ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П ╤Ф.
                    "has_pickup": bool(row.get("hasPickup")),
                }
            )
        return branches

    return _cached(("silpo_branches",), load)


def nearest_silpo_branches(lat: float, lon: float, count: int = 3) -> list[dict]:
    """╨Ъ╤Ц╨╗╤М╨║╨░ ╨╜╨░╨╣╨▒╨╗╨╕╨╢╤З╨╕╤Е ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╤М ╨б╤Ц╨╗╤М╨┐╨╛, ╨▓╤Ц╨┤╤Б╨╛╤А╤В╨╛╨▓╨░╨╜╨╕╤Е ╨╖╨░ ╨▓╤Ц╨┤╤Б╤В╨░╨╜╨╜╤О."""
    branches = get_silpo_branches()
    if not branches:
        return []
    # ╨Т╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П ╨▒╨╡╨╖ hasPickup ╤З╨░╤Б╤В╨╛ ╨╝╨░╤О╤В╤М ╨┐╨╛╤А╨╛╨╢╨╜╤Ц╨╣ ╨║╨░╤В╨░╨╗╨╛╨│ ╤В╨╛╨▓╨░╤А╤Ц╨▓.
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
    """╨Э╨░╨╣╨▒╨╗╨╕╨╢╤З╨╡ ╨┤╨╛ ╤В╨╛╤З╨║╨╕ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П ╨б╤Ц╨╗╤М╨┐╨╛ (╤Б╤Г╨╝╤Ц╤Б╨╜╨╕╨╣ ╨▓╨░╤А╤Ц╨░╨╜╤В)."""
    branches = nearest_silpo_branches(lat, lon, 1)
    return branches[0] if branches else None


def find_silpo_branch_by_address(text: str) -> dict | None:
    """╨У╤А╤Г╨▒╨╕╨╣ ╨┐╨╛╤И╤Г╨║ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П ╨╖╨░ ╨▓╨▓╨╡╨┤╨╡╨╜╨╕╨╝ ╤В╨╡╨║╤Б╤В╨╛╨╝ ╨░╨┤╤А╨╡╤Б╨╕/╤А╨░╨╣╨╛╨╜╤Г."""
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


def get_atb_cities() -> list[dict]:
    """╨Ь╤Ц╤Б╤В╨░ ╨Р╨в╨С ╨╖ ╨║╨╛╨╛╤А╨┤╨╕╨╜╨░╤В╨░╨╝╨╕ тАФ ╨┐╨╛╤В╤А╤Ц╨▒╨╜╤Ц, ╤Й╨╛╨▒ ╨▓╨╕╨▒╤А╨░╤В╨╕ cityid ╨╖╨░ ╨│╨╡╨╛."""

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
    """╨Ь╨░╨│╨░╨╖╨╕╨╜╨╕ ╨Р╨в╨С ╨┐╨╛╨▒╨╗╨╕╨╖╤Г ╤В╨╛╤З╨║╨╕: id ╨╝╨░╨│╨░╨╖╨╕╨╜╨░ ╤Б╨░╨╝╨╡ ╤В╨╛╨╣, ╤Й╨╛ ╤В╤А╨╡╨▒╨░ ╨▓ location."""

    def load() -> list[dict]:
        cities = get_atb_cities()
        # ╨Э╨░ ╨╝╨╡╨╢╤Ц ╨╝╤Ц╤Б╤В ╨╜╨░╨╣╨▒╨╗╨╕╨╢╤З╨╡ ╨╖╨░ ╨║╨╛╨╛╤А╨┤╨╕╨╜╨░╤В╨░╨╝╨╕ ╨╝╤Ц╤Б╤В╨╛ ╨╝╨╛╨╢╨╡ ╨┐╨╛╨▓╨╡╤А╨╜╤Г╤В╨╕ ╨┐╨╛╤А╨╛╨╢╨╜╤Ц╨╣
        # ╤Б╨┐╨╕╤Б╨╛╨║, ╤В╨╛╨╝╤Г ╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛ ╨║╤Ц╨╗╤М╨║╨░ ╨╜╨░╨╣╨▒╨╗╨╕╨╢╤З╨╕╤Е cityid ╨┐╨╛ ╤З╨╡╤А╨╖╤Ц.
        candidates = sorted(
            cities,
            key=lambda city: distance_km(lat, lon, city["latitude"], city["longitude"]),
        )
        # ╨С╨╛╤В ╨╛╤А╤Ц╤Ф╨╜╤В╨╛╨▓╨░╨╜╨╕╨╣ ╨╜╨░ ╨Ъ╨╕╤Ч╨▓: ╤Б╨┐╨╡╤А╤И╤Г ╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛ ╤Б╨░╨╝╨╡ ╨╣╨╛╨│╨╛ cityid.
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
            except Exception as exc:  # noqa: BLE001 тАФ ╨┐╤А╨╛╨▒╤Г╤Ф╨╝╨╛ ╨╜╨░╤Б╤В╤Г╨┐╨╜╨╡ ╨╝╤Ц╤Б╤В╨╛
                LOG.info(f"[atb] cityid {city['id']}: {exc}")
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
    """╨б╨┐╨╕╤Б╨╛╨║ ╨╝╨░╨│╨░╨╖╨╕╨╜╤Ц╨▓ ╨Т╨░╤А╤Г╤Б╨░ ╨╖ Elasticsearch ╤Б╨░╨╣╤В╤Г (╨║╨╡╤И╤Г╤Ф╤В╤М╤Б╤П)."""

    def load() -> list[dict]:
        resp = post(
            VARUS_SHOPS_URL,
    _cached,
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
    """╨Ь╤Ц╤Б╤В╨░ ╨Э╨╛╨▓╤Г╤Б╨░ ╨╖ ID, ╤П╨║╤Ц ╨┐╤А╨╕╨╣╨╝╨░╤Ф API ╤Б╨┐╨╕╤Б╨║╤Г ╨╝╨░╨│╨░╨╖╨╕╨╜╤Ц╨▓."""

    def load() -> list[dict]:
        resp = get(NOVUS_HOME_URL)
        match = re.search(
            r'"cityList"\s*:\s*(\{.*?\})\s*,\s*"shopList"', resp.text, re.DOTALL
        )
        if not match:
            return [{"id": "1", "name": "╨Ъ╨╕╤Ч╨▓"}]
        try:
            items = json.loads(match.group(1)).get("items") or []
        except (ValueError, AttributeError):
            return [{"id": "1", "name": "╨Ъ╨╕╤Ч╨▓"}]
        cities = [
            {"id": str(item.get("entity_id")), "name": str(item.get("name") or "")}
            for item in items
            if item.get("entity_id")
        ]
        return cities or [{"id": "1", "name": "╨Ъ╨╕╤Ч╨▓"}]

    return _cached(("novus_cities",), load)


def get_novus_shops(lat: float | None = None, lon: float | None = None) -> list[dict]:
    """╨Ь╨░╨│╨░╨╖╨╕╨╜╨╕ ╨Э╨╛╨▓╤Г╤Б╨░ ╨╖ ╨║╨╛╨╛╤А╨┤╨╕╨╜╨░╤В╨░╨╝╨╕.

    ╨Я╨╛╨▒╨╗╨╕╨╖╤Г ╨Ъ╨╕╤Ф╨▓╨░ ╨╖╨░╨┐╨╕╤В╤Г╤Ф╨╝╨╛ ╤В╤Ц╨╗╤М╨║╨╕ `cityId=1`, ╨▒╨╛ ╤Ж╨╡ ╨╛╤Б╨╜╨╛╨▓╨╜╨░ ╨░╤Г╨┤╨╕╤В╨╛╤А╤Ц╤П
    ╨▒╨╛╤В╨░ ╨╣ ╨┐╨╡╤А╤И╨╕╨╣ ╤Е╨╛╨╗╨╛╨┤╨╜╨╕╨╣ ╨╖╨░╨┐╨╕╤В ╤Ц╨╜╨░╨║╤И╨╡ ╤В╤А╨╕╨▓╨░╤Ф ╨╜╨░╨┤╤В╨╛ ╨┤╨╛╨▓╨│╨╛.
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
            except Exception as exc:  # noqa: BLE001 тАФ ╨╛╨┤╨╜╨╡ ╨╝╤Ц╤Б╤В╨╛ ╨╜╨╡ ╨▒╨╗╨╛╨║╤Г╤Ф ╤Ц╨╜╤И╤Ц
                LOG.warning(f"[novus] ╨Э╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨╛╤В╤А╨╕╨╝╨░╤В╨╕ ╨╝╨░╨│╨░╨╖╨╕╨╜╨╕ {city.get('name')}: {exc}")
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
            [{"id": "1", "name": "╨Ъ╨╕╤Ч╨▓"}]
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
    """╨Я╤А╨╕╨▓╨╡╤Б╤В╨╕ ╨│╨╡╨╛/╨░╨┤╤А╨╡╤Б╤Г ╨┤╨╛ ╨║╨╛╨╛╤А╨┤╨╕╨╜╨░╤В ╤Ц ╨╜╨░╨╣╨▒╨╗╨╕╨╢╤З╨╛╨│╨╛ ╨▓╤Ц╨┤╨┤╤Ц╨╗╨╡╨╜╨╜╤П."""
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
    # ╨Ф╨╗╤П ╨║╨╛╨╢╨╜╨╛╤Ч ╨╝╨╡╤А╨╡╨╢╤Ц ╨▓╨╕╨▒╨╕╤А╨░╤Ф╨╝╨╛ ╨╜╨░╨╣╨▒╨╗╨╕╨╢╤З╨╕╨╣ ╨╝╨░╨│╨░╨╖╨╕╨╜ ╤Б╨░╨╝╨╡ ╨╖╨░ ╤Ч╤Ч ╨┤╨░╨╜╨╕╨╝╨╕.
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
        except Exception as exc:  # noqa: BLE001 тАФ ╨╗╨╛╨║╨░╤Ж╤Ц╤П ╨╛╨┤╨╜╤Ц╤Ф╤Ч ╨╝╨╡╤А╨╡╨╢╤Ц ╨╜╨╡ ╨▒╨╗╨╛╨║╤Г╤Ф ╨┐╨╛╤И╤Г╨║
            LOG.warning(f"[{key}] ╨Э╨╡ ╨▓╨┤╨░╨╗╨╛╤Б╤П ╨▓╨╕╨▒╤А╨░╤В╨╕ ╨╜╨░╨╣╨▒╨╗╨╕╨╢╤З╨╕╨╣ ╨╝╨░╨│╨░╨╖╨╕╨╜: {exc}")
            result[key] = None
    return result
