from __future__ import annotations

"""HTML-компоненти Mini App."""
import json
from urllib.parse import urlencode

from logging_config import get_logger

from .auth import _safe_url
from .constants import INITIAL_RESULT_CARDS, PAGE_SIZE, SALE_CLASS, SALE_LABELS
from .services_favorites import attach_insights, favorite_key, favorite_payload  # noqa: F401
from .utils import esc, price_text, sparkline

LOG = get_logger(__name__)


def render_insight(insight: dict | None) -> str:
    """Бейдж і графік на картці товару."""
    if not isinstance(insight, dict) or not insight:
        return ""
    verdict = str(insight.get("verdict") or "neutral")
    if verdict not in ("buy", "good", "wait", "neutral"):
        verdict = "neutral"
    i18n = insight.get("i18n") if isinstance(insight.get("i18n"), dict) else {}
    label = esc(insight.get("label") or "")
    note = esc(insight.get("note") or "")
    title = esc(insight.get("title") or label)
    spark = sparkline(insight.get("points"))
    note_html = f"<span class='insight-note'> · {note}</span>" if note else ""
    note_value = i18n.get("value")
    note_value_attr = "" if note_value is None else f"{float(note_value):g}"
    min_v = i18n.get("min")
    max_v = i18n.get("max")
    median_v = i18n.get("median")
    return (
        f"<div class='insight insight-{verdict}' title='{title}' "
        f"data-insight data-label-key='insight_{esc(i18n.get('label') or verdict)}' "
        f"data-note-key='insight_note_{esc(i18n.get('note') or 'near_min')}' "
        f"data-note-value='{esc(note_value_attr)}' "
        f"data-window='{esc(i18n.get('window_days') or '')}' "
        f"data-min='{esc('' if min_v is None else f'{float(min_v):g}')}' "
        f"data-median='{esc('' if median_v is None else f'{float(median_v):g}')}' "
        f"data-max='{esc('' if max_v is None else f'{float(max_v):g}')}'>"
        f"{spark}<span class='insight-text'><b>{label}</b>{note_html}</span>"
        "</div>"
    )


def render_favorite_button(product: dict) -> str:
    """Сердечко «додати / прибрати з обраного»."""
    key = favorite_key(product)
    if not key:
        return ""
    active = bool(product.get("is_favorite"))
    payload = favorite_payload(product)
    label = "Прибрати з обраного" if active else "Додати в обране"
    key_name = "fav_remove" if active else "fav_add"
    pressed = "true" if active else "false"
    return (
        f"<button class='fav-btn{' is-active' if active else ''}' type='button' "
        f"data-fav-key='{esc(key)}' "
        f"data-fav='{esc(json.dumps(payload, ensure_ascii=False))}' "
        f"aria-pressed='{pressed}' aria-label='{label}' "
        f"data-i18n-aria='{key_name}' data-i18n-title='{key_name}' title='{label}'>"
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
        "data-i18n-title='alert_settings' data-i18n-aria='alert_settings' "
        "aria-label='Налаштувати сповіщення'>🔔</button>"
    )


def render_card(product: dict) -> str:
    old = product.get("old_price")
    old_html = (
        f"<span class='old'>{old:.2f} <span data-i18n='cur'>грн</span></span>"
        if old is not None
        else ""
    )
    discount = product.get("discount_percent") or 0
    discount_html = f"<span class='discount'>−{discount:g}%</span>" if discount else ""
    action_badge = (
        "<span class='tag tag-action' data-i18n='badge_action'>акція</span>"
        if product.get("on_sale") and not discount
        else ""
    )

    insight_html = render_insight(product.get("insight"))

    note = product.get("price_note") or ""
    note_html = (
        f"<div class='price-note'>ℹ️ <span data-i18n='atb_note'>{esc(note)}</span></div>"
        if note
        else ""
    )

    sale = product.get("sale_type", "packed")

    weight = product.get("weight") or ""
    weight_html = f"<span class='weight'>{esc(weight)}</span>" if weight else ""
    meta_html = f'<div class="meta">{weight_html}</div>' if weight_html else ""

    image = _safe_url(product.get("image") or "")
    product_url = _safe_url(product.get("url") or "")
    if image:
        img_html = (
            f"<img src='{esc(image)}' alt='{esc(product['name'])}' loading='lazy' decoding='async' "
            "onerror=\"this.style.display='none';this.nextElementSibling.style.display='grid'\">"
            "<span class='img-fallback' aria-hidden='true'>🛍️</span>"
        )
    else:
        img_html = "<span class='img-fallback' style='display:grid' aria-hidden='true'>🛍️</span>"

    fav_button = render_favorite_button(product)
    alert_button = render_alert_button(product)
    share_payload = {
        "name": product.get("name") or "",
        "store": product.get("store") or "",
        "price": product.get("price") or 0,
        "old_price": product.get("old_price"),
        "url": product_url,
    }
    share_button = (
        "<button class='share-btn' type='button' "
        f"data-share='{esc(json.dumps(share_payload, ensure_ascii=False))}' "
        "title='Поділитися' aria-label='Поділитися' "
        "data-i18n-title='share' data-i18n-aria='share'>⤴</button>"
    )

    detail_payload = {
        "name": product.get("name") or "",
        "store": product.get("store") or "",
        "url": product_url,
        "image": image,
        "weight": weight,
        "price": product.get("price") or 0,
        "old_price": product.get("old_price"),
        "discount_percent": discount,
        "price_note": note,
        "price_unit": product.get("price_unit") or "",
        "unit_label": product.get("unit_label") or "",
        "sale_type": sale,
        "form": product.get("form") or "",
        "on_sale": bool(product.get("on_sale")),
    }

    return f"""
    <article class="card" tabindex="0" data-product='{esc(json.dumps(detail_payload, ensure_ascii=False))}'>
      <div class="thumb">{img_html}</div>
      <div class="body">
        <div class="tags">
          <span class="store">{esc(product['store'])}</span>
          <span class="tag {SALE_CLASS.get(sale, 'tag-packed')}" data-i18n="sale_{esc(sale)}">{esc(SALE_LABELS.get(sale, sale))}</span>
          {action_badge}
        </div>
        <div class="name" title="{esc(product['name'])}">{esc(product['name'])}</div>
        {meta_html}
        {insight_html}
        {note_html}
        <div class="bottom">
          <div class="prices">{price_text(product)}{old_html}{discount_html}</div>
          <div class="actions">
            {alert_button}
            {fav_button}
            {share_button}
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
    token: str = "",
) -> str:
    """Красивий селектор у стилі Mini App (відкриває нижню панель)."""
    if not options:
        options = [("", "")]
    labels = dict(options)
    current_label = labels.get(current, options[0][1])
    options_json = esc(json.dumps(options, ensure_ascii=False))
    token_attr = f' data-i18n-select="{esc(token)}"' if token else ""
    return f"""
      <div class="select" data-select data-title="{esc(title)}" data-options="{options_json}"{token_attr}>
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
            "<h3 data-i18n='no_sales'>Акцій не знайдено</h3>"
            "<p data-i18n='no_sales_hint'>Спробуйте іншу категорію або виберіть більше магазинів.</p></div>"
        )
    q = (query or "").strip()
    action = ""
    if q:
        href = "/?" + urlencode(
            {"tab": "feedback", "prefill": f"Не знайшов у пошуку: {q}"}
        )
        action = (
            f"<a class='empty-action' href='{esc(href)}' data-i18n='suggest_product'>"
            "Запропонувати товар</a>"
        )
    return (
        "<div class='empty'><div class='empty-ico'>🔎</div>"
        "<h3 data-i18n='nothing_found'>Нічого не знайшлося</h3>"
        "<p data-i18n='nothing_found_hint'>Спробуйте інший запит або виберіть більше магазинів.</p>"
        f"{action}</div>"
    )


def render_more_button(total_count: int, loaded_count: int) -> str:
    """Кнопка «Показати ще», якщо результатів більше за вже показані."""
    remaining = max(0, int(total_count) - int(loaded_count))
    if remaining <= 0:
        return ""
    return (
        f"<button class='more' id='more' type='button' "
        f"data-offset='{int(loaded_count)}'>Показати ще ({remaining})</button>"
    )


def render_summary_html(
    shown_count: int,
    active_tab: str,
    store_count: int,
) -> str:
    """Короткий підсумок: скільки товарів знайдено і в яких магазинах."""
    what_key = "summary_sale_products" if active_tab == "sales" else "summary_products"
    what = "акційних товарів" if active_tab == "sales" else "товарів"
    return (
        "<div class='summary'>"
        f"<b>{shown_count}</b> <span data-i18n='{what_key}'>{what}</span> · "
        f"<b>{store_count}</b> <span data-i18n='summary_stores'>магазинів</span>"
        "</div>"
    )


def render_errors_html(
    errors: list[tuple[str, str]], has_results: bool = False
) -> str:
    """Повідомлення про помилки магазинів.

    Якщо частина товарів усе ж завантажилась, пишемо м'якше («деякі магазини
    не відповіли»), а не лякаємо повним «не вдалося отримати дані».
    """
    if not errors:
        return ""
    items = "".join(
        f"<li><b>{esc(store)}</b>: {esc(msg)}</li>" for store, msg in errors
    )
    if has_results:
        title = (
            "<b data-i18n='errors_partial'>Деякі магазини не відповіли:</b>"
        )
    else:
        title = "<b data-i18n='errors_title'>Не вдалося отримати дані:</b>"
    return f"<div class='alert'>{title}<ul>{items}</ul></div>"


def render_results_fragment(
    active_tab: str,
    query: str,
    products: list[dict],
    errors: list[tuple[str, str]],
    selected_stores: list[str],
    sale_filter: str = "all",
    sort_by: str = "unit",
    location: dict | None = None,
    *,
    offset: int = 0,
    append: bool = False,
) -> dict:
    """HTML-фрагмент результатів для живого пошуку.

    Перша відповідь містить лише ``INITIAL_RESULT_CARDS`` карток, а решту
    клієнт довантажує порціями по ``PAGE_SIZE`` через ``offset``/``append``.
    Так у DOM не з'являються тисячі карток одразу.
    """
    shown = filter_and_sort_products(products, sale_filter, sort_by)
    total = len(shown)
    start = max(0, int(offset)) if append else 0
    step = PAGE_SIZE if append else INITIAL_RESULT_CARDS
    chunk = shown[start : start + step]
    loaded = min(total, start + len(chunk))
    cards = "\n".join(render_card(p) for p in chunk)
    if not chunk and not append:
        cards = render_empty_state(active_tab, query)
    return {
        "html": cards,
        "summary_html": (
            "" if append else render_summary_html(total, active_tab, len(selected_stores))
        ),
        "errors_html": (
            "" if append else render_errors_html(errors, has_results=bool(total))
        ),
        "more_html": render_more_button(total, loaded),
        "count": total,
        "loaded": loaded,
        "offset": start,
        "next_offset": loaded,
    }
