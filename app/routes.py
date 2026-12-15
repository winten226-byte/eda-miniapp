from __future__ import annotations

"""HTTP-обробник Mini App і API."""
import gzip
import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from price_finder import (
    SALE_CATEGORIES,
    STORES,
    find_products,
    normalize_query,
    search_sales,
)
from favorites import ALERT_MODES, FAVORITE_LIMIT
from product_details import get_product_details
from price_history import build_insight, product_key

from logging_config import get_logger

from .auth import _validated_identity
from .constants import DEFAULT_RESULT_LIMIT, FEEDBACK_CATEGORIES
from .services_favorites import favorite_products, mark_favorite_products
from .services_notifications import notify_admins
from .state import FAVORITES, HISTORY, STORE, feedback_allowed, note_user_search
from .utils import read_location
from .web_components import attach_insights, render_card, render_results_fragment
from .web_page import render_page

LOG = get_logger(__name__)


class Handler(BaseHTTPRequestHandler):
    def do_HEAD(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Allow", "GET, HEAD, POST, OPTIONS")
        self.end_headers()

    def _client_ip(self) -> str:
        """Реальна адреса клієнта за проксі Render (X-Forwarded-For)."""
        forwarded = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if forwarded:
            return forwarded
        return self.client_address[0] if self.client_address else "unknown"

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str = "application/json; charset=utf-8",
    ) -> None:
        """Надіслати тіло відповіді зі стисненням gzip, якщо його підтримує клієнт.

        Сторінка результатів із сотнями карток легко сягає кількох мегабайтів,
        тому для мобільних мереж стиснення критично важливе.
        """
        if len(body) >= 1024 and "gzip" in (
            self.headers.get("Accept-Encoding") or ""
        ).lower():
            body = gzip.compress(body, compresslevel=6)
            encoding = "gzip"
        else:
            encoding = ""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if encoding:
            self.send_header("Content-Encoding", encoding)
            self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body)

    def _read_json(self) -> tuple[dict | None, str | None]:
        """Прочитати JSON-тіло запиту. Повертає ``(payload, error)``."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length <= 0 or length > 20000:
            return None, "bad_length"
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            return None, "bad_json"
        if not isinstance(payload, dict):
            return None, "bad_json"
        return payload, None

    def _init_data(self, payload: dict | None = None) -> str:
        """Дані Mini App: заголовок від frontend або поле в тілі запиту."""
        header = (self.headers.get("X-Telegram-Init-Data") or "").strip()
        if header:
            return header
        if payload:
            return str(payload.get("initData") or "").strip()
        return ""

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path not in (
            "/api/feedback",
            "/api/session",
            "/api/favorites",
            "/api/settings",
        ):
            self._send_json(404, {"ok": False, "error": "not_found"})
            return

        payload, error = self._read_json()
        if error:
            status = 413 if error == "bad_length" else 400
            self._send_json(status, {"ok": False, "error": error})
            return
        assert payload is not None

        identity = _validated_identity(self._init_data(payload))

        if parsed.path == "/api/session":
            if not identity:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            STORE.touch_identity(
                identity["user_id"],
                identity["username"],
                identity["name"],
                "webapp",
            )
            self._send_json(
                200,
                {
                    "ok": True,
                    "user": {
                        "id": identity["user_id"],
                        "name": identity["name"],
                        "username": identity["username"],
                    },
                },
            )
            return

        if parsed.path == "/api/settings":
            if not identity:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            user_id = identity["user_id"]
            updates: dict[str, object] = {}

            if "language" in payload:
                language = str(payload.get("language") or "").strip().lower()
                if language not in ("uk", "ru", "en"):
                    self._send_json(400, {"ok": False, "error": "bad_language"})
                    return
                updates["language"] = language

            if "preferred_stores" in payload:
                raw_stores_value = payload.get("preferred_stores")
                if not isinstance(raw_stores_value, list):
                    self._send_json(400, {"ok": False, "error": "bad_stores"})
                    return
                updates["preferred_stores"] = [
                    key
                    for key in (str(item).strip().lower() for item in raw_stores_value)
                    if key in STORES
                ]

            if "preferred_category" in payload:
                category_value = str(payload.get("preferred_category") or "").strip()
                if category_value not in SALE_CATEGORIES:
                    self._send_json(400, {"ok": False, "error": "bad_category"})
                    return
                updates["preferred_category"] = category_value

            if "alerts_enabled" in payload:
                updates["alerts_enabled"] = bool(payload.get("alerts_enabled"))

            settings = STORE.set_user_settings(user_id, **updates)
            STORE.touch_identity(
                identity["user_id"],
                identity["username"],
                identity["name"],
                "settings",
            )
            self._send_json(200, {"ok": True, "settings": settings})
            return

        if parsed.path == "/api/favorites":
            if not identity:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            user_id = identity["user_id"]
            action = str(payload.get("action") or "").strip().lower()
            key = str(payload.get("key") or "").strip()[:64]

            if action == "add":
                raw_product = payload.get("product")
                if not key or not isinstance(raw_product, dict):
                    self._send_json(400, {"ok": False, "error": "bad_product"})
                    return
                product = dict(raw_product)
                product["history_key"] = key
                added = FAVORITES.add(user_id, product)
                if not added:
                    count = FAVORITES.count(user_id)
                    error = "limit" if count >= FAVORITE_LIMIT else "bad_product"
                    self._send_json(400, {"ok": False, "error": error})
                    return
                keys = FAVORITES.keys(user_id)
                self._send_json(
                    200,
                    {"ok": True, "key": added, "keys": keys, "count": len(keys)},
                )
                return

            if action == "remove":
                if not key:
                    self._send_json(400, {"ok": False, "error": "missing_key"})
                    return
                removed = FAVORITES.remove(user_id, key)
                keys = FAVORITES.keys(user_id)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "removed": removed,
                        "keys": keys,
                        "count": len(keys),
                    },
                )
                return

            if action == "alert":
                if not key:
                    self._send_json(400, {"ok": False, "error": "missing_key"})
                    return
                mode = str(payload.get("mode") or "any").strip().lower()
                if mode not in ALERT_MODES:
                    self._send_json(400, {"ok": False, "error": "bad_mode"})
                    return
                target = payload.get("target_price")
                percent = payload.get("alert_percent")
                try:
                    target_value = (
                        float(target) if target not in (None, "") else None
                    )
                except (TypeError, ValueError):
                    self._send_json(400, {"ok": False, "error": "bad_target"})
                    return
                try:
                    percent_value = (
                        float(percent) if percent not in (None, "") else 0.0
                    )
                except (TypeError, ValueError):
                    self._send_json(400, {"ok": False, "error": "bad_percent"})
                    return
                if mode == "target" and (
                    target_value is None or target_value <= 0
                ):
                    self._send_json(400, {"ok": False, "error": "bad_target"})
                    return
                if mode == "percent" and not (1 <= percent_value <= 90):
                    self._send_json(400, {"ok": False, "error": "bad_percent"})
                    return
                saved = FAVORITES.set_alert(
                    user_id,
                    key,
                    mode=mode,
                    target_price=target_value,
                    alert_percent=percent_value,
                )
                if not saved:
                    self._send_json(404, {"ok": False, "error": "not_found"})
                    return
                self._send_json(
                    200, {"ok": True, "keys": FAVORITES.keys(user_id)}
                )
                return

            self._send_json(400, {"ok": False, "error": "bad_action"})
            return

        text = str(payload.get("text") or "").strip()[:2000]
        if len(text) < 3:
            self._send_json(400, {"ok": False, "error": "too_short"})
            return

        if not feedback_allowed(self._client_ip()):
            self._send_json(429, {"ok": False, "error": "too_many"})
            return

        category = str(payload.get("category") or "other")
        if category not in FEEDBACK_CATEGORIES:
            category = "other"
        if identity:
            user_id = identity["user_id"]
            username = identity["username"]
            name = identity["name"]
        else:
            user_id = str(payload.get("user_id") or "").strip()[:40]
            username = str(payload.get("username") or "").strip()[:120]
            name = str(payload.get("name") or "").strip()[:120]

        entry_id = STORE.add_feedback(
            user_id=user_id or None,
            username=username,
            name=name,
            category=category,
            text=text,
            source="miniapp",
            verified=bool(identity),
        )
        delivered, error = notify_admins(
            category,
            text,
            name,
            username,
            user_id,
            verified=bool(identity),
        )
        if delivered or entry_id:
            self._send_json(
                200,
                {"ok": True, "id": entry_id, "delivered": delivered},
            )
        else:
            self._send_json(503, {"ok": False, "error": error})


    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        params = parse_qs(parsed.query)
        if parsed.path == "/api/history":
            # Історії не потрібні координати й магазини, тому відповідаємо
            # одразу — без повільного визначення локації.
            key = (params.get("key") or [""])[0].strip()
            if not key:
                store = (params.get("store") or [""])[0].strip()
                url = (params.get("url") or [""])[0].strip()
                name = (params.get("name") or [""])[0].strip()
                if not store or not (url or name):
                    self._send_json(400, {"ok": False, "error": "missing_key"})
                    return
                key = product_key(store, url, name)
            try:
                days = int((params.get("days") or ["90"])[0])
            except ValueError:
                days = 90
            days = max(7, min(days, 400))
            stats = HISTORY.price_stats([key], days).get(key)
            self._send_json(
                200,
                {
                    "ok": True,
                    "key": key,
                    "days": days,
                    "stats": stats,
                    "insight": build_insight(stats, days=days) if stats else None,
                },
            )
            return

        if parsed.path == "/api/settings":
            identity = _validated_identity(self._init_data())
            if not identity:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            self._send_json(
                200,
                {
                    "ok": True,
                    "settings": STORE.get_user_settings(identity["user_id"]),
                },
            )
            return

        if parsed.path == "/api/favorites":
            # Обране не потребує координат — відповідаємо без read_location.
            identity = _validated_identity(self._init_data())
            if not identity:
                self._send_json(401, {"ok": False, "error": "unauthorized"})
                return
            user_id = identity["user_id"]
            keys_only = (params.get("keys") or [""])[0].strip().lower()
            if keys_only in ("1", "true", "yes"):
                keys = FAVORITES.keys(user_id)
                self._send_json(
                    200, {"ok": True, "keys": keys, "count": len(keys)}
                )
                return
            products = favorite_products(user_id)
            keys = [
                str(item.get("product_key") or "")
                for item in products
                if item.get("product_key")
            ]
            self._send_json(
                200,
                {
                    "ok": True,
                    "keys": keys,
                    "count": len(products),
                    "products": products,
                    "html": "".join(render_card(item) for item in products),
                },
            )
            return

        if parsed.path == "/api/product/details":
            # Деталі товару не потребують локації чи авторизації.
            url = (params.get("url") or [""])[0].strip()
            if not url:
                self._send_json(400, {"ok": False, "error": "missing_url"})
                return
            try:
                details = get_product_details(url)
            except Exception as exc:  # noqa: BLE001 — картка має працювати без деталей
                LOG.warning(f"[details] Помилка: {exc}")
                details = {"ok": False, "error": "failed"}
            self._send_json(200 if details.get("ok") else 400, details)
            return

        query = (params.get("q") or [""])[0].strip()
        active_tab = (params.get("tab") or ["search"])[0]
        if active_tab not in ("search", "sales", "feedback", "favorites"):
            active_tab = "search"
        category = (params.get("category") or ["dairy"])[0]
        if category not in SALE_CATEGORIES:
            category = "dairy"
        sale_filter = (params.get("sale") or ["all"])[0]
        sort_default = "discount" if active_tab == "sales" else "unit"
        sort_by = (params.get("sort") or [sort_default])[0]
        try:
            limit = int((params.get("limit") or [str(DEFAULT_RESULT_LIMIT)])[0])
        except ValueError:
            limit = DEFAULT_RESULT_LIMIT
        limit = max(5, min(limit, DEFAULT_RESULT_LIMIT))
        try:
            offset = int((params.get("offset") or ["0"])[0])
        except (TypeError, ValueError):
            offset = 0
        offset = max(0, offset)
        append = (params.get("append") or [""])[0].strip().lower() in {
            "1",
            "true",
            "yes",
        }

        raw_stores = params.get("stores")
        if raw_stores is None:
            selected_stores = list(STORES)
        else:
            selected_stores = [
                key for key in (v.strip().lower() for v in raw_stores)
                if key in STORES
            ]
            if not selected_stores:
                selected_stores = list(STORES)

        # Персоналізація: для звичайної сторінки (не AJAX) підставляємо
        # збережені магазини/категорію, якщо користувач не задав їх явно.
        page_identity: dict | None = None
        if parsed.path not in ("/api/search", "/api/sales"):
            page_identity = _validated_identity(self._init_data())
            if page_identity:
                saved_settings = STORE.get_user_settings(page_identity["user_id"])
                if raw_stores is None:
                    preferred = [
                        key
                        for key in (saved_settings.get("preferred_stores") or [])
                        if key in STORES
                    ]
                    if preferred:
                        selected_stores = preferred
                if "category" not in params:
                    saved_category = str(
                        saved_settings.get("preferred_category") or ""
                    )
                    if saved_category in SALE_CATEGORIES:
                        category = saved_category

        if active_tab in ("feedback", "favorites") and parsed.path not in (
            "/api/search",
            "/api/sales",
        ):
            # Цим вкладкам координати не потрібні — не чекаємо повільні API.
            location = {}
        else:
            location = read_location(params)

        products: list[dict] = []
        errors: list[tuple[str, str]] = []
        wants_html = (params.get("format") or [""])[0].strip().lower() == "html"
        if parsed.path == "/api/search":
            normalized_query = normalize_query(query)
            note_user_search()
            if normalized_query and not append:
                STORE.record_search_query(normalized_query)
            found, errors = find_products(
                query or "продукт", selected_stores, limit, location=location
            )
            products = [p.to_dict() for p in found]
            attach_insights(products)
            if wants_html:
                identity = _validated_identity(self._init_data())
                if identity:
                    mark_favorite_products(products, identity["user_id"])
            response: dict[str, object] = {
                "query": query,
                "errors": errors,
                "location": location,
            }
            if wants_html:
                # Клієнт малює картки з готового HTML, тож не дублюємо ще й
                # повний список товарів — це вдвічі менший розмір відповіді.
                response.update(
                    render_results_fragment(
                        "search",
                        query,
                        products,
                        errors,
                        selected_stores,
                        sale_filter,
                        sort_by,
                        location,
                        offset=offset,
                        append=append,
                    )
                )
            else:
                response["products"] = products
            payload = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self._send_bytes(200, payload)
            return

        if parsed.path == "/api/sales":
            note_user_search()
            found, errors = search_sales(
                category, selected_stores, limit, location=location
            )
            sale_products = [p.to_dict() for p in found]
            attach_insights(sale_products)
            if wants_html:
                identity = _validated_identity(self._init_data())
                if identity:
                    mark_favorite_products(sale_products, identity["user_id"])
            response = {
                "category": category,
                "errors": errors,
                "location": location,
            }
            if wants_html:
                response.update(
                    render_results_fragment(
                        "sales",
                        category,
                        sale_products,
                        errors,
                        selected_stores,
                        sale_filter,
                        sort_by,
                        location,
                        offset=offset,
                        append=append,
                    )
                )
            else:
                response["products"] = sale_products
            payload = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self._send_bytes(200, payload)
            return

        searched = active_tab == "sales" or (active_tab == "search" and bool(query))
        if searched:
            note_user_search()
            if active_tab == "sales":
                found, errors = search_sales(
                    category, selected_stores, limit, location=location
                )
            else:
                found, errors = find_products(
                    query, selected_stores, limit, location=location
                )
            products = [p.to_dict() for p in found]

        attach_insights(products)
        if products and page_identity:
            mark_favorite_products(products, page_identity["user_id"])
        feedback_prefill = (params.get("prefill") or [""])[0].strip()[:300]
        html = render_page(
            query=query,
            products=products,
            errors=errors,
            selected_stores=selected_stores,
            sale_filter=sale_filter,
            sort_by=sort_by,
            searched=searched,
            limit=limit,
            active_tab=active_tab,
            category=category,
            location=location,
            feedback_prefill=feedback_prefill,
        )
        body = html.encode("utf-8")
        self._send_bytes(200, body, "text/html; charset=utf-8")

    def log_message(self, fmt: str, *args) -> None:
        pass
