from __future__ import annotations

"""Головна сторінка Mini App (template + композиція)."""
import json
from urllib.parse import urlencode

from price_finder import SALE_CATEGORIES, STORES

from logging_config import get_logger

from .constants import (
    DEFAULT_RESULT_LIMIT,
    FEEDBACK_CATEGORIES,
    INITIAL_RESULT_CARDS,
    PAGE_SIZE,
    POPULAR_QUERIES,
    SALE_LABELS,
    STORE_LABELS,
)
from .utils import esc, location_controls
from .web_components import (
    custom_select,
    filter_and_sort_products,
    render_card,
    render_empty_state,
    render_errors_html,
    render_more_button,
    render_summary_html,
)

LOG = get_logger(__name__)


def render_page(
    query: str = "",
    products: list[dict] | None = None,
    errors: list[tuple[str, str]] | None = None,
    selected_stores: list[str] | None = None,
    sale_filter: str = "all",
    sort_by: str = "unit",
    searched: bool = False,
    limit: int = DEFAULT_RESULT_LIMIT,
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
        token="sale",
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
        token="sort",
    )
    category_select = custom_select(
        "category",
        "Категорія",
        "Категорія",
        [(key, label) for key, (label, _) in SALE_CATEGORIES.items()],
        category,
        token="category",
    )
    feedback_category_select = custom_select(
        "category",
        "Тип повідомлення",
        "Тип",
        list(FEEDBACK_CATEGORIES.items()),
        "idea",
        token="feedback",
    )

    shown = filter_and_sort_products(products, sale_filter, sort_by)
    initial_cards = shown[:INITIAL_RESULT_CARDS]

    cards = "\n".join(render_card(p) for p in initial_cards)
    if searched and not shown:
        cards = render_empty_state(active_tab, query)

    more_button = render_more_button(len(shown), len(initial_cards))

    errors_html = render_errors_html(errors, has_results=bool(shown))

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
                 data-i18n-ph="search_placeholder"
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
                data-i18n-ph="feedback_placeholder"
                placeholder="Напишіть ідею або опишіть, що працює неправильно...">{esc(feedback_prefill)}</textarea>
      <div class="form-status" id="feedback-status" role="status"></div>
      <p class="form-note" data-i18n="feedback_note">Повідомлення надійде адміністратору через бота.</p>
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
        tip_text = "<b>Акції:</b> показано товари зі знижкою у вибраних магазинах."
    elif active_tab == "favorites":
        tip_text = (
            "<b>Обране:</b> натисніть ♡ на картці товару, щоб стежити за ціною. "
            "Бот повідомить, коли ціна знизиться. 🔔 на картці в обраному "
            "змінює умову сповіщення."
        )
    else:
        tip_text = ""

    tip_html = (
        f"<div class='tip' id='tip-text' data-i18n-html='tip_{active_tab}'>{tip_text}</div>"
        if tip_text else ""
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

    favorites_panel = f"""
    <section class="favorites-panel" id="favorites-panel">
      <div class="form-status" id="favorites-status" role="status" data-i18n="favorites_loading">Завантажуємо обране…</div>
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
    <nav class="tabs" data-i18n-aria="tabs_aria" aria-label="Розділи">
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
  .grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(min(320px, 100%), 1fr)); gap: 12px; min-width: 0; }}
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
    min-width: 0; max-width: 100%; overflow: hidden; cursor: pointer;
  }}
  .card:focus-visible {{ outline: 2px solid var(--green); outline-offset: 2px; }}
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
  .name {{
    margin: 7px 0 5px; font-size: 14px; font-weight: 600; line-height: 1.35;
    display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
    overflow-wrap: anywhere; word-break: break-word;
  }}
  .meta {{ display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 11.5px; color: var(--muted); min-width: 0; }}
  .bottom {{
    margin-top: auto; padding-top: 8px; display: flex; flex-wrap: wrap;
    align-items: flex-end; justify-content: space-between; gap: 4px 8px;
    min-width: 0;
  }}
  .prices {{ display: flex; flex-wrap: wrap; gap: 4px 8px; align-items: baseline; min-width: 0; }}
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
    min-width: 0; max-width: 100%; color: var(--muted);
  }}
  .price-note {{ margin-top: 6px; font-size: 10.5px; line-height: 1.3; color: var(--muted); overflow-wrap: anywhere; }}
  .insight .spark {{ flex: 0 0 66px; width: 66px; max-width: 66px; height: 22px; min-width: 0; }}
  .spark {{ display: block; overflow: hidden; }}
  .spark polyline {{
    fill: none; stroke: currentColor; stroke-width: 1.8;
    stroke-linecap: round; stroke-linejoin: round;
  }}
  .insight-text {{
    flex: 1 1 auto; min-width: 0;
    overflow-wrap: anywhere; word-break: break-word; white-space: normal;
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
  .modal-backdrop {{
    position: fixed; inset: 0; z-index: 90; display: flex; align-items: flex-end;
    justify-content: center; background: rgba(3,7,18,.68); backdrop-filter: blur(6px);
  }}
  .modal-backdrop[hidden] {{ display: none; }}
  .modal {{
    position: relative; width: 100%; max-width: 560px; background: var(--bg);
    border: 1px solid var(--border); border-bottom: 0;
    border-radius: 24px 24px 0 0; box-shadow: 0 -20px 60px rgba(0,0,0,.5);
    max-height: 92vh; overflow: hidden; animation: sheet-up .22s ease;
  }}
  .modal-close {{
    position: absolute; top: 10px; right: 10px; z-index: 2;
    width: 38px; height: 38px; border-radius: 12px; border: 1px solid var(--border);
    background: rgba(24,32,54,.92); color: var(--text); font-size: 16px; cursor: pointer;
  }}
  body[data-theme="light"] .modal-close {{ background: rgba(255,255,255,.96); }}
  .detail-scroll {{
    max-height: 92vh; overflow-y: auto; padding: 16px 16px calc(22px + env(safe-area-inset-bottom));
    overscroll-behavior: contain;
  }}
  .detail-hero {{ display: flex; gap: 14px; align-items: flex-start; padding-right: 40px; min-width: 0; }}
  .detail-thumb {{
    flex: 0 0 108px; width: 108px; height: 108px; border-radius: 16px;
    background: #ffffff; border: 1px solid rgba(23,33,58,.08); padding: 8px;
    display: flex; align-items: center; justify-content: center; overflow: hidden;
  }}
  .detail-thumb img {{ max-width: 100%; max-height: 100%; object-fit: contain; display: block; border-radius: 8px; }}
  .detail-thumb .img-fallback {{ display: none; font-size: 34px; color: #475569; opacity: .75; }}
  .detail-thumb.is-fallback .img-fallback {{ display: grid; place-items: center; }}
  .detail-head {{ flex: 1 1 auto; min-width: 0; display: flex; flex-direction: column; }}
  .detail-store {{ color: var(--green); font-weight: 800; font-size: 13px; }}
  .detail-title {{ margin: 4px 0 6px; font-size: 17px; line-height: 1.3; overflow-wrap: anywhere; word-break: break-word; }}
  .detail-weight {{ color: var(--muted); font-size: 12px; }}
  .detail-prices {{ display: flex; flex-wrap: wrap; gap: 6px 8px; align-items: baseline; margin-top: 8px; }}
  .detail-price {{ font-size: 24px; font-weight: 800; }}
  .detail-price small {{ font-size: 12px; font-weight: 600; color: var(--muted); }}
  .detail-note {{ margin-top: 8px; font-size: 11px; line-height: 1.35; color: var(--muted); overflow-wrap: anywhere; }}
  .detail-note[hidden] {{ display: none; }}
  .detail-chips {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }}
  .detail-section {{ margin-top: 18px; }}
  .detail-section h3 {{
    margin: 0 0 6px; font-size: 12px; font-weight: 700; color: var(--muted);
    text-transform: uppercase; letter-spacing: .04em;
  }}
  .detail-section p {{ margin: 0; font-size: 14px; line-height: 1.5; overflow-wrap: anywhere; white-space: pre-line; }}
  .detail-chars {{
    margin: 0; display: grid; grid-template-columns: minmax(0,.9fr) minmax(0,1.1fr);
    gap: 8px 12px; font-size: 13px;
  }}
  .detail-chars dt {{ color: var(--muted); overflow-wrap: anywhere; }}
  .detail-chars dd {{ margin: 0; overflow-wrap: anywhere; }}
  .detail-status {{ margin-top: 14px; font-size: 13px; color: var(--muted); text-align: center; }}
  .detail-status:empty {{ display: none; }}
  .detail-spinner {{
    margin: 16px auto 0; width: 26px; height: 26px; border-radius: 50%;
    border: 3px solid var(--surface-2); border-top-color: var(--green);
    animation: spin .8s linear infinite;
  }}
  .detail-spinner[hidden] {{ display: none; }}
  @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
  .detail-external {{
    display: block; margin-top: 16px; text-align: center; padding: 14px;
    border-radius: 14px; background: linear-gradient(135deg, #6ee7b7, #34d399);
    color: #061a14; font-weight: 800; text-decoration: none;
  }}
  .detail-external[hidden] {{ display: none; }}
  body.modal-open {{ overflow: hidden; }}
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
  @media (max-width: 380px) {{
    .shell {{ padding: 0 12px; }}
    .card {{ gap: 9px; padding: 9px; }}
    .thumb {{ flex: 0 0 76px; height: 96px; }}
    .name {{ font-size: 13px; }}
    .insight {{ gap: 6px; padding: 5px 7px; }}
    .insight .spark {{ flex: 0 0 48px; width: 48px; max-width: 48px; }}
    .price {{ font-size: 18px; }}
    .actions {{ gap: 4px; }}
    .fav-btn, .alert-btn, .share-btn, .go {{ width: 30px; height: 30px; }}
    .detail-thumb {{ flex: 0 0 84px; width: 84px; height: 84px; }}
    .detail-title {{ font-size: 15px; }}
    .detail-price {{ font-size: 21px; }}
    .detail-chars {{ grid-template-columns: 1fr; gap: 2px 0; }}
    .detail-chars dt {{ margin-top: 6px; }}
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
          <h1 data-i18n="brand_title">Де дешевше?</h1>
          <p class="sub">Сільпо · АТБ · Варус · Новус · Траш · Велмарт</p>
        </div>
      </div>
      <div class="head-actions">
        <button class="theme" id="lang-btn" type="button" data-i18n-title="lang_title" title="Мова / Language">🌐</button>
        <button class="theme" id="theme" type="button" data-i18n-title="theme_toggle" title="Змінити тему">☀️</button>
      </div>
    </div>

    {active_form}
  </header>

  {tip_html}

  <div id="summary">{summary}</div>
  <div id="errors">{errors_html}</div>
  {main_content}
</div>

<footer data-i18n="footer">Ціни залежать від міста та магазину · Telegram Mini App</footer>
{tabs_html}

<div class="sheet-backdrop" id="sheet-backdrop" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="sheet-title">
    <div class="sheet-head">
      <span class="sheet-title" id="sheet-title" data-i18n="sheet_default">Вибір</span>
      <button class="sheet-close" id="sheet-close" type="button" aria-label="Закрити" data-i18n-aria="close">✕</button>
    </div>
    <div class="sheet-list" id="sheet-list" role="listbox"></div>
  </div>
</div>

<div class="sheet-backdrop" id="lang-backdrop" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="lang-title">
    <div class="sheet-head">
      <span class="sheet-title" id="lang-title" data-i18n="lang_title">Мова / Language</span>
      <button class="sheet-close" id="lang-close" type="button" aria-label="Закрити" data-i18n-aria="close">✕</button>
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
      <span class="sheet-title" id="alert-title" data-i18n="alert_title">Сповіщення про ціну</span>
      <button class="sheet-close" id="alert-close" type="button" aria-label="Закрити" data-i18n-aria="close">✕</button>
    </div>
    <div class="alert-body">
      <div class="alert-product" id="alert-product"></div>
      <div class="alert-label" data-i18n="alert_when">Коли повідомляти</div>
      <div class="alert-modes" id="alert-modes" role="radiogroup" aria-label="Умова сповіщення" data-i18n-aria="alert_when">
        <button class="alert-mode is-active" type="button" data-mode="any" role="radio" aria-checked="true" data-i18n="mode_any">Будь-яке зниження</button>
        <button class="alert-mode" type="button" data-mode="target" role="radio" aria-checked="false" data-i18n="mode_target">Цільова ціна</button>
        <button class="alert-mode" type="button" data-mode="percent" role="radio" aria-checked="false" data-i18n="mode_percent">Мінімальна знижка</button>
      </div>
      <label class="alert-field" id="alert-target-wrap" hidden>
        <span data-i18n="alert_target_label">Цільова ціна, грн</span>
        <input type="number" id="alert-target" min="0.01" step="0.01" inputmode="decimal" placeholder="0.00">
      </label>
      <label class="alert-field" id="alert-percent-wrap" hidden>
        <span data-i18n="alert_percent_label">Знижка від попередньої ціни, %</span>
        <input type="number" id="alert-percent" min="1" max="90" step="1" inputmode="numeric" value="10">
      </label>
      <button class="submit alert-save" id="alert-save" type="button" data-i18n="save">Зберегти</button>
      <div class="form-status" id="alert-status" role="status"></div>
    </div>
  </div>
</div>

<div class="modal-backdrop" id="detail-backdrop" hidden>
  <div class="modal detail-modal" role="dialog" aria-modal="true" aria-labelledby="detail-title">
    <button class="modal-close" id="detail-close" type="button" aria-label="Закрити" data-i18n-aria="close">✕</button>
    <div class="detail-scroll">
      <div class="detail-hero">
        <div class="detail-thumb" id="detail-thumb"></div>
        <div class="detail-head">
          <div class="detail-store" id="detail-store"></div>
          <h2 class="detail-title" id="detail-title"></h2>
          <div class="detail-weight" id="detail-weight"></div>
          <div class="detail-prices" id="detail-prices"></div>
          <div class="detail-note" id="detail-note" hidden></div>
        </div>
      </div>
      <div class="detail-chips" id="detail-chips"></div>
      <section class="detail-section" id="detail-desc-wrap" hidden>
        <h3 data-i18n="detail_description">Опис</h3>
        <p id="detail-desc"></p>
      </section>
      <section class="detail-section" id="detail-ing-wrap" hidden>
        <h3 data-i18n="detail_ingredients">Склад</h3>
        <p id="detail-ing"></p>
      </section>
      <section class="detail-section" id="detail-char-wrap" hidden>
        <h3 data-i18n="detail_characteristics">Характеристики</h3>
        <dl class="detail-chars" id="detail-chars"></dl>
      </section>
      <div class="detail-status" id="detail-status" role="status"></div>
      <div class="detail-spinner" id="detail-spinner" hidden aria-hidden="true"></div>
      <a class="detail-external" id="detail-external" href="#" target="_blank"
         rel="noopener noreferrer" data-i18n="detail_open" hidden>Відкрити товар у магазині</a>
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
  var INITIAL_CARDS = {INITIAL_RESULT_CARDS};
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
      title_app: 'Де дешевше — Mini App',
      brand_title: 'Де дешевше?',
      theme_toggle: 'Змінити тему',
      footer: 'Ціни залежать від міста та магазину · Telegram Mini App',
      tabs_aria: 'Розділи',
      close: 'Закрити', sheet_default: 'Вибір', save: 'Зберегти',
      tab_search: 'Пошук', tab_sales: 'Акції', tab_favorites: 'Обране', tab_feedback: 'Відгук',
      search_btn: 'Знайти', sales_btn: 'Показати акції', feedback_btn: 'Надіслати',
      search_placeholder: 'Наприклад: молоко, огірок, банани',
      feedback_placeholder: 'Напишіть ідею або опишіть, що працює неправильно...',
      feedback_note: 'Повідомлення надійде адміністратору через бота.',
      searching: 'Шукаємо...', loading: 'Завантажуємо…',
      show_more: 'Показати ще',
      nothing_found: 'Нічого не знайшлося',
      nothing_found_hint: 'Спробуйте інший запит або виберіть більше магазинів.',
      no_sales: 'Акцій не знайдено',
      no_sales_hint: 'Спробуйте іншу категорію або виберіть більше магазинів.',
      suggest_product: 'Запропонувати товар',
      recent: 'Нещодавні', popular: 'Популярні',
      near_idle: 'Шукати біля мене',
      near_active: 'Шукаємо біля вас',
      near_geo_wait: 'Визначаємо вашу геопозицію…',
      near_geo_busy: 'Визначаємо місце…',
      near_geo_done: 'Геопозицію отримано. Шукаємо найближчі магазини…',
      near_geo_search: 'Шукаємо біля вас…',
      near_geo_fail: 'Не вдалося отримати геопозицію. Дозвольте доступ у налаштуваннях Telegram.',
      sale_title: 'Тип продажу', sale_prefix: 'Тип',
      opt_sale_all: 'усі', opt_sale_weighted: 'на вагу', opt_sale_piece: 'штучно', opt_sale_packed: 'упаковка',
      sort_title: 'Сортування', sort_prefix: 'Сортування',
      opt_sort_unit: 'ціна за кг/л', opt_sort_price: 'від найнижчої ціни до найвищої',
      opt_sort_discount: 'найбільша знижка', opt_sort_name: 'назва',
      category_title: 'Категорія', category_prefix: 'Категорія',
      opt_cat_all: 'Всі товари', opt_cat_dairy: 'Молочні продукти', opt_cat_meat: 'М’ясо та птиця',
      opt_cat_bakery: 'Хліб та випічка', opt_cat_fruits: 'Фрукти', opt_cat_vegetables: 'Овочі',
      opt_cat_drinks: 'Напої', opt_cat_sweets: 'Солодке', opt_cat_alcohol: 'Алкоголь',
      fb_cat_title: 'Тип повідомлення', fb_cat_prefix: 'Тип',
      opt_fb_idea: '💡 Ідея', opt_fb_bug: '🐛 Несправність', opt_fb_other: '✍️ Інше',
      favorites_loading: 'Завантажуємо обране…',
      favorites_need_tg: 'Відкрийте Mini App через Telegram, щоб бачити обране.',
      favorites_empty: 'У вас поки немає обраного. Натисніть ♡ на картці товару в пошуку або акціях.',
      favorites_error: 'Не вдалося завантажити обране. Спробуйте оновити сторінку.',
      summary_products: 'товарів', summary_sale_products: 'акційних товарів', summary_stores: 'магазинів',
      errors_title: 'Не вдалося отримати дані:',
      errors_partial: 'Деякі магазини не відповіли:',
      cur: 'грн', cur_kg: 'грн/кг',
      badge_action: 'акція',
      sale_weighted: 'на вагу', sale_piece: 'штучно', sale_packed: 'упаковка',
      product_fallback: 'Товар',
      fav_add: 'Додати в обране', fav_remove: 'Прибрати з обраного',
      alert_settings: 'Налаштувати сповіщення', share: 'Поділитися',
      atb_note: 'Ціна із застосунку АТБ — на полиці може бути вищою (до +10%)',
      insight_buy: 'Купувати зараз', insight_good: 'Гарна ціна',
      insight_wait: 'Можна зачекати', insight_neutral: 'Звична ціна',
      insight_note_min: 'мінімум за {{window}}',
      insight_note_below: 'на {{value}}% нижче звичної',
      insight_note_near_min: 'близько до мінімуму',
      insight_note_lower_mid: 'нижче середини діапазону',
      insight_note_max: 'максимум за {{window}}',
      insight_note_above: 'на {{value}}% вище звичної',
      insight_note_upper_mid: 'вище середини діапазону',
      insight_note_avg: 'середня {{value}} грн',
      insight_window: '{{n}} дн.',
      insight_title: 'Історія ціни: мін. {{min}}, сер. {{median}}, макс. {{max}} {{cur}}',
      insight_aria: 'Динаміка ціни: від {{low}} до {{high}} {{cur}}',
      alert_title: 'Сповіщення про ціну', alert_when: 'Коли повідомляти',
      mode_any: 'Будь-яке зниження', mode_target: 'Цільова ціна', mode_percent: 'Мінімальна знижка',
      alert_target_label: 'Цільова ціна, грн',
      alert_percent_label: 'Знижка від попередньої ціни, %',
      alert_err_target: 'Вкажіть цільову ціну більше нуля.',
      alert_err_percent: 'Вкажіть знижку від 1 до 90%.',
      alert_saving: 'Зберігаємо…', alert_saved: 'Сповіщення збережено 🔔',
      alert_save_failed: 'Не вдалося зберегти. Спробуйте ще раз.',
      toast_added: 'Додано в обране ⭐', toast_removed: 'Прибрано з обраного',
      toast_open_tg: 'Відкрийте Mini App через Telegram',
      toast_limit: 'Ліміт 100 товарів в обраному',
      toast_error: 'Не вдалося. Спробуйте ще раз',
      fb_short: 'Напишіть хоча б кілька символів.', fb_sending: 'Надсилаємо…',
      fb_thanks: 'Дякуємо! Відгук надіслано адміністратору 🙌',
      fb_failed: 'Не вдалося надіслати. Спробуйте ще раз або скористайтеся кнопкою «Відгук» у боті.',
      live_error_title: 'Не вдалося завантажити',
      live_error_hint: 'Перевірте з’єднання та спробуйте ще раз.',
      share_was: 'Було:',
      detail_open: 'Відкрити товар у магазині',
      detail_description: 'Опис', detail_ingredients: 'Склад',
      detail_characteristics: 'Характеристики',
      detail_loading: 'Завантажуємо деталі…',
      detail_unavailable: 'Детальну інформацію не знайдено',
      tip_sales: '<b>Акції:</b> показано товари зі знижкою у вибраних магазинах.',
      tip_favorites: '<b>Обране:</b> натисніть ♡ на картці товару, щоб стежити за ціною. Бот повідомить, коли ціна знизиться. 🔔 на картці в обраному змінює умову сповіщення.',
      tip_feedback: '<b>Маєте пропозицію?</b> Розкажіть про ідею або повідомте про помилку — ми обов’язково розглянемо ваш відгук.',
      lang_title: 'Мова / Language'
    }},
    ru: {{
      title_app: 'Где дешевле — Mini App',
      brand_title: 'Где дешевле?',
      theme_toggle: 'Сменить тему',
      footer: 'Цены зависят от города и магазина · Telegram Mini App',
      tabs_aria: 'Разделы',
      close: 'Закрыть', sheet_default: 'Выбор', save: 'Сохранить',
      tab_search: 'Поиск', tab_sales: 'Акции', tab_favorites: 'Избранное', tab_feedback: 'Отзыв',
      search_btn: 'Найти', sales_btn: 'Показать акции', feedback_btn: 'Отправить',
      search_placeholder: 'Например: молоко, огурец, бананы',
      feedback_placeholder: 'Напишите идею или опишите, что работает неправильно...',
      feedback_note: 'Сообщение придёт администратору через бота.',
      searching: 'Ищем...', loading: 'Загружаем…',
      show_more: 'Показать ещё',
      nothing_found: 'Ничего не найдено',
      nothing_found_hint: 'Попробуйте другой запрос или выберите больше магазинов.',
      no_sales: 'Акции не найдены',
      no_sales_hint: 'Попробуйте другую категорию или выберите больше магазинов.',
      suggest_product: 'Предложить товар',
      recent: 'Недавние', popular: 'Популярные',
      near_idle: 'Искать рядом со мной',
      near_active: 'Ищем рядом с вами',
      near_geo_wait: 'Определяем вашу геопозицию…',
      near_geo_busy: 'Определяем место…',
      near_geo_done: 'Геопозиция получена. Ищем ближайшие магазины…',
      near_geo_search: 'Ищем рядом с вами…',
      near_geo_fail: 'Не удалось получить геопозицию. Разрешите доступ в настройках Telegram.',
      sale_title: 'Тип продажи', sale_prefix: 'Тип',
      opt_sale_all: 'все', opt_sale_weighted: 'на вес', opt_sale_piece: 'поштучно', opt_sale_packed: 'упаковка',
      sort_title: 'Сортировка', sort_prefix: 'Сортировка',
      opt_sort_unit: 'цена за кг/л', opt_sort_price: 'от низкой цены к высокой',
      opt_sort_discount: 'наибольшая скидка', opt_sort_name: 'название',
      category_title: 'Категория', category_prefix: 'Категория',
      opt_cat_all: 'Все товары', opt_cat_dairy: 'Молочные продукты', opt_cat_meat: 'Мясо и птица',
      opt_cat_bakery: 'Хлеб и выпечка', opt_cat_fruits: 'Фрукты', opt_cat_vegetables: 'Овощи',
      opt_cat_drinks: 'Напитки', opt_cat_sweets: 'Сладкое', opt_cat_alcohol: 'Алкоголь',
      fb_cat_title: 'Тип сообщения', fb_cat_prefix: 'Тип',
      opt_fb_idea: '💡 Идея', opt_fb_bug: '🐛 Неисправность', opt_fb_other: '✍️ Другое',
      favorites_loading: 'Загружаем избранное…',
      favorites_need_tg: 'Откройте Mini App через Telegram, чтобы видеть избранное.',
      favorites_empty: 'У вас пока нет избранного. Нажмите ♡ на карточке товара в поиске или акциях.',
      favorites_error: 'Не удалось загрузить избранное. Попробуйте обновить страницу.',
      summary_products: 'товаров', summary_sale_products: 'акционных товаров', summary_stores: 'магазинов',
      errors_title: 'Не удалось получить данные:',
      errors_partial: 'Некоторые магазины не ответили:',
      cur: 'грн', cur_kg: 'грн/кг',
      badge_action: 'акция',
      sale_weighted: 'на вес', sale_piece: 'поштучно', sale_packed: 'упаковка',
      product_fallback: 'Товар',
      fav_add: 'Добавить в избранное', fav_remove: 'Убрать из избранного',
      alert_settings: 'Настроить уведомление', share: 'Поделиться',
      atb_note: 'Цена из приложения АТБ — на полке может быть выше (до +10%)',
      insight_buy: 'Покупать сейчас', insight_good: 'Хорошая цена',
      insight_wait: 'Можно подождать', insight_neutral: 'Обычная цена',
      insight_note_min: 'минимум за {{window}}',
      insight_note_below: 'на {{value}}% ниже обычной',
      insight_note_near_min: 'близко к минимуму',
      insight_note_lower_mid: 'ниже середины диапазона',
      insight_note_max: 'максимум за {{window}}',
      insight_note_above: 'на {{value}}% выше обычной',
      insight_note_upper_mid: 'выше середины диапазона',
      insight_note_avg: 'средняя {{value}} грн',
      insight_window: '{{n}} дн.',
      insight_title: 'История цены: мин. {{min}}, ср. {{median}}, макс. {{max}} {{cur}}',
      insight_aria: 'Динамика цены: от {{low}} до {{high}} {{cur}}',
      alert_title: 'Уведомление о цене', alert_when: 'Когда уведомлять',
      mode_any: 'Любое снижение', mode_target: 'Целевая цена', mode_percent: 'Минимальная скидка',
      alert_target_label: 'Целевая цена, грн',
      alert_percent_label: 'Скидка от предыдущей цены, %',
      alert_err_target: 'Укажите целевую цену больше нуля.',
      alert_err_percent: 'Укажите скидку от 1 до 90%.',
      alert_saving: 'Сохраняем…', alert_saved: 'Уведомление сохранено 🔔',
      alert_save_failed: 'Не удалось сохранить. Попробуйте ещё раз.',
      toast_added: 'Добавлено в избранное ⭐', toast_removed: 'Убрано из избранного',
      toast_open_tg: 'Откройте Mini App через Telegram',
      toast_limit: 'Лимит 100 товаров в избранном',
      toast_error: 'Не удалось. Попробуйте ещё раз',
      fb_short: 'Напишите хотя бы несколько символов.', fb_sending: 'Отправляем…',
      fb_thanks: 'Спасибо! Отзыв отправлен администратору 🙌',
      fb_failed: 'Не удалось отправить. Попробуйте ещё раз или используйте кнопку «Отзыв» в боте.',
      live_error_title: 'Не удалось загрузить',
      live_error_hint: 'Проверьте соединение и попробуйте ещё раз.',
      share_was: 'Было:',
      detail_open: 'Открыть товар в магазине',
      detail_description: 'Описание', detail_ingredients: 'Состав',
      detail_characteristics: 'Характеристики',
      detail_loading: 'Загружаем детали…',
      detail_unavailable: 'Подробная информация не найдена',
      tip_sales: '<b>Акции:</b> показаны товары со скидкой в выбранных магазинах.',
      tip_favorites: '<b>Избранное:</b> нажмите ♡ на карточке товара, чтобы следить за ценой. Бот сообщит, когда цена снизится. 🔔 на карточке в избранном меняет условие уведомления.',
      tip_feedback: '<b>Есть предложение?</b> Расскажите об идее или сообщите об ошибке — мы обязательно рассмотрим ваш отзыв.',
      lang_title: 'Язык / Language'
    }},
    en: {{
      title_app: 'Where cheaper — Mini App',
      brand_title: 'Where cheaper?',
      theme_toggle: 'Toggle theme',
      footer: 'Prices depend on the city and store · Telegram Mini App',
      tabs_aria: 'Sections',
      close: 'Close', sheet_default: 'Select', save: 'Save',
      tab_search: 'Search', tab_sales: 'Deals', tab_favorites: 'Favorites', tab_feedback: 'Feedback',
      search_btn: 'Search', sales_btn: 'Show deals', feedback_btn: 'Send',
      search_placeholder: 'For example: milk, cucumber, bananas',
      feedback_placeholder: 'Write an idea or describe what is not working...',
      feedback_note: 'Your message will be delivered to the admin via the bot.',
      searching: 'Searching...', loading: 'Loading…',
      show_more: 'Show more',
      nothing_found: 'Nothing found',
      nothing_found_hint: 'Try another query or select more stores.',
      no_sales: 'No deals found',
      no_sales_hint: 'Try another category or select more stores.',
      suggest_product: 'Suggest a product',
      recent: 'Recent', popular: 'Popular',
      near_idle: 'Search near me',
      near_active: 'Searching near you',
      near_geo_wait: 'Detecting your location…',
      near_geo_busy: 'Detecting location…',
      near_geo_done: 'Location received. Looking for the nearest stores…',
      near_geo_search: 'Searching near you…',
      near_geo_fail: 'Could not get your location. Allow access in Telegram settings.',
      sale_title: 'Sale type', sale_prefix: 'Type',
      opt_sale_all: 'all', opt_sale_weighted: 'by weight', opt_sale_piece: 'per piece', opt_sale_packed: 'packed',
      sort_title: 'Sorting', sort_prefix: 'Sort',
      opt_sort_unit: 'price per kg/l', opt_sort_price: 'lowest to highest price',
      opt_sort_discount: 'biggest discount', opt_sort_name: 'name',
      category_title: 'Category', category_prefix: 'Category',
      opt_cat_all: 'All products', opt_cat_dairy: 'Dairy', opt_cat_meat: 'Meat and poultry',
      opt_cat_bakery: 'Bread and bakery', opt_cat_fruits: 'Fruits', opt_cat_vegetables: 'Vegetables',
      opt_cat_drinks: 'Drinks', opt_cat_sweets: 'Sweets', opt_cat_alcohol: 'Alcohol',
      fb_cat_title: 'Message type', fb_cat_prefix: 'Type',
      opt_fb_idea: '💡 Idea', opt_fb_bug: '🐛 Bug', opt_fb_other: '✍️ Other',
      favorites_loading: 'Loading favorites…',
      favorites_need_tg: 'Open the Mini App via Telegram to see your favorites.',
      favorites_empty: 'No favorites yet. Tap ♡ on a product card in search or deals.',
      favorites_error: 'Could not load favorites. Try refreshing the page.',
      summary_products: 'products', summary_sale_products: 'deal products', summary_stores: 'stores',
      errors_title: 'Could not load data:',
      errors_partial: 'Some stores did not respond:',
      cur: 'UAH', cur_kg: 'UAH/kg',
      badge_action: 'deal',
      sale_weighted: 'by weight', sale_piece: 'per piece', sale_packed: 'packed',
      product_fallback: 'Product',
      fav_add: 'Add to favorites', fav_remove: 'Remove from favorites',
      alert_settings: 'Set up alert', share: 'Share',
      atb_note: 'ATB app price — the shelf price may be higher (up to +10%)',
      insight_buy: 'Buy now', insight_good: 'Good price',
      insight_wait: 'Can wait', insight_neutral: 'Usual price',
      insight_note_min: 'lowest in {{window}}',
      insight_note_below: '{{value}}% below usual',
      insight_note_near_min: 'close to the minimum',
      insight_note_lower_mid: 'below the middle of the range',
      insight_note_max: 'highest in {{window}}',
      insight_note_above: '{{value}}% above usual',
      insight_note_upper_mid: 'above the middle of the range',
      insight_note_avg: 'average {{value}} UAH',
      insight_window: '{{n}} d.',
      insight_title: 'Price history: min {{min}}, avg {{median}}, max {{max}} {{cur}}',
      insight_aria: 'Price trend: from {{low}} to {{high}} {{cur}}',
      alert_title: 'Price alert', alert_when: 'When to notify',
      mode_any: 'Any price drop', mode_target: 'Target price', mode_percent: 'Minimum discount',
      alert_target_label: 'Target price, UAH',
      alert_percent_label: 'Discount from the previous price, %',
      alert_err_target: 'Enter a target price greater than zero.',
      alert_err_percent: 'Enter a discount from 1 to 90%.',
      alert_saving: 'Saving…', alert_saved: 'Alert saved 🔔',
      alert_save_failed: 'Could not save. Try again.',
      toast_added: 'Added to favorites ⭐', toast_removed: 'Removed from favorites',
      toast_open_tg: 'Open the Mini App via Telegram',
      toast_limit: 'Limit of 100 favorites reached',
      toast_error: 'Something went wrong. Try again',
      fb_short: 'Please write at least a few characters.', fb_sending: 'Sending…',
      fb_thanks: 'Thank you! Your feedback has been sent to the admin 🙌',
      fb_failed: 'Could not send. Try again or use the Feedback button in the bot.',
      live_error_title: 'Could not load',
      live_error_hint: 'Check your connection and try again.',
      share_was: 'Was:',
      detail_open: 'Open product in the store',
      detail_description: 'Description', detail_ingredients: 'Ingredients',
      detail_characteristics: 'Specifications',
      detail_loading: 'Loading details…',
      detail_unavailable: 'No detailed information found',
      tip_sales: '<b>Deals:</b> discounted items in selected stores.',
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

  function langValue(lang, key) {{
    return (I18N[lang] && I18N[lang][key]) || (I18N.uk[key]) || key;
  }}

  // Підстановка {{window}}, {{value}} тощо у локалізовані шаблони.
  function fill(template, vars) {{
    var out = String(template == null ? '' : template);
    if (!vars) return out;
    Object.keys(vars).forEach(function (key) {{
      out = out.split('{{' + key + '}}').join(String(vars[key] == null ? '' : vars[key]));
    }});
    return out;
  }}

  function tf(key, vars) {{
    return fill(t(key), vars);
  }}

  // Ключі локалізації для красивих селекторів.
  var SELECT_I18N = {{
    sale: {{
      title: 'sale_title', prefix: 'sale_prefix',
      options: {{ all: 'opt_sale_all', weighted: 'opt_sale_weighted', piece: 'opt_sale_piece', packed: 'opt_sale_packed' }}
    }},
    sort: {{
      title: 'sort_title', prefix: 'sort_prefix',
      options: {{ unit: 'opt_sort_unit', price: 'opt_sort_price', discount: 'opt_sort_discount', name: 'opt_sort_name' }}
    }},
    category: {{
      title: 'category_title', prefix: 'category_prefix',
      options: {{
        all: 'opt_cat_all', dairy: 'opt_cat_dairy', meat: 'opt_cat_meat',
        bakery: 'opt_cat_bakery', fruits: 'opt_cat_fruits', vegetables: 'opt_cat_vegetables',
        drinks: 'opt_cat_drinks', sweets: 'opt_cat_sweets', alcohol: 'opt_cat_alcohol'
      }}
    }},
    feedback: {{
      title: 'fb_cat_title', prefix: 'fb_cat_prefix',
      options: {{ idea: 'opt_fb_idea', bug: 'opt_fb_bug', other: 'opt_fb_other' }}
    }}
  }};

  function localizeSelects(lang) {{
    document.querySelectorAll('[data-select][data-i18n-select]').forEach(function (select) {{
      var map = SELECT_I18N[select.getAttribute('data-i18n-select')];
      if (!map) return;
      select.dataset.title = langValue(lang, map.title);
      var prefix = select.querySelector('.select-prefix');
      if (prefix) prefix.textContent = langValue(lang, map.prefix);
      var options = [];
      try {{
        options = JSON.parse(select.dataset.options || '[]');
      }} catch (err) {{
        options = [];
      }}
      options = options.map(function (opt) {{
        var value = String(opt[0]);
        var key = map.options[value];
        return [value, key ? langValue(lang, key) : String(opt[1])];
      }});
      select.dataset.options = JSON.stringify(options);
      var input = select.querySelector('input[type=hidden]');
      var current = input ? input.value : '';
      var valueEl = select.querySelector('.select-value');
      if (valueEl) {{
        for (var i = 0; i < options.length; i += 1) {{
          if (String(options[i][0]) === String(current)) {{
            valueEl.textContent = options[i][1];
            break;
          }}
        }}
      }}
    }});
  }}

  function localizeInsights(lang) {{
    var cur = langValue(lang, 'cur');
    document.querySelectorAll('[data-insight]').forEach(function (el) {{
      var labelKey = el.getAttribute('data-label-key');
      var noteKey = el.getAttribute('data-note-key');
      var noteValue = el.getAttribute('data-note-value') || '';
      var windowDays = el.getAttribute('data-window') || '';
      var minV = el.getAttribute('data-min') || '';
      var medianV = el.getAttribute('data-median') || '';
      var maxV = el.getAttribute('data-max') || '';
      var labelEl = el.querySelector('.insight-text b');
      if (labelEl && labelKey) labelEl.textContent = langValue(lang, labelKey);
      var noteEl = el.querySelector('.insight-note');
      if (noteEl && noteKey) {{
        var note = langValue(lang, noteKey);
        note = fill(note, {{
          window: fill(langValue(lang, 'insight_window'), {{ n: windowDays }}),
          value: noteValue
        }});
        noteEl.textContent = ' · ' + note;
      }}
      if (minV && medianV && maxV) {{
        el.setAttribute('title', fill(langValue(lang, 'insight_title'), {{
          min: minV, median: medianV, max: maxV, cur: cur
        }}));
      }}
      var spark = el.querySelector('.spark');
      if (spark && minV && maxV) {{
        spark.setAttribute('aria-label', fill(langValue(lang, 'insight_aria'), {{
          low: minV, high: maxV, cur: cur
        }}));
      }}
    }});
  }}

  function applyLang(lang) {{
    if (!I18N[lang]) lang = 'uk';
    try {{ localStorage.setItem('gde-lang', lang); }} catch (err) {{}}
    document.documentElement.lang = lang;
    document.title = langValue(lang, 'title_app');

    document.querySelectorAll('[data-i18n]').forEach(function (el) {{
      el.textContent = langValue(lang, el.getAttribute('data-i18n'));
    }});
    document.querySelectorAll('[data-i18n-html]').forEach(function (el) {{
      el.innerHTML = langValue(lang, el.getAttribute('data-i18n-html'));
    }});
    document.querySelectorAll('[data-i18n-ph]').forEach(function (el) {{
      el.setAttribute('placeholder', langValue(lang, el.getAttribute('data-i18n-ph')));
    }});
    document.querySelectorAll('[data-i18n-title]').forEach(function (el) {{
      el.setAttribute('title', langValue(lang, el.getAttribute('data-i18n-title')));
    }});
    document.querySelectorAll('[data-i18n-aria]').forEach(function (el) {{
      el.setAttribute('aria-label', langValue(lang, el.getAttribute('data-i18n-aria')));
    }});

    var tip = document.getElementById('tip-text');
    if (tip) {{
      var tipKey = 'tip_' + ACTIVE_TAB;
      tip.innerHTML = langValue(lang, tipKey);
    }}

    localizeSelects(lang);
    localizeInsights(lang);

    var langTitle = document.getElementById('lang-title');
    if (langTitle) langTitle.textContent = langValue(lang, 'lang_title');
    var langBackdrop = document.getElementById('lang-backdrop');
    if (langBackdrop) {{
      langBackdrop.querySelectorAll('[data-lang]').forEach(function (btn) {{
        var on = btn.getAttribute('data-lang') === lang;
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-selected', on ? 'true' : 'false');
      }});
    }}

    var nearBtn = document.getElementById('near-btn');
    if (nearBtn) {{
      var nearText = nearBtn.querySelector('.near-text');
      var nearBusy = nearBtn.classList.contains('is-busy');
      var nearActive = nearBtn.classList.contains('is-active');
      if (nearText && !nearBusy) {{
        nearText.textContent = langValue(lang, nearActive ? 'near_active' : 'near_idle');
      }}
    }}

    var moreBtn = document.getElementById('more');
    if (moreBtn && !moreBtn.hidden) {{
      var gridEl = document.getElementById('grid');
      var totalCards = gridEl ? gridEl.querySelectorAll('.card').length : 0;
      var visibleCards = gridEl ? gridEl.querySelectorAll('.card:not([hidden])').length : 0;
      moreBtn.textContent = langValue(lang, 'show_more') + ' (' + Math.max(0, totalCards - visibleCards) + ')';
    }}

    refreshDetailLabels();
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
    sheetTitle.textContent = select.dataset.title || t('sheet_default');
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
      setNearStatus(t('near_geo_wait'));
      setNearButton(t('near_geo_busy'), true, true);
      getLocation().then(function (loc) {{
        if (!loc || typeof loc.latitude !== 'number' || typeof loc.longitude !== 'number') {{
          setNearStatus(t('near_geo_fail'));
          setNearButton(t('near_idle'), false, false);
          return;
        }}
        if (!nearForm) return;
        var lat = nearForm.querySelector('.loc-lat');
        var lon = nearForm.querySelector('.loc-lon');
        if (lat) lat.value = loc.latitude;
        if (lon) lon.value = loc.longitude;
        var addr = nearForm.querySelector('input[name="address"]');
        if (addr) addr.value = '';
        setNearStatus(t('near_geo_done'));
        setNearButton(t('near_geo_search'), true, true);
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

  function activeSearchForm() {{
    var tab = ACTIVE_TAB || 'search';
    var form = document.querySelector('form[data-live][data-tab="' + tab + '"]');
    if (form) return form;
    var forms = document.querySelectorAll('form[data-live]');
    return forms.length ? forms[0] : null;
  }}

  function bindMoreButton() {{
    var more = document.getElementById('more');
    if (!more) return;
    more.onclick = function () {{
      if (more.disabled) return;
      var form = activeSearchForm();
      var tab = form
        ? (form.getAttribute('data-tab') || ACTIVE_TAB || 'search')
        : (ACTIVE_TAB || 'search');
      var endpoint = tab === 'search' ? '/api/search' : '/api/sales';
      var params;
      if (form) {{
        params = formParams(form);
      }} else {{
        params = new URLSearchParams();
        params.set('tab', tab);
      }}
      params.set('format', 'html');
      params.set('append', '1');
      params.set('offset', String(more.getAttribute('data-offset') || INITIAL_CARDS));
      var grid = document.getElementById('grid');
      var wrap = document.getElementById('more-wrap');
      var label = more.textContent;
      more.disabled = true;
      more.textContent = t('searching');
      fetch(endpoint + '?' + params.toString(), {{
        headers: {{ 'X-Telegram-Init-Data': initData() }}
      }})
        .then(function (res) {{ return res.json(); }})
        .then(function (data) {{
          if (grid && data && data.html) {{
            var holder = document.createElement('div');
            holder.innerHTML = data.html;
            while (holder.firstChild) {{
              grid.appendChild(holder.firstChild);
            }}
          }}
          if (wrap) wrap.innerHTML = (data && data.more_html) || '';
          bindMoreButton();
          applyLang(currentLang());
          loadFavoriteKeys();
        }})
        .catch(function () {{
          more.disabled = false;
          more.textContent = label;
        }});
    }};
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
    if (grid) grid.innerHTML = data.html || '';
    if (summary) summary.innerHTML = data.summary_html || '';
    if (errors) errors.innerHTML = data.errors_html || '';
    if (moreWrap) moreWrap.innerHTML = data.more_html || '';
    bindMoreButton();
    applyLang(currentLang());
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
            + '<h3>' + escapeHtml(t('live_error_title')) + '</h3>'
            + '<p>' + escapeHtml(t('live_error_hint')) + '</p></div>';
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
    sheetTitle.textContent = select.dataset.title || t('sheet_default');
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
        status.textContent = t('fb_short');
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
      status.textContent = t('fb_sending');
      if (sendBtn) {{
        sendBtn.disabled = true;
        sendBtn.textContent = t('fb_sending');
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
            status.textContent = t('fb_thanks');
            if (textEl) textEl.value = '';
            return;
          }}
          throw new Error((out.data && out.data.error) || 'failed');
        }})
        .catch(function () {{
          status.className = 'form-status is-error';
          status.textContent = t('fb_failed');
        }})
        .finally(function () {{
          if (sendBtn) {{
            sendBtn.disabled = false;
            sendBtn.textContent = t('feedback_btn');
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
    var label = active ? t('fav_remove') : t('fav_add');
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
      var name = settings.name || (product && product.name) || t('product_fallback');
      var price = settings.price != null ? settings.price : (product && product.price);
      alertProductEl.textContent = price != null
        ? name + ' · ' + Number(price).toFixed(2) + ' ' + t('cur')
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
            alertStatus.textContent = t('alert_err_target');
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
            alertStatus.textContent = t('alert_err_percent');
          }}
          return;
        }}
        payload.mode = 'percent';
        payload.alert_percent = percent;
      }}
      alertSaveBtn.disabled = true;
      if (alertStatus) {{
        alertStatus.className = 'form-status';
        alertStatus.textContent = t('alert_saving');
      }}
      favoriteRequest(payload).then(function (out) {{
        if (!out.ok || !out.data || !out.data.ok) throw new Error('failed');
        toast(t('alert_saved'));
        closeAlertSheet();
        if (document.getElementById('favorites-grid')) loadFavorites();
      }}).catch(function () {{
        if (alertStatus) {{
          alertStatus.className = 'form-status is-error';
          alertStatus.textContent = t('alert_save_failed');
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
      var name = String(item.name || t('product_fallback'));
      var store = String(item.store || '');
      var price = item.price != null ? Number(item.price) : null;
      var oldPrice = item.old_price != null ? Number(item.old_price) : null;
      var productUrl = String(item.url || '');
      var lines = ['🛒 ' + name];
      if (store) lines.push('🏪 ' + store);
      if (price != null && isFinite(price)) lines.push('💰 ' + price.toFixed(2) + ' ' + t('cur'));
      if (oldPrice != null && isFinite(oldPrice)) lines.push(t('share_was') + ' ' + oldPrice.toFixed(2) + ' ' + t('cur'));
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
          toast(t('toast_added'));
          openAlertSheet(product, key, {{
            mode: 'any',
            name: product.name,
            price: product.price
          }});
        }} else {{
          toast(t('toast_removed'));
          var card = btn.closest('.card');
          if (card && card.parentElement && card.parentElement.id === 'favorites-grid') {{
            card.remove();
          }}
        }}
      }})
      .catch(function (err) {{
        var message = err && err.message ? err.message : '';
        if (message === 'no-init' || message === 'unauthorized') {{
          toast(t('toast_open_tg'));
        }} else if (message === 'limit') {{
          toast(t('toast_limit'));
        }} else {{
          toast(t('toast_error'));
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
        favoritesStatus.textContent = t('favorites_need_tg');
      }}
      return;
    }}
    if (favoritesStatus) favoritesStatus.textContent = t('favorites_loading');
    fetch('/api/favorites?format=html', {{
      headers: {{ 'X-Telegram-Init-Data': init }}
    }})
      .then(function (res) {{ return res.json(); }})
      .then(function (data) {{
        if (!data || !data.ok) throw new Error('failed');
        favoritesGrid.innerHTML = data.html || '';
        if (data.keys) applyFavoriteKeys(data.keys);
        applyLang(currentLang());
        if (favoritesStatus) {{
          favoritesStatus.textContent = data.count
            ? ''
            : t('favorites_empty');
        }}
      }})
      .catch(function () {{
        if (favoritesStatus) {{
          favoritesStatus.textContent = t('favorites_error');
        }}
      }});
  }}

  // --- Деталі товару: модальне вікно з описом, складом і характеристиками ---
  var detailBackdrop = document.getElementById('detail-backdrop');
  var detailCloseBtn = document.getElementById('detail-close');
  var detailExternal = document.getElementById('detail-external');
  var detailState = {{ product: null, data: null, statusKey: '' }};
  var detailCache = {{}};
  var DETAIL_SALE_CLASS = {{ weighted: 'tag-weight', piece: 'tag-piece', packed: 'tag-packed' }};

  function setDetailText(id, text) {{
    var el = document.getElementById(id);
    if (el) el.textContent = text == null ? '' : String(text);
  }}

  function renderDetailThumb(image, name) {{
    var box = document.getElementById('detail-thumb');
    if (!box) return;
    box.innerHTML = '';
    box.classList.remove('is-fallback');
    var fallback = document.createElement('span');
    fallback.className = 'img-fallback';
    fallback.setAttribute('aria-hidden', 'true');
    fallback.textContent = '🛍️';
    if (image) {{
      var img = document.createElement('img');
      img.alt = name || '';
      img.loading = 'eager';
      img.onerror = function () {{
        img.remove();
        box.classList.add('is-fallback');
      }};
      img.src = image;
      box.appendChild(img);
    }} else {{
      box.classList.add('is-fallback');
    }}
    box.appendChild(fallback);
  }}

  function safeHttpUrl(url) {{
    return /^https?:\/\//i.test(url || '') ? url : '';
  }}

  function updateDetailExternal() {{
    if (!detailExternal) return;
    var product = detailState && detailState.product ? detailState.product : {{}};
    var data = detailState && detailState.data ? detailState.data : {{}};
    var url = safeHttpUrl(data.url || product.url || '');
    if (url) {{
      detailExternal.href = url;
      detailExternal.hidden = false;
      detailExternal.textContent = t('detail_open');
    }} else {{
      detailExternal.hidden = true;
      detailExternal.removeAttribute('href');
    }}
  }}

  function renderDetailBase(product) {{
    product = product || {{}};
    var unit = product.price_unit === 'кг' ? t('cur_kg') : t('cur');
    var discount = Number(product.discount_percent || 0);
    renderDetailThumb(product.image, product.name);
    setDetailText('detail-store', product.store || '');
    setDetailText('detail-title', product.name || t('product_fallback'));
    setDetailText('detail-weight', product.weight || '');

    var prices = document.getElementById('detail-prices');
    if (prices) {{
      var html = '';
      html += '<span class="detail-price">' + Number(product.price || 0).toFixed(2)
        + ' <small>' + escapeHtml(unit) + '</small></span>';
      if (product.old_price != null) {{
        html += '<span class="old">' + Number(product.old_price).toFixed(2)
          + ' ' + escapeHtml(unit) + '</span>';
      }}
      if (discount) html += '<span class="discount">−' + discount + '%</span>';
      prices.innerHTML = html;
    }}

    var noteEl = document.getElementById('detail-note');
    if (noteEl) {{
      if (product.price_note) {{
        noteEl.textContent = 'ℹ️ ' + t('atb_note');
        noteEl.hidden = false;
      }} else {{
        noteEl.textContent = '';
        noteEl.hidden = true;
      }}
    }}

    var chips = document.getElementById('detail-chips');
    if (chips) {{
      var chipHtml = '';
      var sale = product.sale_type || '';
      if (sale) {{
        var cls = DETAIL_SALE_CLASS[sale] || 'tag-packed';
        chipHtml += '<span class="tag ' + cls + '">' + escapeHtml(t('sale_' + sale)) + '</span>';
      }}
      if (product.on_sale && !discount) {{
        chipHtml += '<span class="tag tag-action">' + escapeHtml(t('badge_action')) + '</span>';
      }}
      chips.innerHTML = chipHtml;
    }}
    updateDetailExternal();
  }}

  function setDetailSection(wrapId, textId, text) {{
    var wrap = document.getElementById(wrapId);
    var el = document.getElementById(textId);
    if (!wrap || !el) return;
    var clean = String(text == null ? '' : text).trim();
    if (clean) {{
      el.textContent = clean;
      wrap.hidden = false;
    }} else {{
      el.textContent = '';
      wrap.hidden = true;
    }}
  }}

  function renderDetailChars(list) {{
    var wrap = document.getElementById('detail-char-wrap');
    var box = document.getElementById('detail-chars');
    if (!wrap || !box) return;
    box.innerHTML = '';
    var items = Array.isArray(list) ? list.filter(function (item) {{
      return item && item.name && item.value;
    }}) : [];
    if (!items.length) {{
      wrap.hidden = true;
      return;
    }}
    items.forEach(function (item) {{
      var dt = document.createElement('dt');
      dt.textContent = String(item.name);
      var dd = document.createElement('dd');
      dd.textContent = String(item.value);
      box.appendChild(dt);
      box.appendChild(dd);
    }});
    wrap.hidden = false;
  }}

  function renderDetailData(data) {{
    data = data || {{}};
    if (!detailState) return;
    detailState.data = data;
    if (data.image && detailState.product && !detailState.product.image) {{
      detailState.product.image = data.image;
      renderDetailThumb(data.image, detailState.product.name);
    }}
    setDetailSection('detail-desc-wrap', 'detail-desc', data.description);
    setDetailSection('detail-ing-wrap', 'detail-ing', data.ingredients);
    renderDetailChars(data.characteristics);
    updateDetailExternal();
  }}

  function setDetailStatus(key) {{
    if (detailState) detailState.statusKey = key || '';
    var status = document.getElementById('detail-status');
    if (status) status.textContent = key ? t(key) : '';
  }}

  function loadDetail(product) {{
    var spinner = document.getElementById('detail-spinner');
    setDetailSection('detail-desc-wrap', 'detail-desc', '');
    setDetailSection('detail-ing-wrap', 'detail-ing', '');
    renderDetailChars([]);
    var url = product && product.url ? String(product.url) : '';
    if (url && detailCache[url]) {{
      if (spinner) spinner.hidden = true;
      setDetailStatus('');
      renderDetailData(detailCache[url]);
      return;
    }}
    if (!url) {{
      if (spinner) spinner.hidden = true;
      setDetailStatus('detail_unavailable');
      return;
    }}
    setDetailStatus('detail_loading');
    if (spinner) spinner.hidden = false;
    fetch('/api/product/details?url=' + encodeURIComponent(url))
      .then(function (res) {{
        return res.json().then(function (payload) {{
          return {{ ok: res.ok, data: payload }};
        }}).catch(function () {{
          return {{ ok: false, data: {{}} }};
        }});
      }})
      .then(function (out) {{
        if (!detailState || detailState.product !== product) return;
        if (spinner) spinner.hidden = true;
        var data = out.data || {{}};
        if (out.ok && data.ok) {{
          detailCache[url] = data;
          setDetailStatus('');
          renderDetailData(data);
        }} else {{
          setDetailStatus('detail_unavailable');
        }}
      }})
      .catch(function () {{
        if (!detailState || detailState.product !== product) return;
        if (spinner) spinner.hidden = true;
        setDetailStatus('detail_unavailable');
      }});
  }}

  function openDetail(product) {{
    if (!detailBackdrop || !product) return;
    detailState = {{ product: product, data: null, statusKey: '' }};
    renderDetailBase(product);
    loadDetail(product);
    detailBackdrop.hidden = false;
    document.body.classList.add('modal-open');
    if (detailCloseBtn) {{
      try {{ detailCloseBtn.focus({{ preventScroll: true }}); }} catch (err) {{}}
    }}
    if (tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred) {{
      try {{ tg.HapticFeedback.impactOccurred('light'); }} catch (err) {{}}
    }}
  }}

  function closeDetail() {{
    if (!detailBackdrop) return;
    detailBackdrop.hidden = true;
    document.body.classList.remove('modal-open');
    if (detailState) {{
      detailState.product = null;
      detailState.data = null;
      detailState.statusKey = '';
    }}
  }}

  function refreshDetailLabels() {{
    if (typeof detailState === 'undefined' || !detailState || !detailState.product) return;
    renderDetailBase(detailState.product);
    if (detailState.data) renderDetailData(detailState.data);
    var status = document.getElementById('detail-status');
    if (status) status.textContent = detailState.statusKey ? t(detailState.statusKey) : '';
  }}

  if (detailCloseBtn) detailCloseBtn.addEventListener('click', closeDetail);
  if (detailBackdrop) {{
    detailBackdrop.addEventListener('click', function (e) {{
      if (e.target === detailBackdrop) closeDetail();
    }});
  }}
  if (detailExternal) {{
    detailExternal.addEventListener('click', function (e) {{
      var href = safeHttpUrl(detailExternal.getAttribute('href') || '');
      if (tg && typeof tg.openLink === 'function' && href) {{
        e.preventDefault();
        tg.openLink(href);
      }} else if (!href) {{
        e.preventDefault();
      }}
    }});
  }}

  document.addEventListener('click', function (e) {{
    if (!e.target || typeof e.target.closest !== 'function') return;
    var card = e.target.closest('.card[data-product]');
    if (!card) return;
    if (e.target.closest('.fav-btn, .alert-btn, .share-btn, a, button, input, label')) return;
    var product = {{}};
    try {{
      product = JSON.parse(card.getAttribute('data-product') || '{{}}');
    }} catch (err) {{
      product = {{}};
    }}
    openDetail(product);
  }});

  document.addEventListener('keydown', function (e) {{
    if (e.key === 'Escape') {{
      if (detailBackdrop && !detailBackdrop.hidden) {{
        closeDetail();
        return;
      }}
      if (alertBackdrop && !alertBackdrop.hidden) {{
        closeAlertSheet();
        return;
      }}
    }}
    if (e.key !== 'Enter' && e.key !== ' ' && e.key !== 'Spacebar') return;
    var active = document.activeElement;
    if (!active || !active.classList || !active.classList.contains('card')) return;
    var card = active.closest('.card[data-product]');
    if (!card) return;
    e.preventDefault();
    var product = {{}};
    try {{
      product = JSON.parse(card.getAttribute('data-product') || '{{}}');
    }} catch (err) {{
      product = {{}};
    }}
    openDetail(product);
  }});

  loadFavoriteKeys();
  loadFavorites();
  bindMoreButton();
}})();
</script>
</body>
</html>
"""
