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
from stats_store import StatsStore, parse_admin_ids
from telegram_auth import validate_init_data

HOST = "0.0.0.0"
PORT = 8000
PAGE_SIZE = 12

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
        <div class="bottom">
          <div class="prices">{price_text(product)}{old_html}{discount_html}</div>
          {link}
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

    cards = "\n".join(render_card(p) for p in shown)
    if searched and not shown:
        if active_tab == "sales":
            cards = (
                "<div class='empty'><div class='empty-ico'>🏷️</div>"
                "<h3>Акцій не знайдено</h3>"
                "<p>Спробуйте іншу категорію або виберіть більше магазинів.</p></div>"
            )
        else:
            cards = (
                "<div class='empty'><div class='empty-ico'>🔎</div>"
                "<h3>Нічого не знайшлося</h3>"
                "<p>Спробуйте інший запит або виберіть більше магазинів.</p></div>"
            )

    more_button = ""
    if len(shown) > PAGE_SIZE:
        more_button = (
            f"<button class='more' id='more' type='button'>Показати ще "
            f"({len(shown) - PAGE_SIZE})</button>"
        )

    errors_html = ""
    if errors:
        items = "".join(
            f"<li><b>{esc(store)}</b>: {esc(msg)}</li>" for store, msg in errors
        )
        errors_html = (
            "<div class='alert'><b>Не вдалося отримати дані:</b>"
            f"<ul>{items}</ul></div>"
        )

    summary = ""
    if searched:
        what = "акційних товарів" if active_tab == "sales" else "товарів"
        summary = (
            "<div class='summary'>"
            f"<b>{len(shown)}</b> {what} · <b>{len(selected_stores)}</b> магазинів"
            "</div>"
        )

    search_form = f"""
    <form class="search" id="search-form" method="get" action="/">
      <input type="hidden" name="tab" value="search">
      {location_controls(location)}
      <div class="line">
        <div class="input-wrap">
          <span class="ico">🔍</span>
          <input type="text" name="q" value="{esc(query)}"
                 placeholder="Наприклад: молоко, огірок, банани">
        </div>
        {sale_select}
        {sort_select}
        <input type="hidden" name="limit" value="{limit}">
        <button class="submit" id="submit-btn" type="submit">Знайти</button>
      </div>
      <div class="chips">{store_checks}</div>
    </form>
    """

    sales_form = f"""
    <form class="search" id="sales-form" method="get" action="/">
      <input type="hidden" name="tab" value="sales">
      {location_controls(location)}
      <div class="line">
        {category_select}
        {sort_select}
        <input type="hidden" name="limit" value="{limit}">
        <button class="submit" id="sales-btn" type="submit">Показати акції</button>
      </div>
      <div class="chips">{store_checks}</div>
    </form>
    """

    feedback_form = f"""
    <form class="search feedback" id="feedback-form">
      <div class="line">
        {feedback_category_select}
        <button class="submit" id="feedback-btn" type="submit">Надіслати</button>
      </div>
      <textarea id="feedback-text" name="text" rows="4" maxlength="2000"
                placeholder="Напишіть ідею або опишіть, що працює неправильно..."></textarea>
      <div class="form-status" id="feedback-status" role="status"></div>
      <p class="form-note">Повідомлення надійде адміністратору через бота.</p>
    </form>
    """

    if active_tab == "feedback":
        active_form = feedback_form
    elif active_tab == "sales":
        active_form = sales_form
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
    else:
        tip_text = (
            "<b>Як читати:</b> «на вагу» — ціна за 1 кг, «упаковка» — фасований товар. "
            "«Знижка онлайн» — ціна з сайту/застосунку, не з полиці. "
            "Типове сортування — ціна за кг/л."
        )

    def tab_url(tab: str) -> str:
        if tab == "feedback":
            return "/?tab=feedback"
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
        "" if active_tab == "feedback" else location_banner(location)
    )

    tabs_html = f"""
    <nav class="tabs" aria-label="Розділи">
      <a class="tab {'active' if active_tab == 'search' else ''}" href="{esc(tab_url('search'))}">
        <span class="tab-ico">🔍</span><span>Пошук</span>
      </a>
      <a class="tab {'active' if active_tab == 'sales' else ''}" href="{esc(tab_url('sales'))}">
        <span class="tab-ico">🏷️</span><span>Акції</span>
      </a>
      <a class="tab {'active' if active_tab == 'feedback' else ''}" href="{esc(tab_url('feedback'))}">
        <span class="tab-ico">💬</span><span>Відгук</span>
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
  .more {{
    display: block; margin: 20px auto 0; padding: 12px 28px; border-radius: 999px;
    border: 1px solid var(--border); background: var(--surface);
    color: var(--text); font-weight: 600; cursor: pointer;
  }}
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
      <button class="theme" id="theme" type="button" title="Змінити тему">☀️</button>
    </div>

    {active_form}
  </header>

  <div class="tip">{tip_text}</div>

  {location_banner_html}
  {summary}
  {errors_html}
  <div class="grid" id="grid">{cards}</div>
  {more_button}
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

<script>
(function () {{
  var tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) {{
    tg.ready();
    tg.expand();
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

  document.querySelectorAll('form.search:not(#feedback-form)').forEach(function (form) {{
    form.addEventListener('submit', function () {{
      var btn = form.querySelector('button[type=submit]');
      if (btn) {{
        btn.textContent = 'Шукаємо...';
        btn.disabled = true;
      }}
    }});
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

  var all = Array.prototype.slice.call(document.querySelectorAll('.card'));
  var shown = {PAGE_SIZE};
  all.forEach(function (card, i) {{ card.hidden = i >= shown; }});
  var more = document.getElementById('more');
  if (more) {{
    more.addEventListener('click', function () {{
      shown += {PAGE_SIZE};
      all.forEach(function (card, i) {{ card.hidden = i >= shown; }});
      if (shown >= all.length) more.remove();
    }});
  }}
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
        if parsed.path not in ("/api/feedback", "/api/session"):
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

        query = (params.get("q") or [""])[0].strip()
        active_tab = (params.get("tab") or ["search"])[0]
        if active_tab not in ("search", "sales", "feedback"):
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

        location = read_location(params)

        products: list[dict] = []
        errors: list[tuple[str, str]] = []
        if parsed.path == "/api/search":
            found, errors = find_products(
                query or "продукт", selected_stores, limit, location=location
            )
            products = [p.to_dict() for p in found]
            attach_insights(products)
            payload = json.dumps(
                {
                    "query": query,
                    "products": products,
                    "errors": errors,
                    "location": location,
                },
                ensure_ascii=False,
            ).encode("utf-8")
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
            payload = json.dumps(
                {
                    "category": category,
                    "products": sale_products,
                    "errors": errors,
                    "location": location,
                },
                ensure_ascii=False,
            ).encode("utf-8")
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