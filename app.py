# -*- coding: utf-8 -*-
"""Сумісний entrypoint Mini App.

Реалізація рознесена по пакету :mod:`app`. Цей файл зберігає історичні
публічні імена та точку входу ``python app.py``.
"""
from __future__ import annotations

from logging_config import get_logger

from app import Handler, main
from app.auth import _bot_token, _bot_token_lock, _safe_url, _validated_identity
from app.constants import (
    DEFAULT_RESULT_LIMIT,
    FEEDBACK_CATEGORIES,
    FEEDBACK_MAX,
    FEEDBACK_WINDOW,
    HOST,
    INITIAL_RESULT_CARDS,
    PAGE_SIZE,
    POPULAR_QUERIES,
    PORT,
    SALE_CLASS,
    SALE_LABELS,
    STORE_LABELS,
    USER_SEARCH_QUIET_SECONDS,
    WARMUP_QUERIES,
)
from app.server import _prewarm_location, _warm_popular_searches
from app.services_favorites import (
    attach_insights,
    favorite_key,
    favorite_payload,
    favorite_products,
    mark_favorite_products,
)
from app.services_notifications import _deliver_admins, notify_admins
from app.state import (
    FAVORITES,
    HISTORY,
    STORE,
    _feedback_hits,
    _feedback_lock,
    _last_user_search_at,
    _user_search_lock,
    feedback_allowed,
    note_user_search,
    user_search_recent,
)
from app.utils import (
    esc,
    local_ip,
    location_controls,
    price_text,
    read_location,
    sparkline,
)
from app.web_components import (
    custom_select,
    filter_and_sort_products,
    render_alert_button,
    render_card,
    render_empty_state,
    render_errors_html,
    render_favorite_button,
    render_insight,
    render_more_button,
    render_results_fragment,
    render_summary_html,
)
from app.web_page import render_page

LOG = get_logger("app")

__all__ = [
    "DEFAULT_RESULT_LIMIT",
    "FEEDBACK_CATEGORIES",
    "FEEDBACK_MAX",
    "FEEDBACK_WINDOW",
    "FAVORITES",
    "Handler",
    "HISTORY",
    "HOST",
    "INITIAL_RESULT_CARDS",
    "LOG",
    "PAGE_SIZE",
    "POPULAR_QUERIES",
    "PORT",
    "SALE_CLASS",
    "SALE_LABELS",
    "STORE",
    "STORE_LABELS",
    "USER_SEARCH_QUIET_SECONDS",
    "WARMUP_QUERIES",
    "_bot_token",
    "_bot_token_lock",
    "_deliver_admins",
    "_feedback_hits",
    "_feedback_lock",
    "_last_user_search_at",
    "_prewarm_location",
    "_safe_url",
    "_user_search_lock",
    "_validated_identity",
    "_warm_popular_searches",
    "attach_insights",
    "custom_select",
    "esc",
    "favorite_key",
    "favorite_payload",
    "favorite_products",
    "feedback_allowed",
    "filter_and_sort_products",
    "local_ip",
    "location_controls",
    "main",
    "mark_favorite_products",
    "note_user_search",
    "notify_admins",
    "price_text",
    "read_location",
    "render_alert_button",
    "render_card",
    "render_empty_state",
    "render_errors_html",
    "render_favorite_button",
    "render_insight",
    "render_more_button",
    "render_page",
    "render_results_fragment",
    "render_summary_html",
    "sparkline",
    "user_search_recent",
]

if __name__ == "__main__":
    main()
