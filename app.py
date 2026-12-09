# -*- coding: utf-8 -*-
"""
Веб-сервер та інтерфейс Telegram Mini App для пошуку найвигідніших продуктів.

Запуск:
    python app.py
"""
from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from price_finder import (
    SALE_CATEGORIES,
    STORES,
    find_products,
    resolve_location,
    search_sales,
)
from price_history import PriceHistory, build_insight, product_key
from favorites import ALERT_MODES, FAVORITE_LIMIT, FavoriteStore
from stats_store import StatsStore, parse_admin_ids
from telegram_auth import validate_init_data

HOST = "0.0.0.0"
PORT = 8000
PAGE_SIZE = 12

# Популярні запити для підказок під рядком пошуку.
POPULAR_QUERIES = [
    "молоко",
    "яйця",
    "банани",
    "огірки",
    "курка",
    "сир",
    "картопля",
    "помідори",
]

STORE_LABELS = {key: value[0] for key, value in STORES.items()}

FORM_HINTS = {
    "свіжий": ("свіжий", "hint-fresh"),
    "солений": ("солений", "hint-salted"),
    "маринований": ("маринований", "hint-marinated"),
    "консервований": ("консерви", "hint-other"),
    "квашений": ("квашений", "hint-other"),
    "сушений": ("сушений", "hint-dried"),
    "швидкозаморожений": ("заморожений", "hint-other"),
}

SALE_LABELS = {
    "weighted": "на вагу",
    "piece": "штучно",
    "packed": "упаковка",
}
SALE_CLASS = {
    "weighted": "tag-weight",
    "piece": "tag-piece",
    "packed": "tag-packed",
}

FEEDBACK_CATEGORIES = {
    "idea": "💡 Ідея",
    "bug": "🐛 Несправність",
    "other": "✍️ Інше",
}

# Обмеження проти спаму публічної форми відгуків.
FEEDBACK_WINDOW = 600  # секунд
FEEDBACK_MAX = 10  # повідомлень з однієї адреси за вікно
_feedback_lock = threading.Lock()
_feedback_hits: dict[str, list[float]] = defaultdict(list)

# Спільне сховище користувачів, подій і відгуків. Підключення ліниве:
# якщо база тимчасово недоступна, пошук цін продовжує працювати.
STORE = StatsStore(admin_ids=parse_admin_ids())

# Історія цін: підключення так само ліниве, щоб пошук не залежав від БД.
HISTORY = PriceHistory()

# Обране та сповіщення про зниження ціни.
FAVORITES = FavoriteStore()


def feedback_allowed(address: str) -> bool:
    """Пропускає не більше FEEDBACK_MAX відгуків за FEEDBACK_WINDOW секунд."""
    now = time.time()
    key = address or "unknown"
    with _feedback_lock:
        stamps = [stamp for stamp in _feedback_hits.get(key, []) if now - stamp < FEEDBACK_WINDOW]
        if len(stamps) >= FEEDBACK_MAX:
            _feedback_hits[key] = stamps
            return False
        stamps.append(now)
        _feedback_hits[key] = stamps
        return True


def _bot_token() -> str:
    """Токен бота: змінна оточення або локальний bot_token.txt."""
    token = (os.getenv("BOT_TOKEN") or "").strip()
    if token:
        return token
    token_file = Path(__file__).resolve().parent / "bot_token.txt"
    try:
        if token_file.exists():
            return token_file.read_text(encoding="utf-8-sig").strip()
    except OSError as exc:
        print(f"[feedback] Не вдалося прочитати bot_token.txt: {exc}", flush=True)
    return ""


def notify_admins(
    category: str,
    text: str,
    name: str,
    username: str,
    user_id: str,
    verified: bool = False,
) -> tuple[bool, str]:
    """Надіслати відгук адміністраторам через Telegram Bot API.

    Працює незалежно від того, як відкрито Mini App (кнопка, меню чи пряме
    посилання), тому не покладається на ``Telegram.WebApp.sendData()``.
    """
    token = _bot_token()
    if not token:
        return False, "no_token"
    admins = parse_admin_ids()
    if not admins:
        return False, "no_admins"

    label = FEEDBACK_CATEGORIES.get(category, FEEDBACK_CATEGORIES["other"])
    who = name or "Невідомий"
    if username:
        who += f" (@{username})"
    if user_id:
        who += f" · id {user_id}"
    if verified:
        who += " · ✅ Telegram"
    message = (
        f"💬 <b>Новий відгук з Mini App</b> [{label}]\n"
        f"Від: {html_lib.escape(who)}\n\n"
        f"{html_lib.escape(text)}"
    )
    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    delivered = False
    for admin_id in sorted(admins):
        body = urlencode(
            {
                "chat_id": admin_id,
                "text": message,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            }
        ).encode("utf-8")
        request = urllib.request.Request(api_url, data=body, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if 200 <= response.status < 300:
                    delivered = True
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            print(f"[feedback] Не вдалося повідомити {admin_id}: {exc}", flush=True)
    return (True, "") if delivered else (False, "delivery_failed")


def _validated_identity(init_data: str) -> dict | None:
    """Розібрати ``initData`` і повернути дані користувача, якщо підпис валідний."""
    init_data = (init_data or "").strip()
    if not init_data:
        return None
    token = _bot_token()
    if not token:
        return None
    validated = validate_init_data(init_data, token)
    if not validated:
        return None
    user = validated.get("user") or {}
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return None
    name = " ".join(
        part
        for part in (user.get("first_name"), user.get("last_name"))
        if part
    ).strip()
    return {
        "user_id": user_id[:40],
        "username": str(user.get("username") or "")[:120],
        "name": (name or "Невідомий")[:120],
        "user": user,
    }


def local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return ""
    finally:
        sock.close()


def esc(text) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def location_controls(location: dict | None) -> str:
    """Кнопка «Шукати біля мене» та приховані координати.

    Поля вводу адреси немає — єдина дія для вибору місця це геолокація.
    """
    loc = location or {}
    source = loc.get("source")
    active = source == "geo"
    # Координати передаємо далі лише тоді, коли вони справді від користувача.
    lat_value = loc.get("lat") if source in ("geo", "address") else ""
    lon_value = loc.get("lon") if source in ("geo", "address") else ""
    address_value = (loc.get("address") or "") if source == "address" else ""
    button_class = "near-btn is-active" if active else "near-btn"
    label = "Шукаємо біля вас" if active else "Шукати біля мене"
    icon = "🟢" if active else "📍"
    return f"""
      <div class="near-row">
        <button class="{button_class}" type="button" id="near-btn">
          <span class="near-ico">{icon}</span>
          <span class="near-text">{label}</span>
          <span class="near-spinner" aria-hidden="true"></span>
        </button>
        <input type="hidden" name="address" value="{esc(address_value)}">
        <input type="hidden" class="loc-lat" name="lat" value="{esc(lat_value)}">
        <input type="hidden" class="loc-lon" name="lon" value="{esc(lon_value)}">
      </div>
      <div class="location-status" role="status"></div>
    """


def location_banner(location: dict | None) -> str:
    """Показуємо, з яких магазинів узято ціни та асортимент."""
    if not location:
        return ""

    def label(item: dict) -> str:
        parts = [
            str(item.get(key) or "")
            for key in ("name", "city", "address")
            if item.get(key)
        ]
        # Назва часто вже містить адресу — не дублюємо її.
        where = parts[0] if parts else ""
        for part in parts[1:]:
            if part not in where:
                where = " ".join(filter(None, (where, part)))
        distance = item.get("distance_km")
        dist = f" · ~{distance} км" if distance is not None else ""
        return f"<b>{esc(where or 'найближчий магазин')}</b>{dist}"

    lines: list[str] = []
    branches = location.get("branches") or []
    if not branches and location.get("branch"):
        branches = [location["branch"]]
    if branches:
        lines.append("Сільпо: " + ", ".join(label(branch) for branch in branches))
    for key, title in (("atb", "АТБ"), ("varus", "Варус"), ("novus", "Новус")):
        shop = location.get(key)
        if shop:
            lines.append(f"{title}: {label(shop)}")

    if lines:
        how = {
            "geo": "за вашою геолокацією",
            "address": "за вказаною адресою",
            "center": "за центром Києва (геолокацію не вказано)",
        }.get(location.get("source", ""), "")
        text = "📍 Обрано найближчі магазини" + (f" ({how})" if how else "") + ": " + "; ".join(lines) + "."
        if location.get("source") == "center":
            text += " Натисніть «Шукати біля мене», щоб уточнити магазини."
    else:
        text = "📍 Не вдалося визначити найближчі магазини — використовуються стандартні каталоги."
    text += (
        " Ціни беруться з онлайн-каталогів обраних магазинів; "
        "офлайн-акції на полиці можуть відрізнятися. "
        "Для Траш і Велмарт — ціни сайту без прив'язки до магазину."
    )
    if location.get("address"):
        text += f" Введена адреса: <b>{esc(location['address'])}</b>."
    return f"<div class='location-banner'>{text}</div>"


def read_location(params: dict) -> dict:
    """Безпечно визначити координати й найближче відділення."""
    lat = (params.get("lat") or [""])[0].strip()
    lon = (params.get("lon") or [""])[0].strip()
    address = (params.get("address") or [""])[0].strip()
    try:
        return resolve_location(lat, lon, address)
    except Exception as exc:  # noqa: BLE001 — пошук має працювати і без API відділень
        print(f"[location] Не вдалося визначити відділення: {exc}", flush=True)
        return {
            "lat": "",
            "lon": "",
            "address": address,
            "source": "center",
            "branch": None,
            "branches": [],
        }


def price_text(product: dict) -> str:
    if product.get("price_unit") == "кг":
        return f"{product['price']:.2f} <small>грн/кг</small>"
    return f"{product['price']:.2f} <small>грн</small>"


def sparkline(points: list[dict] | None, width: float = 66, height: float = 22) -> str:
    """Компактний SVG-графік історії ціни без JavaScript."""
    values: list[float] = []
    for point in points or []:
        try:
            values.append(float(point.get("value")))
        except (TypeError, ValueError):
            continue
    if len(values) < 2:
        return ""
    pad = 2.5
    low, high = min(values), max(values)
    span = high - low
    step = (width - 2 * pad) / (len(values) - 1)
    coords: list[str] = []
    for index, value in enumerate(values):
        x = pad + index * step
        if span <= 0:
            y = height / 2
        else:
            y = height - pad - (height - 2 * pad) * ((value - low) / span)
        coords.append(f"{x:.1f},{y:.1f}")
    label = f"Динаміка ціни: від {low:.2f} до {high:.2f} грн"
    return (
        f"<svg class='spark' viewBox='0 0 {width:g} {height:g}' role='img' "
        f"aria-label='{esc(label)}'>"
        f"<polyline points='{' '.join(coords)}'/></svg>"
    )


def render_insight(insight: dict | None) -> str:
    """Бейдж і графік на картці товару."""
    if not isinstance(insight, dict) or not insight:
        return ""
    verdict = str(insight.get("verdict") or "neutral")
    if verdict not in ("buy", "good", "wait", "neutral"):
        verdict = "neutral"
    label = esc(insight.get("label") or "")
    note = esc(insight.get("note") or "")
    title = esc(insight.get("title") or label)
    spark = sparkline(insight.get("points"))
    note_html = f"<span class='insight-note'> · {note}</span>" if note else ""
    return (
        f"<div class='insight insight-{verdict}' title='{title}'>"
        f"{spark}<span class='insight-text'><b>{label}</b>{note_html}</span>"
        "</div>"
    )


def attach_insights(products: list[dict]) -> list[dict]:
    """Додати історію цін до товарів перед рендером або JSON-відповіддю."""
    if products:
        HISTORY.stats_for_products(products)
    return products


def favorite_payload(product: dict) -> dict:
    """Дані товару, які Mini App надсилає в обране."""
    return {
        "store": product.get("store") or "",
        "name": product.get("name") or "",
        "url": product.get("url") or "",
        "price": product.get("price") or 0,
        "old_price": product.get("old_price"),
        "unit_price": product.get("unit_price"),
        "unit_label": product.get("unit_label") or "",
        "price_unit": product.get("price_unit") or "шт",
        "image": product.get("image") or "",
        "weight": product.get("weight") or "",
        "sale_type": product.get("sale_type") or "packed",
        "form": product.get("form") or "свіжий",
        "on_sale": bool(product.get("on_sale")),
        "discount_percent": product.get("discount_percent") or 0,
    }


def favorite_key(product: dict) -> str:
    key = str(product.get("history_key") or product.get("product_key") or "")
    if key:
        return key
    return product_key(
        product.get("store"),
        product.get("url"),
        product.get("name"),
    )


def favorite_products(user_id: str, limit: int = FAVORITE_LIMIT) -> list[dict]:
    """Товари з обраного, готові до рендеру карток."""
    if not user_id:
        return []
    items = FAVORITES.list(user_id, limit)
    attach_insights(items)
    return items


def mark_favorite_products(products: list[dict], user_id: str) -> None:
    """Позначити товари з пошуку/акцій, які вже є в обраному."""
    if not products or not user_id:
        return
    meta = {
        str(item.get("product_key") or ""): item
        for item in FAVORITES.list(user_id, FAVORITE_LIMIT)
    }
    if not meta:
        return
    for product in products:
        item = meta.get(favorite_key(product))
        if not item:
            continue
        product["is_favorite"] = True
        product["alert_mode"] = item.get("alert_mode") or "any"
        product["target_price"] = item.get("target_price")
        product["alert_percent"] = item.get("alert_percent") or 0


def render_favorite_button(product: dict) -> str:
    """Сердечко «додати / прибрати з обраного»."""
    key = favorite_key(product)
    if not key:
        return ""
    active = bool(product.get("is_favorite"))
    payload = favorite_payload(product)
    label = "Прибрати з обраного" if active else "Додати в обране"
    pressed = "true" if active else "false"
    return (
        f"<button class='fav-btn{' is-active' if active else ''}' type='button' "
        f"data-fav-key='{esc(key)}' "
        f"data-fav='{esc(json.dumps(payload, ensure_ascii=False))}' "
        f"aria-pressed='{pressed}' aria-label='{label}' title='{label}'>"
        f"{'♥' if active else '♡'}</button>"
    )


def render_alert_button(product: dict) -> str:
    """Кнопка налаштування сповіщення для товару в обраному."""
    if not product.get("is_favorite"):
        return ""
    key = favorite_key(product)
    if not key:
        return ""
    settings = {
        "mode": product.get("alert_mode") or "any",
        "target": product.get("target_price"),
        "percent": product.get("alert_percent") or 0,
        "name": product.get("name") or "",
        "price": product.get("price") or 0,
    }
    return (
        f"<button class='alert-btn' type='button' "
        f"data-alert-key='{esc(key)}' "
        f"data-alert='{esc(json.dumps(settings, ensure_ascii=False))}' "
        "title='Налаштувати сповіщення' "
        "aria-label='Налаштувати сповіщення'>🔔</button>"
    )


def render_card(product: dict) -> str:
    unit_price = product.get("unit_price")
    if unit_price is not None:
        up_html = (
            "<span class='unit'>"
            f"{unit_price:.2f} {esc(product.get('unit_label'))}"
            "</span>"
        )
    else:
        up_html = "<span class='unit unit-muted'>ціна за кг не вказана</span>"

    old = product.get("old_price")
    old_html = f"<span class='old'>{old:.2f} грн</span>" if old is not None else ""
    discount = product.get("discount_percent") or 0
    discount_html = f"<span class='discount'>−{discount:g}%</span>" if discount else ""
    action_badge = (
        "<span class='tag tag-action'>акція</span>"
        if product.get("on_sale") and not discount else ""
    )
    channel_html = ""
    if product.get("on_sale") or discount:
        channel = product.get("sale_channel") or "онлайн"
        channel_html = (
            "<span class='tag tag-channel' "
            "title='Ціна з онлайн-каталогу; у магазині акція може відрізнятися'>"
            f"знижка {esc(channel)}</span>"
        )

    insight_html = render_insight(product.get("insight"))

    note = product.get("price_note") or ""
    note_html = f"<div class='price-note'>ℹ️ {esc(note)}</div>" if note else ""

    sale = product.get("sale_type", "packed")
    form = product.get("form", "свіжий")
    form_label, form_class = FORM_HINTS.get(form, (form, "hint-other"))

    weight = product.get("weight") or ""
    weight_html = f"<span class='weight'>{esc(weight)}</span>" if weight else ""

    image = product.get("image") or ""
    if image:
        img_html = (
            f"<img src='{esc(image)}' alt='{esc(product['name'])}' loading='lazy' decoding='async' "
            "onerror=\"this.style.display='none';this.nextElementSibling.style.display='grid'\">"
            "<span class='img-fallback' aria-hidden='true'>🛍️</span>"
        )
    else:
        img_html = "<span class='img-fallback' style='display:grid' aria-hidden='true'>🛍️</span>"

    url = product.get("url") or ""
    if url:
        link = (
            f"<a class='go' data-ext-url='{esc(url)}' href='{esc(url)}' "
            "target='_blank' rel='noopener noreferrer' title='Відкрити товар у магазині'>↗</a>"
        )
    else:
        link = "<span class='go go-muted' title='Посилання немає'>↗</span>"

    fav_button = render_favorite_button(product)
    alert_button = render_alert_button(product)
    share_payload = {
        "name": product.get("name") or "",
        "store": product.get("store") or "",
        "price": product.get("price") or 0,
        "old_price": product.get("old_price"),
        "url": product.get("url") or "",
    }
    share_button = (
        "<button class='share-btn' type='button' "
        f"data-share='{esc(json.dumps(share_payload, ensure_ascii=False))}' "
        "title='Поділитися' aria-label='Поділитися'>⤴</button>"
    )

    return f"""
    <article class="card">
      <div class="thumb">{img_html}</div>
      <div class="body">
        <div class="tags">
          <span class="store">{esc(product['store'])}</span>
          <span class="tag {SALE_CLASS.get(sale, 'tag-packed')}">{esc(SALE_LABELS.get(sale, sale))}</span>
          <span class="hint {form_class}">{esc(form_label)}</span>
          {action_badge}
          {channel_html}
        </div>
        <div class="name" title="{esc(product['name'])}">{esc(product['name'])}</div>
        <div class="meta">{weight_html}{up_html}</div>
        {insight_html}
        {note_html}
        <div class="bottom">
          <div class="prices">{price_text(product)}{old_html}{discount_html}</div>
          <div class="actions">
            {alert_button}
            {fav_button}
            {share_button}
            {link}
          </div>
        </div>
      </div>
    </article>
    """


def custom_select(
    field: str,
    title: str,
    prefix: str,
    options: list[tuple[str, str]],
    current: str,
) -> str:
    """Красивий селектор у стилі Mini App (відкриває нижню панель)."""
    if not options:
        options = [("", "")]
    labels = dict(options)
    current_label = labels.get(current, options[0][1])
    options_json = esc(json.dumps(options, ensure_ascii=False))
    return f"""
      <div class="select" data-select data-title="{esc(title)}" data-options="{options_json}">
        <button class="select-btn" type="button" aria-haspopup="listbox">
          <span class="select-prefix">{esc(prefix)}</span>
          <span class="select-value">{esc(current_label)}</span>
          <span class="select-chevron" aria-hidden="true">▾</span>
        </button>
        <input type="hidden" name="{esc(field)}" value="{esc(current)}">
      </div>
    """


def filter_and_sort_products(
    products: list[dict],
    sale_filter: str = "all",
    sort_by: str = "unit",
) -> list[dict]:
    """Відфільтрувати та відсортувати товари для карток і JSON-відповіді."""
    shown = [
        p
        for p in products
        if sale_filter == "all" or p.get("sale_type") == sale_filter
    ]
    if sort_by == "price":
        shown.sort(key=lambda p: (p.get("price") or 0, p.get("unit_price") or 0))
    elif sort_by == "discount":
        shown.sort(
            key=lambda p: (
                -(p.get("discount_percent") or 0),
                p.get("price") or 0,
            )
        )
    elif sort_by == "name":
        shown.sort(key=lambda p: p.get("name", "").lower())
    else:
        shown.sort(
            key=lambda p: (
                p.get("unit_price") is None,
                p.get("unit_price") or 0,
                p.get("price") or 0,
            )
        )
    return shown


def render_empty_state(active_tab: str, query: str = "") -> str:
    """Порожній стан з підказкою, що робити далі."""
    if active_tab == "sales":
        return (
            "<div class='empty'><div class='empty-ico'>🏷️</div>"
            "<h3>Акцій не знайдено</h3>"
            "<p>Спробуйте іншу категорію або виберіть більше магазинів.</p></div>"
        )
    q = (query or "").strip()
    action = ""
    if q:
        href = "/?" + urlencode(
            {"tab": "feedback", "prefill": f"Не знайшов у пошуку: {q}"}
        )
        action = (
            f"<a class='empty-action' href='{esc(href)}'>"
            "Запропонувати товар</a>"
        )
    return (
        "<div class='empty'><div class='empty-ico'>🔎</div>"
        "<h3>Нічого не знайшлося</h3>"
        "<p>Спробуйте інший запит або виберіть більше магазинів.</p>"
        f"{action}</div>"
    )


def render_more_button(shown_count: int) -> str:
    """Кнопка «Показати ще», якщо результатів більше за один екран."""
    if shown_count <= PAGE_SIZE:
        return ""
    return (
        f"<button class='more' id='more' type='button'>Показати ще "
        f"({shown_count - PAGE_SIZE})</button>"
    )


def render_summary_html(
    shown_count: int,
    active_tab: str,
    store_count: int,
) -> str:
    """Короткий підсумок: скільки товарів знайдено і в яких магазинах."""
    what = "акційних товарів" if active_tab == "sales" else "товарів"
    return (
        "<div class='summary'>"
        f"<b>{shown_count}</b> {what} · "
        f"<b>{store_count}</b> магазинів"
        "</div>"
    )


def render_errors_html(errors: list[tuple[str, str]]) -> str:
    """Повідомлення про помилки магазинів."""
    if not errors:
        return ""
    items = "".join(
        f"<li><b>{esc(store)}</b>: {esc(msg)}</li>" for store, msg in errors
    )
    return (
        "<div class='alert'><b>Не вдалося отримати дані:</b>"
        f"<ul>{items}</ul></div>"
    )


def render_results_fragment(
    active_tab: str,
    query: str,
    products: list[dict],
    errors: list[tuple[str, str]],
    selected_stores: list[str],
    sale_filter: str = "all",
    sort_by: str = "unit",
    location: dict | None = None,
) -> dict:
    """HTML-фрагмент результатів для живого пошуку."""
    shown = filter_and_sort_products(products, sale_filter, sort_by)
    cards = "\n".join(render_card(p) for p in shown)
    if not shown:
        cards = render_empty_state(active_tab, query)
    return {
        "html": cards,
        "summary_html": render_summary_html(
            len(shown), active_tab, len(selected_stores)
        ),
        "errors_html": render_errors_html(errors),
        "more_html": render_more_button(len(shown)),
        "location_html": location_banner(location),
        "count": len(shown),
    }


def render_page(
    query: str = "",
    products: list[dict] | None = None,
    errors: list[tuple[str, str]] | None = None,
    selected_stores: list[str] | None = None,
    sale_filter: str = "all",
    sort_by: str = "unit",
    searched: bool = False,
    limit: int = 20,
    active_tab: str = "search",
    category: str = "dairy",
    location: dict | None = None,
    feedback_prefill: str = "",
) -> str:
    products = products or []
    errors = errors or []
    if selected_stores is None:
        selected_stores = list(STORES)

    store_checks = "".join(
        f"""<label class="chip"><input type="checkbox" name="stores" value="{key}"
        {'checked' if key in selected_stores else ''}><span>{esc(label)}</span></label>"""
        for key, label in STORE_LABELS.items()
    )

    sale_select = custom_select(
        "sale",
        "Тип продажу",
        "Тип",
        [("all", "усі"), *SALE_LABELS.items()],
        sale_filter,
    )
    sort_select = custom_select(
        "sort",
        "Сортування",
        "Сортування",
        [
            ("unit", "ціна за кг/л"),
            ("price", "від найнижчої ціни до найвищої"),
            ("discount", "найбільша знижка"),
            ("name", "назва"),
        ],
        sort_by,
    )
    category_select = custom_select(
        "category",
        "Категорія",
        "Категорія",
        [(key, label) for key, (label, _) in SALE_CATEGORIES.items()],
        category,
    )
    feedback_category_select = custom_select(
        "category",
        "Тип повідомлення",
        "Тип",
        list(FEEDBACK_CATEGORIES.items()),
        "idea",
    )

    shown = filter_and_sort_products(products, sale_filter, sort_by)

    cards = "\n".join(render_card(p) for p in shown)
    if searched and not shown:
        cards = render_empty_state(active_tab, query)

    more_button = render_more_button(len(shown))

    errors_html = render_errors_html(errors)

    summary = ""
    if searched:
        summary = render_summary_html(len(shown), active_tab, len(selected_stores))

    search_form = f"""
    <form class="search" id="search-form" method="get" action="/"
          data-live data-tab="search" novalidate>
      <input type="hidden" name="tab" value="search">
      {location_controls(location)}
      <div class="line">
        <div class="input-wrap">
          <span class="ico">🔍</span>
          <input type="text" name="q" id="search-input" value="{esc(query)}"
                 placeholder="Наприклад: молоко, огірок, банани"
                 autocomplete="off" autocapitalize="off" spellcheck="false"
                 enterkeyhint="search">
        </div>
        {sale_select}
        {sort_select}
        <input type="hidden" name="limit" value="{limit}">
        <button class="submit" id="submit-btn" type="submit" data-i18n="search_btn">Знайти</button>
      </div>
      <div class="suggest" id="search-suggest" hidden></div>
      <div class="chips">{store_checks}</div>
    </form>
    """

    sales_form = f"""
    <form class="search" id="sales-form" method="get" action="/"
          data-live data-tab="sales" novalidate>
      <input type="hidden" name="tab" value="sales">
      {location_controls(location)}
      <div class="line">
        {category_select}
        {sort_select}
        <input type="hidden" name="limit" value="{limit}">
        <button class="submit" id="sales-btn" type="submit" data-i18n="sales_btn">Показати акції</button>
      </div>
      <div class="chips">{store_checks}</div>
    </form>
    """

    feedback_form = f"""
    <form class="search feedback" id="feedback-form">
      <div class="line">
        {feedback_category_select}
        <button class="submit" id="feedback-btn" type="submit" data-i18n="feedback_btn">Надіслати</button>
      </div>
      <textarea id="feedback-text" name="text" rows="4" maxlength="2000"
                placeholder="Напишіть ідею або опишіть, що працює неправильно...">{esc(feedback_prefill)}</textarea>
      <div class="form-status" id="feedback-status" role="status"></div>
      <p class="form-note">Повідомлення надійде адміністратору через бота.</p>
    </form>
    """

    if active_tab == "feedback":
        active_form = feedback_form
    elif active_tab == "sales":
        active_form = sales_form
    elif active_tab == "favorites":
        active_form = ""
    else:
        active_form = search_form

    if active_tab == "feedback":
        tip_text = (
            "<b>Маєте пропозицію?</b> Розкажіть про ідею або повідомте про помилку — "
            "ми обов'язково розглянемо ваш відгук."
        )
    elif active_tab == "sales":
        tip_text = (
            "<b>Акції:</b> показано товари зі знижкою у вибраних магазинах. "
            "Бейдж «знижка онлайн» означає ціну з онлайн-каталогу — "
            "офлайн-акція в самому магазині може бути іншою."
        )
    elif active_tab == "favorites":
        tip_text = (
            "<b>Обране:</b> натисніть ♡ на картці товару, щоб стежити за ціною. "
            "Бот повідомить, коли ціна знизиться. 🔔 на картці в обраному "
            "змінює умову сповіщення."
        )
    else:
        tip_text = (
            "<b>Як читати:</b> «на вагу» — ціна за 1 кг, «упаковка» — фасований товар. "
            "«Знижка онлайн» — ціна з сайту/застосунку, не з полиці. "
            "Типове сортування — ціна за кг/л."
        )

    def tab_url(tab: str) -> str:
        if tab in ("feedback", "favorites"):
            return f"/?tab={tab}"
        params: dict[str, object] = {
            "tab": tab,
            "sort": sort_by,
            "limit": limit,
            "stores": selected_stores,
        }
        if tab == "search":
            params["q"] = query
            params["sale"] = sale_filter
        else:
            params["category"] = category
        loc = location or {}
        if loc.get("address"):
            params["address"] = loc["address"]
        if loc.get("source") == "geo" and loc.get("lat") and loc.get("lon"):
            params["lat"] = loc["lat"]
            params["lon"] = loc["lon"]
        return "/?" + urlencode(params, doseq=True)

    location_banner_html = (
        ""
        if active_tab in ("feedback", "favorites")
        else f"<div id='location-banner'>{location_banner(location)}</div>"
    )

    favorites_panel = f"""
    <section class="favorites-panel" id="favorites-panel">
      <div class="form-status" id="favorites-status" role="status">Завантажуємо обране…</div>
      <div class="grid" id="favorites-grid"></div>
    </section>
    """
    if active_tab == "favorites":
        main_content = favorites_panel
    else:
        main_content = (
            f'<div class="grid" id="grid">{cards}</div>\n'
            f'<div id="more-wrap">{more_button}</div>'
        )

    tabs_html = f"""
    <nav class="tabs" aria-label="Розділи">
      <a class="tab {'active' if active_tab == 'search' else ''}" data-tab-link="search"
         href="{esc(tab_url('search'))}">
        <span class="tab-ico">🔍</span><span data-i18n="tab_search">Пошук</span>
      </a>
      <a class="tab {'active' if active_tab == 'sales' else ''}" data-tab-link="sales"
         href="{esc(tab_url('sales'))}">
        <span class="tab-ico">🏷️</span><span data-i18n="tab_sales">Акції</span>
      </a>
      <a class="tab {'active' if active_tab == 'favorites' else ''}" data-tab-link="favorites"
         href="{esc(tab_url('favorites'))}">
        <span class="tab-ico">⭐</span><span data-i18n="tab_favorites">Обране</span>
      </a>
      <a class="tab {'active' if active_tab == 'feedback' else ''}" data-tab-link="feedback"
         href="{esc(tab_url('feedback'))}">
        <span class="tab-ico">💬</span><span data-i18n="tab_feedback">Відгук</span>
      </a>
    </nav>
    """

    return f"""<!doctype html>
<html lang="uk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no">
<meta name="color-scheme" content="dark light">
<title>Де дешевше — Mini App</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root {{
    --bg: #0b1020;
    --surface: rgba(255,255,255,.055);
    --surface-2: rgba(255,255,255,.085);
    --border: rgba(255,255,255,.10);
    --text: #eef2ff;
    --muted: #94a0bd;
    --green: #34d399;
    --accent: #7c5cff;
    --amber: #fbbf24;
    --blue: #60a5fa;
    --rose: #fca5a5;
    --shadow: 0 18px 50px rgba(0,0,0,.35);
    --radius: 18px;
  }}
  body[data-theme="light"] {{
    --bg: #f4f6fb;
    --surface: #fff;
    --surface-2: #f4f7fc;
    --border: #e1e7f0;
    --text: #17213a;
    --muted: #6c7891;
    --green: #059669;
    --shadow: 0 12px 32px rgba(23,33,58,.08);
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ min-height: 100%; }}
  body {{
    margin: 0; color: var(--text);
    background:
      radial-gradient(1100px 500px at 8% -8%, rgba(124,92,255,.22), transparent 60%),
      radial-gradient(900px 480px at 100% 0%, rgba(16,185,129,.18), transparent 55%),
      var(--bg);
    font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;
    font-size: 15px; line-height: 1.45;
    padding-bottom: calc(76px + env(safe-area-inset-bottom));
    transition: background .25s, color .25s;
  }}
  a {{ color: inherit; }}
  .shell {{ max-width: 1180px; margin: 0 auto; padding: 0 18px; }}
  header {{ padding: 18px 0 10px; }}
  .head-row {{ display: flex; align-items: center; justify-content: space-between; gap: 12px; }}
  .head-actions {{ display: flex; align-items: center; gap: 8px; }}
  .brand {{ display: flex; align-items: center; gap: 12px; }}
  .logo {{
    width: 42px; height: 42px; border-radius: 14px; display: grid; place-items: center;
    background: linear-gradient(135deg, var(--green), var(--accent));
    box-shadow: 0 8px 24px rgba(52,211,153,.25); font-size: 20px;
  }}
  h1 {{ margin: 0; font-size: 22px; letter-spacing: -.02em; }}
  .sub {{ margin: 2px 0 0; color: var(--muted); font-size: 12px; }}
  .theme {{
    width: 40px; height: 40px; border-radius: 12px; border: 1px solid var(--border);
    background: var(--surface); color: var(--text); font-size: 18px; cursor: pointer;
    display: grid; place-items: center;
  }}
  .search {{
    margin-top: 14px; padding: 14px; border: 1px solid var(--border);
    border-radius: var(--radius); background: var(--surface);
    backdrop-filter: blur(18px); box-shadow: var(--shadow);
  }}
  .line {{ display: flex; flex-wrap: wrap; gap: 10px; }}
  .input-wrap {{ position: relative; flex: 1 1 280px; }}
  .input-wrap .ico {{ position: absolute; left: 14px; top: 50%; transform: translateY(-50%); color: var(--muted); }}
  input[type=text] {{
    width: 100%; padding: 13px 14px 13px 40px; border-radius: 13px;
    border: 1px solid var(--border); background: var(--surface-2);
    color: var(--text); font-size: 16px; outline: none;
  }}
  input[type=text]:focus {{ border-color: var(--green); box-shadow: 0 0 0 3px rgba(52,211,153,.16); }}
  input[type=text]::placeholder {{ color: var(--muted); }}
  .select {{ position: relative; flex: 1 1 170px; }}
  .select-btn {{
    width: 100%; display: flex; align-items: center; gap: 8px;
    padding: 13px 14px; border-radius: 13px; border: 1px solid var(--border);
    background: var(--surface-2); color: var(--text); font: inherit; font-size: 14px;
    text-align: left; cursor: pointer; outline: none;
  }}
  .select-btn:focus-visible {{ border-color: var(--green); box-shadow: 0 0 0 3px rgba(52,211,153,.16); }}
  .select-prefix {{ color: var(--muted); font-size: 12px; white-space: nowrap; }}
  .select-value {{ font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .select-chevron {{ margin-left: auto; color: var(--muted); font-size: 12px; }}
  .submit {{
    border: 0; border-radius: 13px; padding: 13px 22px; font-weight: 700; font-size: 15px;
    color: #061a14; cursor: pointer; white-space: nowrap;
    background: linear-gradient(135deg, #6ee7b7, #34d399);
    box-shadow: 0 8px 24px rgba(52,211,153,.25);
  }}
  .chips {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }}
  .chip {{ position: relative; cursor: pointer; }}
  .chip input {{ position: absolute; opacity: 0; pointer-events: none; }}
  .chip span {{
    display: inline-block; padding: 7px 13px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--surface-2);
    color: var(--muted); font-size: 13px;
  }}
  .chip input:checked + span {{
    color: #061a14; border-color: transparent; font-weight: 700;
    background: linear-gradient(135deg, #6ee7b7, #34d399);
  }}
  .tip {{
    margin: 14px 0; padding: 11px 14px; border-radius: 14px;
    border: 1px solid rgba(52,211,153,.2); background: rgba(52,211,153,.07);
    color: var(--muted); font-size: 12.5px;
  }}
  .tip b {{ color: var(--text); }}
  .near-row {{ margin-bottom: 12px; }}
  .near-btn {{
    width: 100%; display: flex; align-items: center; justify-content: center; gap: 10px;
    padding: 14px 18px; border-radius: 14px; cursor: pointer; font: inherit;
    font-size: 15px; font-weight: 800; color: var(--text);
    border: 1px solid rgba(52,211,153,.35);
    background: linear-gradient(135deg, rgba(52,211,153,.18), rgba(124,92,255,.12));
    transition: transform .15s, box-shadow .2s, background .2s, color .2s;
  }}
  .near-btn:hover {{ box-shadow: 0 10px 30px rgba(52,211,153,.18); }}
  .near-btn:active {{ transform: scale(.99); }}
  .near-btn.is-active {{
    color: #04140f; border-color: transparent;
    background: linear-gradient(135deg, #6ee7b7, #34d399);
    box-shadow: 0 10px 30px rgba(52,211,153,.3);
  }}
  .near-btn.is-busy {{ cursor: progress; opacity: .92; }}
  .near-ico {{ font-size: 18px; line-height: 1; }}
  .near-spinner {{
    display: none; width: 16px; height: 16px; border-radius: 50%;
    border: 2px solid currentColor; border-top-color: transparent;
    animation: spin .8s linear infinite;
  }}
  .near-btn.is-busy .near-spinner {{ display: inline-block; }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
  .location-status {{ min-height: 16px; margin-top: 5px; font-size: 12px; color: var(--muted); }}
  .location-banner {{
    margin: 14px 0; padding: 11px 14px; border-radius: 14px; font-size: 12.5px;
    border: 1px solid rgba(124,92,255,.25); background: rgba(124,92,255,.08);
    color: var(--muted);
  }}
  .location-banner b {{ color: var(--text); }}
  textarea {{
    width: 100%; margin-top: 10px; padding: 13px 14px; border-radius: 13px;
    border: 1px solid var(--border); background: var(--surface-2);
    color: var(--text); font: inherit; font-size: 15px; resize: vertical;
    outline: none; min-height: 96px;
  }}
  textarea:focus {{ border-color: var(--green); box-shadow: 0 0 0 3px rgba(52,211,153,.16); }}
  textarea::placeholder {{ color: var(--muted); }}
  .form-status {{ margin-top: 8px; min-height: 18px; font-size: 13px; color: var(--muted); }}
  .form-status.is-ok {{ color: var(--green); font-weight: 700; }}
  .form-status.is-error {{ color: #fca5a5; font-weight: 600; }}
  .form-note {{ margin: 2px 0 0; color: var(--muted); font-size: 12px; }}
  .sheet-backdrop {{
    position: fixed; inset: 0; z-index: 80; display: flex; align-items: flex-end;
    justify-content: center; background: rgba(3,7,18,.6); backdrop-filter: blur(4px);
  }}
  .sheet-backdrop[hidden] {{ display: none; }}
  .sheet {{
    width: 100%; max-width: 560px; background: var(--bg);
    border: 1px solid var(--border); border-bottom: 0;
    border-radius: 24px 24px 0 0; padding: 6px 8px calc(14px + env(safe-area-inset-bottom));
    box-shadow: 0 -20px 60px rgba(0,0,0,.5); animation: sheet-up .22s ease;
  }}
  @keyframes sheet-up {{
    from {{ transform: translateY(30px); opacity: .5; }}
    to {{ transform: translateY(0); opacity: 1; }}
  }}
  .sheet-head {{ display: flex; align-items: center; justify-content: space-between; padding: 12px 12px 8px; }}
  .sheet-title {{ font-weight: 800; font-size: 16px; }}
  .sheet-close {{
    width: 36px; height: 36px; border-radius: 12px; border: 1px solid var(--border);
    background: var(--surface-2); color: var(--text); font-size: 16px; cursor: pointer;
  }}
  .sheet-list {{ display: flex; flex-direction: column; gap: 2px; max-height: 60vh; overflow-y: auto; }}
  .sheet-option {{
    width: 100%; display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 14px; border: 0; border-radius: 14px; background: transparent;
    color: var(--text); font: inherit; font-size: 15px; text-align: left; cursor: pointer;
  }}
  .sheet-option:hover, .sheet-option:active {{ background: var(--surface-2); }}
  .sheet-option.is-active {{ background: rgba(52,211,153,.12); font-weight: 700; }}
  .sheet-tick {{ color: var(--green); font-weight: 800; opacity: 0; }}
  .sheet-option.is-active .sheet-tick {{ opacity: 1; }}
  body.sheet-open {{ overflow: hidden; }}
  .summary {{ margin: 4px 2px 12px; color: var(--muted); font-size: 13px; }}
  .summary b {{ color: var(--green); }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); gap: 12px; }}
  .suggest {{
    display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px;
  }}
  .suggest[hidden] {{ display: none; }}
  .suggest-label {{
    width: 100%; margin: 2px 0 0; color: var(--muted);
    font-size: 11px; font-weight: 700; letter-spacing: .04em;
    text-transform: uppercase;
  }}
  .suggest-chip {{
    padding: 7px 12px; border-radius: 999px; cursor: pointer;
    border: 1px dashed var(--border); background: transparent;
    color: var(--muted); font: inherit; font-size: 13px;
  }}
  .suggest-chip:hover, .suggest-chip:focus-visible {{
    color: var(--text); border-color: var(--green);
  }}
  .empty-action {{
    display: inline-block; margin-top: 14px; padding: 10px 18px;
    border-radius: 999px; text-decoration: none; font-size: 13px; font-weight: 700;
    color: var(--green); border: 1px solid rgba(52,211,153,.35);
    background: rgba(52,211,153,.10);
  }}
  .sk-card {{
    display: flex; gap: 12px; padding: 12px; min-height: 140px;
    border: 1px solid var(--border); border-radius: var(--radius);
    background: var(--surface);
  }}
  .sk-thumb {{
    flex: 0 0 96px; height: 116px; border-radius: 12px;
  }}
  .sk-body {{ flex: 1; display: flex; flex-direction: column; gap: 9px; padding-top: 4px; }}
  .sk-line {{ height: 12px; border-radius: 999px; }}
  .sk-line.short {{ width: 38%; }}
  .sk-line.tiny {{ width: 60%; height: 10px; }}
  .sk-line.price {{ width: 46%; height: 22px; margin-top: auto; }}
  .sk-thumb, .sk-line {{
    background: linear-gradient(
      90deg,
      var(--surface-2) 0%,
      rgba(148,163,184,.22) 50%,
      var(--surface-2) 100%
    );
    background-size: 200% 100%;
    animation: shimmer 1.2s linear infinite;
  }}
  @keyframes shimmer {{
    from {{ background-position: 200% 0; }}
    to {{ background-position: -200% 0; }}
  }}
  @media (prefers-reduced-motion: reduce) {{
    .sk-thumb, .sk-line {{ animation: none; }}
  }}
  .card {{
    display: flex; gap: 12px; padding: 12px; min-height: 140px;
    border: 1px solid var(--border); border-radius: var(--radius);
    background: var(--surface);
  }}
  .card[hidden] {{ display: none; }}
  .thumb {{
    flex: 0 0 96px; height: 116px; border-radius: 12px; overflow: hidden;
    background: #ffffff; border: 1px solid rgba(23,33,58,.08);
    padding: 6px; display: flex; align-items: center; justify-content: center;
    box-shadow: inset 0 0 0 1px rgba(255,255,255,.6);
  }}
  .thumb img {{
    max-width: 100%; max-height: 100%; width: auto; height: auto;
    object-fit: contain; display: block; border-radius: 6px;
    transition: transform .2s ease;
  }}
  .card:hover .thumb img {{ transform: scale(1.05); }}
  .img-fallback {{
    display: none; align-items: center; justify-content: center;
    width: 100%; height: 100%; font-size: 28px; color: #475569; opacity: .75;
  }}
  .body {{ flex: 1; min-width: 0; display: flex; flex-direction: column; }}
  .tags {{ display: flex; flex-wrap: wrap; gap: 5px; align-items: center; }}
  .store {{ font-weight: 800; color: var(--green); font-size: 13px; }}
  .tag {{ font-size: 10.5px; font-weight: 700; padding: 2px 8px; border-radius: 999px; }}
  .tag-weight {{ background: rgba(251,191,36,.16); color: #fbbf24; }}
  .tag-piece {{ background: rgba(124,92,255,.18); color: #a78bfa; }}
  .tag-packed {{ background: var(--surface-2); color: var(--muted); }}
  .tag-action {{ background: rgba(248,113,113,.16); color: #fca5a5; }}
  .tag-channel {{ background: rgba(96,165,250,.16); color: #93c5fd; }}
  .hint {{ font-size: 10.5px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--border); color: var(--muted); }}
  .hint-fresh {{ color: var(--green); border-color: rgba(52,211,153,.3); }}
  .hint-dried {{ color: #f472b6; border-color: rgba(244,114,182,.3); }}
  .hint-salted {{ color: #fb923c; border-color: rgba(251,146,60,.3); }}
  .hint-marinated {{ color: #facc15; border-color: rgba(250,204,21,.3); }}
  .name {{
    margin: 7px 0 5px; font-size: 14px; font-weight: 600; line-height: 1.35;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  }}
  .meta {{ display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 11.5px; color: var(--muted); }}
  .unit {{ color: var(--green); font-weight: 700; }}
  .unit-muted {{ color: var(--muted); }}
  .bottom {{
    margin-top: auto; padding-top: 8px; display: flex; align-items: flex-end;
    justify-content: space-between; gap: 8px;
  }}
  .prices {{ display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: baseline; }}
  .price {{ font-size: 20px; font-weight: 800; }}
  .price small {{ font-size: 11px; font-weight: 600; color: var(--muted); }}
  .old {{ font-size: 12px; color: var(--muted); text-decoration: line-through; }}
  .discount {{
    font-size: 11px; font-weight: 800; padding: 2px 7px; border-radius: 999px;
    background: rgba(248,113,113,.16); color: #fca5a5;
  }}
  .insight {{
    display: flex; align-items: center; gap: 8px; margin-top: 7px;
    padding: 5px 9px; border-radius: 12px; border: 1px solid var(--border);
    background: var(--surface-2); font-size: 11.5px; line-height: 1.25;
    min-width: 0; color: var(--muted);
  }}
  .price-note {{ margin-top: 6px; font-size: 10.5px; line-height: 1.3; color: var(--muted); }}
  .insight .spark {{ flex: 0 0 66px; width: 66px; height: 22px; }}
  .spark {{ display: block; overflow: visible; }}
  .spark polyline {{
    fill: none; stroke: currentColor; stroke-width: 1.8;
    stroke-linecap: round; stroke-linejoin: round;
  }}
  .insight-text {{
    min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }}
  .insight-text b {{ color: var(--text); font-weight: 800; }}
  .insight-note {{ color: var(--muted); font-weight: 500; }}
  .insight-buy {{
    color: var(--green); border-color: rgba(52,211,153,.35);
    background: rgba(52,211,153,.10);
  }}
  .insight-buy b {{ color: var(--green); }}
  .insight-good {{
    color: #38bdf8; border-color: rgba(56,189,248,.30);
    background: rgba(56,189,248,.08);
  }}
  .insight-good b {{ color: #38bdf8; }}
  .insight-wait {{
    color: var(--amber); border-color: rgba(251,191,36,.32);
    background: rgba(251,191,36,.08);
  }}
  .insight-wait b {{ color: var(--amber); }}
  .insight-neutral b {{ color: var(--text); }}
  body[data-theme="light"] .insight-buy {{ background: rgba(5,150,105,.08); }}
  body[data-theme="light"] .insight-good {{ color: #0284c7; }}
  body[data-theme="light"] .insight-good b {{ color: #0369a1; }}
  body[data-theme="light"] .insight-wait {{ color: #b45309; }}
  body[data-theme="light"] .insight-wait b {{ color: #b45309; }}
  .go {{
    flex: 0 0 auto; width: 34px; height: 34px; border-radius: 10px;
    display: grid; place-items: center; text-decoration: none;
    background: rgba(52,211,153,.14); color: var(--green); font-size: 17px; font-weight: 700;
  }}
  .go-muted {{ opacity: .4; }}
  .actions {{ display: flex; align-items: center; gap: 6px; flex: 0 0 auto; }}
  .fav-btn, .alert-btn, .share-btn {{
    width: 34px; height: 34px; border-radius: 10px; border: 1px solid var(--border);
    background: var(--surface); color: var(--muted); font-size: 18px; line-height: 1;
    display: grid; place-items: center; cursor: pointer; padding: 0;
    transition: transform .12s ease, background .12s ease, color .12s ease;
  }}
  .fav-btn:hover, .alert-btn:hover, .share-btn:hover {{ background: var(--surface-2); }}
  .fav-btn:active, .alert-btn:active, .share-btn:active {{ transform: scale(.94); }}
  .share-btn {{ font-size: 16px; }}
  .fav-btn.is-active {{
    color: #fb7185; border-color: rgba(251,113,133,.4);
    background: rgba(251,113,133,.14);
  }}
  .alert-btn {{ font-size: 15px; }}
  body[data-theme="light"] .fav-btn.is-active {{
    color: #e11d48; background: rgba(225,29,72,.10);
  }}
  .favorites-panel {{ margin-top: 6px; }}
  .favorites-panel .grid {{ margin-top: 14px; }}
  .alert-sheet {{ max-height: 88vh; overflow-y: auto; }}
  .alert-body {{ display: flex; flex-direction: column; gap: 14px; padding: 4px 2px 8px; }}
  .alert-product {{ font-size: 14px; font-weight: 700; color: var(--text); }}
  .alert-label {{
    font-size: 12px; color: var(--muted);
    text-transform: uppercase; letter-spacing: .04em;
  }}
  .alert-modes {{ display: flex; flex-direction: column; gap: 8px; }}
  .alert-mode {{
    text-align: left; padding: 12px 14px; border-radius: 12px; cursor: pointer;
    border: 1px solid var(--border); background: var(--surface); color: var(--text);
    font-size: 14px; font-weight: 600;
  }}
  .alert-mode.is-active {{
    border-color: rgba(52,211,153,.5);
    background: rgba(52,211,153,.12); color: var(--green);
  }}
  .alert-field {{
    display: flex; flex-direction: column; gap: 6px;
    font-size: 12px; color: var(--muted);
  }}
  .alert-field input {{
    padding: 12px 14px; border-radius: 12px; border: 1px solid var(--border);
    background: var(--surface); color: var(--text); font-size: 16px;
  }}
  .alert-save {{ width: 100%; }}
  .toast {{
    position: fixed; left: 50%; bottom: calc(86px + env(safe-area-inset-bottom));
    transform: translate(-50%, 14px); z-index: 40; max-width: calc(100% - 40px);
    padding: 11px 18px; border-radius: 999px; font-size: 13px; font-weight: 600;
    background: rgba(24,32,54,.96); color: var(--text);
    border: 1px solid var(--border); box-shadow: var(--shadow);
    opacity: 0; pointer-events: none;
    transition: opacity .18s ease, transform .18s ease;
  }}
  .toast.is-visible {{ opacity: 1; transform: translate(-50%, 0); }}
  body[data-theme="light"] .toast {{ background: rgba(255,255,255,.98); }}
  .more {{
    display: block; margin: 20px auto 0; padding: 12px 28px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--surface);
    color: var(--text); font-weight: 600; cursor: pointer;
  }}
  .more[hidden] {{ display: none; }}
  .empty {{
    grid-column: 1/-1; text-align: center; padding: 48px 18px;
    border: 1px dashed var(--border); border-radius: var(--radius); color: var(--muted);
  }}
  .empty-ico {{ font-size: 36px; }}
  .empty h3 {{ color: var(--text); margin: 8px 0 4px; }}
  .alert {{
    margin: 0 0 14px; padding: 12px 14px; border-radius: 14px; font-size: 13px;
    background: rgba(248,113,113,.09); border: 1px solid rgba(248,113,113,.25); color: #fca5a5;
  }}
  .alert ul {{ margin: 6px 0 0; padding-left: 18px; }}
  .tabs {{
    position: fixed; left: 0; right: 0; bottom: 0; z-index: 20;
    display: flex; gap: 8px; padding: 8px 18px calc(10px + env(safe-area-inset-bottom));
    border-top: 1px solid var(--border);
    background: rgba(11,16,32,.92); backdrop-filter: blur(18px);
  }}
  body[data-theme="light"] .tabs {{ background: rgba(255,255,255,.94); }}
  .tab {{
    flex: 1; display: flex; flex-direction: column; align-items: center; gap: 2px;
    padding: 7px 0; border-radius: 14px; text-decoration: none;
    color: var(--muted); font-size: 12px; font-weight: 700;
    border: 1px solid transparent;
  }}
  .tab-ico {{ font-size: 19px; line-height: 1; }}
  .tab.active {{
    color: #061a14; border-color: transparent;
    background: linear-gradient(135deg, #6ee7b7, #34d399);
  }}
  footer {{ text-align: center; color: var(--muted); font-size: 12px; padding: 24px 16px 20px; }}
  @media (max-width: 640px) {{
    .grid {{ grid-template-columns: 1fr; }}
    .select {{ flex: 1 1 100%; }}
    .submit {{ width: 100%; padding: 14px; }}
  }}
</style>
</head>
<body>
<div class="shell">
  <header>
    <div class="head-row">
      <div class="brand">
        <div class="logo">🛒</div>
        <div>
          <h1>Де дешевше?</h1>
          <p class="sub">Сільпо · АТБ · Варус · Новус · Траш · Велмарт</p>
        </div>
      </div>
      <div class="head-actions">
        <button class="theme" id="lang-btn" type="button" title="Мова / Language">🌐</button>
        <button class="theme" id="theme" type="button" title="Змінити тему">☀️</button>
      </div>
    </div>

    {active_form}
  </header>

  <div class="tip" id="tip-text" data-i18n-html="tip">{tip_text}</div>

  {location_banner_html}
  <div id="summary">{summary}</div>
  <div id="errors">{errors_html}</div>
  {main_content}
</div>

<footer>Ціни залежать від міста та магазину · Telegram Mini App</footer>
{tabs_html}

<div class="sheet-backdrop" id="sheet-backdrop" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title">
    <div class="sheet-head">
      <span class="sheet-title" id="sheet-title">Вибір</span>
      <button class="sheet-close" id="sheet-close" type="button" aria-label="Закрити">✕</button>
    </div>
    <div class="sheet-list" id="sheet-list" role="listbox"></div>
  </div>
</div>

<div class="sheet-backdrop" id="lang-backdrop" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="lang-title">
    <div class="sheet-head">
      <span class="sheet-title" id="lang-title">Мова / Language</span>
      <button class="sheet-close" id="lang-close" type="button" aria-label="Закрити">✕</button>
    </div>
    <div class="sheet-list" id="lang-list" role="listbox">
      <button type="button" class="sheet-option" data-lang="uk"><span>🇺🇦 Українська</span><span class="sheet-tick">✓</span></button>
      <button type="button" class="sheet-option" data-lang="ru"><span>🇷🇺 Русский</span><span class="sheet-tick">✓</span></button>
      <button type="button" class="sheet-option" data-lang="en"><span>🇬🇧 English</span><span class="sheet-tick">✓</span></button>
    </div>
  </div>
</div>

<div class="sheet-backdrop" id="alert-backdrop" hidden>
  <div class="sheet alert-sheet" role="dialog" aria-modal="true" aria-labelledby="alert-title">
    <div class="sheet-head">
      <span class="sheet-title" id="alert-title">Сповіщення про ціну</span>
      <button class="sheet-close" id="alert-close" type="button" aria-label="Закрити">✕</button>
    </div>
    <div class="alert-body">
      <div class="alert-product" id="alert-product"></div>
      <div class="alert-label">Коли повідомляти</div>
      <div class="alert-modes" id="alert-modes" role="radiogroup" aria-label="Умова сповіщення">
        <button class="alert-mode is-active" type="button" data-mode="any" role="radio" aria-checked="true">Будь-яке зниження</button>
        <button class="alert-mode" type="button" data-mode="target" role="radio" aria-checked="false">Цільова ціна</button>
        <button class="alert-mode" type="button" data-mode="percent" role="radio" aria-checked="false">Мінімальна знижка</button>
      </div>
      <label class="alert-field" id="alert-target-wrap" hidden>
        <span>Цільова ціна, грн</span>
        <input type="number" id="alert-target" min="0.01" step="0.01" inputmode="decimal" placeholder="0.00">
      </label>
      <label class="alert-field" id="alert-percent-wrap" hidden>
        <span>Знижка від попередньої ціни, %</span>
        <input type="number" id="alert-percent" min="1" max="90" step="1" inputmode="numeric" value="10">
      </label>
      <button class="submit alert-save" id="alert-save" type="button">Зберегти</button>
      <div class="form-status" id="alert-status" role="status"></div>
    </div>
  </div>
</div>

<div class="toast" id="toast" role="status" aria-live="polite" hidden></div>

<script>
(function () {{
  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) {{
    tg.ready();
    tg.expand();
  }}

  var ACTIVE_TAB = {json.dumps(active_tab)};
  var PAGE_SIZE = {PAGE_SIZE};
  var PAGE_CATEGORY = {json.dumps(category)};
  var POPULAR_QUERIES = {json.dumps(POPULAR_QUERIES, ensure_ascii=False)};

  function initData() {{
    return tg && tg.initData ? tg.initData : '';
  }}

  var toastEl = document.getElementById('toast');
  var toastTimer = null;
  function toast(message) {{
    if (!toastEl) return;
    toastEl.textContent = message;
    toastEl.hidden = false;
    toastEl.classList.add('is-visible');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {{
      toastEl.classList.remove('is-visible');
      setTimeout(function () {{ toastEl.hidden = true; }}, 220);
    }}, 2600);
  }}

  // --- Облік відкриття Mini App (лише з підписом Telegram) ---
  try {{
    var lastSession = parseInt(sessionStorage.getItem('gde-session-at') || '0', 10) || 0;
    if (tg && tg.initData && Date.now() - lastSession > 30 * 60 * 1000) {{
      fetch('/api/session', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json', 'X-Telegram-Init-Data': tg.initData }},
        body: '{{}}'
      }})
        .then(function (res) {{
          if (res.ok) {{
            try {{ sessionStorage.setItem('gde-session-at', String(Date.now())); }} catch (err) {{}}
          }}
        }})
        .catch(function () {{}});
    }}
  }} catch (err) {{}}

  var btn = document.getElementById('theme');
  var defaultTheme = (tg && tg.colorScheme === 'light') ? 'light' : 'dark';
  var saved = localStorage.getItem('gde-theme') || defaultTheme;
  document.body.dataset.theme = saved;
  btn.textContent = saved === 'dark' ? '☀️' : '🌙';
  btn.addEventListener('click', function () {{
    var next = document.body.dataset.theme === 'dark' ? 'light' : 'dark';
    document.body.dataset.theme = next;
    localStorage.setItem('gde-theme', next);
    btn.textContent = next === 'dark' ? '☀️' : '🌙';
  }});

  // --- Красивий вибір сортування / типу / категорії ---
  // --- Мова інтерфейсу ---
  // --- Мова інтерфейсу ---
  var I18N = {{
    uk: {{
      tab_search: 'Пошук', tab_sales: 'Акції', tab_favorites: 'Обране', tab_feedback: 'Відгук',
      search_btn: 'Знайти', sales_btn: 'Показати акції', feedback_btn: 'Надіслати',
      search_placeholder: 'Наприклад: молоко, огірок, банани',
      feedback_placeholder: 'Напишіть ідею або опишіть, що працює неправильно...',
      searching: 'Шукаємо...', loading: 'Завантажуємо…',
      show_more: 'Показати ще',
      nothing_found: 'Нічого не знайшлося',
      nothing_found_hint: 'Спробуйте інший запит або виберіть більше магазинів.',
      no_sales: 'Акцій не знайдено',
      no_sales_hint: 'Спробуйте іншу категорію або виберіть більше магазинів.',
      suggest_product: 'Запропонувати товар',
      recent: 'Нещодавні', popular: 'Популярні',
      tip_search: '<b>Як читати:</b> «на вагу» — ціна за 1 кг, «упакований» — фасований товар. «Знижка онлайн» — ціна з сайту/застосунку, не з полиці. Типове сортування — ціна за кг/л.',
      tip_sales: '<b>Акції:</b> показано товари зі знижкою у вибраних магазинах. Бейдж «знижка онлайн» означає ціну з онлайн-каталогу — офлайн-акція в самому магазині може бути іншою.',
      tip_favorites: '<b>Обране:</b> натисніть ♡ на картці товару, щоб стежити за ціною. Бот повідомить, коли ціна знизиться. 🔔 на картці в обраному змінює умову сповіщення.',
      tip_feedback: '<b>Маєте пропозицію?</b> Розкажіть про ідею або повідомте про помилку — ми обов\\'язково розглянемо ваш відгук.',
      lang_title: 'Мова / Language'
    }},
    ru: {{
      tab_search: 'Поиск', tab_sales: 'Акции', tab_favorites: 'Избранное', tab_feedback: 'Отзыв',
      search_btn: 'Найти', sales_btn: 'Показать акции', feedback_btn: 'Отправить',
      search_placeholder: 'Например: молоко, огурец, бананы',
      feedback_placeholder: 'Напишите идею или опишите, что работает неправильно...',
      searching: 'Ищем...', loading: 'Загружаем…',
      show_more: 'Показать ещё',
      nothing_found: 'Ничего не найдено',
      nothing_found_hint: 'Попробуйте другой запрос или выберите больше магазинов.',
      no_sales: 'Акции не найдены',
      no_sales_hint: 'Попробуйте другую категорию или выберите больше магазинов.',
      suggest_product: 'Предложить товар',
      recent: 'Недавние', popular: 'Популярные',
      tip_search: '<b>Как читать:</b> «на вес» — цена за 1 кг, «упакованный» — фасованный товар. «Скидка онлайн» — цена с сайта/приложения, не с полки. Обычная сортировка — цена за кг/л.',
      tip_sales: '<b>Акции:</b> показаны товары со скидкой в выбранных магазинах. Бейдж «скидка онлайн» означает цену из онлайн-каталога — офлайн-акция в самом магазине может отличаться.',
      tip_favorites: '<b>Избранное:</b> нажмите ♡ на карточке товара, чтобы следить за ценой. Бот сообщит, когда цена снизится. 🔔 на карточке в избранном меняет условие уведомления.',
      tip_feedback: '<b>Есть предложение?</b> Расскажите об идее или сообщите об ошибке — мы обязательно рассмотрим ваш отзыв.',
      lang_title: 'Язык / Language'
    }},
    en: {{
      tab_search: 'Search', tab_sales: 'Deals', tab_favorites: 'Favorites', tab_feedback: 'Feedback',
      search_btn: 'Search', sales_btn: 'Show deals', feedback_btn: 'Send',
      search_placeholder: 'For example: milk, cucumber, bananas',
      feedback_placeholder: 'Write an idea or describe what is not working...',
      searching: 'Searching...', loading: 'Loading…',
      show_more: 'Show more',
      nothing_found: 'Nothing found',
      nothing_found_hint: 'Try another query or select more stores.',
      no_sales: 'No deals found',
      no_sales_hint: 'Try another category or select more stores.',
      suggest_product: 'Suggest a product',
      recent: 'Recent', popular: 'Popular',
      tip_search: '<b>How to read:</b> “by weight” — price per 1 kg, “packaged” — pre-packed item. “Online discount” — website/app price, not shelf price. Default sort — price per kg/l.',
      tip_sales: '<b>Deals:</b> discounted items in selected stores. The “online discount” badge means the online catalog price — in-store promo may differ.',
      tip_favorites: '<b>Favorites:</b> tap ♡ on a product card to track its price. The bot will notify you when the price drops. 🔔 changes the alert condition.',
      tip_feedback: '<b>Have a suggestion?</b> Share an idea or report a bug — we will review your feedback.',
      lang_title: 'Language / Мова'
    }}
  }};

  function currentLang() {{
    var saved = (localStorage.getItem('gde-lang') || '').toLowerCase();
    if (I18N[saved]) return saved;
    var nav = String((navigator.language || '')).toLowerCase();
    if (nav.indexOf('ru') === 0) return 'ru';
    if (nav.indexOf('en') === 0) return 'en';
    return 'uk';
  }}

  function t(key) {{
    var lang = currentLang();
    return (I18N[lang] && I18N[lang][key]) || (I18N.uk[key]) || key;
  }}

  function applyLang(lang) {{
    if (!I18N[lang]) lang = 'uk';
    try {{ localStorage.setItem('gde-lang', lang); }} catch (err) {{}}
    document.documentElement.lang = lang;
    document.querySelectorAll('[data-i18n]').forEach(function (el) {{
      var key = el.getAttribute('data-i18n');
      if (I18N[lang][key]) el.textContent = I18N[lang][key];
    }});
    var tip = document.getElementById('tip-text');
    if (tip) {{
      var tipKey = 'tip_search';
      if (ACTIVE_TAB === 'sales') tipKey = 'tip_sales';
      if (ACTIVE_TAB === 'favorites') tipKey = 'tip_favorites';
      if (ACTIVE_TAB === 'feedback') tipKey = 'tip_feedback';
      tip.innerHTML = I18N[lang][tipKey] || I18N.uk[tipKey] || tip.innerHTML;
    }}
    var searchInput = document.getElementById('search-input');
    if (searchInput) searchInput.placeholder = I18N[lang].search_placeholder;
    var feedbackText = document.getElementById('feedback-text');
    if (feedbackText) feedbackText.placeholder = I18N[lang].feedback_placeholder;
    var langTitle = document.getElementById('lang-title');
    if (langTitle) langTitle.textContent = I18N[lang].lang_title;
    var langBackdrop = document.getElementById('lang-backdrop');
    if (langBackdrop) {{
      langBackdrop.querySelectorAll('[data-lang]').forEach(function (btn) {{
        var on = btn.getAttribute('data-lang') === lang;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-selected', on ? 'true' : 'false');
      }});
    }}
  }}

  var langBtn = document.getElementById('lang-btn');
  var langBackdrop = document.getElementById('lang-backdrop');
  var langClose = document.getElementById('lang-close');
  function closeLangSheet() {{
    if (!langBackdrop) return;
    langBackdrop.hidden = true;
    document.body.classList.remove('sheet-open');
  }}
  function openLangSheet() {{
    if (!langBackdrop) return;
    applyLang(currentLang());
    langBackdrop.hidden = false;
    document.body.classList.add('sheet-open');
  }}
  if (langBtn) langBtn.addEventListener('click', openLangSheet);
  if (langClose) langClose.addEventListener('click', closeLangSheet);
  if (langBackdrop) {{
    langBackdrop.addEventListener('click', function (e) {{
      if (e.target === langBackdrop) closeLangSheet();
    }});
    langBackdrop.querySelectorAll('[data-lang]').forEach(function (btn) {{
      btn.addEventListener('click', function () {{
        var lang = btn.getAttribute('data-lang') || 'uk';
        applyLang(lang);
        closeLangSheet();
        var init = initData();
        if (init) {{
          fetch('/api/settings', {{
            method: 'POST',
            headers: {{ 'Content-Type': 'application/json', 'X-Telegram-Init-Data': init }},
            body: JSON.stringify({{ language: lang }})
          }}).catch(function () {{}});
        }}
      }});
    }});
  }}
  applyLang(currentLang());

  // Мова, збережена в боті/налаштуваннях, має пріоритет після відкриття Mini App.
  (function syncLangFromServer() {{
    var init = initData();
    if (!init) return;
    fetch('/api/settings', {{
      headers: {{ 'X-Telegram-Init-Data': init }}
    }})
      .then(function (response) {{
        return response.ok ? response.json() : null;
      }})
      .then(function (data) {{
        if (!data || !data.settings) return;
        var serverLang = String(data.settings.language || '').toLowerCase();
        if (I18N[serverLang] && serverLang !== currentLang()) {{
          applyLang(serverLang);
        }}
      }})
      .catch(function () {{}});
  }})();

  var backdrop = document.getElementById('sheet-backdrop');
  var sheetTitle = document.getElementById('sheet-title');
  var sheetList = document.getElementById('sheet-list');
  var sheetClose = document.getElementById('sheet-close');

  function closeSheet() {{
    if (!backdrop) return;
    backdrop.hidden = true;
    document.body.classList.remove('sheet-open');
  }}

  function openSheet(select) {{
    if (!backdrop || !sheetTitle || !sheetList) return;
    var options = [];
    try {{
      options = JSON.parse(select.dataset.options || '[]');
    }} catch (err) {{
      options = [];
    }}
    var input = select.querySelector('input[type=hidden]');
    var current = input ? input.value : '';
    sheetTitle.textContent = select.dataset.title || 'Вибір';
    sheetList.innerHTML = '';
    options.forEach(function (opt) {{
      var value = String(opt[0]);
      var label = String(opt[1]);
      var item = document.createElement('button');
      item.type = 'button';
      item.className = 'sheet-option' + (value === current ? ' is-active' : '');
      item.setAttribute('role', 'option');
      item.setAttribute('aria-selected', value === current ? 'true' : 'false');
      var text = document.createElement('span');
      text.textContent = label;
      var tick = document.createElement('span');
      tick.className = 'sheet-tick';
      tick.textContent = '✓';
      item.appendChild(text);
      item.appendChild(tick);
      item.addEventListener('click', function () {{
        if (input) input.value = value;
        var valueEl = select.querySelector('.select-value');
        if (valueEl) valueEl.textContent = label;
        closeSheet();
      }});
      sheetList.appendChild(item);
    }});
    backdrop.hidden = false;
    document.body.classList.add('sheet-open');
  }}

  document.querySelectorAll('.select').forEach(function (select) {{
    var trigger = select.querySelector('.select-btn');
    if (trigger) trigger.addEventListener('click', function () {{ openSheet(select); }});
  }});
  if (sheetClose) sheetClose.addEventListener('click', closeSheet);
  if (backdrop) {{
    backdrop.addEventListener('click', function (e) {{
      if (e.target === backdrop) closeSheet();
    }});
  }}
  document.addEventListener('keydown', function (e) {{
    if (e.key === 'Escape') closeSheet();
  }});

  // --- Геолокація: лише кнопка «Шукати біля мене» ---
  function getLocation() {{
    return new Promise(function (resolve) {{
      var done = false;
      var timer = setTimeout(function () {{ finish(null); }}, 15000);
      function finish(loc) {{
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolve(loc);
      }}
      if (tg && tg.LocationManager) {{
        var lm = tg.LocationManager;
        try {{
          if (typeof lm.init === 'function') {{
            lm.init(function () {{
              try {{ lm.getLocation(finish); }} catch (err) {{ finish(null); }}
            }});
          }} else if (typeof lm.getLocation === 'function') {{
            lm.getLocation(finish);
          }} else {{
            finish(null);
          }}
          return;
        }} catch (err) {{
          // Telegram не підтримує гео — пробуємо браузерну геолокацію.
        }}
      }}
      if (navigator.geolocation) {{
        navigator.geolocation.getCurrentPosition(
          function (pos) {{
            finish({{ latitude: pos.coords.latitude, longitude: pos.coords.longitude }});
          }},
          function () {{ finish(null); }},
          {{ enableHighAccuracy: true, timeout: 12000, maximumAge: 60000 }}
        );
        return;
      }}
      finish(null);
    }});
  }}

  var nearBtn = document.getElementById('near-btn');
  if (nearBtn) {{
    var nearForm = nearBtn.closest('form');
    var nearStatus = nearForm ? nearForm.querySelector('.location-status') : null;
    var nearText = nearBtn.querySelector('.near-text');
    var setNearStatus = function (msg) {{
      if (nearStatus) nearStatus.textContent = msg;
    }};
    var setNearButton = function (text, active, busy) {{
      if (nearText) nearText.textContent = text;
      nearBtn.classList.toggle('is-active', !!active);
      nearBtn.classList.toggle('is-busy', !!busy);
      nearBtn.disabled = !!busy;
    }};
    nearBtn.addEventListener('click', function () {{
      setNearStatus('Визначаємо вашу геопозицію…');
      setNearButton('Визначаємо місце…', true, true);
      getLocation().then(function (loc) {{
        if (!loc || typeof loc.latitude !== 'number' || typeof loc.longitude !== 'number') {{
          setNearStatus('Не вдалося отримати геопозицію. Дозвольте доступ у налаштуваннях Telegram.');
          setNearButton('Шукати біля мене', false, false);
          return;
        }}
        if (!nearForm) return;
        var lat = nearForm.querySelector('.loc-lat');
        var lon = nearForm.querySelector('.loc-lon');
        if (lat) lat.value = loc.latitude;
        if (lon) lon.value = loc.longitude;
        var addr = nearForm.querySelector('input[name="address"]');
        if (addr) addr.value = '';
        setNearStatus('Геопозицію отримано. Шукаємо найближчі магазини…');
        setNearButton('Шукаємо біля вас…', true, true);
        if (typeof nearForm.requestSubmit === 'function') {{
          nearForm.requestSubmit();
        }} else {{
          nearForm.submit();
        }}
      }});
    }});
  }}

  document.querySelectorAll('a[data-ext-url]').forEach(function (a) {{
    a.addEventListener('click', function (e) {{
      var href = a.getAttribute('data-ext-url');
      if (tg && typeof tg.openLink === 'function' && href) {{
        e.preventDefault();
        tg.openLink(href);
      }}
    }});
  }});

  function escapeHtml(value) {{
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }}

  function skeletonCards() {{
    var html = '';
    for (var i = 0; i < 6; i += 1) {{
      html += ''
        + '<div class="sk-card" aria-hidden="true">'
        +   '<div class="sk-thumb"></div>'
        +   '<div class="sk-body">'
        +     '<div class="sk-line short"></div>'
        +     '<div class="sk-line"></div>'
        +     '<div class="sk-line tiny"></div>'
        +     '<div class="sk-line price"></div>'
        +   '</div>'
        + '</div>';
    }}
    return html;
  }}

  function bindMoreButton() {{
    var grid = document.getElementById('grid');
    var more = document.getElementById('more');
    if (!grid) return;
    var all = Array.prototype.slice.call(grid.querySelectorAll('.card'));
    var shown = PAGE_SIZE;
    all.forEach(function (card, i) {{ card.hidden = i >= shown; }});
    if (more) {{
      more.hidden = all.length <= shown;
      more.textContent = t('show_more') + ' (' + Math.max(0, all.length - shown) + ')';
      more.onclick = function () {{
        shown += PAGE_SIZE;
        all.forEach(function (card, i) {{ card.hidden = i >= shown; }});
        if (shown >= all.length) {{
          more.hidden = true;
        }} else {{
          more.textContent = t('show_more') + ' (' + (all.length - shown) + ')';
        }}
      }};
    }}
  }}

  function formParams(form) {{
    var params = new URLSearchParams();
    Array.prototype.slice.call(form.elements || []).forEach(function (el) {{
      if (!el || !el.name || el.disabled) return;
      if ((el.type === 'checkbox' || el.type === 'radio') && !el.checked) return;
      var value = String(el.value || '').trim();
      if (!value && el.name !== 'q') return;
      if (el.name === 'q' && !value) return;
      params.append(el.name, value);
    }});
    return params;
  }}

  function setFormFromParams(form, params) {{
    if (!form || !params) return;
    var q = params.get('q');
    if (q !== null) {{
      var qInput = form.querySelector('input[name="q"]');
      if (qInput) qInput.value = q;
    }}
    ['sale', 'sort', 'category', 'limit', 'address', 'lat', 'lon'].forEach(function (name) {{
      var value = params.get(name);
      if (value === null) return;
      var input = form.querySelector('[name="' + name + '"]');
      if (!input) return;
      input.value = value;
      if (name === 'sale' || name === 'sort' || name === 'category') {{
        var select = input.closest('.select');
        if (select) {{
          try {{
            var options = JSON.parse(select.dataset.options || '[]');
            for (var i = 0; i < options.length; i += 1) {{
              if (String(options[i][0]) === String(value)) {{
                var valueEl = select.querySelector('.select-value');
                if (valueEl) valueEl.textContent = String(options[i][1]);
                break;
              }}
            }}
          }} catch (err) {{}}
        }}
      }}
    }});
    var stores = params.getAll('stores');
    if (stores.length) {{
      form.querySelectorAll('input[name="stores"]').forEach(function (box) {{
        box.checked = stores.indexOf(box.value) >= 0;
      }});
    }}
  }}

  var liveRequest = 0;
  var liveTimer = null;

  function renderLiveResult(data) {{
    var grid = document.getElementById('grid');
    var summary = document.getElementById('summary');
    var errors = document.getElementById('errors');
    var moreWrap = document.getElementById('more-wrap');
    var locationBanner = document.getElementById('location-banner');
    if (grid) grid.innerHTML = data.html || '';
    if (summary) summary.innerHTML = data.summary_html || '';
    if (errors) errors.innerHTML = data.errors_html || '';
    if (moreWrap) moreWrap.innerHTML = data.more_html || '';
    if (locationBanner && typeof data.location_html === 'string') {{
      locationBanner.innerHTML = data.location_html;
    }}
    bindMoreButton();
    loadFavoriteKeys();
  }}

  function runLiveSearch(form, opts) {{
    if (!form) return;
    opts = opts || {{}};
    var params = formParams(form);
    var tab = form.getAttribute('data-tab') || ACTIVE_TAB || 'search';
    var isSearch = tab === 'search';
    var query = (params.get('q') || '').trim();
    if (isSearch && !query) {{
      return;
    }}
    var endpoint = isSearch ? '/api/search' : '/api/sales';
    params.set('format', 'html');
    var url = endpoint + '?' + params.toString();
    var pageParams = new URLSearchParams(params.toString());
    pageParams.delete('format');
    pageParams.set('tab', tab);
    var pageUrl = '/?' + pageParams.toString();

    if (opts.push !== false) {{
      try {{
        if (opts.replace) {{
          window.history.replaceState({{ tab: tab }}, '', pageUrl);
        }} else {{
          window.history.pushState({{ tab: tab }}, '', pageUrl);
        }}
      }} catch (err) {{}}
    }}

    if (isSearch) {{
      rememberRecentQuery(query);
      renderSuggestions(form);
    }}

    var grid = document.getElementById('grid');
    var summary = document.getElementById('summary');
    var errors = document.getElementById('errors');
    var moreWrap = document.getElementById('more-wrap');
    if (summary) summary.innerHTML = '<div class="summary">' + t('searching') + '</div>';
    if (errors) errors.innerHTML = '';
    if (moreWrap) moreWrap.innerHTML = '';
    if (grid) grid.innerHTML = skeletonCards();

    var button = form.querySelector('button[type=submit]');
    var oldText = button ? button.textContent : '';
    if (button) {{
      button.disabled = true;
      button.textContent = t('searching');
    }}

    var requestId = ++liveRequest;
    fetch(url, {{
      headers: {{ 'X-Telegram-Init-Data': initData() }}
    }})
      .then(function (res) {{ return res.json(); }})
      .then(function (data) {{
        if (requestId !== liveRequest) return;
        renderLiveResult(data || {{}});
      }})
      .catch(function () {{
        if (requestId !== liveRequest) return;
        if (grid) {{
          grid.innerHTML = ''
            + '<div class="empty"><div class="empty-ico">⚠️</div>'
            + '<h3>Не вдалося завантажити</h3>'
            + '<p>Перевірте зʼєднання та спробуйте ще раз.</p></div>';
        }}
        if (summary) summary.innerHTML = '';
      }})
      .finally(function () {{
        if (button) {{
          button.disabled = false;
          button.textContent = oldText || (isSearch ? t('search_btn') : t('sales_btn'));
        }}
      }});
  }}

  function scheduleLiveSearch(form, delay) {{
    if (liveTimer) clearTimeout(liveTimer);
    liveTimer = setTimeout(function () {{
      runLiveSearch(form, {{ push: true, replace: true }});
    }}, typeof delay === 'number' ? delay : 350);
  }}

  function readRecentQueries() {{
    try {{
      var raw = JSON.parse(localStorage.getItem('gde-recent-queries') || '[]');
      if (!Array.isArray(raw)) return [];
      return raw.filter(function (item) {{ return typeof item === 'string' && item.trim(); }}).slice(0, 6);
    }} catch (err) {{
      return [];
    }}
  }}

  function rememberRecentQuery(query) {{
    var q = String(query || '').trim();
    if (q.length < 2) return;
    var items = readRecentQueries().filter(function (item) {{
      return item.toLowerCase() !== q.toLowerCase();
    }});
    items.unshift(q);
    try {{
      localStorage.setItem('gde-recent-queries', JSON.stringify(items.slice(0, 6)));
    }} catch (err) {{}}
  }}

  function renderSuggestions(form) {{
    var box = form ? form.querySelector('#search-suggest') : null;
    var input = form ? form.querySelector('input[name="q"]') : null;
    if (!box || !input) return;
    var current = String(input.value || '').trim().toLowerCase();
    if (current.length >= 2) {{
      box.hidden = true;
      box.innerHTML = '';
      return;
    }}
    var recent = readRecentQueries();
    var popular = POPULAR_QUERIES.filter(function (item) {{
      return recent.map(function (r) {{ return r.toLowerCase(); }}).indexOf(String(item).toLowerCase()) < 0;
    }}).slice(0, 6);
    var html = '';
    if (recent.length) {{
      html += '<div class="suggest-label">' + t('recent') + '</div>';
      recent.slice(0, 4).forEach(function (item) {{
        html += '<button type="button" class="suggest-chip" data-suggest="' + escapeHtml(item) + '">' + escapeHtml(item) + '</button>';
      }});
    }}
    if (popular.length) {{
      html += '<div class="suggest-label">' + t('popular') + '</div>';
      popular.slice(0, 6).forEach(function (item) {{
        html += '<button type="button" class="suggest-chip" data-suggest="' + escapeHtml(item) + '">' + escapeHtml(item) + '</button>';
      }});
    }}
    box.innerHTML = html;
    box.hidden = !html;
  }}

  document.querySelectorAll('form[data-live]').forEach(function (form) {{
    form.addEventListener('submit', function (e) {{
      e.preventDefault();
      if (liveTimer) clearTimeout(liveTimer);
      runLiveSearch(form, {{ push: true, replace: false }});
    }});

    form.querySelectorAll('input[type="checkbox"], input[type="radio"]').forEach(function (input) {{
      input.addEventListener('change', function () {{
        runLiveSearch(form, {{ push: true, replace: true }});
      }});
    }});

    var queryInput = form.querySelector('input[name="q"]');
    if (queryInput) {{
      renderSuggestions(form);
      queryInput.addEventListener('focus', function () {{ renderSuggestions(form); }});
      queryInput.addEventListener('input', function () {{
        renderSuggestions(form);
        var value = String(queryInput.value || '').trim();
        if (value.length >= 2) {{
          scheduleLiveSearch(form, 350);
        }} else if (!value) {{
          if (liveTimer) clearTimeout(liveTimer);
        }}
      }});
    }}

    var suggestBox = form.querySelector('#search-suggest');
    if (suggestBox) {{
      suggestBox.addEventListener('click', function (e) {{
        var chip = e.target.closest('[data-suggest]');
        if (!chip || !queryInput) return;
        queryInput.value = chip.getAttribute('data-suggest') || '';
        renderSuggestions(form);
        runLiveSearch(form, {{ push: true, replace: false }});
      }});
    }}
  }});

  // Після вибору в нижній панелі (сортування/тип/категорія) запускаємо живий пошук.
  openSheet = function (select) {{
    if (!backdrop || !sheetTitle || !sheetList) return;
    var options = [];
    try {{
      options = JSON.parse(select.dataset.options || '[]');
    }} catch (err) {{
      options = [];
    }}
    var input = select.querySelector('input[type=hidden]');
    var current = input ? input.value : '';
    sheetTitle.textContent = select.dataset.title || 'Вибір';
    sheetList.innerHTML = '';
    options.forEach(function (opt) {{
      var value = String(opt[0]);
      var label = String(opt[1]);
      var item = document.createElement('button');
      item.type = 'button';
      item.className = 'sheet-option' + (value === current ? ' is-active' : '');
      item.setAttribute('role', 'option');
      item.setAttribute('aria-selected', value === current ? 'true' : 'false');
      var text = document.createElement('span');
      text.textContent = label;
      var tick = document.createElement('span');
      tick.className = 'sheet-tick';
      tick.textContent = '✓';
      item.appendChild(text);
      item.appendChild(tick);
      item.addEventListener('click', function () {{
        var changed = !input || input.value !== value;
        if (input) input.value = value;
        var valueEl = select.querySelector('.select-value');
        if (valueEl) valueEl.textContent = label;
        closeSheet();
        if (changed) {{
          var liveForm = select.closest('form[data-live]');
          if (liveForm) runLiveSearch(liveForm, {{ push: true, replace: true }});
        }}
      }});
      sheetList.appendChild(item);
    }});
    backdrop.hidden = false;
    document.body.classList.add('sheet-open');
  }};

  window.addEventListener('popstate', function () {{
    try {{
      var params = new URLSearchParams(window.location.search || '');
      var tab = params.get('tab') || 'search';
      var liveForm = document.querySelector('form[data-live][data-tab="' + tab + '"]');
      if (!liveForm) {{
        window.location.reload();
        return;
      }}
      setFormFromParams(liveForm, params);
      if (tab === 'search' && !(params.get('q') || '').trim()) {{
        window.location.reload();
        return;
      }}
      runLiveSearch(liveForm, {{ push: false, replace: true }});
    }} catch (err) {{
      window.location.reload();
    }}
  }});

  // --- Відгук: надсилаємо через HTTP, без sendData ---
  var feedbackForm = document.getElementById('feedback-form');
  if (feedbackForm) {{
    feedbackForm.addEventListener('submit', function (e) {{
      e.preventDefault();
      var textEl = document.getElementById('feedback-text');
      var categoryEl = feedbackForm.querySelector('input[name="category"]');
      var status = document.getElementById('feedback-status');
      var sendBtn = document.getElementById('feedback-btn');
      var text = textEl ? textEl.value.trim() : '';
      var category = categoryEl ? categoryEl.value : 'other';
      if (!status) return;
      status.className = 'form-status';
      if (text.length < 3) {{
        status.textContent = 'Напишіть хоча б кілька символів.';
        status.classList.add('is-error');
        return;
      }}
      var user = tg && tg.initDataUnsafe && tg.initDataUnsafe.user ? tg.initDataUnsafe.user : null;
      var payload = {{
        type: 'feedback',
        category: category,
        text: text.slice(0, 2000),
        name: user ? [user.first_name, user.last_name].filter(Boolean).join(' ') : '',
        username: user && user.username ? user.username : '',
        user_id: user && user.id ? String(user.id) : ''
      }};
      status.textContent = 'Надсилаємо…';
      if (sendBtn) {{
        sendBtn.disabled = true;
        sendBtn.textContent = 'Надсилаємо…';
      }}
      fetch('/api/feedback', {{
        method: 'POST',
        headers: {{
          'Content-Type': 'application/json',
          'X-Telegram-Init-Data': tg && tg.initData ? tg.initData : ''
        }},
        body: JSON.stringify(payload)
      }})
        .then(function (res) {{
          return res.json().then(function (data) {{
            return {{ ok: res.ok, data: data }};
          }}).catch(function () {{
            return {{ ok: res.ok, data: {{}} }};
          }});
        }})
        .then(function (out) {{
          if (out.ok && out.data && out.data.ok) {{
            status.className = 'form-status is-ok';
            status.textContent = 'Дякуємо! Відгук надіслано адміністратору 🙌';
            if (textEl) textEl.value = '';
            return;
          }}
          throw new Error((out.data && out.data.error) || 'failed');
        }})
        .catch(function () {{
          status.className = 'form-status is-error';
          status.textContent = 'Не вдалося надіслати. Спробуйте ще раз або скористайтеся кнопкою «Відгук» у боті.';
        }})
        .finally(function () {{
          if (sendBtn) {{
            sendBtn.disabled = false;
            sendBtn.textContent = 'Надіслати';
          }}
        }});
    }});
  }}

  // --- Обране та сповіщення про зниження ціни ---
  var favoriteKeys = {{}};

  function setFavoriteButton(btn, active) {{
    if (!btn) return;
    btn.classList.toggle('is-active', !!active);
    btn.textContent = active ? '♥' : '♡';
    btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    var label = active ? 'Прибрати з обраного' : 'Додати в обране';
    btn.title = label;
    btn.setAttribute('aria-label', label);
  }}

  function applyFavoriteKeys(keys) {{
    favoriteKeys = {{}};
    (keys || []).forEach(function (key) {{ favoriteKeys[String(key)] = true; }});
    document.querySelectorAll('.fav-btn[data-fav-key]').forEach(function (btn) {{
      setFavoriteButton(btn, !!favoriteKeys[btn.getAttribute('data-fav-key')]);
    }});
  }}

  function favoriteRequest(payload) {{
    var init = initData();
    if (!init) return Promise.reject(new Error('no-init'));
    return fetch('/api/favorites', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json', 'X-Telegram-Init-Data': init }},
      body: JSON.stringify(payload)
    }}).then(function (res) {{
      return res.json().then(function (data) {{
        return {{ ok: res.ok, data: data }};
      }});
    }});
  }}

  function loadFavoriteKeys() {{
    var init = initData();
    if (!init) return Promise.resolve();
    return fetch('/api/favorites?keys=1', {{
      headers: {{ 'X-Telegram-Init-Data': init }}
    }})
      .then(function (res) {{ return res.json(); }})
      .then(function (data) {{
        if (data && data.ok) applyFavoriteKeys(data.keys || []);
      }})
      .catch(function () {{}});
  }}

  var alertBackdrop = document.getElementById('alert-backdrop');
  var alertProductEl = document.getElementById('alert-product');
  var alertModesEl = document.getElementById('alert-modes');
  var alertTargetWrap = document.getElementById('alert-target-wrap');
  var alertPercentWrap = document.getElementById('alert-percent-wrap');
  var alertTargetInput = document.getElementById('alert-target');
  var alertPercentInput = document.getElementById('alert-percent');
  var alertSaveBtn = document.getElementById('alert-save');
  var alertStatus = document.getElementById('alert-status');
  var alertCloseBtn = document.getElementById('alert-close');
  var alertMode = 'any';
  var alertKey = '';

  function closeAlertSheet() {{
    if (!alertBackdrop) return;
    alertBackdrop.hidden = true;
    document.body.classList.remove('sheet-open');
  }}

  function setAlertMode(mode) {{
    alertMode = ['any', 'target', 'percent'].indexOf(mode) >= 0 ? mode : 'any';
    if (alertModesEl) {{
      alertModesEl.querySelectorAll('.alert-mode').forEach(function (btn) {{
        var on = btn.getAttribute('data-mode') === alertMode;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-checked', on ? 'true' : 'false');
      }});
    }}
    if (alertTargetWrap) alertTargetWrap.hidden = alertMode !== 'target';
    if (alertPercentWrap) alertPercentWrap.hidden = alertMode !== 'percent';
  }}

  function openAlertSheet(product, key, settings) {{
    if (!alertBackdrop) return;
    settings = settings || {{}};
    alertKey = key || '';
    if (alertProductEl) {{
      var name = settings.name || (product && product.name) || 'Товар';
      var price = settings.price != null ? settings.price : (product && product.price);
      alertProductEl.textContent = price != null
        ? name + ' · ' + Number(price).toFixed(2) + ' грн'
        : name;
    }}
    setAlertMode(settings.mode || 'any');
    if (alertTargetInput) {{
      alertTargetInput.value = settings.target != null ? String(settings.target) : '';
    }}
    if (alertPercentInput) {{
      alertPercentInput.value = settings.percent ? String(settings.percent) : '10';
    }}
    if (alertStatus) {{
      alertStatus.textContent = '';
      alertStatus.className = 'form-status';
    }}
    alertBackdrop.hidden = false;
    document.body.classList.add('sheet-open');
  }}

  if (alertModesEl) {{
    alertModesEl.addEventListener('click', function (e) {{
      var btn = e.target.closest('.alert-mode');
      if (btn) setAlertMode(btn.getAttribute('data-mode'));
    }});
  }}
  if (alertCloseBtn) alertCloseBtn.addEventListener('click', closeAlertSheet);
  if (alertBackdrop) {{
    alertBackdrop.addEventListener('click', function (e) {{
      if (e.target === alertBackdrop) closeAlertSheet();
    }});
  }}

  if (alertSaveBtn) {{
    alertSaveBtn.addEventListener('click', function () {{
      if (!alertKey) return;
      var payload = {{ action: 'alert', key: alertKey, mode: 'any' }};
      if (alertMode === 'target') {{
        var target = alertTargetInput ? parseFloat(alertTargetInput.value) : NaN;
        if (!isFinite(target) || target <= 0) {{
          if (alertStatus) {{
            alertStatus.className = 'form-status is-error';
            alertStatus.textContent = 'Вкажіть цільову ціну більше нуля.';
          }}
          return;
        }}
        payload.mode = 'target';
        payload.target_price = target;
      }} else if (alertMode === 'percent') {{
        var percent = alertPercentInput ? parseFloat(alertPercentInput.value) : NaN;
        if (!isFinite(percent) || percent < 1 || percent > 90) {{
          if (alertStatus) {{
            alertStatus.className = 'form-status is-error';
            alertStatus.textContent = 'Вкажіть знижку від 1 до 90%.';
          }}
          return;
        }}
        payload.mode = 'percent';
        payload.alert_percent = percent;
      }}
      alertSaveBtn.disabled = true;
      if (alertStatus) {{
        alertStatus.className = 'form-status';
        alertStatus.textContent = 'Зберігаємо…';
      }}
      favoriteRequest(payload).then(function (out) {{
        if (!out.ok || !out.data || !out.data.ok) throw new Error('failed');
        toast('Сповіщення збережено 🔔');
        closeAlertSheet();
        if (document.getElementById('favorites-grid')) loadFavorites();
      }}).catch(function () {{
        if (alertStatus) {{
          alertStatus.className = 'form-status is-error';
          alertStatus.textContent = 'Не вдалося зберегти. Спробуйте ще раз.';
        }}
      }}).finally(function () {{ alertSaveBtn.disabled = false; }});
    }});
  }}

  document.addEventListener('click', function (e) {{
    if (!e.target || typeof e.target.closest !== 'function') return;
    var bell = e.target.closest('.alert-btn[data-alert-key]');
    if (bell) {{
      var settings = {{}};
      try {{
        settings = JSON.parse(bell.getAttribute('data-alert') || '{{}}');
      }} catch (err) {{
        settings = {{}};
      }}
      openAlertSheet(null, bell.getAttribute('data-alert-key') || '', settings);
      return;
    }}
    var shareBtn = e.target.closest('.share-btn[data-share]');
    if (shareBtn) {{
      var item = {{}};
      try {{
        item = JSON.parse(shareBtn.getAttribute('data-share') || '{{}}');
      }} catch (err) {{
        item = {{}};
      }}
      var name = String(item.name || 'Товар');
      var store = String(item.store || '');
      var price = item.price != null ? Number(item.price) : null;
      var oldPrice = item.old_price != null ? Number(item.old_price) : null;
      var productUrl = String(item.url || '');
      var lines = ['🛒 ' + name];
      if (store) lines.push('🏪 ' + store);
      if (price != null && isFinite(price)) lines.push('💰 ' + price.toFixed(2) + ' грн');
      if (oldPrice != null && isFinite(oldPrice)) lines.push('Було: ' + oldPrice.toFixed(2) + ' грн');
      if (productUrl) lines.push(productUrl);
      var text = lines.join('\\n');
      var shareLink = 'https://t.me/share/url?url='
        + encodeURIComponent(productUrl || window.location.href)
        + '&text=' + encodeURIComponent(text);
      if (tg && typeof tg.openTelegramLink === 'function') {{
        tg.openTelegramLink(shareLink);
      }} else if (navigator.share) {{
        navigator.share({{ title: name, text: text, url: productUrl || window.location.href }}).catch(function () {{}});
      }} else {{
        window.open(shareLink, '_blank', 'noopener');
      }}
      return;
    }}
    var btn = e.target.closest('.fav-btn[data-fav-key]');
    if (!btn) return;
    var key = btn.getAttribute('data-fav-key') || '';
    var active = btn.classList.contains('is-active');
    var product = {{}};
    try {{
      product = JSON.parse(btn.getAttribute('data-fav') || '{{}}');
    }} catch (err) {{
      product = {{}};
    }}
    btn.disabled = true;
    favoriteRequest({{ action: active ? 'remove' : 'add', key: key, product: product }})
      .then(function (out) {{
        if (!out.ok || !out.data || !out.data.ok) {{
          throw new Error((out.data && out.data.error) || 'failed');
        }}
        setFavoriteButton(btn, !active);
        if (out.data.keys) applyFavoriteKeys(out.data.keys);
        if (!active) {{
          toast('Додано в обране ⭐');
          openAlertSheet(product, key, {{
            mode: 'any',
            name: product.name,
            price: product.price
          }});
        }} else {{
          toast('Прибрано з обраного');
          var card = btn.closest('.card');
          if (card && card.parentElement && card.parentElement.id === 'favorites-grid') {{
            card.remove();
          }}
        }}
      }})
      .catch(function (err) {{
        var message = err && err.message ? err.message : '';
        if (message === 'no-init' || message === 'unauthorized') {{
          toast('Відкрийте Mini App через Telegram');
        }} else if (message === 'limit') {{
          toast('Ліміт 100 товарів в обраному');
        }} else {{
          toast('Не вдалося. Спробуйте ще раз');
        }}
      }})
      .finally(function () {{ btn.disabled = false; }});
  }});

  var favoritesGrid = document.getElementById('favorites-grid');
  var favoritesStatus = document.getElementById('favorites-status');

  function loadFavorites() {{
    if (!favoritesGrid) return;
    var init = initData();
    if (!init) {{
      if (favoritesStatus) {{
        favoritesStatus.textContent =
          'Відкрийте Mini App через Telegram, щоб бачити обране.';
      }}
      return;
    }}
    if (favoritesStatus) favoritesStatus.textContent = 'Завантажуємо обране…';
    fetch('/api/favorites?format=html', {{
      headers: {{ 'X-Telegram-Init-Data': init }}
    }})
      .then(function (res) {{ return res.json(); }})
      .then(function (data) {{
        if (!data || !data.ok) throw new Error('failed');
        favoritesGrid.innerHTML = data.html || '';
        if (data.keys) applyFavoriteKeys(data.keys);
        if (favoritesStatus) {{
          favoritesStatus.textContent = data.count
            ? ''
            : 'У вас поки немає обраного. Натисніть ♡ на картці товару в пошуку або акціях.';
        }}
      }})
      .catch(function () {{
        if (favoritesStatus) {{
          favoritesStatus.textContent =
            'Не вдалося завантажити обране. Спробуйте оновити сторінку.';
        }}
      }});
  }}

  loadFavoriteKeys();
  loadFavorites();
  bindMoreButton();
}})();
</script>
</body>
</html>
"""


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

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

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
            limit = int((params.get("limit") or ["20"])[0])
        except ValueError:
            limit = 20
        limit = max(5, min(limit, 50))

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
                "products": products,
                "errors": errors,
                "location": location,
            }
            if wants_html:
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
                    )
                )
            payload = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/api/sales":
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
                "products": sale_products,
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
                    )
                )
            payload = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
            return

        searched = active_tab == "sales" or (active_tab == "search" and bool(query))
        if searched:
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
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args) -> None:
        pass


def main() -> None:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="Сервер Mini App пошуку продуктів")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    raw_port = os.environ.get("PORT")
    port = int(raw_port) if raw_port and raw_port.isdigit() else args.port
    on_render = bool(raw_port)

    server = ThreadingHTTPServer((args.host, port), Handler)
    url = f"http://localhost:{port}"
    print(f"Сервер запущено: {url}", flush=True)
    ip = local_ip()
    if ip and not on_render:
        print(f"Локальна IP-адреса: http://{ip}:{port}", flush=True)
    if not args.no_browser and not on_render:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nЗупинено.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()